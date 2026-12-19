"""Hold rules: placing, reading and ending holds. Routes call this; it calls the repository.

Placing a hold is a retry loop around one DynamoDB transaction. When the transaction is
cancelled, the per-item reasons say what to do next:

  guard failed      -> the attendee already holds a place for this event: 409, unless that
                       hold has expired, in which case it is freed and we try again
  counter failed    -> no counter yet: create it from Catalogue and try again;
                       otherwise the event has started or is sold out: 409
  TransactionConflict -> another request was writing the same items (e.g. the counter in a
                       launch-day rush): wait a short, random time and try again

Before the transaction, the hold reads the event's price from its counter (fetching it from
Catalogue once if the counter is new or older than prices) and copies it onto the
reservation: confirm charges exactly the price the attendee was shown.

Expiry is lazy in Phase 1: nothing runs when a hold expires. An expired hold is reported as
EXPIRED straight away, and its place is returned the next time its owner reserves, releases
or confirms. Phase 2 adds a background release.
"""

import logging
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from app.catalogue import CatalogueClient, CatalogueEvent
from app.models import Price, Reservation, ReservationStatus
from app.repository import (
    END_RESERVATION,
    HOLD_COUNTER,
    HOLD_GUARD,
    ItemBusyError,
    ReservationRepository,
    TransactionCancelledError,
    to_iso,
)

logger = logging.getLogger("reservation")

MAX_ATTEMPTS = 6
BASE_BACKOFF_SECONDS = 0.05


# ---------------------------------------------------------------- outcomes routes turn into HTTP


class EventNotFoundError(Exception):
    pass


class EventNotBookableError(Exception):
    """The event exists but can't be booked (cancelled, or created before prices)."""


class EventStartedError(Exception):
    pass


class SoldOutError(Exception):
    pass


class ActiveHoldExistsError(Exception):
    def __init__(self, reservation_id: str) -> None:
        super().__init__(reservation_id)
        self.reservation_id = reservation_id


class ReservationNotFoundError(Exception):
    pass


class NotReservationOwnerError(Exception):
    pass


class NotHeldError(Exception):
    def __init__(self, status: ReservationStatus) -> None:
        super().__init__(status.value)
        self.status = status


class BusyError(Exception):
    """Still conflicting after every retry: the client should try again in a moment."""


# ---------------------------------------------------------------- service


def _utc_now() -> datetime:
    return datetime.now(UTC)


