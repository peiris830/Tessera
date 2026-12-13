"""Cover photos through the API: the organiser-only search proxy and covers on events."""

from datetime import UTC, datetime, timedelta

from app.models import EventStatus
from tests.conftest import ATTENDEE, ORGANISER, make_event


def create_body(**extra) -> dict:
    starts = (datetime.now(UTC) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "title": "Synthetic Covers Night",
        "venue": {"name": "Test Hall", "city": "Testville"},
        "startsAt": starts,
        "capacity": 50,
        "price": {"amountMinor": 0, "currency": "EUR"},
        **extra,
    }


# ---------- search ----------


def test_organisers_can_search_cover_photos(client, act_as, unsplash):
    act_as(ORGANISER)

    response = client.get("/v1/cover-photos", params={"query": "  jazz night ", "page": 2})

    assert response.status_code == 200
    body = response.json()
    assert body["page"] == 2 and body["totalPages"] == 1
    assert body["items"][0]["photoId"] == "photo-aaa"
    assert set(body["items"][0]) == {
        "photoId", "url", "alt", "color", "photographerName", "photographerUrl"
    }  # fmt: skip
    assert unsplash.searches == [("jazz night", 2)]  # trimmed


def test_only_organisers_can_search(client, act_as, unsplash):
    act_as(ATTENDEE)
    assert client.get("/v1/cover-photos", params={"query": "x"}).status_code == 403
    act_as(None)
    assert client.get("/v1/cover-photos", params={"query": "x"}).status_code == 401
    assert unsplash.searches == []


def test_search_needs_a_query(client, act_as):
    act_as(ORGANISER)
    assert client.get("/v1/cover-photos").status_code == 422
    assert client.get("/v1/cover-photos", params={"query": "   "}).status_code == 422
    assert client.get("/v1/cover-photos", params={"query": "x" * 101}).status_code == 422
    assert client.get("/v1/cover-photos", params={"query": "x", "page": 51}).status_code == 422


def test_search_reports_unsplash_outage_as_503(client, act_as, unsplash):
    act_as(ORGANISER)
    unsplash.available = False

    response = client.get("/v1/cover-photos", params={"query": "x"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "COVER_SERVICE_UNAVAILABLE"


# ---------- covers on events ----------


def test_create_with_a_cover_stores_unsplash_data_and_pings_download(client, act_as, unsplash):
    act_as(ORGANISER)

    response = client.post("/v1/events", json=create_body(coverPhotoId="photo-aaa"))

    assert response.status_code == 201
    cover = response.json()["cover"]
    assert cover["photoId"] == "photo-aaa"
    assert cover["url"].startswith("https://images.unsplash.com/")
    assert unsplash.downloads == ["https://api.unsplash.com/photos/photo-aaa/download"]
    # Stored, not just echoed: the owner's read returns it too.
    event_id = response.json()["eventId"]
    assert client.get(f"/v1/organisers/me/events/{event_id}").json()["cover"] == cover


def test_create_without_a_cover_never_calls_unsplash(client, act_as, unsplash):
    act_as(ORGANISER)

    response = client.post("/v1/events", json=create_body())

    assert response.status_code == 201
    assert response.json()["cover"] is None
    assert unsplash.lookups == [] and unsplash.downloads == []


def test_cover_details_cannot_be_supplied_by_the_client(client, act_as):
    act_as(ORGANISER)
    fake = {"photoId": "x", "url": "https://evil.example/x.jpg"}

    response = client.post("/v1/events", json=create_body(cover=fake))

    assert response.status_code == 422  # unknown field: only coverPhotoId is accepted


def test_unknown_photo_is_a_validation_error_on_the_field(client, act_as, unsplash):
    act_as(ORGANISER)

    response = client.post("/v1/events", json=create_body(coverPhotoId="no-such-photo"))

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith("body.coverPhotoId:")
    assert unsplash.downloads == []


def test_photo_ids_that_could_change_the_url_are_rejected(client, act_as, unsplash):
    act_as(ORGANISER)

    for bad in ("../me", "a/b", "a?b=c", ""):
        response = client.post("/v1/events", json=create_body(coverPhotoId=bad))
        assert response.status_code == 422, bad
    assert unsplash.lookups == []


def test_unsplash_outage_while_saving_is_503_and_nothing_is_saved(client, act_as, repo, unsplash):
    event = make_event(status=EventStatus.DRAFT)
    repo.create(event)
    act_as(ORGANISER)
    unsplash.available = False

    response = client.patch(f"/v1/events/{event.event_id}", json={"coverPhotoId": "photo-aaa"})

    assert response.status_code == 503
    assert repo.get(event.event_id).cover is None


def test_patch_sets_changes_and_removes_the_cover(client, act_as, repo, unsplash):
    event = make_event()  # published: covers can still change
    repo.create(event)
    act_as(ORGANISER)
    url = f"/v1/events/{event.event_id}"

    assert client.patch(url, json={"coverPhotoId": "photo-aaa"}).json()["cover"]["photoId"] == (
        "photo-aaa"
    )
    assert client.patch(url, json={"coverPhotoId": "photo-bbb"}).json()["cover"]["photoId"] == (
        "photo-bbb"
    )
    removed = client.patch(url, json={"coverPhotoId": None})

    assert removed.status_code == 200
    assert removed.json()["cover"] is None
    assert repo.get(event.event_id).cover is None
    assert len(unsplash.downloads) == 2  # one ping per photo actually used


def test_resending_the_same_cover_makes_no_unsplash_call(client, act_as, repo, unsplash):
    event = make_event(status=EventStatus.DRAFT)
    repo.create(event)
    act_as(ORGANISER)
    url = f"/v1/events/{event.event_id}"
    client.patch(url, json={"coverPhotoId": "photo-aaa"})

    response = client.patch(url, json={"coverPhotoId": "photo-aaa", "title": "Renamed"})

    assert response.status_code == 200
    assert response.json()["title"] == "Renamed"
    assert unsplash.lookups == ["photo-aaa"]  # only the first time


def test_refused_updates_spend_no_unsplash_calls(client, act_as, repo, unsplash):
    cancelled = make_event(status=EventStatus.CANCELLED)
    repo.create(cancelled)
    act_as(ORGANISER)

    response = client.patch(f"/v1/events/{cancelled.event_id}", json={"coverPhotoId": "photo-aaa"})

    assert response.status_code == 409
    assert unsplash.lookups == []


def test_null_is_still_refused_for_other_fields(client, act_as, repo):
    event = make_event(status=EventStatus.DRAFT)
    repo.create(event)
    act_as(ORGANISER)

    response = client.patch(f"/v1/events/{event.event_id}", json={"title": None})

    assert response.status_code == 422


def test_public_reads_include_the_cover(client, act_as, repo):
    event = make_event()
    repo.create(event)
    act_as(ORGANISER)
    client.patch(f"/v1/events/{event.event_id}", json={"coverPhotoId": "photo-aaa"})
    act_as(None)

    listed = client.get("/v1/events").json()["items"][0]
    single = client.get(f"/v1/events/{event.event_id}").json()

    assert listed["cover"]["photoId"] == single["cover"]["photoId"] == "photo-aaa"
