"""Confirming: pay, keep the place while paying, recover lost outcomes, refund if too late."""

from dataclasses import replace

import pytest

from app.confirmations import (
    MAX_PAYMENT_ATTEMPTS,
    HoldExpiredError,
    PaymentDeclinedError,
    PaymentPendingError,
    PaymentProviderError,
    TooManyAttemptsError,
)
from app.holds import ActiveHoldExistsError, EventNotBookableError, NotHeldError, SoldOutError
from app.models import PaymentError, ReservationStatus
from app.payments import Outcome, PaymentResult
from app.repository import ConditionFailedError, reservation_key
from tests.conftest import FREE, GBP_25, succeeded

DECLINED = PaymentResult(Outcome.DECLINED, code="CARD_DECLINED", message="Card declined")
UNKNOWN = PaymentResult(Outcome.UNKNOWN)


@pytest.fixture
def held(holds, catalogue):
    """A fresh hold on a £25 event with 100 places, by att-1."""
    return holds.place(catalogue.add(), "att-1")


def confirm(confirmations, reservation, method="pm_success"):
    return confirmations.confirm(reservation.reservation_id, reservation.user_id, method)


# ---------------------------------------------------------------- the happy path


def test_paid_confirm_moves_the_place_to_confirmed(confirmations, held, payments, repo):
    confirmed = confirm(confirmations, held)

    assert confirmed.status is ReservationStatus.CONFIRMED
    assert confirmed.payment_id == "pay-1" and confirmed.confirmed_at is not None
    assert payments.charges == [
        (f"{held.reservation_id}:1", held.reservation_id, GBP_25, "pm_success")
    ]
    counter = repo.get_counter(held.event_id)
    assert (counter.available, counter.held, counter.confirmed) == (99, 0, 1)
    assert repo.get_guard(held.event_id, "att-1") is None  # may book another place later


def test_confirming_again_returns_the_same_result_without_charging(confirmations, held, payments):
    first = confirm(confirmations, held)
    again = confirm(confirmations, held, "pm_declined")

    assert again == first and len(payments.charges) == 1


def test_after_confirming_the_attendee_can_hold_another_place(confirmations, holds, held):
    confirm(confirmations, held)

    assert holds.place(held.event_id, "att-1").status is ReservationStatus.HELD


def test_free_events_confirm_without_payment(confirmations, holds, catalogue, payments, repo):
    reservation = holds.place(catalogue.add(price=FREE), "att-1")

    confirmed = confirm(confirmations, reservation)

    assert confirmed.status is ReservationStatus.CONFIRMED and confirmed.payment_id is None
    assert payments.charges == []
    assert repo.get_counter(reservation.event_id).confirmed == 1


# ---------------------------------------------------------------- not charged: keep the hold


def test_a_decline_keeps_the_hold_and_the_next_attempt_gets_a_new_key(
    confirmations, held, payments, repo
):
    payments.next = [DECLINED]

    with pytest.raises(PaymentDeclinedError) as declined:
        confirm(confirmations, held, "pm_declined")

    assert declined.value.error.code == "CARD_DECLINED"
    after = repo.get(held.reservation_id)
    assert after.status is ReservationStatus.HELD and after.payment_attempt == 1
    assert after.last_payment_error == PaymentError("CARD_DECLINED", "Card declined")
    assert repo.get_counter(held.event_id).held == 1  # place still held

    confirmed = confirm(confirmations, held)

    assert confirmed.status is ReservationStatus.CONFIRMED
    assert confirmed.last_payment_error is None
    assert [c[0] for c in payments.charges] == [
        f"{held.reservation_id}:1",
        f"{held.reservation_id}:2",
    ]


def test_a_provider_error_keeps_the_hold(confirmations, held, payments, repo):
    payments.next = [PaymentResult(Outcome.PROVIDER_ERROR, code="PROVIDER_ERROR")]

    with pytest.raises(PaymentProviderError):
        confirm(confirmations, held, "pm_error")

    after = repo.get(held.reservation_id)
    assert after.status is ReservationStatus.HELD
    assert after.last_payment_error.code == "PAYMENT_PROVIDER_ERROR"


