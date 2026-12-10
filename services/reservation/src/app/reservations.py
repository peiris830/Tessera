"""/v1/reservations: an attendee's holds on event places.

Every route requires the `attendee` group (401 without identity, 403 for other roles), and an
attendee only ever sees their own reservations:
  - no such reservation                -> 404 RESERVATION_NOT_FOUND
  - someone else's reservation         -> 403 NOT_RESERVATION_OWNER
"""

from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.auth import AttendeeCaller
from app.catalogue import CatalogueUnavailableError
from app.dependencies import Holds
from app.errors import APIError, error_responses
from app.holds import (
    ActiveHoldExistsError,
    BusyError,
    EventNotBookableError,
    EventNotFoundError,
    EventStartedError,
    NotHeldError,
    NotReservationOwnerError,
    ReservationNotFoundError,
    SoldOutError,
)
from app.models import Reservation, ReservationCreate, ReservationOut, ReservationPage
from app.pagination import MAX_TOKEN_LENGTH, InvalidPageTokenError, decode_token, encode_token

router = APIRouter(prefix="/v1/reservations", tags=["reservations"])

BUSY = APIError(503, "TRY_AGAIN", "Too many people are booking right now; please try again")


def _location(reservation_id: str) -> str:
    return f"/v1/reservations/{reservation_id}"


@router.post(
    "",
    status_code=201,
    response_model=ReservationOut,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
def place_hold(
    body: ReservationCreate, caller: AttendeeCaller, holds: Holds, response: Response
) -> ReservationOut:
    """Hold one place on a published event for `expiresAt - createdAt` (10 minutes).

    409 codes: SOLD_OUT, EVENT_STARTED, EVENT_NOT_BOOKABLE (cancelled), ACTIVE_HOLD_EXISTS
    (one active hold per attendee per event; `Location` points at the existing one)."""
    try:
        reservation = holds.place(body.event_id, caller.user_id)
    except EventNotFoundError as exc:
        raise APIError(404, "EVENT_NOT_FOUND", "Event not found") from exc
    except EventNotBookableError as exc:
        raise APIError(409, "EVENT_NOT_BOOKABLE", "This event can't be booked") from exc
    except EventStartedError as exc:
        raise APIError(409, "EVENT_STARTED", "This event has already started") from exc
    except SoldOutError as exc:
        raise APIError(409, "SOLD_OUT", "No places left for this event") from exc
    except ActiveHoldExistsError as exc:
        raise APIError(
            409,
            "ACTIVE_HOLD_EXISTS",
            "You already hold a place for this event",
            headers={"Location": _location(exc.reservation_id)},
        ) from exc
    except CatalogueUnavailableError as exc:
        raise APIError(
            503, "CATALOGUE_UNAVAILABLE", "Event details are unavailable; please try again"
        ) from exc
    except BusyError as exc:
        raise BUSY from exc
    response.headers["Location"] = _location(reservation.reservation_id)
    return ReservationOut.from_reservation(reservation, holds.now())


@router.get("", response_model=ReservationPage, responses=error_responses(400, 401, 403, 422))
def list_my_reservations(
    caller: AttendeeCaller,
    holds: Holds,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    next_token: Annotated[str | None, Query(alias="nextToken", max_length=MAX_TOKEN_LENGTH)] = None,
) -> ReservationPage:
    """The caller's reservations, newest first. Follow `nextToken` for more pages."""
    try:
        start_key = None
        if next_token:
            start_key, scope = decode_token(next_token)
            if scope != caller.user_id:  # a token issued to a different attendee
                raise InvalidPageTokenError("token belongs to another caller")
        reservations, last_key = holds.list_mine(caller.user_id, limit, start_key)
    except InvalidPageTokenError as exc:
        raise APIError(400, "INVALID_NEXT_TOKEN", "nextToken is invalid or expired") from exc
    now = holds.now()
    return ReservationPage(
        items=[ReservationOut.from_reservation(r, now) for r in reservations],
        next_token=encode_token(last_key, caller.user_id) if last_key else None,
    )


def _load_owned(holds: Holds, reservation_id: str, caller: AttendeeCaller) -> Reservation:
    try:
        return holds.get_owned(reservation_id, caller.user_id)
    except ReservationNotFoundError as exc:
        raise APIError(404, "RESERVATION_NOT_FOUND", "Reservation not found") from exc
    except NotReservationOwnerError as exc:
        raise APIError(403, "NOT_RESERVATION_OWNER", "This reservation isn't yours") from exc


@router.get(
    "/{reservation_id}",
    response_model=ReservationOut,
    responses=error_responses(401, 403, 404, 422),
)
def get_reservation(reservation_id: str, caller: AttendeeCaller, holds: Holds) -> ReservationOut:
    """One of the caller's reservations."""
    return ReservationOut.from_reservation(_load_owned(holds, reservation_id, caller), holds.now())


@router.post(
    "/{reservation_id}/release",
    response_model=ReservationOut,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
def release_hold(reservation_id: str, caller: AttendeeCaller, holds: Holds) -> ReservationOut:
    """Give a held place back (status RELEASED; EXPIRED if the hold had already run out).
    409 RESERVATION_NOT_HELD if it was already released or expired."""
    try:
        reservation = holds.release(reservation_id, caller.user_id)
    except ReservationNotFoundError as exc:
        raise APIError(404, "RESERVATION_NOT_FOUND", "Reservation not found") from exc
    except NotReservationOwnerError as exc:
        raise APIError(403, "NOT_RESERVATION_OWNER", "This reservation isn't yours") from exc
    except NotHeldError as exc:
        raise APIError(
            409, "RESERVATION_NOT_HELD", f"This reservation is {exc.status.value.lower()}"
        ) from exc
    except BusyError as exc:
        raise BUSY from exc
    return ReservationOut.from_reservation(reservation, holds.now())
