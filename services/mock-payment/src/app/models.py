"""Request and response shapes for the Mock Payment API.

Amounts are integers in the currency's smallest unit (pence/cents: 1250 GBP = 12.50; yen
have none: 1250 JPY = ¥1,250). Integers can't pick up float rounding errors, which is why
real providers do the same.

`paymentMethod` is a test token, never card data. Each token makes the provider behave in a
fixed way (see TestMethod), so tests and demos can choose the outcome per request.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# Caller-chosen IDs (reservation IDs, idempotency keys): short and simple, so they're safe in
# keys and logs.
ID_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"


class TestMethod(StrEnum):
    """Test payment methods, in the style of a real provider's test cards."""

    __test__ = False  # not a pytest test class, despite the name

    SUCCESS = "pm_success"  # charged
    DECLINED = "pm_declined"  # 402, card_declined
    INSUFFICIENT_FUNDS = "pm_insufficient_funds"  # 402, insufficient_funds
    SLOW = "pm_slow"  # charged after a delay that should still fit the caller's timeout
    TIMEOUT = "pm_timeout"  # charged, then the response is held back past the caller's timeout
    ERROR = "pm_error"  # 500, nothing charged
    MALFORMED = "pm_malformed"  # charged, but the 200 response body isn't valid JSON


class Currency(StrEnum):
    """The currencies Catalogue lets organisers sell in (same list)."""

    GBP = "GBP"
    EUR = "EUR"
    USD = "USD"
    CAD = "CAD"
    AUD = "AUD"
    SGD = "SGD"
    JPY = "JPY"  # no minor unit: amountMinor 2500 = ¥2,500
    LKR = "LKR"
    ZAR = "ZAR"


class PaymentStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    DECLINED = "DECLINED"
    REFUNDED = "REFUNDED"


class ChargeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reservationId: str = Field(
        pattern=ID_PATTERN, examples=["3f6c1d2e-5b7a-4c1e-9d0f-1a2b3c4d5e6f"]
    )
    amountMinor: int = Field(ge=1, le=100_000_000, examples=[2500])
    currency: Currency
    paymentMethod: TestMethod


class Refund(BaseModel):
    refundId: str
    idempotencyKey: str
    refundedAt: str


class Payment(BaseModel):
    paymentId: str
    reservationId: str
    amountMinor: int
    currency: Currency
    paymentMethod: TestMethod
    status: PaymentStatus
    declineCode: str | None = Field(
        default=None, description="Why it was declined, e.g. card_declined (DECLINED only)."
    )
    createdAt: str = Field(description="UTC, ISO 8601")
    refund: Refund | None = None
