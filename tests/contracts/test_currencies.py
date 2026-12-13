"""Contracts between services that can't share code.

Catalogue sells in a list of currencies and Mock Payment charges in a list of currencies; an
event priced in a currency the provider refuses could never be paid for. Each service's
generated openapi.yaml is the source of truth, so the lists are compared there.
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


def test_mock_payment_accepts_every_currency_catalogue_sells_in():
    assert currencies("catalogue") == currencies("mock-payment")
    assert len(currencies("catalogue")) == 9
