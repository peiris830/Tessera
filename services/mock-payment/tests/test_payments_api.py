import json
import uuid
from datetime import timedelta

import pytest

from app.models import ChargeRequest
from app.payments import request_hash
from app.routes import REPLAYED_HEADER
from tests.test_errors import assert_error_body


def body(method="pm_success", **overrides):
    return {
        "reservationId": "res-0001",
        "amountMinor": 2500,
        "currency": "GBP",
        "paymentMethod": method,
        **overrides,
    }


def charge(client, method="pm_success", key=None, **overrides):
    key = key or str(uuid.uuid4())
    headers = {"Idempotency-Key": key}
    return client.post("/v1/payments", json=body(method, **overrides), headers=headers)


def lookup(client, key):
    return client.get("/v1/payments", params={"idempotencyKey": key})


def refund(client, payment_id, key="refund-1"):
    return client.post(f"/v1/payments/{payment_id}/refunds", headers={"Idempotency-Key": key})


# ---------------------------------------------------------------- charges


def test_success_charges_and_returns_the_payment(client):
    response = charge(client, key="key-1")

    assert response.status_code == 201
    payment = response.json()
    assert payment["status"] == "SUCCEEDED"
    assert payment["reservationId"] == "res-0001"
    assert (payment["amountMinor"], payment["currency"]) == (2500, "GBP")
    assert payment["refund"] is None
    assert REPLAYED_HEADER not in response.headers
    assert client.get(f"/v1/payments/{payment['paymentId']}").json() == payment


def test_idempotency_key_is_required(client):
    response = client.post("/v1/payments", json=body())

    assert_error_body(response, 400, "IDEMPOTENCY_KEY_REQUIRED")


def test_malformed_idempotency_key_is_rejected(client):
    response = charge(client, key="has spaces")

    assert_error_body(response, 400, "INVALID_IDEMPOTENCY_KEY")


@pytest.mark.parametrize(
    "overrides",
    [
        {"paymentMethod": "4242424242424242"},  # a card number is not a test method
        {"amountMinor": 0},
        {"amountMinor": 12.5},
        {"currency": "JPY"},
        {"reservationId": ""},
        {"cardNumber": "4242424242424242"},  # unknown fields are refused, not ignored
    ],
)
def test_invalid_charges_are_rejected(client, overrides):
    assert_error_body(charge(client, **overrides), 422, "VALIDATION_ERROR")


def test_retry_with_the_same_key_replays_without_charging_again(client, table):
    first = charge(client, key="key-1")
    second = charge(client, key="key-1")

    assert second.status_code == 201
    assert second.json() == first.json()
    assert second.headers[REPLAYED_HEADER] == "true"
    payments = [i for i in table.scan()["Items"] if i["SK"] == "PAYMENT"]
    assert len(payments) == 1


def test_same_key_with_a_different_request_is_refused(client):
    charge(client, key="key-1")

    response = charge(client, key="key-1", amountMinor=9999)

    assert_error_body(response, 422, "IDEMPOTENCY_KEY_REUSED")


def test_same_key_while_the_first_request_runs_is_409(client, repo, clock):
    request = ChargeRequest(**body())
    repo.claim_charge_key("key-1", request_hash(request), clock(), timedelta(seconds=60))

    assert_error_body(charge(client, key="key-1"), 409, "PAYMENT_IN_PROGRESS")
    assert_error_body(lookup(client, "key-1"), 409, "PAYMENT_IN_PROGRESS")


def test_a_lock_left_by_a_crashed_request_can_be_taken_over(client, repo, clock):
    request = ChargeRequest(**body())
    repo.claim_charge_key("key-1", request_hash(request), clock(), timedelta(seconds=60))
    clock.advance(seconds=61)

    assert charge(client, key="key-1").status_code == 201


def test_declined_returns_402_and_records_the_decline(client):
    response = charge(client, "pm_declined", key="key-1")

    assert_error_body(response, 402, "CARD_DECLINED")
    found = lookup(client, "key-1").json()
    assert (found["status"], found["declineCode"]) == ("DECLINED", "card_declined")


def test_a_replayed_decline_carries_the_new_correlation_id(client):
    charge(client, "pm_declined", key="key-1")

    replay = charge(client, "pm_declined", key="key-1")

    assert_error_body(replay, 402, "CARD_DECLINED")  # body and header IDs match
    assert replay.headers[REPLAYED_HEADER] == "true"


def test_insufficient_funds_returns_402(client):
    assert_error_body(charge(client, "pm_insufficient_funds"), 402, "INSUFFICIENT_FUNDS")


def test_slow_charges_after_a_delay(client, sleeps):
    response = charge(client, "pm_slow")

    assert response.status_code == 201
    assert sleeps.calls == [3]


