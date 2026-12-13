"""Realistic synthetic events: real cities, fictional venues and performers.

Pure functions (no AWS), so the generator is unit-tested and reusable later by the launch-day
simulator and load tests. The same seed always gives the same events; dates are relative
to `now`, so they're always upcoming.

Venue and performer names are invented on purpose: real names would imply a connection to
real people or businesses (and this is a demo ticketing site).
"""

import random
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

from cover_photos import COVER_PHOTOS
from pricing import band_name, price_for

CITIES = [
    "London", "Manchester", "Edinburgh", "Dublin", "Paris", "Berlin", "Amsterdam", "Barcelona",
    "Lisbon", "New York", "Chicago", "Toronto", "Melbourne", "Sydney", "Singapore", "Tokyo",
    "Colombo", "Cape Town",
]  # fmt: skip

ADJECTIVES = [
    "Velvet", "Golden", "Copper", "Silver", "Harbour", "Lantern", "Northern", "Crimson", "Quiet",
    "Electric", "Midnight", "Amber", "Cobalt", "Willow", "Paper", "Lumen",
]  # fmt: skip
NOUNS = [
    "Lantern", "Harbour", "Sparrow", "Orchard", "Compass", "Meridian", "Foundry", "Lighthouse",
    "Atlas", "Juniper", "Beacon", "Canal", "Signal", "Riverside", "Ember", "Kestrel",
]  # fmt: skip
FIRST_NAMES = [
    "Amara", "Theo", "Priya", "Jonah", "Mei", "Lucas", "Nadia", "Oscar", "Imani", "Felix",
    "Sana", "Hugo", "Leila", "Mateo", "Ines", "Rohan",
]  # fmt: skip
LAST_NAMES = [
    "Hartley", "Okafor", "Lindqvist", "Moreau", "Tanaka", "Fernando", "Castell", "Brennan",
    "Novak", "Ashworth", "Delacroix", "Varga", "Whitlow", "Sato", "Reyes", "Quill",
]  # fmt: skip


@dataclass(frozen=True)
class VenueKind:
    name_templates: tuple[str, ...]
    capacity: tuple[int, int]


VENUES = {
    "club": VenueKind(("The {adj} Room", "{noun} Cellar", "The {noun} Club"), (80, 300)),
    "theatre": VenueKind(("{adj} Theatre", "The {noun} Playhouse"), (300, 1200)),
    "hall": VenueKind(("{noun} Hall", "{adj} Concert Hall"), (800, 2500)),
    "arena": VenueKind(("{noun} Arena", "{adj} Dome"), (8000, 18000)),
    "outdoor": VenueKind(("{noun} Park Stage", "{adj} Gardens"), (2000, 15000)),
    "forum": VenueKind(("{noun} Forum", "The {adj} Exchange"), (150, 600)),
}


@dataclass(frozen=True)
class Genre:
    venues: tuple[str, ...]
    titles: tuple[str, ...]
    descriptions: tuple[str, ...]
    hours: tuple[int, ...]  # typical start hours
    weekend_bias: float  # chance of moving the date to Friday-Sunday


GENRES = {
    "jazz": Genre(
        ("club", "hall"),
        ("{band}: Late Night Sessions", "An Evening with {person}", "{band} Album Launch"),
        (
            "{band} bring their warm, swinging sound to {venue} for one night only. Expect "
            "standards, new originals and plenty of room to improvise.",
            "An intimate set of modern jazz from {person}, joined by special guests. Doors open "
            "45 minutes before the first set.",
        ),
        (19, 20, 21),
        0.6,
    ),
    "classical": Genre(
        ("hall", "theatre"),
        ("{orchestra}: {piece}", "{orchestra} Plays {piece}", "{piece} by Candlelight"),
        (
            "The {orchestra} performs {piece} under guest conductor {person}. A short pre-concert "
            "talk begins an hour before the performance.",
            "An evening of orchestral favourites in the acoustics of {venue}, featuring {piece}.",
        ),
        (19, 20),
        0.5,
    ),
    "rock": Genre(
        ("club", "hall", "arena"),
        ("{band}: {tour} Tour", "{band} with Special Guests", "{band} Live"),
        (
            "{band} return on their {tour} Tour with songs from the new record and the old "
            "favourites. Standing only on the floor.",
            "Loud guitars, big choruses: {band} play {venue}. Support acts announced soon.",
        ),
        (19, 20),
        0.7,
    ),
    "comedy": Genre(
        ("club", "theatre"),
        ("{person}: {show}", "{noun} Comedy Night", "{person} – Work in Progress"),
        (
            "{person} brings their new hour, {show}, to {venue}. Recommended for ages 16+.",
            "A line-up of the circuit's sharpest stand-ups, hosted by {person}.",
        ),
        (19, 20, 21),
        0.7,
    ),
    "theatre": Genre(
        ("theatre",),
        ("The {noun} of {city}", "A {adj} Winter", "The {adj} Hour"),
        (
            "A new production about family, memory and the stories we inherit, directed by "
            "{person}. Running time about two hours including an interval.",
            "Award-winning company {band} stage a bold reimagining of a classic tale.",
        ),
        (14, 19, 20),
        0.5,
    ),
    "food": Genre(
        ("outdoor", "hall"),
        ("{city} Street Food Festival", "{adj} Harvest Food & Wine Fair", "{noun} Night Market"),
        (
            "Over forty traders, live music and demonstrations from local chefs. Family friendly; "
            "bring your appetite.",
            "Tastings from independent producers across the region, with talks and workshops "
            "throughout the day.",
        ),
        (11, 12, 17),
        0.9,
    ),
    "tech": Genre(
        ("forum",),
        ("{topic} Summit", "{topic} Meetup: {city}", "{topic} in Practice"),
        (
            "Talks and hands-on sessions on {topic_lower} from practitioners, with time for "
            "questions and networking. Keynote by {person}.",
            "A one-day conference on {topic_lower}: case studies, lessons learned and an "
            "evening social.",
        ),
        (9, 10, 18),
        0.0,
    ),
}

