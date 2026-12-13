"""What the mock provider does with a charge, a lookup or a refund.

Idempotency: every charge and refund carries the caller's Idempotency-Key. For a charge:
  1. claim the key (conditional put). If another request already has it:
     - different body   -> 422 IDEMPOTENCY_KEY_REUSED
     - still running    -> 409 PAYMENT_IN_PROGRESS (try again shortly)
     - finished         -> the stored response again, nothing charged twice
  2. act out the test payment method (delay, decline, error, ...)
  3. store the payment and the response under the key in one transaction
So a caller that timed out can simply retry with the same key, or look the key up.
"""

import hashlib
import json
import logging
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.errors import APIError
from app.models import ChargeRequest, PaymentStatus, TestMethod
from app.repository import COMPLETED, PaymentRepository, to_iso

logger = logging.getLogger("mock-payment")

DECLINES = {
    TestMethod.DECLINED: ("card_declined", "CARD_DECLINED", "The card was declined"),
    TestMethod.INSUFFICIENT_FUNDS: (
        "insufficient_funds",
        "INSUFFICIENT_FUNDS",
        "The card has insufficient funds",
    ),
}


@dataclass(frozen=True)
class ChargeOutcome:
    """What the route should send back.

    `body` is {"payment": {...}} on success or {"error": {"code", "message"}} on a decline
    (the route adds the correlation ID). `malformed` asks the route to send a broken body
    instead; a retry with the same key replays the real one.
    """

    status_code: int
    body: dict[str, Any]
    replayed: bool = False
    malformed: bool = False


def request_hash(request: ChargeRequest) -> str:
    canonical = json.dumps(request.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class PaymentService:
    def __init__(
        self,
        repo: PaymentRepository,
        *,
        failure_rate: float = 0.0,
        slow_seconds: float = 3,
        timeout_seconds: float = 12,
        lock_for: timedelta = timedelta(seconds=60),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        chance: Callable[[], float] = random.random,
    ) -> None:
        self._repo = repo
        self._failure_rate = failure_rate
        self._slow_seconds = slow_seconds
        self._timeout_seconds = timeout_seconds
        self._lock_for = lock_for
        self._clock = clock
        self._sleep = sleep
        self._chance = chance

    # ---------------------------------------------------------------- charge

    def charge(self, request: ChargeRequest, idempotency_key: str) -> ChargeOutcome:
        fingerprint = request_hash(request)
        existing = self._repo.claim_charge_key(
            idempotency_key, fingerprint, self._clock(), self._lock_for
        )
        if existing is not None:
            if existing.request_hash != fingerprint:
                raise APIError(
                    422,
                    "IDEMPOTENCY_KEY_REUSED",
                    "This Idempotency-Key was already used with a different request",
                )
            if existing.state != COMPLETED or existing.response_body is None:
                raise _in_progress()
            logger.info("charge replayed", extra={"paymentId": existing.payment_id})
            return ChargeOutcome(existing.response_status or 200, existing.response_body, True)

        method = request.paymentMethod
        if method is TestMethod.ERROR or self._random_failure():
            self._repo.release_charge_key(idempotency_key)
            logger.info("charge failed (simulated)", extra={"paymentMethod": method.value})
            raise APIError(500, "PROVIDER_ERROR", "Simulated provider error: nothing was charged")
        if method is TestMethod.SLOW:
            self._sleep(self._slow_seconds)

        now = self._clock()
        payment = {
            "paymentId": str(uuid.uuid4()),
            "reservationId": request.reservationId,
            "amountMinor": request.amountMinor,
            "currency": request.currency.value,
            "paymentMethod": method.value,
            "status": PaymentStatus.SUCCEEDED.value,
            "declineCode": None,
            "createdAt": to_iso(now),
            "refund": None,
        }
        if method in DECLINES:
            decline_code, error_code, message = DECLINES[method]
            payment |= {"status": PaymentStatus.DECLINED.value, "declineCode": decline_code}
            status_code, body = 402, {"error": {"code": error_code, "message": message}}
        else:
            status_code, body = 201, {"payment": payment}

        self._repo.record_charge(idempotency_key, payment, status_code, body, now)
        logger.info(
            "charge recorded",
            extra={
                "paymentId": payment["paymentId"],
                "status": payment["status"],
                "paymentMethod": method.value,
            },
        )

        if method is TestMethod.TIMEOUT:
            # Charged and stored; now hold the response back so the caller gives up first.
            self._sleep(self._timeout_seconds)
        return ChargeOutcome(status_code, body, malformed=method is TestMethod.MALFORMED)

    # ---------------------------------------------------------------- lookup

    def find_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any]:
        """What happened to a charge, for a caller that never got the response."""
        record = self._repo.get_charge_record(idempotency_key)
        if record is None:
            raise APIError(
                404, "PAYMENT_NOT_FOUND", "No charge with this Idempotency-Key: nothing charged"
            )
        if record.state != COMPLETED or record.payment_id is None:
            raise _in_progress()
        return self.get(record.payment_id)

    def get(self, payment_id: str) -> dict[str, Any]:
        payment = self._repo.get_payment(payment_id)
        if payment is None:
            raise APIError(404, "PAYMENT_NOT_FOUND", "Payment not found")
        return payment

    # ---------------------------------------------------------------- refund

    def refund(self, payment_id: str, idempotency_key: str) -> tuple[dict[str, Any], bool]:
        """Refund the full amount. Returns (payment, replayed): a retry with the same key gets
        the same refund back."""
        if self._random_failure():
            raise APIError(500, "PROVIDER_ERROR", "Simulated provider error: nothing refunded")
        refunded = self._repo.refund(payment_id, str(uuid.uuid4()), idempotency_key, self._clock())
        if refunded is not None:
            logger.info("payment refunded", extra={"paymentId": payment_id})
            return refunded, False

        payment = self.get(payment_id)  # 404 if it doesn't exist
        refund = payment["refund"]
        if refund is not None and refund["idempotencyKey"] == idempotency_key:
            return payment, True
        if refund is not None:
            raise APIError(409, "ALREADY_REFUNDED", "This payment was already refunded")
        status = payment["status"]
        raise APIError(
            409, "PAYMENT_NOT_REFUNDABLE", f"Only SUCCEEDED payments can be refunded, not {status}"
        )

    def _random_failure(self) -> bool:
        return self._failure_rate > 0 and self._chance() < self._failure_rate


def _in_progress() -> APIError:
    return APIError(
        409,
        "PAYMENT_IN_PROGRESS",
        "A request with this Idempotency-Key is still being processed: retry shortly",
    )
