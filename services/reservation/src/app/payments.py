"""Mock Payment client: charge, look up and refund, with SigV4-signed requests (ADR 0004).

Mock Payment's routes use API Gateway's IAM authorizer, so every request is signed with this
Lambda's role credentials (botocore's SigV4Auth, the same signer the AWS SDKs use). The role
may only invoke `/v1/payments*` on that one API (template.yaml).

The important question for each response is "was the attendee charged?":
  SUCCEEDED       yes (payment ID known)
  DECLINED        no: the card was refused (402, or a stored DECLINED payment)
  PROVIDER_ERROR  no: Mock Payment said so explicitly (500 PROVIDER_ERROR, key released)
  NOT_FOUND       no: a lookup found no charge with that key
  IN_PROGRESS     not decided yet (409 PAYMENT_IN_PROGRESS)
  UNKNOWN         can't tell: timeout, connection error, broken JSON, gateway 5xx
A charge that ends UNKNOWN is sent once more with the same Idempotency-Key: Mock Payment
either replays the stored result or says it's still running, so a retry can't charge twice.

Uses the standard library (urllib), like the Catalogue client, so the bundle stays small.
"""

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from app.correlation import HEADER, get_correlation_id
from app.models import Price

logger = logging.getLogger("reservation")

TIMEOUT_SECONDS = 5  # pm_slow (3 s) fits; pm_timeout (12 s) doesn't, on purpose
RETRY_WAIT_SECONDS = (0.3, 0.7)


class Outcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    DECLINED = "DECLINED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    NOT_FOUND = "NOT_FOUND"
    IN_PROGRESS = "IN_PROGRESS"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class PaymentResult:
    outcome: Outcome
    payment_id: str | None = None
    code: str | None = None  # Mock Payment's error code, e.g. CARD_DECLINED
    message: str | None = None


class PaymentClientError(Exception):
    """A response that means our request is wrong (403 not allowed, 422 invalid): a bug or a
    misconfiguration, not a payment outcome."""


# send(method, url, headers, body) -> (status, body). Swappable so tests never use the network.
Send = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


def urllib_send(method: str, url: str, headers: dict[str, str], body: bytes | None):
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except HTTPError as exc:  # 4xx/5xx still carry a status and body
        return exc.code, exc.read()


