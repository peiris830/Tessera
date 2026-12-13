"""Print Unsplash photo candidates per genre, to curate scripts/cover_photos.py.

    $env:AWS_PROFILE = "tessera-dev"
    python scripts/find_cover_photos.py            # one search per genre (7 Unsplash calls)

Searches through the dev Catalogue API as the synthetic organiser (the same organiser-only proxy the
frontend uses), so the Unsplash key stays in SSM. Run it only when the list needs refreshing:
the seed script itself never searches.
"""

import sys

import boto3
import httpx
from synthetic_users import ORGANISER, get_password, load_config, sign_in

QUERIES = {
    "jazz": "jazz club",
    "classical": "orchestra concert hall",
    "rock": "rock concert crowd",
    "comedy": "comedy club microphone",
    "theatre": "theatre stage",
    "food": "food market",
    "tech": "tech conference",
}
PER_GENRE = 6


def main() -> int:
    session = boto3.Session()
    ssm, cognito = session.client("ssm"), session.client("cognito-idp")
    config = load_config(ssm, "dev")
    password = get_password(ssm, config.env)
    if password is None:
        print("Test users not seeded: run python scripts/seed_users.py first", file=sys.stderr)
        return 1
    api_url = ssm.get_parameter(Name=f"/tessera/{config.env}/catalogue/api-url")["Parameter"][
        "Value"
    ]
    token = sign_in(cognito, config, ORGANISER, password)["AccessToken"]

    with httpx.Client(base_url=api_url, timeout=15) as http:
        for genre, query in QUERIES.items():
            response = http.get(
                "/v1/cover-photos",
                params={"query": query},
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code == 503:
                print("Unsplash unavailable (hourly limit?); try again later.", file=sys.stderr)
                return 1
            response.raise_for_status()
            print(f"# {genre} ({query!r})")
            for photo in response.json()["items"][:PER_GENRE]:
                print(
                    f"  {photo['photoId']!r},  # {photo['alt'][:70]} / {photo['photographerName']}"
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
