"""FastAPI dependencies.

Routes ask for a HoldService via `Depends(get_hold_service)` instead of creating one, so tests
can swap in one backed by moto, a fake Catalogue and a controllable clock
(`app.dependency_overrides`); likewise a fake Mock Payment via `get_payment_client`.
"""

import os
from datetime import timedelta
from functools import lru_cache
from typing import Annotated

import boto3
from fastapi import Depends

from app.catalogue import CatalogueClient
from app.confirmations import ConfirmService
from app.holds import HoldService
from app.payments import PaymentClient
from app.repository import ReservationRepository


@lru_cache
def get_hold_service() -> HoldService:
    # Created once per Lambda execution environment and reused across warm invocations,
    # which also reuses the underlying HTTPS connection to DynamoDB.
    table = boto3.resource("dynamodb").Table(os.environ["RESERVATIONS_TABLE_NAME"])
    return HoldService(
        repo=ReservationRepository(table),
        catalogue=CatalogueClient(os.environ["CATALOGUE_API_URL"]),
        hold_duration=timedelta(minutes=int(os.environ.get("HOLD_MINUTES", "10"))),
    )


Holds = Annotated[HoldService, Depends(get_hold_service)]


@lru_cache
def get_payment_client() -> PaymentClient:
    session = boto3.Session()
    return PaymentClient(
        os.environ["MOCK_PAYMENT_API_URL"],
        region=session.region_name or os.environ["AWS_REGION"],
        # The Lambda role's credentials; botocore refreshes them when they rotate.
        credentials=session.get_credentials(),
    )


def get_confirm_service(
    holds: Holds, payments: Annotated[PaymentClient, Depends(get_payment_client)]
) -> ConfirmService:
    return ConfirmService(holds, payments)


Confirmations = Annotated[ConfirmService, Depends(get_confirm_service)]
