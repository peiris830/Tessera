"""DynamoDB access for the events table. The only module that talks to DynamoDB.

Table design (see docs/architecture.md):
  - Primary key:          eventId (partition key)
  - GSI by-status-start:  status (partition) + startsAt (sort) -> browse published, by date
  - GSI by-organiser:     organiserId (partition) + startsAt (sort) -> organiser's own events

Timestamps are stored as fixed-format UTC strings (2026-12-01T19:00:00Z) so that string
order equals time order, which is what makes startsAt usable as a sort key.
"""

from datetime import UTC, datetime
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from app.models import Cover, Event, EventStatus, Price, Venue
from app.pagination import InvalidPageTokenError

BY_STATUS_START = "by-status-start"
BY_ORGANISER = "by-organiser"

# Model field -> DynamoDB attribute, for the fields an organiser may update.
_UPDATABLE_ATTRS = {
    "title": "title",
    "description": "description",
    "venue": "venue",
    "starts_at": "startsAt",
    "capacity": "capacity",
    "cover": "cover",
    "price": "price",
}

# Every write is conditional. `attribute_exists(eventId)` matters because UpdateItem is an
# UPSERT: without it, updating a non-existent ID would silently create a half-empty item.
# Ownership and expected status are repeated in the condition so that a change between our
# read and our write (a race) makes the write fail instead of silently applying.
_OWNED_IN_STATE = "attribute_exists(eventId) AND organiserId = :owner AND #status = :expected"


