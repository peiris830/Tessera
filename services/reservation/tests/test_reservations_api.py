"""/v1/reservations over HTTP: status codes, error bodies, roles and ownership."""

from datetime import timedelta

import pytest

from app.payments import Outcome, PaymentResult
from tests.conftest import ATTENDEE, ORGANISER, OTHER_ATTENDEE, succeeded


def assert_error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def reserve(client, event_id: str):
    return client.post("/v1/reservations", json={"eventId": event_id})


def test_reserve_returns_201_held_with_location(client, catalogue):
    event_id = catalogue.add()

    response = reserve(client, event_id)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "HELD"
    assert body["eventId"] == event_id
    assert set(body) == {
        "reservationId",
        "eventId",
        "status",
        "createdAt",
        "updatedAt",
        "expiresAt",
        "price",
        "confirmedAt",
        "payment",
        "lastPaymentError",
    }  # no userId: it's always the caller
    assert body["price"] == {"amountMinor": 2500, "currency": "GBP"}  # copied from the event
    assert body["payment"] == {"paymentId": None, "attempts": 0}
    assert response.headers["location"] == f"/v1/reservations/{body['reservationId']}"


def test_sold_out_is_409(client, catalogue, act_as):
    event_id = catalogue.add(capacity=1)
    reserve(client, event_id)
    act_as(OTHER_ATTENDEE)

    assert_error(reserve(client, event_id), 409, "SOLD_OUT")


def test_second_hold_is_409_pointing_at_the_first(client, catalogue):
    event_id = catalogue.add()
    first = reserve(client, event_id).json()

    response = reserve(client, event_id)

    assert_error(response, 409, "ACTIVE_HOLD_EXISTS")
    assert response.headers["location"] == f"/v1/reservations/{first['reservationId']}"


@pytest.mark.parametrize(
    ("setup", "status", "code"),
    [
        (lambda c: "no-such-event", 404, "EVENT_NOT_FOUND"),
        (lambda c: c.add(status="CANCELLED"), 409, "EVENT_NOT_BOOKABLE"),
        (lambda c: c.add(starts_in=timedelta(minutes=-1)), 409, "EVENT_STARTED"),
    ],
)
def test_unbookable_events(client, catalogue, setup, status, code):
    assert_error(reserve(client, setup(catalogue)), status, code)


def test_catalogue_outage_on_first_booking_is_503(client, catalogue):
    event_id = catalogue.add()
    catalogue.available = False

    assert_error(reserve(client, event_id), 503, "CATALOGUE_UNAVAILABLE")


@pytest.mark.parametrize(
    "body",
    [{}, {"eventId": ""}, {"eventId": "has spaces"}, {"eventId": "x", "userId": "someone"}],
)
def test_invalid_bodies_are_422(client, body):
    assert_error(client.post("/v1/reservations", json=body), 422, "VALIDATION_ERROR")


def test_get_own_reservation(client, catalogue):
    created = reserve(client, catalogue.add()).json()

    response = client.get(f"/v1/reservations/{created['reservationId']}")

    assert response.status_code == 200
    assert response.json() == created


def test_someone_elses_reservation_is_403(client, catalogue, act_as):
    created = reserve(client, catalogue.add()).json()
    act_as(OTHER_ATTENDEE)

    path = f"/v1/reservations/{created['reservationId']}"
    assert_error(client.get(path), 403, "NOT_RESERVATION_OWNER")
    assert_error(client.post(f"{path}/release"), 403, "NOT_RESERVATION_OWNER")


def test_unknown_reservation_is_404(client):
    assert_error(client.get("/v1/reservations/nope"), 404, "RESERVATION_NOT_FOUND")
    assert_error(client.post("/v1/reservations/nope/release"), 404, "RESERVATION_NOT_FOUND")


