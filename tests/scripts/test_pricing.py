"""Unit tests for the shared synthetic pricing rules (no AWS needed)."""

import random

import pytest
from pricing import BANDS, CITY_CURRENCY, EXPONENT, RATES, band_name, guess_band, price_for
from synthetic_events import CITIES, GENRES, _names


def test_every_seed_city_has_a_currency_and_unknown_cities_get_pounds():
    assert set(CITIES) == set(CITY_CURRENCY)
    assert set(CITY_CURRENCY.values()) <= set(RATES)
    assert price_for("e1", "jazz", "Atlantis")["currency"] == "GBP"


def test_the_same_key_always_gets_the_same_price():
    assert price_for("event-1", "rock", "Paris") == price_for("event-1", "rock", "Paris")
    prices = {price_for(f"event-{i}", "rock", "Paris")["amountMinor"] for i in range(50)}
    assert len(prices) > 5  # but different events differ


@pytest.mark.parametrize("city", sorted(CITY_CURRENCY))
@pytest.mark.parametrize("band", sorted(BANDS))
def test_prices_stay_in_the_band_and_are_round_amounts(band, city):
    rule, currency = BANDS[band], CITY_CURRENCY[city]
    for i in range(40):
        price = price_for(f"{band}-{city}-{i}", band, city)
        assert price["currency"] == currency
        if price["amountMinor"] == 0:
            assert rule.free_chance > 0
            continue
        major = price["amountMinor"] / 10 ** EXPONENT[currency]
        pounds = major / RATES[currency]
        assert rule.low * 0.8 <= pounds <= rule.high * 1.2  # rounding moves it a little
        assert (major * 2) % 1 == 0  # whole units or .50, never 12.37
        assert price["amountMinor"] <= 100_000_000  # Catalogue's and Mock Payment's limit


def test_examples_look_like_real_box_office_prices():
    examples = [price_for(f"k{i}", "tech-summit", "Colombo") for i in range(20)]
    assert all(p["amountMinor"] % 50_000 == 0 for p in examples)  # LKR in steps of 500
    yen = [price_for(f"k{i}", "rock", "Tokyo")["amountMinor"] for i in range(20)]
    assert all(y % 500 == 0 for y in yen)  # JPY has no minor unit: 5000 = ¥5,000
    assert price_for("k", "tech-meetup", "London") == {"amountMinor": 0, "currency": "GBP"}


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_the_band_can_be_recovered_from_a_generated_title(genre):
    rng = random.Random(1)
    for _ in range(60):
        names = _names(rng, rng.choice(CITIES))
        title = rng.choice(GENRES[genre].titles).format(**names)
        assert guess_band(title) == band_name(genre, title), title


def test_titles_from_real_organisers_fall_back_to_a_general_band():
    assert guess_band("Quiz night") == "other"
    assert band_name("unknown", "Anything") == "other"
