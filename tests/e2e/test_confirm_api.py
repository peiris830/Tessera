"""End-to-end confirm: Reservation -> Mock Payment (SigV4, IAM-authorised) -> CONFIRMED.

Each test uses its own synthetic attendee, so holds don't collide. Mock Payment's test methods
drive the outcomes: pm_timeout and pm_malformed charge but lose the response, so Reservation's
retry with the same Idempotency-Key gets the stored result and confirms without a second
charge. Creates two events (paid and free) and deletes them and their reservations afterwards
(dev only); payment records expire through Mock Payment's TTL.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

import httpx
import pytest
from synthetic_users import ATTENDEE, ORGANISER, OTHER_ATTENDEE, RACE_ATTENDEES, sign_in
from test_reservation_api import _delete_reservation_items, api_url, reserve

USERS = [ATTENDEE, OTHER_ATTENDEE] + [
    e for e in RACE_ATTENDEES if e not in (ATTENDEE, OTHER_ATTENDEE)
]


@pytest.fixture(scope="module")
def reservations(ssm: Any, config) -> Iterator[httpx.Client]:
    # pm_timeout makes Reservation wait 5 s for Mock Payment, then retry.
    with httpx.Client(base_url=api_url(ssm, config.env, "reservation"), timeout=30) as client:
        yield client


@pytest.fixture(scope="module")
def catalogue(ssm: Any, config) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=api_url(ssm, config.env, "catalogue"), timeout=15) as client:
        yield client


@pytest.fixture(scope="module")
def as_user(cognito: Any, config, password: str):
    @cache
    def headers(email: str) -> dict[str, str]:
        token = sign_in(cognito, config, email, password)["AccessToken"]
        return {"Authorization": f"Bearer {token}"}

    return headers


@pytest.fixture(scope="module")
def table(aws: Any, config) -> Any:
    return aws.resource("dynamodb").Table(f"tessera-{config.env}-reservations")


def _event(catalogue, as_user, aws, config, table, price: dict) -> Iterator[str]:
    owner = as_user(ORGANISER)
    starts = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)
    body = {
        "title": "[e2e] Confirm",
        "description": "Created by tests/e2e; deleted afterwards.",
        "venue": {"name": "Test Hall", "city": "Testville"},
        "startsAt": starts.isoformat(),
        "capacity": 20,
        "price": price,
    }
    created = catalogue.post("/v1/events", json=body, headers=owner)
    assert created.status_code == 201, created.text
    event_id = created.json()["eventId"]
    try:
        published = catalogue.post(f"/v1/events/{event_id}/publish", headers=owner)
        assert published.status_code == 200, published.text
        yield event_id
    finally:
        aws.resource("dynamodb").Table(f"tessera-{config.env}-catalogue-events").delete_item(
            Key={"eventId": event_id}
        )
        _delete_reservation_items(table, event_id)


@pytest.fixture(scope="module")
def paid_event(catalogue, as_user, aws, config, table) -> Iterator[str]:
    yield from _event(
        catalogue, as_user, aws, config, table, {"amountMinor": 2500, "currency": "GBP"}
    )


@pytest.fixture(scope="module")
def free_event(catalogue, as_user, aws, config, table) -> Iterator[str]:
    yield from _event(catalogue, as_user, aws, config, table, {"amountMinor": 0, "currency": "GBP"})


def hold(reservations, headers, event_id) -> str:
    response = reserve(reservations, headers, event_id)
    assert response.status_code == 201, response.text
    assert response.json()["price"] is not None
    return response.headers["location"]


def confirm(reservations, headers, path: str, method: str) -> httpx.Response:
    return reservations.post(f"{path}/confirm", json={"paymentMethod": method}, headers=headers)


def error_code(response: httpx.Response) -> str:
    return response.json()["error"]["code"]


def test_paid_confirm_charges_once_and_confirms(reservations, as_user, paid_event, table):
    me = as_user(USERS[0])
    path = hold(reservations, me, paid_event)

    first = confirm(reservations, me, path, "pm_success")
    again = confirm(reservations, me, path, "pm_success")

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "CONFIRMED" and body["price"] == {
        "amountMinor": 2500,
        "currency": "GBP",
    }
    assert body["payment"]["paymentId"] and body["payment"]["attempts"] == 1
    assert again.status_code == 200 and again.json() == body  # retry: same answer, no charge
    counter = table.get_item(Key={"PK": f"EVENT#{paid_event}", "SK": "COUNTER"})["Item"]
    assert counter["confirmed"] >= 1


def test_a_decline_keeps_the_hold_and_another_method_succeeds(reservations, as_user, paid_event):
    me = as_user(USERS[1])
    path = hold(reservations, me, paid_event)

    declined = confirm(reservations, me, path, "pm_declined")
    meanwhile = reservations.get(path, headers=me).json()
    paid = confirm(reservations, me, path, "pm_success")

    assert declined.status_code == 402 and error_code(declined) == "PAYMENT_DECLINED"
    assert meanwhile["status"] == "HELD"
    assert meanwhile["lastPaymentError"]["code"] == "CARD_DECLINED"
    assert paid.status_code == 200, paid.text
    assert paid.json()["payment"]["attempts"] == 2 and paid.json()["lastPaymentError"] is None


def test_insufficient_funds_is_a_decline(reservations, as_user, paid_event):
    me = as_user(USERS[2])
    path = hold(reservations, me, paid_event)

    response = confirm(reservations, me, path, "pm_insufficient_funds")

    assert response.status_code == 402 and error_code(response) == "PAYMENT_DECLINED"


def test_a_provider_error_keeps_the_hold(reservations, as_user, paid_event):
    me = as_user(USERS[3])
    path = hold(reservations, me, paid_event)

    response = confirm(reservations, me, path, "pm_error")

    assert response.status_code == 502 and error_code(response) == "PAYMENT_PROVIDER_ERROR"
    assert reservations.get(path, headers=me).json()["status"] == "HELD"


@pytest.mark.parametrize(
    ("user", "method"), [(4, "pm_timeout"), (5, "pm_malformed"), (6, "pm_slow")]
)
def test_lost_or_slow_responses_still_confirm_exactly_once(
    reservations, as_user, paid_event, user, method
):
    me = as_user(USERS[user])
    path = hold(reservations, me, paid_event)

    response = confirm(reservations, me, path, method)

    # pm_timeout: Reservation gives up after 5 s and re-sends with the same key; pm_malformed:
    # the body is cut off, the re-send gets the stored result. Either way: charged once.
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "CONFIRMED"
    assert response.json()["payment"]["attempts"] == 1


def test_free_events_confirm_without_payment(reservations, as_user, free_event):
    me = as_user(USERS[7])
    path = hold(reservations, me, free_event)

    response = confirm(reservations, me, path, "pm_declined")  # never charged, so no decline

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "CONFIRMED"
    assert response.json()["payment"] == {"paymentId": None, "attempts": 0}


def test_someone_elses_reservation_cant_be_confirmed(reservations, as_user, paid_event):
    path = hold(reservations, as_user(USERS[8]), paid_event)

    response = confirm(reservations, as_user(USERS[9]), path, "pm_success")

    assert response.status_code == 403 and error_code(response) == "NOT_RESERVATION_OWNER"
