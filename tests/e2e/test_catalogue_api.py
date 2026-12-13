"""Smoke tests for the deployed Catalogue API, with real Cognito tokens.

Covers the path unit tests can't: API Gateway's JWT authorizer, the real token claims reaching
the Lambda, IAM permissions on the real table, and ownership/visibility rules end to end.
Events created here are deleted from DynamoDB afterwards (dev only).
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

import httpx
import pytest
from synthetic_users import ATTENDEE, ORGANISER, OTHER_ORGANISER, PlatformConfig, sign_in


@pytest.fixture(scope="module")
def api_url(ssm: Any, config: PlatformConfig) -> str:
    try:
        return ssm.get_parameter(Name=f"/tessera/{config.env}/catalogue/api-url")["Parameter"][
            "Value"
        ]
    except ssm.exceptions.ParameterNotFound:
        pytest.skip(f"Catalogue not deployed (no /tessera/{config.env}/catalogue/api-url)")


@pytest.fixture(scope="module")
def http(api_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=api_url, timeout=15) as client:
        yield client


@pytest.fixture(scope="module")
def token(cognito: Any, config: PlatformConfig, password: str):
    @cache
    def access_token(email: str) -> str:
        return sign_in(cognito, config, email, password)["AccessToken"]

    return access_token


@pytest.fixture(scope="module")
def as_user(token):
    def headers(email: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token(email)}"}

    return headers


@pytest.fixture(scope="module")
def created_events(aws: Any, config: PlatformConfig) -> Iterator[list[str]]:
    """Collects IDs of events the tests create, then deletes them from the table."""
    ids: list[str] = []
    yield ids
    table = aws.resource("dynamodb").Table(f"tessera-{config.env}-catalogue-events")
    for event_id in ids:
        table.delete_item(Key={"eventId": event_id})


def new_event_body() -> dict[str, Any]:
    starts = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)
    return {
        "title": "[e2e] Smoke test concert",
        "description": "Created by tests/e2e; deleted afterwards.",
        "venue": {"name": "Test Hall", "city": "Testville"},
        "startsAt": starts.isoformat(),
        "capacity": 100,
        "price": {"amountMinor": 4500, "currency": "JPY"},  # ¥4,500: yen have no minor unit
    }


# ---------------------------------------------------------------- edge and identity


def test_health_is_public(http: httpx.Client):
    response = http.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "catalogue"}
    assert response.headers["x-correlation-id"]


def test_browsing_is_public(http: httpx.Client):
    response = http.get("/v1/events")
    assert response.status_code == 200
    assert "items" in response.json()


def test_missing_token_on_protected_route_is_rejected_by_api_gateway(http: httpx.Client):
    response = http.get("/v1/organisers/me/events")
    assert response.status_code == 401
    # API Gateway's own body, not ours: HTTP APIs can't customise authorizer responses.
    assert response.json() == {"message": "Unauthorized"}


def test_forged_token_is_rejected(http: httpx.Client):
    response = http.get("/v1/organisers/me/events", headers={"Authorization": "Bearer not.a.jwt"})
    assert response.status_code == 401


# ---------------------------------------------------------------- CORS (browser rules)

DEV_ORIGIN = "http://localhost:5173"


def preflight(http: httpx.Client, origin: str, method: str, path: str) -> httpx.Response:
    """What a browser sends before a cross-origin request with an Authorization header."""
    return http.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization,content-type,x-correlation-id",
        },
    )


def test_preflight_from_dev_origin_is_allowed_even_on_protected_routes(http: httpx.Client):
    response = preflight(http, DEV_ORIGIN, "POST", "/v1/events")
    assert response.status_code in (200, 204)
    assert response.headers["access-control-allow-origin"] == DEV_ORIGIN
    assert "authorization" in response.headers["access-control-allow-headers"].lower()


def test_preflight_from_unknown_origin_gets_no_permission(http: httpx.Client):
    response = preflight(http, "https://evil.example", "POST", "/v1/events")
    assert "access-control-allow-origin" not in response.headers


def test_cross_origin_response_exposes_correlation_id(http: httpx.Client):
    response = http.get("/v1/events", headers={"Origin": DEV_ORIGIN})
    assert response.headers["access-control-allow-origin"] == DEV_ORIGIN
    assert "x-correlation-id" in response.headers["access-control-expose-headers"].lower()


def test_correlation_id_is_propagated(http: httpx.Client, as_user):
    response = http.get(
        "/v1/events",
        headers={**as_user(ATTENDEE), "X-Correlation-Id": "e2e-check-123"},
    )
    assert response.status_code == 200
    assert response.headers["x-correlation-id"] == "e2e-check-123"


# ---------------------------------------------------------------- roles and ownership


def test_attendee_cannot_create_events(http: httpx.Client, as_user):
    response = http.post("/v1/events", json=new_event_body(), headers=as_user(ATTENDEE))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_event_lifecycle_and_visibility(http: httpx.Client, as_user, created_events: list[str]):
    owner = as_user(ORGANISER)
    other = as_user(OTHER_ORGANISER)
    attendee = as_user(ATTENDEE)

    # Organiser creates a DRAFT (writes to the real table through the Lambda's IAM role).
    created = http.post("/v1/events", json=new_event_body(), headers=owner)
    assert created.status_code == 201, created.text
    event = created.json()
    created_events.append(event["eventId"])
    assert event["status"] == "DRAFT"
    assert event["price"] == {"amountMinor": 4500, "currency": "JPY"}
    assert created.headers["location"] == f"/v1/events/{event['eventId']}"
    path = f"/v1/events/{event['eventId']}"

    # Drafts never appear on the public route (not even for the owner, or anonymously);
    # the owner reads them via the authenticated /organisers/me route.
    mine = f"/v1/organisers/me/events/{event['eventId']}"
    assert http.get(mine, headers=owner).json()["status"] == "DRAFT"
    assert http.get(mine, headers=other).status_code == 404
    for headers in (owner, attendee, {}):
        assert http.get(path, headers=headers).status_code == 404
    assert http.patch(path, json={"title": "Hijacked"}, headers=other).status_code == 404

    # Publish; now everyone can see it, but only the owner can change it.
    published = http.post(f"{path}/publish", headers=owner)
    assert published.status_code == 200, published.text
    assert published.json()["status"] == "PUBLISHED"
    assert http.get(path, headers=attendee).json()["status"] == "PUBLISHED"

    hijack = http.patch(path, json={"title": "Hijacked"}, headers=other)
    assert hijack.status_code == 403
    assert hijack.json()["error"]["code"] == "NOT_EVENT_OWNER"

    # Reservation copies the price on the first booking, so it can't change any more.
    repriced = http.patch(
        path, json={"price": {"amountMinor": 100, "currency": "JPY"}}, headers=owner
    )
    assert repriced.status_code == 409
    assert repriced.json()["error"]["code"] == "PRICE_LOCKED"

    # It shows up when an attendee browses (follow pages until found).
    assert _browse_contains(http, attendee, event["eventId"])

    # The owner's own list includes it (by-organiser index); the other organiser's doesn't.
    mine = http.get("/v1/organisers/me/events", headers=owner).json()["items"]
    theirs = http.get("/v1/organisers/me/events", headers=other).json()["items"]
    assert event["eventId"] in {e["eventId"] for e in mine}
    assert event["eventId"] not in {e["eventId"] for e in theirs}


def _browse_contains(http: httpx.Client, headers: dict[str, str], event_id: str) -> bool:
    params: dict[str, Any] = {"limit": 100}
    for _ in range(10):
        page = http.get("/v1/events", params=params, headers=headers)
        assert page.status_code == 200, page.text
        body = page.json()
        if event_id in {e["eventId"] for e in body["items"]}:
            return True
        if not body.get("nextToken"):
            return False
        params["nextToken"] = body["nextToken"]
    return False


def test_browse_window_with_to(http: httpx.Client):
    past = http.get("/v1/events", params={"to": "2000-01-01T00:00:00Z"})
    assert past.status_code == 200
    assert past.json() == {"items": [], "nextToken": None}

    week_end = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    week = http.get("/v1/events", params={"to": week_end, "limit": 100}).json()["items"]
    assert all(e["startsAt"] <= week_end.replace("+00:00", "Z") for e in week)

    backwards = {"from": "2030-02-01T00:00:00Z", "to": "2030-01-01T00:00:00Z"}
    assert http.get("/v1/events", params=backwards).status_code == 422


# ---------------------------------------------------------------- cover photos (Unsplash)
# Each run spends ~3 of the 50 hourly Unsplash calls (search, lookup, download ping).


def test_cover_photo_search_is_for_organisers_only(http: httpx.Client, as_user):
    response = http.get("/v1/cover-photos", params={"query": "concert"}, headers=as_user(ATTENDEE))
    assert response.status_code == 403
    assert http.get("/v1/cover-photos", params={"query": "concert"}).status_code == 401


def test_cover_photo_search_and_cover_on_an_event(
    http: httpx.Client, as_user, created_events: list[str]
):
    owner = as_user(ORGANISER)
    search = http.get("/v1/cover-photos", params={"query": "concert stage"}, headers=owner)
    if search.status_code == 503:
        pytest.skip("Unsplash unavailable (key not in SSM yet, or hourly limit used up)")
    assert search.status_code == 200, search.text
    photo = search.json()["items"][0]
    assert photo["url"].startswith("https://images.unsplash.com/")
    assert photo["photographerUrl"].startswith("https://unsplash.com/")

    created = http.post(
        "/v1/events", json={**new_event_body(), "coverPhotoId": photo["photoId"]}, headers=owner
    )
    assert created.status_code == 201, created.text
    event = created.json()
    created_events.append(event["eventId"])
    assert event["cover"]["photoId"] == photo["photoId"]

    removed = http.patch(
        f"/v1/events/{event['eventId']}", json={"coverPhotoId": None}, headers=owner
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["cover"] is None
