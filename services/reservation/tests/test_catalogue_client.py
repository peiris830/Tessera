"""CatalogueClient: what each Catalogue answer turns into. No network: `fetch` is faked."""

import json
from urllib.error import URLError

import pytest

from app.catalogue import RETRY_WAIT_SECONDS, CatalogueClient, CatalogueUnavailableError
from app.correlation import HEADER, set_correlation_id
from app.models import Price

EVENT = {
    "eventId": "evt-1",
    "title": "Synthetic Jazz Night",
    "status": "PUBLISHED",
    "capacity": 120,
    "startsAt": "2026-12-20T19:00:00Z",
    "price": {"amountMinor": 4500, "currency": "JPY"},
}


class FakeFetch:
    def __init__(self, status: int = 200, body: object = EVENT, error: Exception | None = None):
        self.status, self.body, self.error = status, body, error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        raw = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        return self.status, raw


class FetchSequence:
    """Answers with each fake in turn: first call -> first fake, and so on."""

    def __init__(self, *fakes: FakeFetch):
        self.fakes = list(fakes)
        self.calls = 0

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        fake = self.fakes[self.calls]
        self.calls += 1
        return fake(url, headers)


def client(fetch, sleeps: list[float] | None = None) -> CatalogueClient:
    """A client that records its retry waits instead of sleeping."""
    record = sleeps if sleeps is not None else []
    return CatalogueClient("https://cat.example", fetch, sleep=record.append)


def test_reads_the_bookable_facts():
    fetch = FakeFetch()

    event = CatalogueClient("https://cat.example/", fetch).get_event("evt-1")

    assert (event.event_id, event.status, event.capacity) == ("evt-1", "PUBLISHED", 120)
    assert event.starts_at.isoformat() == "2026-12-20T19:00:00+00:00"
    assert fetch.calls[0][0] == "https://cat.example/v1/events/evt-1"


def test_forwards_the_correlation_id_and_sends_no_token():
    set_correlation_id("corr-7")
    fetch = FakeFetch()

    CatalogueClient("https://cat.example", fetch).get_event("evt-1")

    headers = fetch.calls[0][1]
    assert headers[HEADER] == "corr-7"
    assert "Authorization" not in headers  # the public route needs none


def test_event_id_cant_change_the_url_path():
    fetch = FakeFetch(status=404)

    CatalogueClient("https://cat.example", fetch).get_event("../organisers/me/events")

    assert fetch.calls[0][0] == "https://cat.example/v1/events/..%2Forganisers%2Fme%2Fevents"


def test_404_means_no_such_event():
    assert CatalogueClient("https://cat.example", FakeFetch(status=404)).get_event("x") is None


@pytest.mark.parametrize(
    "fetch",
    [
        FakeFetch(status=500),
        FakeFetch(status=429),
        FakeFetch(error=URLError("down")),
        FakeFetch(error=TimeoutError()),
        FakeFetch(body=b"<html>not json</html>"),
        FakeFetch(body={**EVENT, "capacity": "lots"}),
        FakeFetch(body={**EVENT, "capacity": 0}),
        FakeFetch(body={**EVENT, "startsAt": "2026-12-20T19:00:00"}),  # no time zone
        FakeFetch(body={**EVENT, "eventId": "another-event"}),
        FakeFetch(body={"eventId": "evt-1"}),
    ],
)
def test_anything_else_is_unavailable(fetch):
    with pytest.raises(CatalogueUnavailableError):
        client(fetch).get_event("evt-1")


@pytest.mark.parametrize(
    "first",
    [
        FakeFetch(status=429),
        FakeFetch(status=502),
        FakeFetch(status=503),
        FakeFetch(status=504),
        FakeFetch(error=URLError("down")),
        FakeFetch(error=TimeoutError()),
    ],
)
def test_a_throttled_or_unreachable_catalogue_is_retried_once(first):
    fetch, sleeps = FetchSequence(first, FakeFetch()), []

    event = client(fetch, sleeps).get_event("evt-1")

    assert event is not None and event.capacity == 120
    assert fetch.calls == 2
    assert len(sleeps) == 1 and RETRY_WAIT_SECONDS[0] <= sleeps[0] <= RETRY_WAIT_SECONDS[1]


def test_gives_up_after_the_second_failure():
    fetch, sleeps = FetchSequence(FakeFetch(status=503), FakeFetch(status=503)), []

    with pytest.raises(CatalogueUnavailableError):
        client(fetch, sleeps).get_event("evt-1")

    assert fetch.calls == 2 and len(sleeps) == 1


@pytest.mark.parametrize("status", [404, 500])
def test_definite_answers_are_not_retried(status):
    fetch, sleeps = FetchSequence(FakeFetch(status=status)), []

    try:
        client(fetch, sleeps).get_event("evt-1")
    except CatalogueUnavailableError:
        pass

    assert fetch.calls == 1 and sleeps == []


def test_reads_the_price_or_null():
    assert client(FakeFetch()).get_event("evt-1").price == Price(4500, "JPY")
    assert client(FakeFetch(body={**EVENT, "price": None})).get_event("evt-1").price is None
    assert (
        client(FakeFetch(body={k: v for k, v in EVENT.items() if k != "price"}))
        .get_event("evt-1")
        .price
        is None
    )


@pytest.mark.parametrize(
    "price",
    [
        {"amountMinor": -1, "currency": "GBP"},
        {"amountMinor": 12.5, "currency": "GBP"},
        {"amountMinor": True, "currency": "GBP"},
        {"amountMinor": 100, "currency": "pounds"},
        {"amountMinor": 100},
        "free",
    ],
)
def test_a_malformed_price_is_unavailable_not_free(price):
    with pytest.raises(CatalogueUnavailableError):
        client(FakeFetch(body={**EVENT, "price": price})).get_event("evt-1")