def to_iso(value: datetime) -> str:
    """Normalise to UTC, second precision, 'Z' suffix: lexicographically sortable."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class EventAlreadyExistsError(Exception):
    pass


class EventConflictError(Exception):
    """A conditional write failed: the event changed (or vanished) since it was read."""


class EventRepository:
    def __init__(self, table: Any) -> None:
        self._table = table  # a boto3 DynamoDB Table resource

    def create(self, event: Event) -> None:
        """Insert a new event; never overwrite an existing one."""
        try:
            self._table.put_item(
                Item=_to_item(event),
                # Condition expression: DynamoDB checks this atomically with the write.
                # If an item with this eventId already exists, the put is rejected.
                ConditionExpression="attribute_not_exists(eventId)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise EventAlreadyExistsError(event.event_id) from exc
            raise

    def get(self, event_id: str) -> Event | None:
        # Eventually consistent read (the default): cheaper, and may lag a write by
        # under a second, which is fine for browsing.
        item = self._table.get_item(Key={"eventId": event_id}).get("Item")
        return _from_item(item) if item else None

    def list_published(
        self,
        starts_from: str,
        limit: int,
        start_key: dict[str, Any] | None = None,
        starts_to: str | None = None,
    ) -> tuple[list[Event], dict[str, Any] | None]:
        """Published events starting at or after `starts_from` (and, if given, at or before
        `starts_to`), soonest first.

        Both bounds are a key condition on the index's sort key, so DynamoDB reads only the
        events in the window (no filtering after reading).
        Returns (events, last_key). last_key is None when there are no more pages
        (DynamoDB may occasionally return a key whose next page turns out empty).
        """
        starts = Key("startsAt")
        window = (
            starts.gte(starts_from) if starts_to is None else starts.between(starts_from, starts_to)
        )
        query: dict[str, Any] = {
            "IndexName": BY_STATUS_START,
            "KeyConditionExpression": Key("status").eq(EventStatus.PUBLISHED.value) & window,
            "Limit": limit,
        }
        if start_key is not None:
            _validate_start_key(
                start_key,
                fields={"eventId", "status", "startsAt"},
                equals={"status": EventStatus.PUBLISHED.value},
                min_starts_at=starts_from,
                max_starts_at=starts_to,
            )
            query["ExclusiveStartKey"] = start_key
        return self._run_query(query)

    def list_by_organiser(
        self, organiser_id: str, limit: int, start_key: dict[str, Any] | None = None
    ) -> tuple[list[Event], dict[str, Any] | None]:
        """All of one organiser's events (any status), ordered by start time."""
        query: dict[str, Any] = {
            "IndexName": BY_ORGANISER,
            "KeyConditionExpression": Key("organiserId").eq(organiser_id),
            "Limit": limit,
        }
        if start_key is not None:
            _validate_start_key(
                start_key,
                fields={"eventId", "organiserId", "startsAt"},
                equals={"organiserId": organiser_id},
            )
            query["ExclusiveStartKey"] = start_key
        return self._run_query(query)

    def update_fields(
        self,
        event_id: str,
        changes: dict[str, Any],
        *,
        owner_id: str,
        expected_status: EventStatus,
        now: datetime,
    ) -> Event:
        """Apply `changes` (model field names) if the event is still owned and in that status.
        A value of None removes the attribute (used for `cover`)."""
        # "status" is a DynamoDB reserved word, so attribute names go through placeholders
        # (#name) and values through :placeholders, never string concatenation.
        names = {"#status": "status", "#updatedAt": "updatedAt"}
        values: dict[str, Any] = {
            ":owner": owner_id,
            ":expected": expected_status.value,
            ":now": to_iso(now),
        }
        assignments = ["#updatedAt = :now"]
        removals = []
        for i, (field, value) in enumerate(changes.items()):
            names[f"#f{i}"] = _UPDATABLE_ATTRS[field]
            if value is None:
                removals.append(f"#f{i}")
                continue
            values[f":v{i}"] = _serialise(field, value)
            assignments.append(f"#f{i} = :v{i}")
        update = "SET " + ", ".join(assignments)
        if removals:
            update += " REMOVE " + ", ".join(removals)
        return self._conditional_update(
            event_id,
            update=update,
            condition=_OWNED_IN_STATE,
            names=names,
            values=values,
        )

    def publish(self, event_id: str, *, owner_id: str, now: datetime) -> Event:
        """DRAFT -> PUBLISHED, only for the owner and only if the event is still in the future."""
        return self._conditional_update(
            event_id,
            update="SET #status = :published, updatedAt = :now",
            condition=_OWNED_IN_STATE + " AND startsAt > :now",
            names={"#status": "status"},
            values={
                ":owner": owner_id,
                ":expected": EventStatus.DRAFT.value,
                ":published": EventStatus.PUBLISHED.value,
                ":now": to_iso(now),
            },
        )

    def _conditional_update(
        self, event_id: str, *, update: str, condition: str, names: dict, values: dict
    ) -> Event:
        try:
            response = self._table.update_item(
                Key={"eventId": event_id},
                UpdateExpression=update,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",  # return the item as it is after the update
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise EventConflictError(event_id) from exc
            raise
        return _from_item(response["Attributes"])

    def _run_query(self, query: dict[str, Any]) -> tuple[list[Event], dict[str, Any] | None]:
        response = self._table.query(**query)
        events = [_from_item(item) for item in response.get("Items", [])]
        return events, response.get("LastEvaluatedKey")


def _validate_start_key(
    key: dict[str, Any],
    *,
    fields: set[str],
    equals: dict[str, str],
    min_starts_at: str | None = None,
    max_starts_at: str | None = None,
) -> None:
    """A client-supplied start key must be exactly a key this query could have produced."""
    if (
        set(key) != fields
        or not all(isinstance(v, str) for v in key.values())
        or any(key[name] != expected for name, expected in equals.items())
        or (min_starts_at is not None and key["startsAt"] < min_starts_at)
        or (max_starts_at is not None and key["startsAt"] > max_starts_at)
    ):
        raise InvalidPageTokenError("start key does not match this query")


def _serialise(field: str, value: Any) -> Any:
    if field == "starts_at":
        return to_iso(value)
    if field == "venue":
        return {"name": value["name"], "city": value["city"]}
    if field == "cover":
        return _cover_item(value)
    if field == "price":
        return {"amountMinor": value["amount_minor"], "currency": str(value["currency"])}
    return value


def _cover_item(cover: Cover) -> dict[str, str]:
    return cover.model_dump(by_alias=True)  # camelCase keys, like the other attributes


def _to_item(event: Event) -> dict[str, Any]:
    item = {
        "eventId": event.event_id,
        "organiserId": event.organiser_id,
        "title": event.title,
        "description": event.description,
        "venue": {"name": event.venue.name, "city": event.venue.city},
        "startsAt": to_iso(event.starts_at),
        "capacity": event.capacity,
        "status": event.status.value,
        "createdAt": to_iso(event.created_at),
        "updatedAt": to_iso(event.updated_at),
    }
    if event.cover is not None:
        item["cover"] = _cover_item(event.cover)
    if event.price is not None:
        item["price"] = {
            "amountMinor": event.price.amount_minor,
            "currency": event.price.currency.value,
        }
    return item


def _from_item(item: dict[str, Any]) -> Event:
    return Event(
        event_id=item["eventId"],
        organiser_id=item["organiserId"],
        title=item["title"],
        description=item.get("description", ""),
        venue=Venue(**item["venue"]),
        starts_at=item["startsAt"],
        capacity=int(item["capacity"]),  # boto3 returns DynamoDB numbers as Decimal
        status=item["status"],
        created_at=item["createdAt"],
        updated_at=item["updatedAt"],
        cover=Cover.model_validate(item["cover"]) if item.get("cover") else None,
        price=_price(item.get("price")),
    )


def _price(item: dict[str, Any] | None) -> Price | None:
    if not item:
        return None
    return Price(amount_minor=int(item["amountMinor"]), currency=item["currency"])
