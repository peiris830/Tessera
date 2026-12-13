"""Invoke the Lambda entry point the way API Gateway (HTTP API, payload format 2.0) does,
after its IAM authorizer has accepted a signed request."""

import json

import pytest

from app.dependencies import get_payment_service
from app.main import app as lambda_app
from app.main import handler


def http_api_event(method: str, path: str, headers=None, body=None) -> dict:
    event = {
        "version": "2.0",
        "routeKey": "ANY /v1/{proxy+}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"host": "abc123.execute-api.eu-west-1.amazonaws.com", **(headers or {})},
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "abc123",
            # What the IAM authorizer adds: who signed the request (synthetic values).
            "authorizer": {
                "iam": {
                    "accountId": "123456789012",
                    "userArn": "arn:aws:sts::123456789012:assumed-role/tessera-test/fn",
                }
            },
            "domainName": "abc123.execute-api.eu-west-1.amazonaws.com",
            "http": {
                "method": method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": "203.0.113.10",
                "userAgent": "pytest",
            },
            "requestId": "req-1",
            "routeKey": "ANY /v1/{proxy+}",
            "stage": "$default",
            "time": "13/Dec/2026:10:00:00 +0000",
            "timeEpoch": 1797156000000,
        },
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = json.dumps(body)
        event["headers"]["content-type"] = "application/json"
    return event


@pytest.fixture
def lambda_service(service):
    """Point the real module-level app (the one `handler` serves) at the moto-backed service."""
    lambda_app.dependency_overrides[get_payment_service] = lambda: service
    yield service
    lambda_app.dependency_overrides.clear()


def test_charge_through_the_lambda_handler(lambda_service):
    body = {
        "reservationId": "res-1",
        "amountMinor": 1500,
        "currency": "EUR",
        "paymentMethod": "pm_success",
    }
    event = http_api_event("POST", "/v1/payments", {"idempotency-key": "key-1"}, body)

    result = handler(event, None)

    assert result["statusCode"] == 201
    assert json.loads(result["body"])["status"] == "SUCCEEDED"


def test_health_and_correlation_id():
    result = handler(http_api_event("GET", "/v1/health", {"x-correlation-id": "lambda-1"}), None)

    assert result["statusCode"] == 200
    assert json.loads(result["body"]) == {"status": "ok", "service": "mock-payment"}
    assert result["headers"]["x-correlation-id"] == "lambda-1"
