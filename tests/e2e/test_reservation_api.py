"""End-to-end tests for the deployed Reservation API, with real Cognito tokens.

The main one is the "last place" race: ten attendees reserve a capacity-1 event at the same
moment, on real DynamoDB, through API Gateway and Lambda. Exactly one may win. The counter
doesn't exist before the race, so the "two first bookings create the counter" race (ADR 0003)
is exercised too.

Creates one event through Catalogue (as ORGANISER); afterwards the event, its counter, guards
and reservations are deleted from both tables (dev only).
"""

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

import httpx
import pytest
from boto3.dynamodb.conditions import Key
from synthetic_users import (
    ATTENDEE,
    ORGANISER,
    OTHER_ATTENDEE,
    RACE_ATTENDEES,
    PlatformConfig,
    sign_in,
)

RACERS = tuple(email for email in RACE_ATTENDEES if email not in (ATTENDEE, OTHER_ATTENDEE))


def api_url(ssm: Any, env: str, service: str) -> str:
    try:
        return ssm.get_parameter(Name=f"/tessera/{env}/{service}/api-url")["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        pytest.skip(f"{service} not deployed (no /tessera/{env}/{service}/api-url)")


@pytest.fixture(scope="module")
def reservations(ssm: Any, config: PlatformConfig) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=api_url(ssm, config.env, "reservation"), timeout=15) as client:
        yield client


@pytest.fixture(scope="module")
def catalogue(ssm: Any, config: PlatformConfig) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=api_url(ssm, config.env, "catalogue"), timeout=15) as client:
        yield client


@pytest.fixture(scope="module")
def as_user(cognito: Any, config: PlatformConfig, password: str):
    @cache
    def headers(email: str) -> dict[str, str]:
        token = sign_in(cognito, config, email, password)["AccessToken"]
        return {"Authorization": f"Bearer {token}"}

    return headers


@pytest.fixture(scope="module")
def table(aws: Any, config: PlatformConfig) -> Any:
    return aws.resource("dynamodb").Table(f"tessera-{config.env}-reservations")


@pytest.fixture(scope="module")
def event_id(catalogue, as_user, aws, config, table) -> Iterator[str]:
    """A published capacity-1 event, removed from both services' tables afterwards."""
    owner = as_user(ORGANISER)
    starts = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)
    body = {
        "title": "[e2e] Last place race",
        "description": "Created by tests/e2e; deleted afterwards.",
        "venue": {"name": "Test Hall", "city": "Testville"},
        "startsAt": starts.isoformat(),
        "capacity": 1,
        "price": {"amountMinor": 2500, "currency": "GBP"},
    }
    created = catalogue.post("/v1/events", json=body, headers=owner)
    assert created.status_code == 201, created.text
    new_id = created.json()["eventId"]
    try:
        published = catalogue.post(f"/v1/events/{new_id}/publish", headers=owner)
        assert published.status_code == 200, published.text
        yield new_id
    finally:
        aws.resource("dynamodb").Table(f"tessera-{config.env}-catalogue-events").delete_item(
            Key={"eventId": new_id}
        )
        _delete_reservation_items(table, new_id)


def _delete_reservation_items(table: Any, event_id: str) -> None:
    """Counter and guards (partition EVENT#<id>), then the reservations they point at."""
    event_items = table.query(KeyConditionExpression=Key("PK").eq(f"EVENT#{event_id}"))["Items"]
    reservation_ids = {item["reservationId"] for item in event_items if "reservationId" in item}
    # Released holds have no guard left, so find the rest with a scan (tests only: tiny table).
    found = table.scan(
        FilterExpression="eventId = :e AND begins_with(PK, :p)",
        ExpressionAttributeValues={":e": event_id, ":p": "RESERVATION#"},
    )["Items"]
    reservation_ids.update(item["reservationId"] for item in found)
    for item in event_items:
        table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
    for reservation_id in reservation_ids:
        table.delete_item(Key={"PK": f"RESERVATION#{reservation_id}", "SK": "RESERVATION"})


def reserve(client: httpx.Client, headers: dict[str, str], event_id: str) -> httpx.Response:
    return client.post("/v1/reservations", json={"eventId": event_id}, headers=headers)


# ---------------------------------------------------------------- edge and identity


def test_health_is_public(reservations: httpx.Client):
    response = reservations.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "reservation"}


def test_missing_token_is_rejected_by_api_gateway(reservations: httpx.Client):
    assert reservations.get("/v1/reservations").status_code == 401


def test_organisers_cant_reserve(reservations, as_user, event_id):
    response = reserve(reservations, as_user(ORGANISER), event_id)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_unknown_event_is_404(reservations, as_user):
    response = reserve(reservations, as_user(ATTENDEE), "00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "EVENT_NOT_FOUND"


# ---------------------------------------------------------------- the last place


@pytest.fixture(scope="module")
def race(reservations, as_user, event_id) -> list[httpx.Response]:
    """Every racer fires at once: a barrier releases all threads together."""
    headers = [as_user(email) for email in RACERS]  # sign in first, outside the race
    barrier = threading.Barrier(len(RACERS))

    def attempt(h: dict[str, str]) -> httpx.Response:
        barrier.wait()
        return reserve(reservations, h, event_id)

    with ThreadPoolExecutor(max_workers=len(RACERS)) as pool:
        return list(pool.map(attempt, headers))


def test_exactly_one_racer_gets_the_last_place(race, table, event_id):
    statuses = sorted(r.status_code for r in race)
    codes = sorted(r.json().get("error", {}).get("code", "HELD") for r in race)

    assert len(race) >= 10
    assert statuses.count(201) == 1, codes
    assert codes.count("SOLD_OUT") == len(race) - 1, codes  # no 503s, no double winners
    counter = table.get_item(Key={"PK": f"EVENT#{event_id}", "SK": "COUNTER"})["Item"]
    assert (counter["available"], counter["held"], counter["capacity"]) == (0, 1, 1)


def test_winner_sees_the_hold_and_others_get_403(race, reservations, as_user):
    (winner_index,) = [i for i, r in enumerate(race) if r.status_code == 201]
    winner = as_user(RACERS[winner_index])
    path = race[winner_index].headers["location"]

    mine = reservations.get(path, headers=winner)
    theirs = reservations.get(path, headers=as_user(OTHER_ATTENDEE))

    assert mine.status_code == 200
    assert mine.json()["status"] == "HELD"
    assert theirs.status_code == 403
    assert theirs.json()["error"]["code"] == "NOT_RESERVATION_OWNER"


def test_release_frees_the_place_for_someone_else(race, reservations, as_user, event_id):
    (winner_index,) = [i for i, r in enumerate(race) if r.status_code == 201]
    path = race[winner_index].headers["location"]

    released = reservations.post(f"{path}/release", headers=as_user(RACERS[winner_index]))
    again = reservations.post(f"{path}/release", headers=as_user(RACERS[winner_index]))
    taken = reserve(reservations, as_user(ATTENDEE), event_id)
    duplicate = reserve(reservations, as_user(ATTENDEE), event_id)

    assert released.status_code == 200 and released.json()["status"] == "RELEASED"
    assert again.status_code == 409 and again.json()["error"]["code"] == "RESERVATION_NOT_HELD"
    assert taken.status_code == 201, taken.text
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "ACTIVE_HOLD_EXISTS"
    assert duplicate.headers["location"] == taken.headers["location"]
