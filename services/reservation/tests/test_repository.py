"""The repository's transactions against moto: all-or-nothing, with a reason per item."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import ClientError

from app.models import Reservation, ReservationStatus
from app.pagination import InvalidPageTokenError
from app.repository import (
    END_RESERVATION,
    HOLD_COUNTER,
    HOLD_GUARD,
    ItemBusyError,
    TransactionCancelledError,
    counter_key,
    guard_key,
    reservation_key,
)

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
STARTS = NOW + timedelta(days=7)


def hold(event_id: str, user_id: str = "att-1", at: datetime = NOW) -> Reservation:
    return Reservation(
        reservation_id=str(uuid.uuid4()),
        event_id=event_id,
        user_id=user_id,
        status=ReservationStatus.HELD,
        created_at=at,
        updated_at=at,
        expires_at=at + timedelta(minutes=10),
    )


def item_count(table) -> int:
    return table.scan(Select="COUNT")["Count"]  # tests only: the app never scans


def test_create_counter_starts_with_every_place_available(repo):
    repo.create_counter("evt-1", 3, STARTS)

    counter = repo.get_counter("evt-1")
    assert (counter.capacity, counter.available, counter.held, counter.confirmed) == (3, 3, 0, 0)
    assert counter.starts_at == "2026-12-08T12:00:00Z"


def test_second_create_counter_keeps_the_first(repo):
    """Two "first" bookings racing: the loser's put fails its condition and is ignored."""
    repo.create_counter("evt-1", 3, STARTS)
    repo.place_hold(hold("evt-1"))

    repo.create_counter("evt-1", 999, STARTS)

    counter = repo.get_counter("evt-1")
    assert (counter.capacity, counter.available, counter.held) == (3, 2, 1)


def test_place_hold_writes_counter_guard_and_reservation_together(repo, table):
    repo.create_counter("evt-1", 3, STARTS)
    reservation = hold("evt-1")

    repo.place_hold(reservation)

    assert repo.get(reservation.reservation_id) == reservation
    assert repo.get_guard("evt-1", "att-1") == reservation.reservation_id
    counter = repo.get_counter("evt-1")
    assert (counter.available, counter.held) == (2, 1)


def test_last_place_goes_once_and_nothing_else_is_written(repo, table):
    repo.create_counter("evt-1", 1, STARTS)
    repo.place_hold(hold("evt-1", "att-1"))
    before = item_count(table)

    with pytest.raises(TransactionCancelledError) as caught:
        repo.place_hold(hold("evt-1", "att-2"))

    assert caught.value.failed(HOLD_COUNTER)
    assert not caught.value.failed(HOLD_GUARD)
    assert item_count(table) == before  # no guard, no reservation: all or nothing
    counter = repo.get_counter("evt-1")
    assert (counter.available, counter.held) == (0, 1)


def test_missing_counter_cancels_instead_of_creating_one(repo, table):
    """UpdateItem is an upsert; attribute_exists(PK) stops it inventing a counter."""
    with pytest.raises(TransactionCancelledError) as caught:
        repo.place_hold(hold("evt-unknown"))

    assert caught.value.failed(HOLD_COUNTER)
    assert item_count(table) == 0


def test_started_event_cancels_the_hold(repo):
    repo.create_counter("evt-1", 5, NOW - timedelta(minutes=1))

    with pytest.raises(TransactionCancelledError) as caught:
        repo.place_hold(hold("evt-1"))

    assert caught.value.failed(HOLD_COUNTER)


def test_second_hold_by_same_user_fails_on_the_guard(repo):
    repo.create_counter("evt-1", 5, STARTS)
    repo.place_hold(hold("evt-1"))

    with pytest.raises(TransactionCancelledError) as caught:
        repo.place_hold(hold("evt-1"))

    assert caught.value.failed(HOLD_GUARD)
    assert repo.get_counter("evt-1").held == 1


def test_end_hold_returns_the_place_and_removes_the_guard(repo):
    repo.create_counter("evt-1", 1, STARTS)
    reservation = hold("evt-1")
    repo.place_hold(reservation)

    repo.end_hold(reservation, ReservationStatus.RELEASED, NOW + timedelta(minutes=1))

    stored = repo.get(reservation.reservation_id)
    assert stored.status == ReservationStatus.RELEASED
    assert stored.updated_at == NOW + timedelta(minutes=1)
    assert repo.get_guard("evt-1", "att-1") is None
    counter = repo.get_counter("evt-1")
    assert (counter.available, counter.held) == (1, 0)