def test_timeout_charges_first_then_holds_the_response_back(client, sleeps, repo):
    seen_during_delay = {}
    sleeps.on_sleep = lambda: seen_during_delay.update(record=repo.get_charge_record("key-1"))

    response = charge(client, "pm_timeout", key="key-1")

    assert response.status_code == 201
    assert sleeps.calls == [12]
    assert seen_during_delay["record"].state == "COMPLETED"  # charged before the delay
    assert lookup(client, "key-1").json()["status"] == "SUCCEEDED"


def test_error_returns_500_and_charges_nothing(client):
    response = charge(client, "pm_error", key="key-1")

    assert_error_body(response, 500, "PROVIDER_ERROR")
    assert_error_body(lookup(client, "key-1"), 404, "PAYMENT_NOT_FOUND")
    # Nothing was remembered, so a retry runs again (and fails again, as asked).
    assert_error_body(charge(client, "pm_error", key="key-1"), 500, "PROVIDER_ERROR")


def test_malformed_charges_but_returns_a_broken_body(client):
    response = charge(client, "pm_malformed", key="key-1")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    with pytest.raises(json.JSONDecodeError):
        json.loads(response.text)
    assert lookup(client, "key-1").json()["status"] == "SUCCEEDED"
    retry = charge(client, "pm_malformed", key="key-1")
    assert (retry.status_code, retry.json()["status"]) == (201, "SUCCEEDED")


def test_failure_rate_fails_charges_at_random(client, make_service, use_service):
    use_service(make_service(failure_rate=0.3, chance=lambda: 0.1))
    assert_error_body(charge(client, key="key-1"), 500, "PROVIDER_ERROR")
    assert_error_body(lookup(client, "key-1"), 404, "PAYMENT_NOT_FOUND")

    use_service(make_service(failure_rate=0.3, chance=lambda: 0.5))
    assert charge(client, key="key-1").status_code == 201


# ---------------------------------------------------------------- lookups


def test_lookup_of_an_unused_key_is_404(client):
    assert_error_body(lookup(client, "never-used"), 404, "PAYMENT_NOT_FOUND")


def test_unknown_payment_is_404(client):
    assert_error_body(client.get(f"/v1/payments/{uuid.uuid4()}"), 404, "PAYMENT_NOT_FOUND")


# ---------------------------------------------------------------- refunds


def test_refund_marks_the_payment_refunded(client):
    payment_id = charge(client).json()["paymentId"]

    response = refund(client, payment_id)

    assert response.status_code == 201
    refunded = response.json()
    assert refunded["status"] == "REFUNDED"
    assert refunded["refund"]["idempotencyKey"] == "refund-1"
    assert client.get(f"/v1/payments/{payment_id}").json() == refunded


def test_refund_retry_with_the_same_key_returns_the_same_refund(client):
    payment_id = charge(client).json()["paymentId"]
    first = refund(client, payment_id)

    second = refund(client, payment_id)

    assert second.status_code == 201
    assert second.json()["refund"] == first.json()["refund"]
    assert second.headers[REPLAYED_HEADER] == "true"


def test_second_refund_with_another_key_is_409(client):
    payment_id = charge(client).json()["paymentId"]
    refund(client, payment_id, key="refund-1")

    assert_error_body(refund(client, payment_id, key="refund-2"), 409, "ALREADY_REFUNDED")


def test_a_declined_payment_cannot_be_refunded(client):
    charge(client, "pm_declined", key="key-1")
    payment_id = lookup(client, "key-1").json()["paymentId"]

    assert_error_body(refund(client, payment_id), 409, "PAYMENT_NOT_REFUNDABLE")


def test_refund_of_an_unknown_payment_is_404(client):
    assert_error_body(refund(client, str(uuid.uuid4())), 404, "PAYMENT_NOT_FOUND")


def test_refund_needs_an_idempotency_key(client):
    payment_id = charge(client).json()["paymentId"]

    response = client.post(f"/v1/payments/{payment_id}/refunds")

    assert_error_body(response, 400, "IDEMPOTENCY_KEY_REQUIRED")


def test_failure_rate_fails_refunds_without_refunding(client, make_service, use_service):
    payment_id = charge(client).json()["paymentId"]
    use_service(make_service(failure_rate=1, chance=lambda: 0.5))

    assert_error_body(refund(client, payment_id), 500, "PROVIDER_ERROR")
    assert client.get(f"/v1/payments/{payment_id}").json()["status"] == "SUCCEEDED"


# ---------------------------------------------------------------- storage


def test_every_item_expires_after_30_days(client, table, clock):
    payment_id = charge(client).json()["paymentId"]
    refund(client, payment_id)

    items = table.scan()["Items"]

    assert {i["SK"] for i in items} == {"PAYMENT", "CHARGE"}
    expected = int((clock() + timedelta(days=30)).timestamp())
    assert all(int(i["expiresAt"]) == expected for i in items)