PIECES = ["Beethoven's Seventh", "The Four Seasons", "Brahms & Dvořák", "Mahler's Fifth",
          "A Night at the Opera", "Debussy & Ravel"]  # fmt: skip
TOURS = ["Northern Lights", "Paper Moons", "Long Way Home", "Static Bloom", "Open Water"]
SHOWS = ["Overthinking It", "Live and Unprepared", "Small Talk", "Mostly Harmless"]
TOPICS = [
    "Cloud Native",
    "Data Engineering",
    "Applied ML",
    "Platform Engineering",
    "Web Performance",
]


def _names(rng: random.Random, city: str) -> dict[str, str]:
    topic = rng.choice(TOPICS)
    return {
        "adj": rng.choice(ADJECTIVES),
        "noun": rng.choice(NOUNS),
        "city": city,
        "person": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
        "band": rng.choice(
            [
                f"The {rng.choice(ADJECTIVES)} {rng.choice(NOUNS)}s",
                f"{rng.choice(ADJECTIVES)} {rng.choice(NOUNS)}",
                f"The {rng.choice(LAST_NAMES)} Trio",
                f"{rng.choice(NOUNS)} Quartet",
            ]
        ),
        "orchestra": f"{rng.choice(NOUNS)} Chamber Orchestra",
        "piece": rng.choice(PIECES),
        "tour": rng.choice(TOURS),
        "show": rng.choice(SHOWS),
        "topic": topic,
        "topic_lower": topic.lower(),
    }


def _start(rng: random.Random, genre: Genre, now: datetime) -> datetime:
    # Mostly the coming weeks, some further out, so "This week"/"This month" have events.
    days = rng.choice([rng.randint(1, 7), rng.randint(8, 31), rng.randint(32, 150)])
    day = (now + timedelta(days=days)).date()
    if rng.random() < genre.weekend_bias and day.weekday() < 4:
        day += timedelta(days=4 - day.weekday() + rng.randint(0, 2))  # Fri, Sat or Sun
    minute = rng.choice([0, 0, 30])
    # Stored in UTC; events have no venue time zone yet (the UI shows the viewer's time).
    return datetime.combine(day, time(rng.choice(genre.hours), minute), tzinfo=UTC)


def generate_events(count: int, seed: int = 7, now: datetime | None = None) -> list[dict[str, Any]]:
    """`count` POST /v1/events bodies (camelCase, as the API expects), soonest first.

    Each body has a `coverPhotoId` from its genre's curated list (cover_photos.py) and a `price`
    from pricing.py (genre band, city currency). Both come from the position, not the random
    generator, so they don't change the events themselves.
    """
    rng = random.Random(seed)
    now = now or datetime.now(UTC)
    events = []
    genre_names = list(GENRES)
    for i in range(count):
        genre_name = genre_names[i % len(genre_names)]  # every genre is represented
        genre = GENRES[genre_name]
        photos = COVER_PHOTOS[genre_name]
        city = rng.choice(CITIES)
        names = _names(rng, city)
        kind = VENUES[rng.choice(genre.venues)]
        venue = rng.choice(kind.name_templates).format(**names)
        names["venue"] = venue
        low, high = kind.capacity
        title = rng.choice(genre.titles).format(**names)
        events.append(
            {
                "title": title,
                "description": rng.choice(genre.descriptions).format(**names),
                "venue": {"name": venue, "city": city},
                "startsAt": _start(rng, genre, now).isoformat().replace("+00:00", "Z"),
                "capacity": round(rng.randint(low, high), -1),
                "coverPhotoId": photos[(i // len(genre_names)) % len(photos)],
                "price": price_for(f"seed-{seed}-{i}", band_name(genre_name, title), city),
            }
        )
    return sorted(events, key=lambda e: e["startsAt"])
