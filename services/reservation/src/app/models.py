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
    RELEASED = "RELEASED"  # the attendee gave the place back
    EXPIRED = "EXPIRED"  # the hold ran out; the place went back to the pool
    # CONFIRMED and FAILED arrive with payment in step 6c.


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    event_id: str
    user_id: str  # Cognito `sub` of the attendee (never an email)
    status: ReservationStatus  # as stored; see effective_status()
    created_at: datetime
    updated_at: datetime
    expires_at: datetime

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


class ReservationCreate(InputModel):
    event_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9-]+$")


class ReservationOut(CamelModel):
    reservation_id: str
    event_id: str
    status: ReservationStatus
    created_at: datetime
    updated_at: datetime
    expires_at: datetime = Field(description="When a HELD reservation stops holding its place")

    @classmethod
    def from_reservation(cls, reservation: Reservation, now: datetime) -> "ReservationOut":
        return cls(
            reservation_id=reservation.reservation_id,
            event_id=reservation.event_id,
            status=reservation.effective_status(now),
            created_at=reservation.created_at,
            updated_at=reservation.updated_at,
            expires_at=reservation.expires_at,
        )


class ReservationPage(CamelModel):
    items: list[ReservationOut]
    next_token: str | None = Field(
        default=None, description="Pass as nextToken to get the next page; absent on the last"
    )
