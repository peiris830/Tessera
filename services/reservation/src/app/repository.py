"""DynamoDB access for the reservations table. The only module that talks to DynamoDB.

Single-table design: three kinds of item share one table, told apart by their keys.

  item                PK                    SK                    attributes
  counter             EVENT#<eventId>       COUNTER               capacity, available, held,
                                                                  confirmed, startsAt, price
  active-hold guard   EVENT#<eventId>       ACTIVEHOLD#<userId>   reservationId, expiresAt
  reservation         RESERVATION#<id>      RESERVATION           eventId, userId, status,
                                                                  createdAt, updatedAt, expiresAt,
                                                                  price, paymentAttempt, ...

  GSI by-user: userId (partition) + createdAt (sort) -> an attendee's reservations. Only
  reservation items have userId, so the index holds nothing else (a "sparse" index).

Why the counter stores `available`: a ConditionExpression can compare attributes and values
but can't do arithmetic, so "held + confirmed < capacity" isn't expressible. Keeping
available = capacity - held - confirmed up to date makes the rule simply `available > 0`.

Writes that touch several items use TransactWriteItems: all succeed or none do. Each item can
carry its own condition; if any fails, DynamoDB cancels the whole transaction and reports a
reason per item, in order ("None" for items that were fine).
"""

from datetime import UTC, datetime
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from app.models import Counter, PaymentError, Price, Reservation, ReservationStatus
from app.pagination import InvalidPageTokenError

BY_USER = "by-user"

# Positions of the items in place_hold's transaction, for reading cancellation reasons.
HOLD_COUNTER, HOLD_GUARD, HOLD_RESERVATION = 0, 1, 2
# ... and in end_hold's.
END_RESERVATION, END_COUNTER, END_GUARD = 0, 1, 2
# ... and in confirm's.
CONFIRM_RESERVATION, CONFIRM_COUNTER, CONFIRM_GUARD = 0, 1, 2

CONDITION_FAILED = "ConditionalCheckFailed"
# Another transaction was changing one of the same items at that moment. Nothing was written;
# trying again shortly is the documented fix.
TRANSACTION_CONFLICT = "TransactionConflict"


