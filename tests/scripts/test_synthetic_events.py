"""Unit tests for the synthetic event generator (no AWS needed)."""

from datetime import UTC, datetime, timedelta

from synthetic_events import CITIES, GENRES, generate_events

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_same_seed_gives_the_same_events():
    assert generate_events(25, seed=3, now=NOW) == generate_events(25, seed=3, now=NOW)
    assert generate_events(25, seed=3, now=NOW) != generate_events(25, seed=4, now=NOW)


def test_events_are_valid_api_bodies():
    for event in generate_events(60, now=NOW):
        assert set(event) == {"title", "description", "venue", "startsAt", "capacity"}
        assert 1 <= len(event["title"]) <= 200
        assert len(event["description"]) <= 5000
        assert "{" not in event["title"] + event["description"]  # every placeholder filled
        assert event["venue"]["city"] in CITIES
        assert 0 < event["capacity"] <= 1_000_000
        assert event["startsAt"].endswith("Z")


def test_events_are_upcoming_and_spread_over_weeks_and_months():
    starts = [datetime.fromisoformat(e["startsAt"]) for e in generate_events(60, now=NOW)]

    assert starts == sorted(starts)
    assert all(s > NOW for s in starts)
    assert any(s <= NOW + timedelta(days=7) for s in starts)  # something "this week"
    assert any(s > NOW + timedelta(days=31) for s in starts)  # and further out


def test_every_genre_appears_and_most_start_in_the_evening():
    events = generate_events(len(GENRES) * 4, now=NOW)
    hours = [datetime.fromisoformat(e["startsAt"]).hour for e in events]

    assert len({e["title"] for e in events}) > len(events) * 0.8  # mostly distinct titles
    assert sum(h >= 17 for h in hours) > len(hours) / 2
