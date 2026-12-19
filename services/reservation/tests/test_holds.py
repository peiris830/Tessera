"""HoldService rules: retries, lazy expiry and the counter's first creation (ADR 0003)."""

from datetime import timedelta

import pytest

from app.catalogue import CatalogueUnavailableError
from app.holds import (
    MAX_ATTEMPTS,
    ActiveHoldExistsError,
    BusyError,
    EventNotBookableError,
    EventNotFoundError,
    EventStartedError,
    HoldService,
    NotHeldError,
    NotReservationOwnerError,
    ReservationNotFoundError,
    SoldOutError,
)
from app.models import ReservationStatus
from app.repository import TRANSACTION_CONFLICT, ItemBusyError, TransactionCancelledError
from tests.conftest import HOLD


class ConflictingRepo:
    """Wraps the real repository; the first `conflicts` transactions are cancelled the way
    DynamoDB cancels one that collided with another request's transaction."""

    def __init__(self, repo, conflicts: int) -> None:
        self._repo = repo
        self.remaining = conflicts

    def _maybe_conflict(self) -> None:
        if self.remaining > 0:
            self.remaining -= 1
            raise TransactionCancelledError(("None", TRANSACTION_CONFLICT, "None"))

    def place_hold(self, reservation):
        self._maybe_conflict()
        return self._repo.place_hold(reservation)

    def end_hold(self, reservation, status, at):
        self._maybe_conflict()
        return self._repo.end_hold(reservation, status, at)

    def __getattr__(self, name):
        return getattr(self._repo, name)


class RacedCounterCreation:
    """Wraps the real repository: the first create_counter loses a race the way DynamoDB
    reports it when the winner's hold transaction already holds the new counter: the winner's
    counter exists, and this put is rejected with a transaction conflict."""

    def __init__(self, repo, winner_capacity: int, winner_holds=None) -> None:
        self._repo = repo
        self._winner_capacity = winner_capacity
        self._winner_holds = winner_holds  # optional: the winner's hold, run during the race
        self.raced = False

    def create_counter(self, event_id, capacity, starts_at, price=None):
        if not self.raced:
            self.raced = True
            self._repo.create_counter(event_id, self._winner_capacity, starts_at, price)
            if self._winner_holds:
                self._winner_holds(event_id)
            raise ItemBusyError()
        return self._repo.create_counter(event_id, capacity, starts_at, price)

    def __getattr__(self, name):
        return getattr(self._repo, name)


def test_first_reservation_creates_the_counter_from_catalogue(holds, catalogue, repo):
    event_id = catalogue.add(capacity=50)

    reservation = holds.place(event_id, "att-1")

    assert reservation.status == ReservationStatus.HELD
    assert reservation.expires_at - reservation.created_at == HOLD
    counter = repo.get_counter(event_id)
    assert (counter.capacity, counter.available, counter.held) == (50, 49, 1)


def test_catalogue_is_called_once_per_event_not_per_reservation(holds, catalogue):
    event_id = catalogue.add()

    for user in ("att-1", "att-2", "att-3"):
        holds.place(event_id, user)

    assert catalogue.calls == 1


def test_bookings_continue_when_catalogue_is_down_after_the_first(holds, catalogue):
    event_id = catalogue.add()
    holds.place(event_id, "att-1")
    catalogue.available = False

    assert holds.place(event_id, "att-2").status == ReservationStatus.HELD


def test_catalogue_down_on_the_first_booking_is_reported(holds, catalogue):
    event_id = catalogue.add()
    catalogue.available = False

    with pytest.raises(CatalogueUnavailableError):
        holds.place(event_id, "att-1")


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        (lambda c: "no-such-event", EventNotFoundError),
        (lambda c: c.add(status="CANCELLED"), EventNotBookableError),
        (lambda c: c.add(starts_in=timedelta(minutes=-5)), EventStartedError),
    ],
)
def test_unbookable_events_are_refused_before_creating_a_counter(
    holds, catalogue, repo, setup, error
):
    event_id = setup(catalogue)

    with pytest.raises(error):
        holds.place(event_id, "att-1")

    assert repo.get_counter(event_id) is None


def test_sold_out(holds, catalogue):
    event_id = catalogue.add(capacity=2)
    holds.place(event_id, "att-1")
    holds.place(event_id, "att-2")

    with pytest.raises(SoldOutError):
        holds.place(event_id, "att-3")


def test_event_that_starts_after_its_counter_exists(holds, catalogue, clock):
    event_id = catalogue.add(starts_in=timedelta(hours=1))
    holds.place(event_id, "att-1")
    clock.advance(hours=2)

    with pytest.raises(EventStartedError):
        holds.place(event_id, "att-2")


def test_one_active_hold_per_attendee_per_event(holds, catalogue):
    event_id = catalogue.add()
    first = holds.place(event_id, "att-1")

    with pytest.raises(ActiveHoldExistsError) as caught:
        holds.place(event_id, "att-1")

    assert caught.value.reservation_id == first.reservation_id


def test_holds_on_different_events_are_independent(holds, catalogue):
    holds.place(catalogue.add(), "att-1")
    assert holds.place(catalogue.add(), "att-1").status == ReservationStatus.HELD


def test_expired_hold_is_freed_when_its_owner_reserves_again(holds, catalogue, repo, clock):
    event_id = catalogue.add(capacity=1)
    old = holds.place(event_id, "att-1")
    clock.advance(minutes=11)

    new = holds.place(event_id, "att-1")

    assert repo.get(old.reservation_id).status == ReservationStatus.EXPIRED
    assert new.reservation_id != old.reservation_id
    counter = repo.get_counter(event_id)
    assert (counter.available, counter.held) == (0, 1)  # the one place moved to the new hold