def test_expired_hold_reads_as_expired(client, catalogue, clock):
    created = reserve(client, catalogue.add()).json()
    clock.advance(minutes=11)

    response = client.get(f"/v1/reservations/{created['reservationId']}")

    assert response.json()["status"] == "EXPIRED"


def test_release_then_release_again(client, catalogue):
    created = reserve(client, catalogue.add()).json()
    path = f"/v1/reservations/{created['reservationId']}/release"

    first = client.post(path)
    second = client.post(path)

    assert first.status_code == 200
    assert first.json()["status"] == "RELEASED"
    assert_error(second, 409, "RESERVATION_NOT_HELD")


def test_list_shows_only_my_reservations_newest_first(client, catalogue, act_as, clock):
    mine_old = reserve(client, catalogue.add()).json()
    clock.advance(seconds=5)
    mine_new = reserve(client, catalogue.add()).json()
    act_as(OTHER_ATTENDEE)
    reserve(client, catalogue.add())
    act_as(ATTENDEE)

    items = client.get("/v1/reservations").json()["items"]

    assert [r["reservationId"] for r in items] == [
        mine_new["reservationId"],
        mine_old["reservationId"],
    ]


def test_list_pages_with_next_token(client, catalogue, clock):
    for _ in range(3):
        reserve(client, catalogue.add())
        clock.advance(seconds=1)

    first = client.get("/v1/reservations", params={"limit": 2}).json()
    second = client.get(
        "/v1/reservations", params={"limit": 2, "nextToken": first["nextToken"]}
    ).json()

    assert len(first["items"]) == 2
    assert len(second["items"]) == 1
    assert second.get("nextToken") is None


def test_next_token_from_another_attendee_is_400(client, catalogue, act_as, clock):
    for _ in range(2):
        reserve(client, catalogue.add())
        clock.advance(seconds=1)
    token = client.get("/v1/reservations", params={"limit": 1}).json()["nextToken"]
    act_as(OTHER_ATTENDEE)

    response = client.get("/v1/reservations", params={"nextToken": token})

    assert_error(response, 400, "INVALID_NEXT_TOKEN")


def test_garbage_next_token_is_400(client):
    response = client.get("/v1/reservations", params={"nextToken": "not-a-token"})
    assert_error(response, 400, "INVALID_NEXT_TOKEN")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/reservations"),
        ("GET", "/v1/reservations"),
        ("GET", "/v1/reservations/r1"),
        ("POST", "/v1/reservations/r1/release"),
    ],
)
def test_non_attendees_are_403(client, act_as, method, path):
    act_as(ORGANISER)

    response = client.request(method, path, json={"eventId": "e1"})

    assert_error(response, 403, "FORBIDDEN")


def test_no_identity_is_401(client, act_as):
    act_as(None)

    assert_error(reserve(client, "e1"), 401, "UNAUTHENTICATED")


# ---------------------------------------------------------------- confirm


def confirm(client, reservation_id: str, method: str = "pm_success"):
    return client.post(f"/v1/reservations/{reservation_id}/confirm", json={"paymentMethod": method})


def held_id(client, catalogue, **event) -> str:
    return reserve(client, catalogue.add(**event)).json()["reservationId"]


def test_confirm_returns_200_confirmed(client, catalogue):
    reservation_id = held_id(client, catalogue)

    response = confirm(client, reservation_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "CONFIRMED"
    assert body["payment"] == {"paymentId": "pay-1", "attempts": 1}
    assert body["confirmedAt"] is not None and body["lastPaymentError"] is None
    assert confirm(client, reservation_id).json() == body  # safe to retry


def test_declined_is_402_and_the_reservation_shows_why(client, catalogue, payments):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.DECLINED, code="CARD_DECLINED", message="Declined")]

    assert_error(confirm(client, reservation_id, "pm_declined"), 402, "PAYMENT_DECLINED")

    body = client.get(f"/v1/reservations/{reservation_id}").json()
    assert body["status"] == "HELD"
    assert body["lastPaymentError"] == {"code": "CARD_DECLINED", "message": "Declined"}


