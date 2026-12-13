"""Give existing dev events a price: a one-off migration for events created before prices.

    $env:AWS_PROFILE = "tessera-dev"
    python scripts/backfill_prices.py --dry-run   # list the prices it would set, change nothing
    python scripts/backfill_prices.py             # set them

Events keep their IDs (reservations and covers stay valid). The price comes from pricing.py:
the band from the title, the currency from `venue.city` (GBP for unknown cities), the amount
stable per event ID, so a second run would pick the same prices. Each write is conditional on
`attribute_not_exists(price)`, so prices set since (or by an earlier run) are never replaced,
and running it again changes nothing. `updatedAt` is left alone: no one edited the event.

Writes the Catalogue table directly (like seed_events.py --delete): there is no API for
setting the price of a published event, by design (PRICE_LOCKED).
"""

import argparse
import sys
from typing import Any

import boto3
from botocore.exceptions import ClientError
from pricing import EXPONENT, guess_band, price_for


def plan(items: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(event, price) for every event without a price, in a stable order."""
    unpriced = [item for item in items if not item.get("price")]
    return [
        (item, price_for(item["eventId"], guess_band(item["title"]), item["venue"]["city"]))
        for item in sorted(unpriced, key=lambda i: (i["startsAt"], i["eventId"]))
    ]


def scan_all(table: Any) -> list[dict[str, Any]]:
    fields = "eventId, title, venue, startsAt, #status, price"
    kwargs: dict[str, Any] = {
        "ProjectionExpression": fields,
        "ExpressionAttributeNames": {"#status": "status"},  # reserved word
    }
    items: list[dict[str, Any]] = []
    while True:
        page = table.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def describe(item: dict[str, Any], price: dict[str, Any]) -> str:
    digits = EXPONENT[price["currency"]]
    whole = price["amountMinor"] / 10**digits
    amount = "free" if price["amountMinor"] == 0 else f"{price['currency']} {whole:,.{digits}f}"
    return f"{item['status']:<9} {item['venue']['city']:<10} {amount:>16}  {item['title']}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="list the prices, change nothing")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")  # titles like "Dvořák" on a cp1252 console

    env = "dev"  # dev only: this script writes the table directly
    table = boto3.Session().resource("dynamodb").Table(f"tessera-{env}-catalogue-events")
    items = scan_all(table)
    changes = plan(items)
    print(f"{len(items)} events, {len(changes)} without a price.")
    updated = skipped = 0
    for item, price in changes:
        print(describe(item, price))
        if args.dry_run:
            continue
        try:
            table.update_item(
                Key={"eventId": item["eventId"]},
                UpdateExpression="SET price = :price",
                ConditionExpression="attribute_exists(eventId) AND attribute_not_exists(price)",
                ExpressionAttributeValues={":price": price},
            )
            updated += 1
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            skipped += 1  # priced (or deleted) since the scan: leave it
    if args.dry_run:
        print("Dry run: nothing changed.")
    else:
        print(f"Set {updated} prices; skipped {skipped} changed since the scan.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