def test_attempts_are_capped(confirmations, held, payments):
    payments.next = [DECLINED] * MAX_PAYMENT_ATTEMPTS
    for _ in range(MAX_PAYMENT_ATTEMPTS):
        with pytest.raises(PaymentDeclinedError):
            confirm(confirmations, held)

    with pytest.raises(TooManyAttemptsError):
        confirm(confirmations, held)
    assert len(payments.charges) == MAX_PAYMENT_ATTEMPTS


# ---------------------------------------------------------------- states that can't be paid


def test_an_expired_hold_is_not_charged_and_its_place_is_freed(
    confirmations, held, payments, repo, clock
):
    clock.advance(minutes=11)

    with pytest.raises(HoldExpiredError):
        confirm(confirmations, held)

    assert payments.charges == []
    assert repo.get(held.reservation_id).status is ReservationStatus.EXPIRED
    assert repo.get_counter(held.event_id).available == 100


def test_released_reservations_cant_be_confirmed(confirmations, holds, held):
    holds.release(held.reservation_id, "att-1")

    with pytest.raises(NotHeldError):
        confirm(confirmations, held)


def test_a_hold_from_before_prices_is_not_bookable(confirmations, held, table, payments):
    table.update_item(Key=reservation_key(held.reservation_id), UpdateExpression="REMOVE price")

    with pytest.raises(EventNotBookableError):
        confirm(confirmations, held)
    assert payments.charges == []


# ---------------------------------------------------------------- unknown outcome: PAYMENT_PENDING


def test_an_unknown_outcome_leaves_the_payment_pending(confirmations, held, payments, repo):
    payments.next = [UNKNOWN]

    with pytest.raises(PaymentPendingError) as pending:
        confirm(confirmations, held, "pm_timeout")

    assert pending.value.reservation.status is ReservationStatus.PAYMENT_PENDING
    assert repo.get(held.reservation_id).status is ReservationStatus.PAYMENT_PENDING


def test_a_pending_payment_keeps_its_place_even_past_the_hold_expiry(
    confirmations, holds, held, catalogue, payments, clock
):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    clock.advance(minutes=11)

    with pytest.raises(NotHeldError):  # release refused while paying
        holds.release(held.reservation_id, "att-1")
    with pytest.raises(ActiveHoldExistsError):  # lazy expiry doesn't touch it
        holds.place(held.event_id, "att-1")


def test_a_pending_payment_is_left_alone_while_it_may_still_be_running(
    confirmations, held, payments, clock
):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    clock.advance(seconds=10)

    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    assert len(payments.charges) == 1  # no second charge, no lookup yet


def test_recovery_confirms_when_the_lost_charge_succeeded(confirmations, held, payments, clock):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    payments.lookups[f"{held.reservation_id}:1"] = succeeded("pay-late")
    clock.advance(seconds=31)

    confirmed = confirm(confirmations, held)

    assert confirmed.status is ReservationStatus.CONFIRMED
    assert confirmed.payment_id == "pay-late" and len(payments.charges) == 1


def test_recovery_returns_to_held_when_nothing_was_charged_then_pays_again(
    confirmations, held, payments, clock
):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    clock.advance(seconds=31)  # lookup finds nothing (FakePayments default: NOT_FOUND)

    confirmed = confirm(confirmations, held)

    assert confirmed.status is ReservationStatus.CONFIRMED
    assert [c[0] for c in payments.charges] == [
        f"{held.reservation_id}:1",
        f"{held.reservation_id}:2",
    ]


def test_recovery_after_the_hold_ran_out_frees_the_place(
    confirmations, held, payments, repo, clock
):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    clock.advance(minutes=11)

    with pytest.raises(HoldExpiredError):
        confirm(confirmations, held)

    assert repo.get(held.reservation_id).status is ReservationStatus.EXPIRED
    assert repo.get_counter(held.event_id).available == 100


