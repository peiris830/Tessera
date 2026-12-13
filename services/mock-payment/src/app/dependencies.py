"""FastAPI dependencies.

Routes ask for the PaymentService via `Depends(get_payment_service)`, so tests can swap in one
backed by moto with a fake clock and no real sleeping (`app.dependency_overrides`).
"""

import os
from functools import lru_cache
from typing import Annotated

import boto3
from fastapi import Depends

from app.payments import PaymentService
from app.repository import PaymentRepository


@lru_cache
def get_payment_service() -> PaymentService:
    # Created once per Lambda execution environment and reused across warm invocations.
    table = boto3.resource("dynamodb").Table(os.environ["PAYMENTS_TABLE_NAME"])
    return PaymentService(
        PaymentRepository(table), failure_rate=float(os.environ.get("FAILURE_RATE", "0"))
    )


Payments = Annotated[PaymentService, Depends(get_payment_service)]
