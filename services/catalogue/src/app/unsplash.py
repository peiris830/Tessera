"""Unsplash API client: the only module that talks to Unsplash.

Unsplash's API terms, and how this module follows them:
  - hotlink images: we store and return Unsplash's own image URLs (images.unsplash.com);
  - credit the photographer: every Cover carries the name and a profile link with
    Unsplash's referral parameters (utm_source=<app>, utm_medium=referral);
  - "download" ping: when a photo is actually used (saved on an event), call its
    download_location (`track_download`);
  - keep the access key secret: it stays on the server (SSM SecureString), never in the browser.

Demo apps get 50 requests per hour, so searches are cached for 10 minutes. Showing images
doesn't count: browsers load them from Unsplash's image CDN, not the API.

Uses the standard library (urllib) rather than an HTTP package, so the Lambda bundle doesn't
grow. One Lambda environment handles one request at a time, so the cache needs no lock.
"""

import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Protocol
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from app.models import Cover, CoverSearchPage

logger = logging.getLogger("catalogue")

API_BASE = "https://api.unsplash.com"
SEARCH_PAGE_SIZE = 24
CACHE_TTL_SECONDS = 600
CACHE_MAX_ENTRIES = 200
TIMEOUT_SECONDS = 3  # the Lambda has 10 s; a create may make two Unsplash calls
_HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")
_FALLBACK_COLOUR = "#7a8699"


class CoverServiceUnavailableError(Exception):
    """Unsplash can't be used right now: no key, rate limited, down, slow or malformed."""


class PhotoNotFoundError(Exception):
    """Unsplash has no photo with this ID."""


class KeySource(Protocol):
    def get(self) -> str | None: ...
    def forget(self) -> None: ...


# fetch(url, headers) -> (status, body). Swappable so tests never reach the internet.
Fetch = Callable[[str, dict[str, str]], tuple[int, bytes]]


def urllib_fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
    try:
        with urlopen(Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except HTTPError as exc:  # 4xx/5xx still carry a status and body
        return exc.code, exc.read()


class UnsplashClient:
    def __init__(
        self,
        key_source: KeySource,
        app_name: str,
        fetch: Fetch = urllib_fetch,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._key_source = key_source
        self._utm = urlencode({"utm_source": app_name, "utm_medium": "referral"})
        self._fetch = fetch
        self._clock = clock
        self._cache: OrderedDict[tuple[str, int], tuple[float, CoverSearchPage]] = OrderedDict()

    def search(self, query: str, page: int) -> CoverSearchPage:
        """Landscape photos matching `query`, safe-search on, SEARCH_PAGE_SIZE per page."""
        cache_key = (" ".join(query.casefold().split()), page)
        cached = self._cache.get(cache_key)
        if cached and cached[0] > self._clock():
            logger.info("cover search", extra={"cache": "hit"})
            return cached[1]

        params = {
            "query": query,
            "page": page,
            "per_page": SEARCH_PAGE_SIZE,
            "orientation": "landscape",
            "content_filter": "high",
        }
        status, body = self._get(f"{API_BASE}/search/photos?{urlencode(params)}")
        if status != 200:
            raise _unavailable("search", status)
        data = _json(body)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise CoverServiceUnavailableError("malformed search results from Unsplash")
        items = []
        for photo in data["results"]:
            try:
                items.append(self._to_cover(photo)[0])
            except (KeyError, TypeError, ValueError):
                logger.warning("skipped a malformed Unsplash search result")
        total_pages = data.get("total_pages")
        result = CoverSearchPage(
            items=items, page=page, total_pages=total_pages if isinstance(total_pages, int) else 0
        )

        self._cache[cache_key] = (self._clock() + CACHE_TTL_SECONDS, result)
        self._cache.move_to_end(cache_key)
        while len(self._cache) > CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)  # drop the oldest
        logger.info("cover search", extra={"cache": "miss", "results": len(items)})
        return result

    def get_photo(self, photo_id: str) -> tuple[Cover, str]:
        """Unsplash's current data for one photo: (cover, download_location for the ping)."""
        status, body = self._get(f"{API_BASE}/photos/{quote(photo_id, safe='')}")
        if status == 404:
            raise PhotoNotFoundError(photo_id)
        if status != 200:
            raise _unavailable("photo lookup", status)
        try:
            return self._to_cover(_json(body))
        except (KeyError, TypeError, ValueError) as exc:
            raise CoverServiceUnavailableError("malformed photo from Unsplash") from exc

    def track_download(self, download_location: str) -> None:
        """Tell Unsplash the photo was used (required). Best effort: never fails a save."""
        try:
            status, _ = self._get(download_location)
            if status != 200:
                logger.warning("Unsplash download ping failed", extra={"upstreamStatus": status})
        except CoverServiceUnavailableError:
            logger.warning("Unsplash download ping failed")

    # ---------- helpers ----------

    def _get(self, url: str) -> tuple[int, bytes]:
        key = self._key_source.get()
        if not key:
            raise CoverServiceUnavailableError("Unsplash access key not configured")
        headers = {"Authorization": f"Client-ID {key}", "Accept-Version": "v1"}
        try:
            status, body = self._fetch(url, headers)
        except OSError as exc:  # URLError, timeouts, DNS and connection errors
            logger.warning("Unsplash unreachable", extra={"errorType": type(exc).__name__})
            raise CoverServiceUnavailableError("Unsplash unreachable") from exc
        if status == 401:
            self._key_source.forget()  # revoked or replaced key: re-read it next time
        return status, body

    def _to_cover(self, photo: dict[str, Any]) -> tuple[Cover, str]:
        raw_url = _require_host(photo["urls"]["raw"], "images.unsplash.com")
        profile = _require_host(photo["user"]["links"]["html"], "unsplash.com")
        download = _require_host(photo["links"]["download_location"], "api.unsplash.com")
        colour = photo.get("color") or ""
        alt = photo.get("alt_description") or photo.get("description") or ""
        cover = Cover(
            photo_id=str(photo["id"]),
            url=raw_url,
            alt=str(alt)[:300],
            color=colour if _HEX_COLOUR.match(colour) else _FALLBACK_COLOUR,
            photographer_name=str(photo["user"]["name"])[:200],
            photographer_url=f"{profile}?{self._utm}",
        )
        return cover, download


def _require_host(url: Any, host: str) -> str:
    """Only accept https URLs on Unsplash's own host: we store and show these."""
    parsed = urlparse(str(url))
    if parsed.scheme != "https" or parsed.hostname != host:
        raise ValueError(f"unexpected URL host for {host}")
    return str(url)


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError as exc:
        raise CoverServiceUnavailableError("Unsplash sent invalid JSON") from exc


def _unavailable(action: str, status: int) -> CoverServiceUnavailableError:
    # 403 is Unsplash's "Rate Limit Exceeded"; 401 a bad key; 5xx their outage.
    logger.warning("Unsplash request failed", extra={"action": action, "upstreamStatus": status})
    return CoverServiceUnavailableError(f"Unsplash {action} failed with {status}")
