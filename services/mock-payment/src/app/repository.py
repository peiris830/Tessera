"""DynamoDB access for the payments table. The only module that talks to DynamoDB.

Two kinds of item share one table:

  item                PK                    SK         attributes
  payment             PAYMENT#<paymentId>   PAYMENT    reservationId, amountMinor, currency,
                                                       paymentMethod, status, declineCode,
                                                       createdAt, refundId, refundKey,
                                                       refundedAt
  charge key record   IDEMPOTENCY#<key>     CHARGE     requestHash, state, lockedUntil,
                                                       paymentId, responseStatus, responseBody

A charge key record remembers what happened to one Idempotency-Key: IN_PROGRESS while the
first request runs, then COMPLETED with the response it returned, so a retry gets the same
response instead of a second charge.

Every item has `expiresAt` (Unix seconds). The table's TTL setting deletes items some time
after that moment (usually within a few days), at no cost, so old test payments clean
themselves up.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

RETENTION = timedelta(days=30)

IN_PROGRESS = "IN_PROGRESS"
COMPLETED = "COMPLETED"


def to_iso(value: datetime) -> str:
    """UTC, second precision, 'Z' suffix."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def payment_key(payment_id: str) -> dict[str, str]:
    return {"PK": f"PAYMENT#{payment_id}", "SK": "PAYMENT"}


def charge_key(idempotency_key: str) -> dict[str, str]:
    return {"PK": f"IDEMPOTENCY#{idempotency_key}", "SK": "CHARGE"}


def expires_at(now: datetime) -> int:
    return int((now + RETENTION).timestamp())


@dataclass(frozen=True)
class ChargeRecord:
    request_hash: str
    state: str
    payment_id: str | None
    response_status: int | None
    response_body: dict[str, Any] | None


def _condition_failed(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


class PaymentRepository:
    def __init__(self, table: Any) -> None:
        self._table = table  # a boto3 DynamoDB Table resource
        self._client = table.meta.client

    # ---------------------------------------------------------------- charge keys

    def claim_charge_key(
        self, idempotency_key: str, request_hash: str, now: datetime, lock_for: timedelta
    ) -> ChargeRecord | None:
        """Mark the key IN_PROGRESS for this request. Returns None if this request now owns it,
        or the existing record if another request got there first.

        A lock that outlived `lock_for` belongs to a request that crashed half-way; a retry with
        the same body may take it over (nothing was charged: charging and completing the
        record happen in one transaction)."""
        try:
            self._table.put_item(
                Item={
                    **charge_key(idempotency_key),
                    "requestHash": request_hash,
                    "state": IN_PROGRESS,
                    "lockedUntil": int((now + lock_for).timestamp()),
                    "expiresAt": expires_at(now),
                },
                ConditionExpression=(
                    "attribute_not_exists(PK) OR "
                    "(#state = :in_progress AND lockedUntil < :now AND requestHash = :hash)"
                ),
                ExpressionAttributeNames={"#state": "state"},  # STATE is a reserved word
                ExpressionAttributeValues={
                    ":in_progress": IN_PROGRESS,
                    ":now": int(now.timestamp()),
                    ":hash": request_hash,
                },
            )
            return None
        except ClientError as error:
            if not _condition_failed(error):
                raise
        existing = self.get_charge_record(idempotency_key)
        if existing is None:
            # Deleted between the put and the read (a failed attempt released it): report it
            # as still running, and the caller's retry will claim it.
            return ChargeRecord(request_hash, IN_PROGRESS, None, None, None)
        return existing

    def get_charge_record(self, idempotency_key: str) -> ChargeRecord | None:
        item = self._table.get_item(Key=charge_key(idempotency_key), ConsistentRead=True).get(
            "Item"
        )
        if not item:
            return None
        body = item.get("responseBody")
        return ChargeRecord(
            request_hash=item["requestHash"],
            state=item["state"],
            payment_id=item.get("paymentId"),
            response_status=int(item["responseStatus"]) if "responseStatus" in item else None,
            response_body=json.loads(body) if body else None,
        )

    def release_charge_key(self, idempotency_key: str) -> None:
        """Forget an attempt that charged nothing (simulated provider error), so a retry with
        the same key runs again instead of replaying the error."""
        self._table.delete_item(
            Key=charge_key(idempotency_key),
            ConditionExpression="#state = :in_progress",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":in_progress": IN_PROGRESS},
        )

    def record_charge(
        self,
        idempotency_key: str,
        payment: dict[str, Any],
        response_status: int,
        response_body: dict[str, Any],
        now: datetime,
    ) -> None:
        """Store the payment and complete its key record in one transaction: either both are
        written or neither, so a lookup never finds a completed key without its payment."""
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self._table.name,
                        "Item": {
                            **payment_key(payment["paymentId"]),
                            **{k: v for k, v in payment.items() if v is not None},
                            "expiresAt": expires_at(now),
                        },
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": charge_key(idempotency_key),
                        "UpdateExpression": (
                            "SET #state = :completed, paymentId = :payment_id, "
                            "responseStatus = :status, responseBody = :body"
                        ),
                        "ConditionExpression": "#state = :in_progress",
                        "ExpressionAttributeNames": {"#state": "state"},
                        "ExpressionAttributeValues": {
                            ":completed": COMPLETED,
                            ":in_progress": IN_PROGRESS,
                            ":payment_id": payment["paymentId"],
                            ":status": response_status,
                            ":body": json.dumps(response_body, separators=(",", ":")),
                        },
                    }
                },
            ]
        )

    # ---------------------------------------------------------------- payments

    def get_payment(self, payment_id: str) -> dict[str, Any] | None:
        item = self._table.get_item(Key=payment_key(payment_id), ConsistentRead=True).get("Item")
        return _payment_from_item(item) if item else None

    def refund(
        self, payment_id: str, refund_id: str, idempotency_key: str, now: datetime
    ) -> dict[str, Any] | None:
        """SUCCEEDED -> REFUNDED, atomically. Returns the refunded payment, or None if the
        payment doesn't exist or isn't SUCCEEDED (the caller reads it to find out which)."""
        try:
            result = self._table.update_item(
                Key=payment_key(payment_id),
                UpdateExpression=(
                    "SET #status = :refunded, refundId = :refund_id, refundKey = :key, "
                    "refundedAt = :now"
                ),
                ConditionExpression="#status = :succeeded",  # also fails if the item is missing
                ExpressionAttributeNames={"#status": "status"},  # STATUS is a reserved word
                ExpressionAttributeValues={
                    ":refunded": "REFUNDED",
                    ":succeeded": "SUCCEEDED",
                    ":refund_id": refund_id,
                    ":key": idempotency_key,
                    ":now": to_iso(now),
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if _condition_failed(error):
                return None
            raise
        return _payment_from_item(result["Attributes"])


def _payment_from_item(item: dict[str, Any]) -> dict[str, Any]:
    payment = {
        "paymentId": item["paymentId"],
        "reservationId": item["reservationId"],
        "amountMinor": int(item["amountMinor"]),  # boto3 returns numbers as Decimal
        "currency": item["currency"],
        "paymentMethod": item["paymentMethod"],
        "status": item["status"],
        "declineCode": item.get("declineCode"),
        "createdAt": item["createdAt"],
        "refund": None,
    }
    if "refundId" in item:
        payment["refund"] = {
            "refundId": item["refundId"],
            "idempotencyKey": item["refundKey"],
            "refundedAt": item["refundedAt"],
        }
    return payment
