"""FastAPI dependencies.

Routes ask for an EventRepository via `Depends(get_repository)` instead of creating one, so
tests can swap in a repository backed by moto (`app.dependency_overrides`). The Unsplash
client works the same way, so tests never reach Unsplash.
"""

import logging
import os
from functools import lru_cache
from typing import Annotated, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends

from app.repository import EventRepository
from app.unsplash import UnsplashClient

logger = logging.getLogger("catalogue")


@lru_cache
def get_repository() -> EventRepository:
    # Created once per Lambda execution environment and reused across warm invocations,
    # which also reuses the underlying HTTPS connection to DynamoDB.
    table = boto3.resource("dynamodb").Table(os.environ["EVENTS_TABLE_NAME"])
    return EventRepository(table)


Repo = Annotated[EventRepository, Depends(get_repository)]


class SsmKey:
    """The Unsplash access key from an SSM SecureString, read on first use and kept in memory.

    SecureString values are encrypted with KMS; `WithDecryption=True` asks SSM to decrypt it
    (the AWS-managed aws/ssm key lets the account's roles do that through SSM, so the Lambda
    needs only ssm:GetParameter on this one parameter). A missing parameter isn't cached:
    the next request tries again, so creating it later works without a redeploy.
    """

    def __init__(self, ssm: Any, name: str) -> None:
        self._ssm = ssm
        self._name = name
        self._value: str | None = None

    def get(self) -> str | None:
        if self._value is None:
            try:
                response = self._ssm.get_parameter(Name=self._name, WithDecryption=True)
                self._value = response["Parameter"]["Value"].strip() or None
            except (ClientError, BotoCoreError) as exc:
                code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else "BotoCore"
                logger.warning("Unsplash key unavailable", extra={"errorCode": code})
        return self._value

    def forget(self) -> None:
        self._value = None


@lru_cache
def get_unsplash() -> UnsplashClient:
    key = SsmKey(boto3.client("ssm"), os.environ["UNSPLASH_ACCESS_KEY_PARAM"])
    return UnsplashClient(key, app_name=os.environ.get("UNSPLASH_APP_NAME", "tessera"))


Unsplash = Annotated[UnsplashClient, Depends(get_unsplash)]