class PaymentClient:
    def __init__(
        self,
        base_url: str,
        region: str,
        credentials: Any,  # botocore credentials (refreshable in Lambda)
        send: Send = urllib_send,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._region = region
        self._credentials = credentials
        self._send = send
        self._sleep = sleep

    # ---------------------------------------------------------------- operations

    def charge(
        self, idempotency_key: str, reservation_id: str, price: Price, payment_method: str
    ) -> PaymentResult:
        body = {
            "reservationId": reservation_id,
            "amountMinor": price.amount_minor,
            "currency": price.currency,
            "paymentMethod": payment_method,
        }
        result = self._charge_once(idempotency_key, body)
        if result.outcome is Outcome.UNKNOWN:
            self._sleep(random.uniform(*RETRY_WAIT_SECONDS))
            result = self._charge_once(idempotency_key, body)  # same key: never charges twice
        logger.info(
            "payment charge",
            extra={"outcome": result.outcome.value, "idempotencyKey": idempotency_key},
        )
        return result

    def lookup(self, idempotency_key: str) -> PaymentResult:
        """What happened to the charge made with this key (for recovering a lost response)."""
        query = urlencode({"idempotencyKey": idempotency_key})
        status, data = self._request("GET", f"/v1/payments?{query}", {})
        if status == 200 and isinstance(data, dict):
            return _from_payment(data)
        if status == 404:
            return PaymentResult(Outcome.NOT_FOUND)
        if status == 409:
            return PaymentResult(Outcome.IN_PROGRESS)
        self._raise_for_client_error(status, data)
        return PaymentResult(Outcome.UNKNOWN)

    def refund(self, payment_id: str, idempotency_key: str) -> bool:
        """Refund in full. True once refunded (now or earlier); False if it couldn't be done
        now (logged as an error: it needs a person or a later retry with the same key)."""
        path = f"/v1/payments/{quote(payment_id, safe='')}/refunds"
        for attempt in (1, 2):
            status, data = self._request("POST", path, {"Idempotency-Key": idempotency_key})
            if status == 201 or (status == 409 and _code(data) == "ALREADY_REFUNDED"):
                logger.info("payment refunded", extra={"paymentId": payment_id})
                return True
            if attempt == 1:
                self._sleep(random.uniform(*RETRY_WAIT_SECONDS))
        logger.error(
            "refund failed",
            extra={"paymentId": payment_id, "upstreamStatus": status, "code": _code(data)},
        )
        return False

    # ---------------------------------------------------------------- internals

    def _charge_once(self, idempotency_key: str, body: dict[str, Any]) -> PaymentResult:
        status, data = self._request(
            "POST", "/v1/payments", {"Idempotency-Key": idempotency_key}, body
        )
        if status in (200, 201) and isinstance(data, dict):
            return _from_payment(data)
        code, message = _code(data), _message(data)
        if status == 402:
            return PaymentResult(Outcome.DECLINED, code=code or "PAYMENT_DECLINED", message=message)
        if status == 409 and code == "PAYMENT_IN_PROGRESS":
            return PaymentResult(Outcome.IN_PROGRESS)
        if status == 500 and code == "PROVIDER_ERROR":
            return PaymentResult(Outcome.PROVIDER_ERROR, code=code, message=message)
        self._raise_for_client_error(status, data)
        return PaymentResult(Outcome.UNKNOWN)

    def _request(
        self, method: str, path: str, headers: dict[str, str], body: dict[str, Any] | None = None
    ) -> tuple[int | None, Any]:
        """(status, parsed JSON). Status None: no response at all. Data None: not JSON."""
        payload = json.dumps(body).encode() if body is not None else None
        headers = {
            **headers,
            "Accept": "application/json",
            HEADER: get_correlation_id(),
            **({"Content-Type": "application/json"} if payload is not None else {}),
        }
        url = self._base_url + path
        signed = self._sign(method, url, headers, payload)
        try:
            status, raw = self._send(method, url, signed, payload)
        except (TimeoutError, OSError) as exc:  # URLError is an OSError
            logger.warning("Mock Payment unreachable", extra={"errorType": type(exc).__name__})
            return None, None
        try:
            return status, json.loads(raw)
        except ValueError:
            logger.warning("Mock Payment response not JSON", extra={"upstreamStatus": status})
            return status, None

    def _sign(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> dict[str, str]:
        request = AWSRequest(method=method, url=url, data=body, headers=headers)
        SigV4Auth(self._credentials.get_frozen_credentials(), "execute-api", self._region).add_auth(
            request
        )
        return dict(request.headers.items())

    @staticmethod
    def _raise_for_client_error(status: int | None, data: Any) -> None:
        if status in (400, 403, 422):
            logger.error(
                "Mock Payment refused the request",
                extra={"upstreamStatus": status, "code": _code(data)},
            )
            raise PaymentClientError(f"status {status}: {_code(data)}")


def _from_payment(data: dict[str, Any]) -> PaymentResult:
    status, payment_id = data.get("status"), data.get("paymentId")
    if status == "SUCCEEDED" and isinstance(payment_id, str):
        return PaymentResult(Outcome.SUCCEEDED, payment_id=payment_id)
    if status == "REFUNDED":  # charged, then given back: no money kept
        return PaymentResult(Outcome.NOT_FOUND, payment_id=payment_id, code="PAYMENT_REFUNDED")
    if status == "DECLINED":
        return PaymentResult(
            Outcome.DECLINED,
            payment_id=payment_id,
            code=str(data.get("declineCode") or "PAYMENT_DECLINED").upper(),
            message="The payment was declined",
        )
    return PaymentResult(Outcome.UNKNOWN)


def _code(data: Any) -> str | None:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        code = data["error"].get("code")
        return code if isinstance(code, str) else None
    return None


def _message(data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        message = data["error"].get("message")
        if isinstance(message, str):
            return message
    return "The payment was declined"
