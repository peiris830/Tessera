"""/v1/reservations over HTTP: status codes, error bodies, roles and ownership."""

from datetime import timedelta

import pytest

from tests.conftest import ATTENDEE, ORGANISER, OTHER_ATTENDEE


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
    }  # no userId: it's always the caller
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