def to_iso(value: datetime) -> str:
    """UTC, second precision, 'Z' suffix: string order equals time order."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def counter_key(event_id: str) -> dict[str, str]:
    return {"PK": f"EVENT#{event_id}", "SK": "COUNTER"}


def guard_key(event_id: str, user_id: str) -> dict[str, str]:
    return {"PK": f"EVENT#{event_id}", "SK": f"ACTIVEHOLD#{user_id}"}


def reservation_key(reservation_id: str) -> dict[str, str]:
    return {"PK": f"RESERVATION#{reservation_id}", "SK": "RESERVATION"}


class TransactionCancelledError(Exception):
    """DynamoDB cancelled a transaction. `reasons` has one code per item, in order."""

    def __init__(self, reasons: tuple[str, ...]) -> None:
        super().__init__(f"transaction cancelled: {reasons}")
        self.reasons = reasons

    def failed(self, index: int) -> bool:
        return index < len(self.reasons) and self.reasons[index] == CONDITION_FAILED

    @property
    def conflict(self) -> bool:
        return TRANSACTION_CONFLICT in self.reasons


class ConditionFailedError(Exception):
    """A single-item write's condition was false: the item isn't in the expected state."""


class ItemBusyError(Exception):
    """A single-item write hit an item that another request's transaction is using
    (TransactionConflictException). Safe to retry after a short wait."""


class ReservationRepository:
    def __init__(self, table: Any) -> None:
        self._table = table  # a boto3 DynamoDB Table resource
        # The resource's own client still converts plain Python values to DynamoDB's typed
        # format ({"S": ...}), so transactions can use the same plain dicts as the table.
        self._client = table.meta.client

    # ---------------------------------------------------------------- counter

    def get_counter(self, event_id: str) -> Counter | None:
        # Strongly consistent: read after a failed condition to learn *why* it failed, so it
        # must reflect every write that came before.
        item = self._table.get_item(Key=counter_key(event_id), ConsistentRead=True).get("Item")
        if not item:
            return None
        return Counter(
            event_id=event_id,
            capacity=int(item["capacity"]),  # boto3 returns DynamoDB numbers as Decimal
            available=int(item["available"]),
            held=int(item["held"]),
            confirmed=int(item["confirmed"]),
            starts_at=item["startsAt"],
            price=_price(item.get("price")),
        )

    def create_counter(
        self, event_id: str, capacity: int, starts_at: datetime, price: Price | None = None
    ) -> bool:
        """Create the counter unless it exists (ADR 0003); True if this call created it. If two
        first bookings race, one put wins and the other's failed condition is ignored (False):
        either way the counter now exists.
        If the winner's hold transaction is already using the item, DynamoDB rejects the put
        with a transaction conflict instead: raised as ItemBusyError."""
        try:
            self._table.put_item(
                Item={
                    **counter_key(event_id),
                    "eventId": event_id,
                    "capacity": capacity,
                    "available": capacity,
                    "held": 0,
                    "confirmed": 0,
                    "startsAt": to_iso(starts_at),
                    **({"price": _price_item(price)} if price else {}),
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "TransactionConflictException":
                raise ItemBusyError() from exc
            if code != "ConditionalCheckFailedException":
                raise
            return False
        return True

    def set_counter_price(self, event_id: str, price: Price) -> None:
        """Give a counter created before prices existed its price. Never replaces one (another
        request may have set it first: same value either way, since prices are locked)."""
        try:
            self._update(
                counter_key(event_id),
                "SET price = :price",
                "attribute_exists(PK) AND attribute_not_exists(price)",
                {":price": _price_item(price)},
            )
        except ConditionFailedError:
            pass

    # ---------------------------------------------------------------- holds

    def get_guard(self, event_id: str, user_id: str) -> str | None:
        """The reservation ID of the caller's active hold on this event, if any."""
        item = self._table.get_item(Key=guard_key(event_id, user_id), ConsistentRead=True).get(
            "Item"
        )
        return item["reservationId"] if item else None

    def place_hold(self, reservation: Reservation) -> None:
        """Take one place and record the hold, atomically. Raises TransactionCancelledError."""
        now = to_iso(reservation.created_at)
        expires = to_iso(reservation.expires_at)
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": counter_key(reservation.event_id),
                        "UpdateExpression": "SET available = available - :one, held = held + :one",
                        # The no-overselling rule. Also refuses events that have started, and a
                        # counter that doesn't exist yet (UpdateItem would otherwise create it).
                        "ConditionExpression": (
                            "attribute_exists(PK) AND available > :zero AND startsAt > :now"
                        ),
                        "ExpressionAttributeValues": {":one": 1, ":zero": 0, ":now": now},
                    }
                },
                {
                    "Put": {
                        "TableName": self._table.name,
                        "Item": {
                            **guard_key(reservation.event_id, reservation.user_id),
                            "reservationId": reservation.reservation_id,
                            "expiresAt": expires,
                        },
                        # One active hold per attendee per event.
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
                {
                    "Put": {
                        "TableName": self._table.name,
                        "Item": _to_item(reservation),
                        "ConditionExpression": "attribute_not_exists(PK)",  # never overwrite
                    }
                },
            ]
        )

    def end_hold(self, reservation: Reservation, status: ReservationStatus, at: datetime) -> None:
        """Give a held place back (RELEASED or EXPIRED), atomically. Raises
        TransactionCancelledError; END_RESERVATION failing means it was no longer HELD."""
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": reservation_key(reservation.reservation_id),
                        "UpdateExpression": "SET #status = :new, updatedAt = :at",
                        # Only a HELD reservation can end, so a place is never returned twice.
                        "ConditionExpression": "#status = :held",
                        "ExpressionAttributeNames": {"#status": "status"},  # a reserved word
                        "ExpressionAttributeValues": {
                            ":new": status.value,
                            ":held": ReservationStatus.HELD.value,
                            ":at": to_iso(at),
                        },
                    }
                },
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": counter_key(reservation.event_id),
                        "UpdateExpression": "SET available = available + :one, held = held - :one",
                        "ConditionExpression": "attribute_exists(PK) AND held > :zero",
                        "ExpressionAttributeValues": {":one": 1, ":zero": 0},
                    }
                },
                {
                    "Delete": {
                        "TableName": self._table.name,
                        "Key": guard_key(reservation.event_id, reservation.user_id),
                        # Only this hold's guard: never a newer hold's.
                        "ConditionExpression": ("attribute_not_exists(PK) OR reservationId = :rid"),
                        "ExpressionAttributeValues": {":rid": reservation.reservation_id},
                    }
                },
            ]
        )

    # ---------------------------------------------------------------- payment

    def start_payment(self, reservation: Reservation, at: datetime, correlation_id: str) -> None:
        """HELD -> PAYMENT_PENDING for attempt reservation.payment_attempt (already incremented).
        Only from the attempt before it, and only while the hold is still valid: from now on
        the place stays held until the payment's outcome is recorded. Raises
        ConditionFailedError if the reservation changed meanwhile."""
        self._update(
            reservation_key(reservation.reservation_id),
            "SET #status = :pending, paymentAttempt = :attempt, paymentStartedAt = :at, "
            "updatedAt = :at, correlationId = :cid",
            "#status = :held AND expiresAt > :at AND "
            "(paymentAttempt = :previous OR attribute_not_exists(paymentAttempt))",
            {
                ":pending": ReservationStatus.PAYMENT_PENDING.value,
                ":held": ReservationStatus.HELD.value,
                ":attempt": reservation.payment_attempt,
                ":previous": reservation.payment_attempt - 1,
                ":at": to_iso(at),
                ":cid": correlation_id,
            },
            names={"#status": "status"},
        )

    def end_payment(self, reservation: Reservation, error: PaymentError, at: datetime) -> None:
        """PAYMENT_PENDING -> HELD: this attempt charged nothing. The hold keeps its original
        expiry (lazy expiry applies again). Raises ConditionFailedError if it wasn't pending
        with this attempt."""
        self._update(
            reservation_key(reservation.reservation_id),
            "SET #status = :held, updatedAt = :at, lastPaymentError = :error",
            "#status = :pending AND paymentAttempt = :attempt",
            {
                ":held": ReservationStatus.HELD.value,
                ":pending": ReservationStatus.PAYMENT_PENDING.value,
                ":attempt": reservation.payment_attempt,
                ":at": to_iso(at),
                ":error": {"code": error.code, "message": error.message},
            },
            names={"#status": "status"},
        )

    def confirm(
        self,
        reservation: Reservation,
        at: datetime,
        payment_id: str | None,
        correlation_id: str,
    ) -> None:
        """The place becomes the attendee's, atomically: reservation CONFIRMED, counter
        held -> confirmed, guard deleted (they may book another place later). With a payment:
        only from PAYMENT_PENDING with this attempt. Free (payment_id None): only from a valid
        HELD. Raises TransactionCancelledError; CONFIRM_RESERVATION failing means the
        reservation was no longer in that state."""
        values: dict[str, Any] = {
            ":confirmed": ReservationStatus.CONFIRMED.value,
            ":at": to_iso(at),
            ":cid": correlation_id,
        }
        update = (
            "SET #status = :confirmed, updatedAt = :at, confirmedAt = :at, correlationId = :cid"
        )
        if payment_id is None:
            condition = "#status = :held AND expiresAt > :at"
            values[":held"] = ReservationStatus.HELD.value
        else:
            update += ", paymentId = :pid"
            condition = "#status = :pending AND paymentAttempt = :attempt"
            values |= {
                ":pid": payment_id,
                ":pending": ReservationStatus.PAYMENT_PENDING.value,
                ":attempt": reservation.payment_attempt,
            }
        self._transact(
            [
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": reservation_key(reservation.reservation_id),
                        "UpdateExpression": update + " REMOVE lastPaymentError",
                        "ConditionExpression": condition,
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": values,
                    }
                },
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": counter_key(reservation.event_id),
                        # `available` is unchanged: the place was already taken by the hold.
                        "UpdateExpression": "SET held = held - :one, confirmed = confirmed + :one",
                        "ConditionExpression": "attribute_exists(PK) AND held > :zero",
                        "ExpressionAttributeValues": {":one": 1, ":zero": 0},
                    }
                },
                {
                    "Delete": {
                        "TableName": self._table.name,
                        "Key": guard_key(reservation.event_id, reservation.user_id),
                        "ConditionExpression": "attribute_not_exists(PK) OR reservationId = :rid",
                        "ExpressionAttributeValues": {":rid": reservation.reservation_id},
                    }
                },
            ]
        )

    def record_refund(self, reservation_id: str, payment_id: str) -> None:
        """Note a charge that was refunded because the reservation couldn't be confirmed. Kept
        as a list (an audit trail); no condition, whatever state the reservation is in now."""
        self._table.update_item(
            Key=reservation_key(reservation_id),
            UpdateExpression="SET refundedPaymentIds = "
            "list_append(if_not_exists(refundedPaymentIds, :empty), :ids)",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":empty": [], ":ids": [payment_id]},
        )

    def _update(
        self,
        key: dict[str, str],
        update: str,
        condition: str,
        values: dict[str, Any],
        names: dict[str, str] | None = None,
    ) -> None:
        kwargs: dict[str, Any] = {
            "Key": key,
            "UpdateExpression": update,
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names
        try:
            self._table.update_item(**kwargs)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "ConditionalCheckFailedException":
                raise ConditionFailedError() from exc
            if code == "TransactionConflictException":
                raise ItemBusyError() from exc
            raise

    def _transact(self, items: list[dict[str, Any]]) -> None:
        try:
            self._client.transact_write_items(TransactItems=items)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = tuple(
                reason.get("Code", "None") for reason in exc.response.get("CancellationReasons", [])
            )
            raise TransactionCancelledError(reasons) from exc

    # ---------------------------------------------------------------- reservations

    def get(self, reservation_id: str) -> Reservation | None:
        # Strongly consistent, so an attendee always sees their own latest write.
        item = self._table.get_item(Key=reservation_key(reservation_id), ConsistentRead=True).get(
            "Item"
        )
        return _from_item(item) if item else None

    def list_by_user(
        self, user_id: str, limit: int, start_key: dict[str, Any] | None = None
    ) -> tuple[list[Reservation], dict[str, Any] | None]:
        """An attendee's reservations, newest first. GSIs are eventually consistent, so a
        reservation made a moment ago may take up to about a second to appear here."""
        kwargs: dict[str, Any] = {
            "IndexName": BY_USER,
            "KeyConditionExpression": Key("userId").eq(user_id),
            "ScanIndexForward": False,  # newest first
            "Limit": limit,
        }
        if start_key is not None:
            _validate_start_key(start_key, user_id)
            kwargs["ExclusiveStartKey"] = start_key
        response = self._table.query(**kwargs)
        items = [_from_item(item) for item in response["Items"]]
        return items, response.get("LastEvaluatedKey")


def _validate_start_key(key: dict[str, Any], user_id: str) -> None:
    """A page token comes from the client: accept only a by-user key for this same user."""
    expected = {"PK", "SK", "userId", "createdAt"}
    if set(key) != expected or not all(isinstance(v, str) for v in key.values()):
        raise InvalidPageTokenError("unexpected key shape")
    if key["userId"] != user_id or not key["PK"].startswith("RESERVATION#"):
        raise InvalidPageTokenError("key belongs to another query")


def _price_item(price: Price) -> dict[str, Any]:
    return {"amountMinor": price.amount_minor, "currency": price.currency}


def _price(item: dict[str, Any] | None) -> Price | None:
    if not item:
        return None
    return Price(amount_minor=int(item["amountMinor"]), currency=item["currency"])


def _to_item(reservation: Reservation) -> dict[str, Any]:
    item = {
        **reservation_key(reservation.reservation_id),
        "reservationId": reservation.reservation_id,
        "eventId": reservation.event_id,
        "userId": reservation.user_id,
        "status": reservation.status.value,
        "createdAt": to_iso(reservation.created_at),
        "updatedAt": to_iso(reservation.updated_at),
        "expiresAt": to_iso(reservation.expires_at),
        "paymentAttempt": reservation.payment_attempt,
    }
    if reservation.price is not None:
        item["price"] = _price_item(reservation.price)
    return item


def _optional_time(value: str | None) -> datetime | None:
    return from_iso(value) if value else None


def _from_item(item: dict[str, Any]) -> Reservation:
    return Reservation(
        reservation_id=item["reservationId"],
        event_id=item["eventId"],
        user_id=item["userId"],
        status=ReservationStatus(item["status"]),
        created_at=from_iso(item["createdAt"]),
        updated_at=from_iso(item["updatedAt"]),
        expires_at=from_iso(item["expiresAt"]),
        price=_price(item.get("price")),
        payment_attempt=int(item.get("paymentAttempt", 0)),
        payment_started_at=_optional_time(item.get("paymentStartedAt")),
        payment_id=item.get("paymentId"),
        confirmed_at=_optional_time(item.get("confirmedAt")),
        last_payment_error=PaymentError(**item["lastPaymentError"])
        if item.get("lastPaymentError")
        else None,
        correlation_id=item.get("correlationId"),
    )
