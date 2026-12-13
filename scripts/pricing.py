"""Synthetic ticket prices, shared by the seed generator and the one-off price backfill.

A price depends only on a key (the event ID, or a seed position), the genre and the city, so
the same event always gets the same price. Bands are in pounds and converted with rough,
fixed rates, then rounded to amounts a box office would charge (12.50, 45, ¥5,000).
"""

import hashlib
from dataclasses import dataclass
from typing import Any

CITY_CURRENCY = {
    "London": "GBP", "Manchester": "GBP", "Edinburgh": "GBP",
    "Dublin": "EUR", "Paris": "EUR", "Berlin": "EUR", "Amsterdam": "EUR", "Barcelona": "EUR",
    "Lisbon": "EUR",
    "New York": "USD", "Chicago": "USD",
    "Toronto": "CAD",
    "Melbourne": "AUD", "Sydney": "AUD",
    "Singapore": "SGD",
    "Tokyo": "JPY",
    "Colombo": "LKR",
    "Cape Town": "ZAR",
}  # fmt: skip
DEFAULT_CURRENCY = "GBP"

# Rough pounds -> currency rates: only to make prices look local, never for accounting.
RATES = {"GBP": 1, "EUR": 1.15, "USD": 1.3, "CAD": 1.8, "AUD": 2.0, "SGD": 1.7, "JPY": 190,
         "LKR": 400, "ZAR": 23}  # fmt: skip
EXPONENT = {currency: 0 if currency == "JPY" else 2 for currency in RATES}  # ISO 4217


@dataclass(frozen=True)
class Band:
    low: float  # pounds
    high: float
    free_chance: float = 0.0


BANDS = {
    "jazz": Band(15, 45),
    "classical": Band(20, 80),
    "rock": Band(25, 90),
    "comedy": Band(12, 35),
    "theatre": Band(15, 70),
    "food": Band(5, 15, free_chance=0.4),
    "tech": Band(30, 120, free_chance=0.2),
    "tech-meetup": Band(0, 0, free_chance=1.0),
    "tech-summit": Band(150, 450),
    "other": Band(15, 60),
}

# Keywords in a title that identify the generator's genres (synthetic_events.GENRES), for
# events that don't record their genre: the backfill only has the stored event.
_KEYWORDS = [
    ("tech-summit", ("Summit",)),
    ("tech-meetup", ("Meetup",)),
    ("tech", ("in Practice",)),
    ("food", ("Food", "Night Market", "Harvest")),
    ("classical", ("Orchestra", "Candlelight")),
    ("comedy", ("Comedy", "Work in Progress", "Overthinking It", "Live and Unprepared",
                "Small Talk", "Mostly Harmless")),
    ("rock", ("Tour", "Special Guests", " Live")),
    ("jazz", ("Late Night Sessions", "An Evening with", "Album Launch")),
    ("theatre", ("The ", "A ")),
]  # fmt: skip


def band_name(genre: str, title: str) -> str:
    """The price band for a generated event: tech splits into meetups, summits and the rest."""
    if genre == "tech":
        if "Summit" in title:
            return "tech-summit"
        if "Meetup" in title:
            return "tech-meetup"
    return genre if genre in BANDS else "other"


def guess_band(title: str) -> str:
    """The band for a stored event, from its title alone ("other" when nothing matches)."""
    for band, words in _KEYWORDS:
        if any(word in title for word in words):
            return band
    return "other"


def currency_for(city: str) -> str:
    return CITY_CURRENCY.get(city, DEFAULT_CURRENCY)


def _fractions(key: str) -> tuple[float, float]:
    """Two stable numbers in [0, 1) from the key (hashlib, not hash(): that one is salted)."""
    digest = hashlib.sha256(key.encode()).digest()
    return (
        int.from_bytes(digest[:8], "big") / 2**64,
        int.from_bytes(digest[8:16], "big") / 2**64,
    )


def _step(amount: float) -> float:
    for limit, step in ((20, 0.5), (200, 5), (2_000, 50), (20_000, 500)):
        if amount < limit:
            return step
    return 5_000


def price_for(key: str, band: str, city: str) -> dict[str, Any]:
    """`{"amountMinor", "currency"}` (the API's shape) for this key, band and city."""
    rule = BANDS[band]
    currency = currency_for(city)
    free, position = _fractions(key)
    if free < rule.free_chance:
        return {"amountMinor": 0, "currency": currency}
    amount = (rule.low + (rule.high - rule.low) * position) * RATES[currency]
    step = _step(amount)
    amount = max(step, round(amount / step) * step)
    return {"amountMinor": round(amount * 10 ** EXPONENT[currency]), "currency": currency}