def test_provider_error_is_502(client, catalogue, payments):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.PROVIDER_ERROR, code="PROVIDER_ERROR")]

    assert_error(confirm(client, reservation_id, "pm_error"), 502, "PAYMENT_PROVIDER_ERROR")


def test_unknown_outcome_is_202_payment_pending(client, catalogue, payments):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.UNKNOWN)]

    response = confirm(client, reservation_id, "pm_timeout")

    assert response.status_code == 202
    assert response.json()["status"] == "PAYMENT_PENDING"


def test_get_settles_a_stale_pending_payment(client, catalogue, payments, clock):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.UNKNOWN)]
    confirm(client, reservation_id, "pm_timeout")
    assert client.get(f"/v1/reservations/{reservation_id}").json()["status"] == "PAYMENT_PENDING"

    payments.lookups[f"{reservation_id}:1"] = succeeded("pay-late")
    clock.advance(seconds=31)

    body = client.get(f"/v1/reservations/{reservation_id}").json()
    assert body["status"] == "CONFIRMED" and body["payment"]["paymentId"] == "pay-late"


def test_get_still_answers_when_mock_payment_is_down(client, catalogue, payments, clock):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.UNKNOWN)]
    confirm(client, reservation_id, "pm_timeout")
    clock.advance(seconds=31)

    def down(key):
        raise OSError("unreachable")

    payments.lookup = down

    response = client.get(f"/v1/reservations/{reservation_id}")
    assert response.status_code == 200 and response.json()["status"] == "PAYMENT_PENDING"


def test_confirm_after_expiry_is_409_hold_expired(client, catalogue, clock):
    reservation_id = held_id(client, catalogue)
    clock.advance(minutes=11)

    assert_error(confirm(client, reservation_id), 409, "HOLD_EXPIRED")


def test_confirm_released_is_409_not_held(client, catalogue):
    reservation_id = held_id(client, catalogue)
    client.post(f"/v1/reservations/{reservation_id}/release")

    assert_error(confirm(client, reservation_id), 409, "RESERVATION_NOT_HELD")


def test_release_while_paying_is_409(client, catalogue, payments):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.UNKNOWN)]
    confirm(client, reservation_id, "pm_timeout")

    response = client.post(f"/v1/reservations/{reservation_id}/release")
    assert_error(response, 409, "RESERVATION_NOT_HELD")


def test_too_many_attempts_is_409(client, catalogue, payments):
    reservation_id = held_id(client, catalogue)
    payments.next = [PaymentResult(Outcome.DECLINED, code="CARD_DECLINED", message="x")] * 5
    for _ in range(5):
        confirm(client, reservation_id, "pm_declined")

    assert_error(confirm(client, reservation_id), 409, "TOO_MANY_PAYMENT_ATTEMPTS")


def test_confirm_someone_elses_is_403_and_unknown_is_404(client, catalogue, act_as):
    reservation_id = held_id(client, catalogue)
    act_as(OTHER_ATTENDEE)

    assert_error(confirm(client, reservation_id), 403, "NOT_RESERVATION_OWNER")
    assert_error(confirm(client, "nope"), 404, "RESERVATION_NOT_FOUND")


@pytest.mark.parametrize(
    "body",
    [{}, {"paymentMethod": "4111111111111111"}, {"paymentMethod": "pm_x", "amountMinor": 1}],
)
def test_confirm_body_is_validated(client, catalogue, body, payments):
    reservation_id = held_id(client, catalogue)

    response = client.post(f"/v1/reservations/{reservation_id}/confirm", json=body)

    assert_error(response, 422, "VALIDATION_ERROR")  # no card numbers, no client-set amounts
    assert payments.charges == []


def test_confirm_needs_the_attendee_role(client, catalogue, act_as):
    reservation_id = held_id(client, catalogue)
    act_as(ORGANISER)

    assert confirm(client, reservation_id).status_code == 403