class HoldService:
    def __init__(
        self,
        repo: ReservationRepository,
        catalogue: CatalogueClient,
        hold_duration: timedelta,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self._repo = repo
        self._catalogue = catalogue
        self._hold_duration = hold_duration
        self._clock = clock
        self._sleep = sleep

    @property
    def repo(self) -> ReservationRepository:
        return self._repo

    def now(self) -> datetime:
        # Second precision: what the table stores, so returned objects match stored items.
        return self._clock().astimezone(UTC).replace(microsecond=0)

    # ---------- place

    def place(self, event_id: str, user_id: str) -> Reservation:
        price = self._price(event_id)
        for attempt in range(MAX_ATTEMPTS):
            now = self.now()
            reservation = Reservation(
                reservation_id=str(uuid.uuid4()),
                event_id=event_id,
                user_id=user_id,
                status=ReservationStatus.HELD,
                created_at=now,
                updated_at=now,
                expires_at=now + self._hold_duration,
                price=price,
            )
            try:
                self._repo.place_hold(reservation)
            except TransactionCancelledError as exc:
                try:
                    # Guard first: "you already have one" is more useful than "sold out".
                    if exc.failed(HOLD_GUARD):
                        self._free_expired_hold_or_refuse(event_id, user_id, now)
                    elif exc.failed(HOLD_COUNTER):
                        self._explain_counter_failure(event_id, now)
                    elif exc.conflict:
                        self.backoff(attempt)
                    else:
                        raise
                except ItemBusyError:
                    # Another first booking created the counter and is mid-transaction on it.
                    self.backoff(attempt)
                continue
            logger.info(
                "hold placed",
                extra={"reservationId": reservation.reservation_id, "eventId": event_id},
            )
            return reservation
        logger.warning("hold gave up after retries", extra={"eventId": event_id})
        raise BusyError()

    def _free_expired_hold_or_refuse(self, event_id: str, user_id: str, now: datetime) -> None:
        existing_id = self._repo.get_guard(event_id, user_id)
        if existing_id is None:
            return  # released in the meantime: just try again
        existing = self._repo.get(existing_id)
        if existing is not None and existing.is_expired_hold(now):
            try:
                self.end(existing, ReservationStatus.EXPIRED, now)
            except NotHeldError:
                pass  # someone else ended it first; either way the guard is gone
            return
        raise ActiveHoldExistsError(existing_id)

    def _explain_counter_failure(self, event_id: str, now: datetime) -> None:
        counter = self._repo.get_counter(event_id)
        if counter is None:
            self._create_counter(event_id, now)
            return
        if counter.starts_at <= to_iso(now):
            raise EventStartedError()
        if counter.available <= 0:
            raise SoldOutError()
        # A place came free between the transaction and this read: try again.

    def _price(self, event_id: str) -> Price:
        """The price from the counter; from Catalogue (stored for next time) if it has none."""
        counter = self._repo.get_counter(event_id)
        if counter is not None and counter.price is not None:
            return counter.price
        event = self._bookable_event(event_id, self.now())
        assert event.price is not None  # _bookable_event refuses events without one
        try:
            if counter is None:
                self._create_counter_from(event)
            else:
                self._repo.set_counter_price(event_id, event.price)
        except ItemBusyError:
            pass  # another first booking is writing it; the hold loop copes either way
        return event.price

    def _create_counter(self, event_id: str, now: datetime) -> None:
        self._create_counter_from(self._bookable_event(event_id, now))

    def _bookable_event(self, event_id: str, now: datetime) -> CatalogueEvent:
        event = self._catalogue.get_event(event_id)  # may raise CatalogueUnavailableError
        if event is None:
            raise EventNotFoundError()
        if event.status != "PUBLISHED" or event.price is None:
            raise EventNotBookableError()
        if event.starts_at <= now:
            raise EventStartedError()
        return event

    def _create_counter_from(self, event: CatalogueEvent) -> None:
        if self._repo.create_counter(event.event_id, event.capacity, event.starts_at, event.price):
            logger.info("capacity counter created", extra={"eventId": event.event_id})

    # ---------- read

    def get_owned(self, reservation_id: str, user_id: str) -> Reservation:
        reservation = self._repo.get(reservation_id)
        if reservation is None:
            raise ReservationNotFoundError()
        if reservation.user_id != user_id:
            raise NotReservationOwnerError()
        return reservation

    def list_mine(
        self, user_id: str, limit: int, start_key: dict[str, Any] | None
    ) -> tuple[list[Reservation], dict[str, Any] | None]:
        return self._repo.list_by_user(user_id, limit, start_key)

    # ---------- release

    def release(self, reservation_id: str, user_id: str) -> Reservation:
        """Give the place back. A hold that already ran out ends as EXPIRED instead."""
        reservation = self.get_owned(reservation_id, user_id)
        now = self.now()
        if reservation.status != ReservationStatus.HELD:
            raise NotHeldError(reservation.status)
        status = (
            ReservationStatus.EXPIRED
            if reservation.is_expired_hold(now)
            else ReservationStatus.RELEASED
        )
        self.end(reservation, status, now)
        logger.info("hold ended", extra={"reservationId": reservation_id, "status": status.value})
        return replace(reservation, status=status, updated_at=now)

    def end(self, reservation: Reservation, status: ReservationStatus, now: datetime) -> None:
        """End a HELD reservation (RELEASED or EXPIRED) and return its place."""
        for attempt in range(MAX_ATTEMPTS):
            try:
                self._repo.end_hold(reservation, status, now)
                return
            except TransactionCancelledError as exc:
                if exc.failed(END_RESERVATION):
                    current = self._repo.get(reservation.reservation_id)
                    raise NotHeldError(current.status if current else status) from exc
                if not exc.conflict:
                    raise
                self.backoff(attempt)
        raise BusyError()

    def backoff(self, attempt: int) -> None:
        # "Full jitter": a random wait up to an exponentially growing cap, so requests that
        # collided don't all retry at the same instant and collide again.
        self._sleep(random.uniform(0, BASE_BACKOFF_SECONDS * 2**attempt))
