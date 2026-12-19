"""Domain and API models for reservations.

`Reservation` is the internal model (snake_case, includes user_id).
`ReservationOut` is what the API returns (camelCase JSON, no user ID: it's always the caller).
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    """Serialises fields as camelCase in JSON (expiresAt), accepts either case on input."""

    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, validate_by_alias=True
    )


class InputModel(CamelModel):
    """Base for request bodies. extra="forbid" rejects unknown fields (no mass assignment:
    a client can't send userId or status)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ReservationStatus(StrEnum):
    HELD = "HELD"  # a place is held until expiresAt
    PAYMENT_PENDING = "PAYMENT_PENDING"  # being paid for: the place stays held, even past expiry
    CONFIRMED = "CONFIRMED"  # paid (or free): the place is the attendee's
    RELEASED = "RELEASED"  # the attendee gave the place back
    EXPIRED = "EXPIRED"  # the hold ran out; the place went back to the pool


@dataclass(frozen=True)
class Price:
    """One place's price, copied from Catalogue: an integer in the currency's smallest unit."""

    amount_minor: int
    currency: str

    @property
    def is_free(self) -> bool:
        return self.amount_minor == 0


@dataclass(frozen=True)
class PaymentError:
    """Why the last payment attempt didn't charge, for the attendee ("Card declined")."""

    code: str
    message: str


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    event_id: str
    user_id: str  # Cognito `sub` of the attendee (never an email)
    status: ReservationStatus  # as stored; see effective_status()
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    price: Price | None = None  # None only for holds placed before prices existed
    payment_attempt: int = 0  # attempts started; the Idempotency-Key is <id>:<attempt>
    payment_started_at: datetime | None = None
    payment_id: str | None = None
    confirmed_at: datetime | None = None
    last_payment_error: PaymentError | None = None
    correlation_id: str | None = None  # of the confirm request, for the IssueTicket message

    @property
    def payment_key(self) -> str:
        """Mock Payment Idempotency-Key of the current attempt."""
        return f"{self.reservation_id}:{self.payment_attempt}"

    def is_expired_hold(self, now: datetime) -> bool:
        return self.status == ReservationStatus.HELD and now >= self.expires_at

    def effective_status(self, now: datetime) -> ReservationStatus:
        """A hold past its expiry is EXPIRED even before anything has freed its place:
        nothing runs at the moment of expiry until Phase 2's background release."""
        return ReservationStatus.EXPIRED if self.is_expired_hold(now) else self.status


@dataclass(frozen=True)
class Counter:
    """An event's capacity consumption. Invariant: available = capacity - held - confirmed."""

    event_id: str
    capacity: int  # snapshot from Catalogue (capacity is locked once published)
    available: int
    held: int
    confirmed: int
    starts_at: str  # ISO UTC; holds are refused once the event has started
    price: Price | None = None  # snapshot from Catalogue (locked once published)


class ReservationCreate(InputModel):
    event_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9-]+$")


class ConfirmRequest(InputModel):
    payment_method: str = Field(
        pattern=r"^pm_[a-z_]{1,40}$",
        description="A Mock Payment test method (pm_success, pm_declined, ...); never card data",
        examples=["pm_success"],
    )


class PriceOut(CamelModel):
    amount_minor: int = Field(description="In the currency's smallest unit (JPY has none)")
    currency: str = Field(examples=["GBP"])


class PaymentOut(CamelModel):
    payment_id: str | None = Field(description="Mock Payment's ID, once a charge succeeded")
    attempts: int


class PaymentErrorOut(CamelModel):
    code: str = Field(examples=["CARD_DECLINED"])
    message: str


class ReservationOut(CamelModel):
    reservation_id: str
    event_id: str
    status: ReservationStatus
    created_at: datetime
    updated_at: datetime
    expires_at: datetime = Field(description="When a HELD reservation stops holding its place")
    price: PriceOut | None = Field(description="null only for holds placed before prices")
    confirmed_at: datetime | None = None
    payment: PaymentOut
    last_payment_error: PaymentErrorOut | None = Field(
        default=None, description="Why the last attempt didn't charge; the hold is kept"
    )

    @classmethod
    def from_reservation(cls, reservation: Reservation, now: datetime) -> "ReservationOut":
        price, error = reservation.price, reservation.last_payment_error
        return cls(
            reservation_id=reservation.reservation_id,
            event_id=reservation.event_id,
            status=reservation.effective_status(now),
            created_at=reservation.created_at,
            updated_at=reservation.updated_at,
            expires_at=reservation.expires_at,
            price=PriceOut(amount_minor=price.amount_minor, currency=price.currency)
            if price
            else None,
            confirmed_at=reservation.confirmed_at,
            payment=PaymentOut(
                payment_id=reservation.payment_id, attempts=reservation.payment_attempt
            ),
            last_payment_error=PaymentErrorOut(code=error.code, message=error.message)
            if error
            else None,
        )


class ReservationPage(CamelModel):
    items: list[ReservationOut]
    next_token: str | None = Field(
        default=None, description="Pass as nextToken to get the next page; absent on the last"
    )
