"""Unit tests for the price backfill's planning (no AWS needed)."""

from backfill_prices import describe, plan
from pricing import guess_band, price_for


def item(event_id, title="Rock Band Live", city="Tokyo", starts="2027-01-01T19:00:00Z", **extra):
    return {
        "eventId": event_id,
        "title": title,
        "venue": {"name": "Hall", "city": city},
        "startsAt": starts,
        "status": "PUBLISHED",
        **extra,
    }


def test_only_events_without_a_price_are_planned():
    priced = item("a", price={"amountMinor": 2500, "currency": "GBP"})
    changes = plan([priced, item("b"), item("c", price=None)])

    assert [event["eventId"] for event, _ in changes] == ["b", "c"]


def test_prices_follow_the_city_title_and_event_id_and_are_stable():
    changes = plan([item("b", city="Cape Town"), item("c", city="Nowhere")])

    assert changes[0][1] == price_for("b", guess_band("Rock Band Live"), "Cape Town")
    assert changes[0][1]["currency"] == "ZAR"
    assert changes[1][1]["currency"] == "GBP"
    assert plan([item("b", city="Cape Town")])[0][1] == changes[0][1]


def test_planned_in_date_order_and_described_readably():
    changes = plan([item("late", starts="2027-03-01T19:00:00Z"), item("soon")])

    assert [event["eventId"] for event, _ in changes] == ["soon", "late"]
    line = describe(*changes[0])
    assert "Tokyo" in line and "JPY" in line and "Rock Band Live" in line
    assert "JPY 5,000 " in describe(item("y"), {"amountMinor": 5000, "currency": "JPY"})
    assert "free" in describe(item("x"), {"amountMinor": 0, "currency": "GBP"})