def test_ending_twice_never_returns_the_place_twice(repo):
    repo.create_counter("evt-1", 1, STARTS)
    reservation = hold("evt-1")
    repo.place_hold(reservation)
    repo.end_hold(reservation, ReservationStatus.RELEASED, NOW)

    with pytest.raises(TransactionCancelledError) as caught:
        repo.end_hold(reservation, ReservationStatus.EXPIRED, NOW)

    assert caught.value.failed(END_RESERVATION)
    counter = repo.get_counter("evt-1")
    assert (counter.available, counter.held) == (1, 0)


def test_ending_an_old_hold_leaves_a_newer_holds_guard(repo, table):
    """The guard delete is conditional on its reservationId."""
    repo.create_counter("evt-1", 5, STARTS)
    old = hold("evt-1")
    repo.place_hold(old)
    repo.end_hold(old, ReservationStatus.RELEASED, NOW)
    new = hold("evt-1")
    repo.place_hold(new)
    # Simulate a stale copy of the old hold still marked HELD (e.g. a retried request).
    table.update_item(
        Key=reservation_key(old.reservation_id),
        UpdateExpression="SET #s = :held",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":held": "HELD"},
    )

    with pytest.raises(TransactionCancelledError):
        repo.end_hold(old, ReservationStatus.EXPIRED, NOW)

    assert repo.get_guard("evt-1", "att-1") == new.reservation_id


def test_keys_keep_item_types_apart():
    assert counter_key("e")["PK"] == guard_key("e", "u")["PK"]  # same partition: one event
    assert counter_key("e")["SK"] != guard_key("e", "u")["SK"]
    assert reservation_key("r")["PK"].startswith("RESERVATION#")


def test_list_by_user_is_newest_first_and_only_mine(repo):
    repo.create_counter("evt-1", 10, STARTS)
    repo.create_counter("evt-2", 10, STARTS)
    older = hold("evt-1", "att-1", NOW)
    newer = hold("evt-2", "att-1", NOW + timedelta(minutes=1))
    someone_else = hold("evt-1", "att-2", NOW)
    for reservation in (older, newer, someone_else):
        repo.place_hold(reservation)

    items, last_key = repo.list_by_user("att-1", limit=10)

    assert [r.reservation_id for r in items] == [newer.reservation_id, older.reservation_id]
    assert last_key is None


def test_list_by_user_pages(repo):
    repo.create_counter("evt-1", 10, STARTS)
    repo.create_counter("evt-2", 10, STARTS)
    repo.place_hold(hold("evt-1", "att-1", NOW))
    repo.place_hold(hold("evt-2", "att-1", NOW + timedelta(minutes=1)))

    first, last_key = repo.list_by_user("att-1", limit=1)
    second, _ = repo.list_by_user("att-1", limit=1, start_key=last_key)

    assert last_key is not None
    assert first[0].event_id == "evt-2" and second[0].event_id == "evt-1"


@pytest.mark.parametrize(
    "key",
    [
        {"PK": "RESERVATION#x"},  # wrong shape
        {"PK": "RESERVATION#x", "SK": "RESERVATION", "userId": "att-2", "createdAt": "x"},
        {"PK": "EVENT#x", "SK": "COUNTER", "userId": "att-1", "createdAt": "x"},
        {"PK": 1, "SK": "RESERVATION", "userId": "att-1", "createdAt": "x"},
    ],
)
def test_list_by_user_rejects_foreign_or_malformed_start_keys(repo, key):
    with pytest.raises(InvalidPageTokenError):
        repo.list_by_user("att-1", limit=1, start_key=key)


def test_create_counter_reports_a_transaction_in_progress_as_busy(repo, monkeypatch):
    # moto doesn't model in-flight transactions, so DynamoDB's error is raised by hand.
    error = {"Error": {"Code": "TransactionConflictException", "Message": "ongoing"}}

    def put_item(**_):
        raise ClientError(error, "PutItem")

    monkeypatch.setattr(repo._table, "put_item", put_item)

    with pytest.raises(ItemBusyError):
        repo.create_counter("evt-1", 3, STARTS)
