"""Confirming a reservation: pay for the held place, then make it the attendee's.

    HELD --start_payment--> PAYMENT_PENDING --charged--> CONFIRMED   (one transaction with the
      ^                          |                                    counter and the guard)
      +------ not charged -------+   (declined / provider error: the hold is kept, try again)

Why PAYMENT_PENDING: while a charge is running, the place must not be freed (lazy expiry and
release only act on HELD). Once the charge succeeds, confirming can't fail for lack of a place.

Each attempt has its own Mock Payment Idempotency-Key, `<reservationId>:<attempt>`: a retry of
the same attempt can never charge twice, and a new attempt (another payment method after a
decline) gets a fresh key.

If the outcome is unknown (timeout, broken response), the reservation stays PAYMENT_PENDING and
the caller gets 202. After RECOVER_AFTER, the next confirm or GET asks Mock Payment what
happened to that attempt's key and finishes the job: charged -> CONFIRMED, not charged -> HELD.

Compensation: if a charge succeeded but the reservation can no longer be confirmed (recovery
already concluded "not charged" and returned it to HELD, after which it was released or
expired), the payment is refunded and the caller gets 409 HOLD_EXPIRED.
"""

import logging
from dataclasses import replace
from datetime import datetime, timedelta

from app.correlation import get_correlation_id
from app.holds import BusyError, EventNotBookableError, HoldService, NotHeldError
from app.models import PaymentError, Reservation, ReservationStatus
from app.payments import Outcome, PaymentClient, PaymentResult
from app.repository import (
    CONFIRM_RESERVATION,
    ConditionFailedError,
    ItemBusyError,
    TransactionCancelledError,
)

logger = logging.getLogger("reservation")

MAX_PAYMENT_ATTEMPTS = 5  # a cheap guard against card-testing bots
RECOVER_AFTER = timedelta(seconds=30)  # longer than any one confirm request can run
MAX_ATTEMPTS = 6  # retries of a conflicting write (same as holds)

NOT_COMPLETED = PaymentError(
    "PAYMENT_NOT_COMPLETED", "The last payment didn't go through; nothing was charged"
)


# ---------------------------------------------------------------- outcomes routes turn into HTTP


class HoldExpiredError(Exception):
    def __init__(self, refunded: bool = False) -> None:
        super().__init__("refunded" if refunded else "expired")
        self.refunded = refunded


class TooManyAttemptsError(Exception):
    pass


class PaymentDeclinedError(Exception):
    def __init__(self, error: PaymentError) -> None:
        super().__init__(error.code)
        self.error = error


class PaymentProviderError(Exception):
    pass


class PaymentPendingError(Exception):
    """The outcome isn't known yet; the reservation stays PAYMENT_PENDING (-> 202)."""

    def __init__(self, reservation: Reservation) -> None:
        super().__init__(reservation.reservation_id)
        self.reservation = reservation


# ---------------------------------------------------------------- service


