"""Invoke the Lambda entry point the way API Gateway (HTTP API, payload format 2.0) does."""

import json

import pytest

from app.dependencies import get_hold_service
from app.main import app as lambda_app
from app.main import handler


def http_api_event(
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    claims: dict | None = None,
    body: dict | None = None,
) -> dict:
    event = {
        "version": "2.0",
        "routeKey": f"{method} {path}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"host": "abc123.execute-api.eu-west-1.amazonaws.com", **(headers or {})},
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "abc123",
            "domainName": "abc123.execute-api.eu-west-1.amazonaws.com",
            "http": {
                "method": method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": "203.0.113.10",
                "userAgent": "pytest",
            },
            "requestId": "req-1",
            "routeKey": f"{method} {path}",
            "stage": "$default",
            "time": "10/Dec/2026:10:00:00 +0000",
            "timeEpoch": 1796896800000,
        },
        "isBase64Encoded": False,
    }
    if claims is not None:
        # What API Gateway's JWT authorizer adds after verifying the token.
        event["requestContext"]["authorizer"] = {"jwt": {"claims": claims, "scopes": None}}
    if body is not None:
        event["body"] = json.dumps(body)
        event["headers"]["content-type"] = "application/json"
    return event


@pytest.fixture
def lambda_holds(holds):
    """Point the real module-level app (the one `handler` serves) at the moto-backed service."""
    lambda_app.dependency_overrides[get_hold_service] = lambda: holds
    yield holds
    lambda_app.dependency_overrides.clear()


def test_attendee_claims_reserve_as_that_user(lambda_holds, catalogue, repo):
    event_id = catalogue.add()
    claims = {"sub": "att-0042", "cognito:groups": "[attendee]"}  # flattened, as HTTP API sends

    result = handler(
        http_api_event("POST", "/v1/reservations", claims=claims, body={"eventId": event_id}), None
    )

    assert result["statusCode"] == 201
    stored = repo.get(json.loads(result["body"])["reservationId"])
    assert stored.user_id == "att-0042"


def test_organiser_claims_are_forbidden(lambda_holds):
    claims = {"sub": "org-0001", "cognito:groups": "[organiser]"}
    event = http_api_event("POST", "/v1/reservations", claims=claims, body={"eventId": "e"})

    assert handler(event, None)["statusCode"] == 403


def test_no_claims_is_unauthenticated(lambda_holds):
    assert handler(http_api_event("GET", "/v1/reservations"), None)["statusCode"] == 401


def test_health_and_correlation_id():
    event = http_api_event("GET", "/v1/health", {"x-correlation-id": "lambda-test-1"})

    result = handler(event, None)

    assert result["statusCode"] == 200
    assert json.loads(result["body"]) == {"status": "ok", "service": "reservation"}
    assert result["headers"]["x-correlation-id"] == "lambda-test-1"


def test_cors_preflight_is_answered_without_claims():
    headers = {"origin": "http://localhost:5173", "access-control-request-method": "POST"}

    assert (
        handler(http_api_event("OPTIONS", "/v1/reservations", headers), None)["statusCode"] == 204
    )
