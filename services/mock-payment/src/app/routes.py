"""Mock Payment routes. Every route sits behind API Gateway's IAM authorizer (ADR 0004)."""

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, Header, Path, Query, Response
from fastapi.responses import JSONResponse

from app.correlation import get_correlation_id
from app.dependencies import Payments
from app.errors import APIError, error_responses
from app.models import ID_PATTERN, ChargeRequest, Payment

router = APIRouter(prefix="/v1/payments", tags=["payments"])

REPLAYED_HEADER = "Idempotent-Replayed"

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Caller-chosen key (e.g. the reservation ID). Retries with the same key "
        "never charge or refund twice.",
    ),
]
PaymentId = Annotated[str, Path(pattern=ID_PATTERN)]


def _require(key: str | None) -> str:
    if key is None:
        raise APIError(400, "IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is required")
    if not re.fullmatch(ID_PATTERN, key):
        raise APIError(
            400, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key: 1-128 letters, digits or ._:-"
        )
    return key


def _with_correlation(body: dict[str, Any]) -> dict[str, Any]:
    if "error" in body:
        return {"error": {**body["error"], "correlationId": get_correlation_id()}}
    return body["payment"]


@router.post(
    "",
    status_code=201,
    response_model=Payment,
    summary="Charge a test payment method",
    description=(
        "Behaviour depends on `paymentMethod`: `pm_success` charges; `pm_declined` and "
        "`pm_insufficient_funds` return 402; `pm_slow` charges after a few seconds; "
        "`pm_timeout` charges and then holds the response back long enough for the caller to "
        "time out; `pm_error` returns 500 without charging; `pm_malformed` charges and returns "
        "a body that isn't valid JSON. Retrying with the same Idempotency-Key returns the "
        "original result (header Idempotent-Replayed: true)."
    ),
    responses={
        402: {"description": "Declined (error body, code CARD_DECLINED or INSUFFICIENT_FUNDS)"},
        **error_responses(400, 409, 422, 500),
    },
)
def charge(request: ChargeRequest, payments: Payments, idempotency_key: IdempotencyKey = None):
    outcome = payments.charge(request, _require(idempotency_key))
    headers = {REPLAYED_HEADER: "true"} if outcome.replayed else None
    if outcome.malformed:
        # Valid start, cut off half-way, with a JSON content type: like a proxy dropping the
        # connection. The charge did happen.
        broken = json.dumps(_with_correlation(outcome.body))[:40]
        return Response(broken, status_code=200, media_type="application/json")
    return JSONResponse(
        _with_correlation(outcome.body), status_code=outcome.status_code, headers=headers
    )


@router.get(
    "",
    response_model=Payment,
    summary="Find the charge made with an Idempotency-Key",
    description="For a caller whose charge request timed out: 404 means nothing was charged.",
    responses=error_responses(404, 409, 422),
)
def find_payment(
    payments: Payments,
    idempotency_key: Annotated[str, Query(alias="idempotencyKey", pattern=ID_PATTERN)],
) -> dict[str, Any]:
    return payments.find_by_idempotency_key(idempotency_key)


@router.get(
    "/{payment_id}",
    response_model=Payment,
    summary="Get a payment",
    responses=error_responses(404, 422),
)
def get_payment(payment_id: PaymentId, payments: Payments) -> dict[str, Any]:
    return payments.get(payment_id)


@router.post(
    "/{payment_id}/refunds",
    status_code=201,
    response_model=Payment,
    summary="Refund a payment in full",
    description="Returns the payment with its `refund`. A retry with the same Idempotency-Key "
    "returns the same refund (header Idempotent-Replayed: true).",
    responses=error_responses(400, 404, 409, 422, 500),
)
def refund_payment(
    payment_id: PaymentId, payments: Payments, idempotency_key: IdempotencyKey = None
) -> JSONResponse:
    payment, replayed = payments.refund(payment_id, _require(idempotency_key))
    headers = {REPLAYED_HEADER: "true"} if replayed else None
    return JSONResponse(Payment(**payment).model_dump(mode="json"), 201, headers=headers)