class ConfirmService:
    def __init__(self, holds: HoldService, payments: PaymentClient) -> None:
        self._holds = holds
        self._repo = holds.repo
        self._payments = payments

    def confirm(self, reservation_id: str, user_id: str, payment_method: str) -> Reservation:
        reservation = self._holds.get_owned(reservation_id, user_id)
        now = self._holds.now()

        if reservation.status is ReservationStatus.CONFIRMED:
            return reservation  # a retried confirm: same answer
        if reservation.status is ReservationStatus.PAYMENT_PENDING:
            reservation = self.recover(reservation, now)  # raises if still undecided
            if reservation.status is ReservationStatus.CONFIRMED:
                return reservation
        if reservation.status is not ReservationStatus.HELD:
            raise NotHeldError(reservation.status)
        if reservation.is_expired_hold(now):
            try:
                self._holds.end(reservation, ReservationStatus.EXPIRED, now)  # free the place
            except NotHeldError:
                pass
            raise HoldExpiredError()
        if reservation.price is None:  # a hold from before prices: nothing to charge
            raise EventNotBookableError()
        if reservation.price.is_free:
            return self._finish(reservation, payment_id=None)
        return self._pay(reservation, payment_method, now)

    def recover(self, reservation: Reservation, now: datetime) -> Reservation:
        """Settle a PAYMENT_PENDING reservation whose request didn't finish: ask Mock Payment
        what happened to this attempt's key. Raises PaymentPendingError if it's too early to
        ask or the answer is still unknown."""
        started = reservation.payment_started_at
        if started is not None and now - started < RECOVER_AFTER:
            raise PaymentPendingError(reservation)
        result = self._payments.lookup(reservation.payment_key)
        logger.info(
            "payment recovery",
            extra={"reservationId": reservation.reservation_id, "outcome": result.outcome.value},
        )
        if result.outcome is Outcome.SUCCEEDED:
            return self._finish(reservation, payment_id=result.payment_id)
        if result.outcome in (Outcome.NOT_FOUND, Outcome.DECLINED):
            return self._back_to_held(reservation, NOT_COMPLETED)
        raise PaymentPendingError(reservation)

    # ---------- internals

    def _pay(self, reservation: Reservation, payment_method: str, now: datetime) -> Reservation:
        if reservation.payment_attempt >= MAX_PAYMENT_ATTEMPTS:
            raise TooManyAttemptsError()
        attempt = replace(
            reservation,
            status=ReservationStatus.PAYMENT_PENDING,
            payment_attempt=reservation.payment_attempt + 1,
            payment_started_at=now,
            updated_at=now,
        )
        try:
            self._repo.start_payment(attempt, now, get_correlation_id())
        except ConditionFailedError:
            # Changed since we read it (a parallel confirm, a release, expiry): start over once
            # from the current state.
            current = self._holds.get_owned(reservation.reservation_id, reservation.user_id)
            if current.status is ReservationStatus.PAYMENT_PENDING:
                raise PaymentPendingError(current) from None
            if current.status is ReservationStatus.CONFIRMED:
                return current
            if current.status is ReservationStatus.HELD and current.is_expired_hold(now):
                raise HoldExpiredError() from None
            raise NotHeldError(current.status) from None
        except ItemBusyError:
            raise BusyError() from None

        assert attempt.price is not None
        result = self._payments.charge(
            attempt.payment_key, attempt.reservation_id, attempt.price, payment_method
        )
        return self._settle(attempt, result)

    def _settle(self, attempt: Reservation, result: PaymentResult) -> Reservation:
        if result.outcome is Outcome.SUCCEEDED:
            return self._finish(attempt, payment_id=result.payment_id)
        if result.outcome is Outcome.DECLINED:
            error = PaymentError(result.code or "PAYMENT_DECLINED", result.message or "Declined")
            self._back_to_held(attempt, error)
            raise PaymentDeclinedError(error)
        if result.outcome is Outcome.PROVIDER_ERROR:
            self._back_to_held(
                attempt,
                PaymentError("PAYMENT_PROVIDER_ERROR", "The payment service failed; not charged"),
            )
            raise PaymentProviderError()
        raise PaymentPendingError(attempt)  # IN_PROGRESS or UNKNOWN: recovered later

    def _back_to_held(self, attempt: Reservation, error: PaymentError) -> Reservation:
        now = self._holds.now()
        try:
            self._repo.end_payment(attempt, error, now)
        except ConditionFailedError:
            pass  # someone else settled this attempt first
        return self._holds.get_owned(attempt.reservation_id, attempt.user_id)

    def _finish(self, reservation: Reservation, payment_id: str | None) -> Reservation:
        for attempt in range(MAX_ATTEMPTS):
            now = self._holds.now()
            try:
                self._repo.confirm(reservation, now, payment_id, get_correlation_id())
            except TransactionCancelledError as exc:
                if exc.failed(CONFIRM_RESERVATION):
                    return self._cannot_confirm(reservation, payment_id)
                if not exc.conflict:
                    raise
                self._holds.backoff(attempt)
                continue
            logger.info(
                "reservation confirmed",
                extra={"reservationId": reservation.reservation_id, "paymentId": payment_id},
            )
            return self._holds.get_owned(reservation.reservation_id, reservation.user_id)
        raise BusyError()

    def _cannot_confirm(self, reservation: Reservation, payment_id: str | None) -> Reservation:
        current = self._holds.get_owned(reservation.reservation_id, reservation.user_id)
        if current.status is ReservationStatus.CONFIRMED and current.payment_id == payment_id:
            return current  # a parallel request finished it with this same payment
        if payment_id is None:  # free: nothing to give back
            if current.status is ReservationStatus.PAYMENT_PENDING:
                raise PaymentPendingError(current)
            raise HoldExpiredError()
        # Charged, but the place is no longer this payment's: compensate.
        key = f"refund:{reservation.reservation_id}:{reservation.payment_attempt}"
        refunded = self._payments.refund(payment_id, key)
        if refunded:
            self._repo.record_refund(reservation.reservation_id, payment_id)
        logger.warning(
            "charged but not confirmable",
            extra={
                "reservationId": reservation.reservation_id,
                "paymentId": payment_id,
                "status": current.status.value,
                "refunded": refunded,
            },
        )
        raise HoldExpiredError(refunded=refunded)
