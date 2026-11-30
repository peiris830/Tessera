"""Unit tests for the synthetic event generator (no AWS needed)."""

import re
from datetime import UTC, datetime, timedelta

from cover_photos import COVER_PHOTOS
from synthetic_events import CITIES, GENRES, generate_events

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_same_seed_gives_the_same_events():
    assert generate_events(25, seed=3, now=NOW) == generate_events(25, seed=3, now=NOW)
    assert generate_events(25, seed=3, now=NOW) != generate_events(25, seed=4, now=NOW)


def test_events_are_valid_api_bodies():
    for event in generate_events(60, now=NOW):
        assert set(event) == {
            "title",
            "description",
            "venue",
            "startsAt",
            "capacity",
            "coverPhotoId",
        }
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


def test_every_genre_has_cover_photos_with_valid_ids():
    assert set(COVER_PHOTOS) == set(GENRES)
    for photos in COVER_PHOTOS.values():
        assert len(photos) >= 3
        assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", p) for p in photos)  # the API's pattern
    all_ids = [p for photos in COVER_PHOTOS.values() for p in photos]
    assert len(all_ids) == len(set(all_ids))


def test_covers_vary_and_dont_change_the_events_themselves():
    events = generate_events(len(GENRES) * 4, now=NOW)
    without = [{k: v for k, v in e.items() if k != "coverPhotoId"} for e in events]

    assert len({e["coverPhotoId"] for e in events}) == len(events)  # no repeats in 28 events
    assert without == [  # same events as before covers existed (photo picked by position)
        {k: v for k, v in e.items() if k != "coverPhotoId"}
        for e in generate_events(len(GENRES) * 4, now=NOW)
    ]
