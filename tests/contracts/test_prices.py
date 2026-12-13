"""Contracts between services that can't share code.

An event priced in a currency, or at an amount, that Mock Payment refuses could be published
but never paid for. Each service's generated openapi.yaml is the source of truth, so the
currency lists and the amount limits are compared there.
"""

import re
from pathlib import Path

SERVICES = Path(__file__).resolve().parents[2] / "services"


def currencies(service: str) -> list[str]:
    spec = (SERVICES / service / "openapi.yaml").read_text(encoding="utf-8")
    enum = r"^    Currency:\n      type: string\n      enum:\n((?:      - \w+\n)+)"
    block = re.search(enum, spec, re.MULTILINE)
    assert block, f"no Currency enum in {service}/openapi.yaml"
    return re.findall(r"- (\w+)", block.group(1))


def max_amount(service: str, schema: str) -> float:
    spec = (SERVICES / service / "openapi.yaml").read_text(encoding="utf-8")
    pattern = (
        rf"^    {schema}:\n(?:      .*\n)*?        amountMinor:\n"
        r"(?:          .*\n)*?          maximum: ([\d.]+)"
    )
    found = re.search(pattern, spec, re.MULTILINE)
    assert found, f"no {schema}.amountMinor maximum in {service}/openapi.yaml"
    return float(found.group(1))


def test_mock_payment_accepts_every_currency_catalogue_sells_in():
    assert currencies("catalogue") == currencies("mock-payment")
    assert len(currencies("catalogue")) == 9


def test_mock_payment_accepts_the_highest_price_catalogue_allows():
    assert max_amount("mock-payment", "ChargeRequest") == max_amount("catalogue", "Price")
