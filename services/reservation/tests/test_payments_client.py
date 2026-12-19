"""PaymentClient: SigV4 signing and how each Mock Payment response is classified."""

import json

import pytest
from botocore.credentials import Credentials

from app.models import Price
from app.payments import Outcome, PaymentClient, PaymentClientError

GBP_25 = Price(amount_minor=2500, currency="GBP")
URL = "https://pay.example.test"
PAYMENT = {"paymentId": "pay-1", "status": "SUCCEEDED", "reservationId": "r-1"}


def error(code: str) -> dict:
    return {"error": {"code": code, "message": f"{code} happened", "correlationId": "c"}}


class Script:
    """A fake `send`: replays queued responses (or raises queued exceptions), records calls."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict, bytes | None]] = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        status, data = response
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return status, raw


def client(script: Script) -> tuple[PaymentClient, list[float]]:
    sleeps: list[float] = []
    credentials = Credentials("AKIDEXAMPLE", "secret", token="session-token")
    return PaymentClient(URL, "eu-west-1", credentials, send=script, sleep=sleeps.append), sleeps


def test_requests_are_sigv4_signed_for_execute_api_and_carry_the_key():
    script = Script((201, PAYMENT))
    payments, _ = client(script)

    payments.charge("r-1:1", "r-1", GBP_25, "pm_success")

    method, url, headers, body = script.calls[0]
    assert (method, url) == ("POST", f"{URL}/v1/payments")
    auth = headers["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/eu-west-1/execute-api/aws4_request" in auth
    assert "idempotency-key" in auth  # the key is part of the signature, so it can't be swapped
    assert headers["X-Amz-Security-Token"] == "session-token"  # the role's session credentials
    assert headers["Idempotency-Key"] == "r-1:1"
    assert "X-Correlation-Id" in headers
    assert json.loads(body) == {
        "reservationId": "r-1",
        "amountMinor": 2500,
        "currency": "GBP",
        "paymentMethod": "pm_success",
    }


@pytest.mark.parametrize(
    ("response", "outcome", "code"),
    [
        ((201, PAYMENT), Outcome.SUCCEEDED, None),
        ((402, error("CARD_DECLINED")), Outcome.DECLINED, "CARD_DECLINED"),
        ((402, error("INSUFFICIENT_FUNDS")), Outcome.DECLINED, "INSUFFICIENT_FUNDS"),
        ((409, error("PAYMENT_IN_PROGRESS")), Outcome.IN_PROGRESS, None),
        ((500, error("PROVIDER_ERROR")), Outcome.PROVIDER_ERROR, "PROVIDER_ERROR"),
    ],
)
def test_definite_answers_are_classified_without_a_retry(response, outcome, code):
    script = Script(response)
    payments, sleeps = client(script)

    result = payments.charge("r-1:1", "r-1", GBP_25, "pm_x")

    assert result.outcome is outcome and result.code == code
    assert len(script.calls) == 1 and sleeps == []
    if outcome is Outcome.SUCCEEDED:
        assert result.payment_id == "pay-1"


@pytest.mark.parametrize(
    "first",
    [
        TimeoutError("read timed out"),  # pm_timeout
        OSError("connection reset"),
        (200, b'{"paymentId": "pay-1", "stat'),  # pm_malformed: cut-off JSON
        (500, {"message": "Internal Server Error"}),  # gateway/Lambda failure, not our error
        (503, {"message": "Service Unavailable"}),
        (429, {"message": "Too Many Requests"}),
    ],
)
def test_unknown_outcomes_are_retried_once_with_the_same_key(first):
    script = Script(first, (201, PAYMENT))
    payments, sleeps = client(script)

    result = payments.charge("r-1:1", "r-1", GBP_25, "pm_x")

    assert result.outcome is Outcome.SUCCEEDED
    assert [call[2]["Idempotency-Key"] for call in script.calls] == ["r-1:1", "r-1:1"]
    assert len(sleeps) == 1


def test_still_unknown_after_the_retry_is_reported_as_unknown():
    payments, _ = client(Script(TimeoutError(), TimeoutError()))

    assert payments.charge("r-1:1", "r-1", GBP_25, "pm_x").outcome is Outcome.UNKNOWN


@pytest.mark.parametrize("status", [400, 403, 422])
def test_a_refused_request_is_a_bug_not_a_payment_outcome(status):
    payments, _ = client(Script((status, error("NOPE"))))

    with pytest.raises(PaymentClientError):
        payments.charge("r-1:1", "r-1", GBP_25, "pm_x")


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        ((200, PAYMENT), Outcome.SUCCEEDED),
        (
            (200, {**PAYMENT, "status": "DECLINED", "declineCode": "card_declined"}),
            Outcome.DECLINED,
        ),
        ((200, {**PAYMENT, "status": "REFUNDED"}), Outcome.NOT_FOUND),  # no money kept
        ((404, error("PAYMENT_NOT_FOUND")), Outcome.NOT_FOUND),
        ((409, error("PAYMENT_IN_PROGRESS")), Outcome.IN_PROGRESS),
        ((502, {"message": "Bad Gateway"}), Outcome.UNKNOWN),
        (TimeoutError(), Outcome.UNKNOWN),
    ],
)
def test_lookup_by_key(response, outcome):
    script = Script(response)
    payments, _ = client(script)

    assert payments.lookup("r-1:2").outcome is outcome
    assert script.calls[0][1] == f"{URL}/v1/payments?idempotencyKey=r-1%3A2"


def test_declined_lookup_keeps_the_decline_code():
    payments, _ = client(
        Script((200, {**PAYMENT, "status": "DECLINED", "declineCode": "card_declined"}))
    )

    assert payments.lookup("r-1:1").code == "CARD_DECLINED"


def test_refund_succeeds_or_was_already_done():
    script = Script((201, {**PAYMENT, "status": "REFUNDED"}))
    payments, _ = client(script)
    assert payments.refund("pay-1", "refund:r-1:1") is True
    method, url, headers, _ = script.calls[0]
    assert (method, url) == ("POST", f"{URL}/v1/payments/pay-1/refunds")
    assert headers["Idempotency-Key"] == "refund:r-1:1"

    payments, _ = client(Script((409, error("ALREADY_REFUNDED"))))
    assert payments.refund("pay-1", "refund:r-1:1") is True


def test_refund_is_retried_once_then_reported_as_failed():
    script = Script((500, error("PROVIDER_ERROR")), TimeoutError())
    payments, sleeps = client(script)

    assert payments.refund("pay-1", "refund:r-1:1") is False
    assert len(script.calls) == 2 and len(sleeps) == 1
