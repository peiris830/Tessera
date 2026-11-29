"""UnsplashClient against a scripted fake `fetch` (never the internet), and the SSM key."""

import json

import boto3
import pytest
from moto import mock_aws

from app.dependencies import SsmKey
from app.unsplash import (
    CACHE_TTL_SECONDS,
    CoverServiceUnavailableError,
    PhotoNotFoundError,
    UnsplashClient,
)


def photo(photo_id: str = "Dwu85P9SOIk", **overrides) -> dict:
    """The parts of an Unsplash photo object the client uses (shape from their API docs)."""
    data = {
        "id": photo_id,
        "color": "#26402a",
        "alt_description": "crowd in front of a lit stage",
        "description": None,
        "urls": {"raw": f"https://images.unsplash.com/photo-{photo_id}?ixid=abc"},
        "links": {
            "download_location": f"https://api.unsplash.com/photos/{photo_id}/download?ixid=abc"
        },
        "user": {
            "name": "Synthetic Photographer",
            "links": {"html": "https://unsplash.com/@synthetic"},
        },
    }
    data.update(overrides)
    return data


class StaticKey:
    def __init__(self, value: str | None = "test-key") -> None:
        self.value = value
        self.forgotten = 0

    def get(self) -> str | None:
        return self.value

    def forget(self) -> None:
        self.forgotten += 1


class FakeFetch:
    """Replies with queued (status, body) pairs and records each request."""

    def __init__(self, *replies: tuple[int, object]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        self.calls.append((url, headers))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        return status, body if isinstance(body, bytes) else json.dumps(body).encode()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def client(fetch: FakeFetch, key: StaticKey | None = None, clock: Clock | None = None):
    return UnsplashClient(
        key or StaticKey(), app_name="tessera", fetch=fetch, clock=clock or Clock()
    )


def test_search_sends_key_and_safe_landscape_query_and_maps_results():
    fetch = FakeFetch((200, {"total": 1, "total_pages": 7, "results": [photo()]}))

    page = client(fetch).search("jazz night", 2)

    url, headers = fetch.calls[0]
    assert url.startswith("https://api.unsplash.com/search/photos?")
    assert "query=jazz+night" in url and "page=2" in url and "per_page=24" in url
    assert "orientation=landscape" in url and "content_filter=high" in url
    assert headers == {"Authorization": "Client-ID test-key", "Accept-Version": "v1"}
    assert page.page == 2 and page.total_pages == 7
    (cover,) = page.items
    assert cover.photo_id == "Dwu85P9SOIk"
    assert cover.url == "https://images.unsplash.com/photo-Dwu85P9SOIk?ixid=abc"
    assert cover.alt == "crowd in front of a lit stage"
    assert cover.color == "#26402a"
    assert cover.photographer_name == "Synthetic Photographer"
    assert cover.photographer_url == (
        "https://unsplash.com/@synthetic?utm_source=tessera&utm_medium=referral"
    )


def test_search_results_are_cached_for_ten_minutes_per_normalised_query():
    clock = Clock()
    fetch = FakeFetch(
        (200, {"total_pages": 1, "results": [photo()]}),
        (200, {"total_pages": 1, "results": [photo("second")]}),
    )
    unsplash = client(fetch, clock=clock)

    unsplash.search("Jazz  Night", 1)
    unsplash.search("jazz night", 1)  # same query after normalising: cached
    assert len(fetch.calls) == 1

    clock.now += CACHE_TTL_SECONDS + 1
    assert unsplash.search("jazz night", 1).items[0].photo_id == "second"
    assert len(fetch.calls) == 2


def test_results_pointing_outside_unsplash_are_dropped():
    evil = photo("evil", urls={"raw": "https://evil.example/x.jpg"})
    fake_profile = photo("fake", user={"name": "X", "links": {"html": "http://unsplash.com/@x"}})
    fetch = FakeFetch((200, {"total_pages": 1, "results": [evil, fake_profile, photo("ok")]}))

    page = client(fetch).search("x", 1)

    assert [c.photo_id for c in page.items] == ["ok"]


def test_odd_colour_and_missing_alt_get_safe_defaults():
    fetch = FakeFetch((200, photo(color="red; background:url(x)", alt_description=None)))

    cover, _ = client(fetch).get_photo("Dwu85P9SOIk")

    assert cover.color == "#7a8699"
    assert cover.alt == ""


def test_get_photo_returns_cover_and_download_location():
    fetch = FakeFetch((200, photo()))

    cover, download = client(fetch).get_photo("Dwu85P9SOIk")

    assert fetch.calls[0][0] == "https://api.unsplash.com/photos/Dwu85P9SOIk"
    assert cover.photo_id == "Dwu85P9SOIk"
    assert download == "https://api.unsplash.com/photos/Dwu85P9SOIk/download?ixid=abc"


def test_unknown_photo_is_not_found():
    with pytest.raises(PhotoNotFoundError):
        client(FakeFetch((404, {"errors": ["Couldn't find Photo"]}))).get_photo("nope")


@pytest.mark.parametrize(
    "reply",
    [
        (403, b"Rate Limit Exceeded"),
        (500, b"oops"),
        (200, b"not json"),
        (200, {"unexpected": "shape"}),
        TimeoutError("timed out"),
        OSError("connection refused"),
    ],
)
def test_rate_limits_outages_and_garbage_mean_unavailable(reply):
    with pytest.raises(CoverServiceUnavailableError):
        client(FakeFetch(reply)).search("x", 1)


def test_missing_key_means_unavailable_without_calling_unsplash():
    fetch = FakeFetch()
    with pytest.raises(CoverServiceUnavailableError):
        client(fetch, key=StaticKey(None)).search("x", 1)
    assert fetch.calls == []


def test_rejected_key_is_forgotten_so_a_new_one_is_read():
    key = StaticKey()
    with pytest.raises(CoverServiceUnavailableError):
        client(FakeFetch((401, b"OAuth error")), key=key).search("x", 1)
    assert key.forgotten == 1


def test_download_ping_failures_never_raise():
    fetch = FakeFetch((500, b""), OSError("down"))
    unsplash = client(fetch)

    unsplash.track_download("https://api.unsplash.com/photos/a/download")
    unsplash.track_download("https://api.unsplash.com/photos/a/download")

    assert len(fetch.calls) == 2


# ---------- SsmKey ----------


@pytest.fixture
def ssm():
    with mock_aws():
        yield boto3.client("ssm", region_name="eu-west-1")


def test_key_is_read_decrypted_once_and_kept(ssm):
    ssm.put_parameter(Name="/tessera/test/unsplash/access-key", Value="secret", Type="SecureString")
    key = SsmKey(ssm, "/tessera/test/unsplash/access-key")

    assert key.get() == "secret"
    ssm.delete_parameter(Name="/tessera/test/unsplash/access-key")
    assert key.get() == "secret"  # cached: no SSM call per request


def test_missing_key_is_retried_so_creating_it_later_works(ssm):
    key = SsmKey(ssm, "/tessera/test/unsplash/access-key")
    assert key.get() is None

    ssm.put_parameter(Name="/tessera/test/unsplash/access-key", Value="late", Type="SecureString")
    assert key.get() == "late"
