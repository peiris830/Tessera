"""Create (or remove) realistic synthetic events in the dev Catalogue, through the real API.

    $env:AWS_PROFILE = "tessera-dev"
    python scripts/seed_events.py              # ~25 events by organiser1/organiser2
    python scripts/seed_events.py --replace    # remove their events first, then seed again
    python scripts/seed_events.py --delete     # remove all events of the synthetic organisers

Events are created and published through the API (so validation and ownership run exactly as
for a real organiser); a few stay drafts. The API has no delete endpoint, so removal deletes
the organisers' items from the dev table directly. Needs the users from seed_users.py.
"""

import argparse
import sys
from typing import Any

import boto3
import httpx
from synthetic_events import generate_events
from synthetic_users import get_password, load_config, sign_in

ORGANISERS = ["organiser1@example.com", "organiser2@example.com"]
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

        published = drafts = 0
        for i, body in enumerate(generate_events(args.count, args.seed)):
            owner = headers[ORGANISERS[i % len(ORGANISERS)]]
            created = http.post("/v1/events", json=body, headers=owner)
            created.raise_for_status()
            if i % DRAFT_EVERY == DRAFT_EVERY - 1:
                drafts += 1
                continue
            event_id = created.json()["eventId"]
            http.post(f"/v1/events/{event_id}/publish", headers=owner).raise_for_status()
            published += 1
        print(f"Created {published} published and {drafts} draft events.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
