"""Create (or remove) realistic synthetic events in the dev Catalogue, through the real API.

    $env:AWS_PROFILE = "tessera-dev"
    python scripts/seed_events.py              # ~25 events by the two synthetic organisers
    python scripts/seed_events.py --replace    # remove their events first, then seed again
    python scripts/seed_events.py --delete     # remove all events of the synthetic organisers
    python scripts/seed_events.py --replace --no-covers   # keep the generated mosaic covers

Events are created and published through the API (so validation and ownership run exactly as
for a real organiser); a few stay drafts. The API has no delete endpoint, so removal deletes
the organisers' items from the dev table directly. Needs the users from seed_users.py.

Every event gets a price from pricing.py (genre band, the city's currency).

Published events get an Unsplash cover photo (from cover_photos.py). Each costs about 2 of the
app's 50 hourly Unsplash API calls (photo lookup + download ping), only while seeding: showing
the photos later uses Unsplash's image CDN, not the API. If Unsplash refuses (hourly limit,
outage), the remaining events are created without a cover and the script says so.
"""

import argparse
import sys
from typing import Any

import boto3
import httpx
from synthetic_events import generate_events
from synthetic_users import ORGANISER, OTHER_ORGANISER, get_password, load_config, sign_in

ORGANISERS = [ORGANISER, OTHER_ORGANISER]
DRAFT_EVERY = 8  # every 8th event stays a draft (visible only in its organiser's console)


def owned_event_ids(http: httpx.Client, headers: dict[str, str]) -> list[str]:
    ids: list[str] = []
    params: dict[str, Any] = {"limit": 100}
    while True:
        page = http.get("/v1/organisers/me/events", params=params, headers=headers)
        page.raise_for_status()
        body = page.json()
        ids += [e["eventId"] for e in body["items"]]
        if not body.get("nextToken"):
            return ids
        params["nextToken"] = body["nextToken"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=25)
    parser.add_argument("--seed", type=int, default=7, help="same seed, same events")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--replace", action="store_true", help="delete existing events first")
    action.add_argument("--delete", action="store_true", help="only delete existing events")
    parser.add_argument(
        "--no-covers", action="store_true", help="no Unsplash photos (saves the hourly allowance)"
    )
    args = parser.parse_args()

    session = boto3.Session()
    ssm, cognito = session.client("ssm"), session.client("cognito-idp")
    config = load_config(ssm, "dev")  # dev only: this script deletes table items directly
    password = get_password(ssm, config.env)
    if password is None:
        print("Test users not seeded: run python scripts/seed_users.py first", file=sys.stderr)
        return 1
    api_url = ssm.get_parameter(Name=f"/tessera/{config.env}/catalogue/api-url")["Parameter"][
        "Value"
    ]
    headers = {
        email: {
            "Authorization": f"Bearer {sign_in(cognito, config, email, password)['AccessToken']}"
        }
        for email in ORGANISERS
    }

    with httpx.Client(base_url=api_url, timeout=15) as http:
        existing = {email: owned_event_ids(http, h) for email, h in headers.items()}
        total = sum(len(ids) for ids in existing.values())

        if total and not (args.replace or args.delete):
            print(f"The synthetic organisers already have {total} events. Use --replace to "
                  "re-seed or --delete to remove them.", file=sys.stderr)  # fmt: skip
            return 1
        if total:
            table = session.resource("dynamodb").Table(f"tessera-{config.env}-catalogue-events")
            with table.batch_writer() as batch:
                for ids in existing.values():
                    for event_id in ids:
                        batch.delete_item(Key={"eventId": event_id})
            print(f"Deleted {total} existing events.")
        if args.delete:
            return 0

        published = drafts = with_cover = 0
        covers = not args.no_covers
        for i, body in enumerate(generate_events(args.count, args.seed)):
            owner = headers[ORGANISERS[i % len(ORGANISERS)]]
            is_draft = i % DRAFT_EVERY == DRAFT_EVERY - 1
            photo_id = body.pop("coverPhotoId")
            if covers and not is_draft:  # drafts keep mosaics: saves Unsplash calls
                body["coverPhotoId"] = photo_id
            created = http.post("/v1/events", json=body, headers=owner)
            if "coverPhotoId" in body and created.status_code in (422, 503):
                # 503: Unsplash unavailable (likely the hourly limit) -> stop asking for covers.
                # 422: that photo was removed from Unsplash -> just skip this one.
                if created.status_code == 503:
                    covers = False
                    print("Unsplash unavailable (hourly limit?): the remaining events get the "
                          "generated mosaic cover.", file=sys.stderr)  # fmt: skip
                else:
                    print(f"Photo {photo_id} not found on Unsplash; using the mosaic for "
                          f"{body['title']!r}.", file=sys.stderr)  # fmt: skip
                del body["coverPhotoId"]
                created = http.post("/v1/events", json=body, headers=owner)
            created.raise_for_status()
            with_cover += created.json().get("cover") is not None
            if is_draft:
                drafts += 1
                continue
            event_id = created.json()["eventId"]
            http.post(f"/v1/events/{event_id}/publish", headers=owner).raise_for_status()
            published += 1
        print(
            f"Created {published} published and {drafts} draft events ({with_cover} with photos)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
