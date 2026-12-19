"""Catalogue API client: how Reservation learns an event's capacity and price (ADR 0003).

Called once per event, when its first reservation arrives and the capacity counter doesn't
exist yet (or a counter from before prices has none). Both are locked once an event is
published, so the copy never goes stale. It uses Catalogue's public `GET /v1/events/{id}`,
which needs no token and only returns PUBLISHED and CANCELLED events (drafts are 404), so no
service credentials are needed.

The correlation ID is forwarded, so Catalogue's log line for this call carries the same ID as
the reservation request that caused it.

A throttled or unreachable Catalogue (429/502/503/504, connection error, timeout) is retried
once after a short random wait: a burst of first bookings can briefly throttle Catalogue's
Lambda. Anything still failing after that becomes CatalogueUnavailableError (a 503).

Uses the standard library (urllib), like Catalogue's Unsplash client, so the bundle stays small.
"""

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.correlation import HEADER, get_correlation_id
from app.models import Price

logger = logging.getLogger("reservation")

TIMEOUT_SECONDS = 3  # the Lambda has 10 s; a slow Catalogue becomes a 503, not a hang
ATTEMPTS = 2  # worst case 3 s + 0.5 s wait + 3 s, still inside the Lambda's 10 s
RETRY_WAIT_SECONDS = (0.2, 0.5)  # random within this range, so retries don't line up
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})


class CatalogueUnavailableError(Exception):
    """Catalogue didn't give a usable answer: down, slow, an error status or a malformed body."""


@dataclass(frozen=True)
class CatalogueEvent:
    event_id: str
    status: str  # PUBLISHED or CANCELLED (the public route never returns drafts)
    capacity: int
    starts_at: datetime
    price: Price | None = None  # null for events created before prices (not bookable)


# fetch(url, headers) -> (status, body). Swappable so tests never make network calls.
Fetch = Callable[[str, dict[str, str]], tuple[int, bytes]]


def urllib_fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
    try:
        with urlopen(Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except HTTPError as exc:  # 4xx/5xx still carry a status and body
        return exc.code, exc.read()


class CatalogueClient:
    def __init__(
        self,
        base_url: str,
        fetch: Fetch = urllib_fetch,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._fetch = fetch
        self._sleep = sleep

    def get_event(self, event_id: str) -> CatalogueEvent | None:
        """The bookable facts about an event, or None if Catalogue says it doesn't exist."""
        url = f"{self._base_url}/v1/events/{quote(event_id, safe='')}"
        headers = {"Accept": "application/json", HEADER: get_correlation_id()}
        status, body = self._fetch_with_retry(url, headers)
        if status == 404:
            return None
        if status != 200:
            logger.warning("Catalogue error", extra={"upstreamStatus": status})
            raise CatalogueUnavailableError(f"status {status}")
        try:
            data = json.loads(body)
            starts_at = datetime.fromisoformat(data["startsAt"])
            if starts_at.tzinfo is None:
                raise ValueError("startsAt has no time zone")
            event = CatalogueEvent(
                event_id=str(data["eventId"]),
                status=str(data["status"]),
                capacity=int(data["capacity"]),
                starts_at=starts_at,
                price=_price(data.get("price")),
            )
            if event.event_id != event_id or event.capacity < 1:
                raise ValueError("unexpected event")
            return event
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("Catalogue response malformed")
            raise CatalogueUnavailableError("malformed response") from exc

    def _fetch_with_retry(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        for attempt in range(1, ATTEMPTS + 1):
            last = attempt == ATTEMPTS
            try:
                status, body = self._fetch(url, headers)
            except (URLError, TimeoutError, OSError) as exc:
                logger.warning(
                    "Catalogue unreachable",
                    extra={"errorType": type(exc).__name__, "attempt": attempt},
                )
                if last:
                    raise CatalogueUnavailableError("unreachable") from exc
            else:
                if status not in RETRYABLE_STATUSES or last:
                    return status, body
                logger.warning(
                    "Catalogue busy", extra={"upstreamStatus": status, "attempt": attempt}
                )
            self._sleep(random.uniform(*RETRY_WAIT_SECONDS))
        raise AssertionError("unreachable: the last attempt returns or raises")


def _price(data: object) -> Price | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("price is not an object")
    amount, currency = data["amountMinor"], data["currency"]
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise ValueError("amountMinor is not a non-negative integer")
    if not isinstance(currency, str) or not currency.isalpha() or len(currency) != 3:
        raise ValueError("currency is not a 3-letter code")
    return Price(amount_minor=amount, currency=currency)