def test_recovery_with_the_outcome_still_unknown_stays_pending(
    confirmations, held, payments, clock
):
    payments.next = [UNKNOWN]
    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)
    payments.lookups[f"{held.reservation_id}:1"] = PaymentResult(Outcome.IN_PROGRESS)
    clock.advance(seconds=31)

    with pytest.raises(PaymentPendingError):
        confirm(confirmations, held)


def test_a_parallel_confirm_is_told_the_payment_is_pending(confirmations, held, payments):
    def second_confirm_meanwhile():
        payments.on_charge = None
        with pytest.raises(PaymentPendingError):
            confirm(confirmations, held)

    payments.on_charge = second_confirm_meanwhile

    assert confirm(confirmations, held).status is ReservationStatus.CONFIRMED
    assert len(payments.charges) == 1


# ---------------------------------------------------------------- compensation


def test_a_charge_that_can_no_longer_be_confirmed_is_refunded(
    confirmations, held, payments, repo, table
):
    def recovery_gave_the_place_back_meanwhile():
        # Another request's recovery saw no charge yet and returned the hold to HELD.
        repo.end_payment(
            replace(held, payment_attempt=1),
            PaymentError("PAYMENT_NOT_COMPLETED", "x"),
            held.created_at,
        )

    payments.on_charge = recovery_gave_the_place_back_meanwhile

    with pytest.raises(HoldExpiredError) as expired:
        confirm(confirmations, held)

    assert expired.value.refunded
    assert payments.refunds == [("pay-1", f"refund:{held.reservation_id}:1")]
    item = table.get_item(Key=reservation_key(held.reservation_id))["Item"]
    assert item["refundedPaymentIds"] == ["pay-1"]
    assert item["status"] == "HELD"  # untouched: whoever holds it now decides
    assert repo.get_counter(held.event_id).confirmed == 0


def test_a_failed_refund_is_reported(confirmations, held, payments, repo):
    payments.on_charge = lambda: repo.end_payment(
        replace(held, payment_attempt=1), PaymentError("X", "x"), held.created_at
    )
    payments.refund_ok = False

    with pytest.raises(HoldExpiredError) as expired:
        confirm(confirmations, held)

    assert not expired.value.refunded


# ---------------------------------------------------------------- price on holds


def test_holds_copy_the_events_price(holds, catalogue, repo):
    reservation = holds.place(catalogue.add(), "att-1")

    assert reservation.price == GBP_25
    assert repo.get(reservation.reservation_id).price == GBP_25
    assert repo.get_counter(reservation.event_id).price == GBP_25


def test_a_counter_from_before_prices_gets_its_price_once(holds, catalogue, repo):
    event_id = catalogue.add()
    event = catalogue.events[event_id]
    repo.create_counter(event_id, event.capacity, event.starts_at)  # no price

    holds.place(event_id, "att-1")
    holds.place(event_id, "att-2")

    assert repo.get_counter(event_id).price == GBP_25
    assert catalogue.calls == 1  # the second hold read it from the counter


def test_an_event_without_a_price_cant_be_held(holds, catalogue):
    with pytest.raises(EventNotBookableError):
        holds.place(catalogue.add(price=None), "att-1")


def test_a_sold_out_event_is_still_sold_out(holds, catalogue):
    event_id = catalogue.add(capacity=1)
    holds.place(event_id, "att-1")

    with pytest.raises(SoldOutError):
        holds.place(event_id, "att-2")


# ---------------------------------------------------------------- the conditions themselves


def test_start_payment_refuses_a_hold_that_expired_since_it_was_read(held, repo):
    # confirm() checks expiry first; this condition covers expiry between that read and the write.
    attempt = replace(held, payment_attempt=1)

    with pytest.raises(ConditionFailedError):
        repo.start_payment(attempt, held.expires_at, "corr-1")


def test_start_payment_refuses_a_stale_attempt_number(held, repo):
    repo.start_payment(replace(held, payment_attempt=1), held.created_at, "corr-1")
    repo.end_payment(replace(held, payment_attempt=1), PaymentError("X", "x"), held.created_at)

    with pytest.raises(ConditionFailedError):  # a second request that also read attempt 0
        repo.start_payment(replace(held, payment_attempt=1), held.created_at, "corr-2")
