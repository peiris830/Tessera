"""End-to-end tests for the deployed Mock Payment API.

Every request is signed with AWS Signature Version 4 using your own credentials (tessera-dev
is a power user, so it may call execute-api), the same way Reservation will sign with its
role in step 6c. Unsigned requests must be refused by API Gateway before the Lambda runs.

The payments created here are test data with made-up reservation IDs; the table's TTL deletes
them after 30 days.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import boto3
import httpx
import pytest
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from synthetic_users import PlatformConfig

SIGNED_HEADERS = ("content-type", "idempotency-key", "x-correlation-id")


class SigV4(httpx.Auth):
    """Adds an AWS SigV4 signature (service execute-api) to each httpx request."""

    requires_request_body = True  # the body is part of what gets signed

    def __init__(self, session: boto3.Session) -> None:
        self._session = session

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        headers = {k: v for k, v in request.headers.items() if k.lower() in SIGNED_HEADERS}
        signed = AWSRequest(
            method=request.method, url=str(request.url), data=request.content, headers=headers
        )
        credentials = self._session.get_credentials().get_frozen_credentials()
        SigV4Auth(credentials, "execute-api", self._session.region_name).add_auth(signed)
        request.headers.update(dict(signed.headers))
        yield request


@pytest.fixture(scope="module")
def base_url(ssm: Any, config: PlatformConfig) -> str:
    name = f"/tessera/{config.env}/mock-payment/api-url"
    try:
        return ssm.get_parameter(Name=name)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        pytest.skip(f"mock-payment not deployed (no {name})")


@pytest.fixture(scope="module")
def payments(aws: boto3.Session, base_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=base_url, auth=SigV4(aws), timeout=20) as client:
        yield client


def body(method: str = "pm_success", **overrides: Any) -> dict[str, Any]:
    return {
        "reservationId": f"e2e-{uuid.uuid4()}",
        "amountMinor": 2500,
        "currency": "GBP",
        "paymentMethod": method,
        **overrides,
    }


def new_key() -> str:
    return f"e2e-{uuid.uuid4()}"


def charge(client: httpx.Client, payload: dict[str, Any], key: str, **kwargs: Any):
    return client.post("/v1/payments", json=payload, headers={"Idempotency-Key": key}, **kwargs)


def test_unsigned_requests_are_refused_before_the_lambda(base_url):
    for method, path in (("GET", "/v1/health"), ("POST", "/v1/payments")):
        response = httpx.request(method, f"{base_url}{path}", json={}, timeout=10)

        assert response.status_code == 403, (method, path)
        assert "correlationId" not in response.text  # API Gateway's answer, not the app's


def test_signed_health_check(payments):
    response = payments.get("/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "mock-payment"}


def test_charge_retry_lookup_and_refund(payments):
    key, payload = new_key(), body()

    first = charge(payments, payload, key)
    retry = charge(payments, payload, key)
    found = payments.get("/v1/payments", params={"idempotencyKey": key})

    assert first.status_code == 201, first.text
    payment = first.json()
    assert (retry.status_code, retry.json()) == (201, payment)
    assert retry.headers["idempotent-replayed"] == "true"
    assert found.json() == payment

    refund_key = new_key()
    refund_path = f"/v1/payments/{payment['paymentId']}/refunds"
    refunded = payments.post(refund_path, headers={"Idempotency-Key": refund_key})
    refund_retry = payments.post(refund_path, headers={"Idempotency-Key": refund_key})

    assert refunded.status_code == 201, refunded.text
    assert refunded.json()["status"] == "REFUNDED"
    assert refund_retry.json()["refund"] == refunded.json()["refund"]


def test_key_reused_with_a_different_body_is_refused(payments):
    key = new_key()
    charge(payments, body(), key)

    response = charge(payments, body(amountMinor=1), key)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_charges_up_to_the_highest_price_catalogue_allows(payments):
    # A Colombo summit costs LKR 180,000 = 18,000,000 cents; the limit is Catalogue's 100,000,000.
    accepted = charge(payments, body(amountMinor=100_000_000, currency="LKR"), new_key())
    refused = charge(payments, body(amountMinor=100_000_001, currency="LKR"), new_key())

    assert accepted.status_code == 201, accepted.text
    assert refused.status_code == 422


def test_declined(payments):
    response = charge(payments, body("pm_declined"), new_key())

    assert response.status_code == 402
    assert response.json()["error"]["code"] == "CARD_DECLINED"


def test_provider_error_charges_nothing(payments):
    key = new_key()

    response = charge(payments, body("pm_error"), key)

    assert response.status_code == 500
    assert payments.get("/v1/payments", params={"idempotencyKey": key}).status_code == 404


def test_timeout_leaves_a_charge_the_caller_can_find(payments):
    """The caller gives up after 3 s; the provider charged anyway. The lookup tells the truth."""
    key = new_key()

    with pytest.raises(httpx.ReadTimeout):
        charge(payments, body("pm_timeout"), key, timeout=3)

    found = payments.get("/v1/payments", params={"idempotencyKey": key})
    assert found.status_code == 200
    assert found.json()["status"] == "SUCCEEDED"


def test_malformed_response_but_the_charge_happened(payments):
    key, payload = new_key(), body("pm_malformed")

    response = charge(payments, payload, key)

    assert response.status_code == 200
    with pytest.raises(ValueError):
        response.json()
    retry = charge(payments, payload, key)
    assert (retry.status_code, retry.json()["status"]) == (201, "SUCCEEDED")