def test_expired_hold_still_counts_until_freed(holds, catalogue, clock):
    """The known Phase 1 gap: nothing frees an expired hold its owner never touches again."""
    event_id = catalogue.add(capacity=1)
    holds.place(event_id, "att-1")
    clock.advance(minutes=11)

    with pytest.raises(SoldOutError):
        holds.place(event_id, "att-2")


def test_release_returns_the_place(holds, catalogue, repo):
    event_id = catalogue.add(capacity=1)
    reservation = holds.place(event_id, "att-1")

    released = holds.release(reservation.reservation_id, "att-1")

    assert released.status == ReservationStatus.RELEASED
    assert holds.place(event_id, "att-2").status == ReservationStatus.HELD


def test_releasing_an_expired_hold_ends_it_as_expired(holds, catalogue, clock):
    event_id = catalogue.add()
    reservation = holds.place(event_id, "att-1")
    clock.advance(minutes=10)  # expiry is inclusive: at expiresAt the hold has ended

    assert holds.release(reservation.reservation_id, "att-1").status == ReservationStatus.EXPIRED


def test_release_twice_is_refused(holds, catalogue):
    reservation = holds.place(catalogue.add(), "att-1")
    holds.release(reservation.reservation_id, "att-1")

    with pytest.raises(NotHeldError) as caught:
        holds.release(reservation.reservation_id, "att-1")

    assert caught.value.status == ReservationStatus.RELEASED


def test_only_the_owner_can_read_or_release(holds, catalogue):
    reservation = holds.place(catalogue.add(), "att-1")

    with pytest.raises(NotReservationOwnerError):
        holds.get_owned(reservation.reservation_id, "att-2")
    with pytest.raises(NotReservationOwnerError):
        holds.release(reservation.reservation_id, "att-2")
    with pytest.raises(ReservationNotFoundError):
        holds.get_owned("missing", "att-1")


def test_transaction_conflicts_are_retried(repo, catalogue, clock):
    sleeps: list[float] = []
    conflicting = ConflictingRepo(repo, conflicts=3)
    service = HoldService(conflicting, catalogue, HOLD, clock=clock, sleep=sleeps.append)
    event_id = catalogue.add()
    repo.create_counter(event_id, 5, catalogue.events[event_id].starts_at)

    reservation = service.place(event_id, "att-1")

    assert reservation.status == ReservationStatus.HELD
    assert len(sleeps) == 3  # one backoff per conflict
    assert repo.get_counter(event_id).held == 1


def test_gives_up_with_busy_after_max_attempts(repo, catalogue, clock):
    service = HoldService(
        ConflictingRepo(repo, conflicts=MAX_ATTEMPTS),
        catalogue,
        HOLD,
        clock=clock,
        sleep=lambda _: None,
    )
    event_id = catalogue.add()
    repo.create_counter(event_id, 5, catalogue.events[event_id].starts_at)

    with pytest.raises(BusyError):
        service.place(event_id, "att-1")

    assert repo.get_counter(event_id).held == 0  # nothing half-written


def test_release_retries_conflicts_too(repo, catalogue, clock):
    plain = HoldService(repo, catalogue, HOLD, clock=clock, sleep=lambda _: None)
    reservation = plain.place(catalogue.add(), "att-1")
    service = HoldService(
        ConflictingRepo(repo, conflicts=2), catalogue, HOLD, clock=clock, sleep=lambda _: None
    )

    assert service.release(reservation.reservation_id, "att-1").status == ReservationStatus.RELEASED


def test_backoff_grows_but_stays_jittered(repo, catalogue, clock):
    sleeps: list[float] = []
    service = HoldService(
        ConflictingRepo(repo, conflicts=MAX_ATTEMPTS),
        catalogue,
        HOLD,
        clock=clock,
        sleep=sleeps.append,
    )
    event_id = catalogue.add()
    repo.create_counter(event_id, 5, catalogue.events[event_id].starts_at)

    with pytest.raises(BusyError):
        service.place(event_id, "att-1")

    assert len(sleeps) == MAX_ATTEMPTS
    for attempt, wait in enumerate(sleeps):
        assert 0 <= wait <= 0.05 * 2**attempt


def test_losing_the_counter_creation_race_retries_the_hold(repo, catalogue, clock):
    sleeps: list[float] = []
    raced = RacedCounterCreation(repo, winner_capacity=5)
    service = HoldService(raced, catalogue, HOLD, clock=clock, sleep=sleeps.append)
    event_id = catalogue.add()

    reservation = service.place(event_id, "att-1")

    assert raced.raced and reservation.status == ReservationStatus.HELD
    assert sleeps == []  # the counter is created before the hold, so the winner's is just used
    assert repo.get_counter(event_id).held == 1
    assert repo.get_counter(event_id).capacity == 5  # the winner's counter, not a second one


def test_losing_the_counter_race_for_the_last_place_is_sold_out(repo, catalogue, clock):
    winner = HoldService(repo, catalogue, HOLD, clock=clock, sleep=lambda _: None)
    raced = RacedCounterCreation(
        repo, winner_capacity=1, winner_holds=lambda event_id: winner.place(event_id, "att-2")
    )
    service = HoldService(raced, catalogue, HOLD, clock=clock, sleep=lambda _: None)
    event_id = catalogue.add()

    with pytest.raises(SoldOutError):
        service.place(event_id, "att-1")
    assert repo.get_counter(event_id).held == 1
