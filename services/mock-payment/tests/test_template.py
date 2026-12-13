"""Policy-as-tests for template.yaml: security and cost rules that must not regress."""

import importlib

from tests.cfn import load_template, resource

# Exactly the DynamoDB calls app/repository.py makes (the transaction's items are authorised as
# their own Put and Update). A new call fails this test until the policy is updated.
EXPECTED_DYNAMODB_ACTIONS = {
    "dynamodb:GetItem",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
}


def function_props() -> dict:
    return resource("MockPaymentFunction")["Properties"]


def test_function_policy_is_least_privilege():
    statements = [s for policy in function_props()["Policies"] for s in policy["Statement"]]

    assert {a for s in statements for a in s["Action"]} == EXPECTED_DYNAMODB_ACTIONS
    for statement in statements:
        assert statement["Effect"] == "Allow"
        assert statement["Resource"] == {"!GetAtt": "PaymentsTable.Arn"}


def test_handler_setting_points_at_real_lambda_entry_point():
    module_name, attr = function_props()["Handler"].rsplit(".", 1)

    assert function_props()["CodeUri"] == "src/"
    assert callable(getattr(importlib.import_module(module_name), attr))
    assert function_props()["Runtime"] == "python3.12"


def test_function_outlasts_the_simulated_timeout():
    from app.payments import PaymentService

    held_back = PaymentService.__init__.__kwdefaults__["timeout_seconds"]
    assert held_back + 5 <= function_props()["Timeout"] < 30  # HTTP APIs give up at 30 s


def test_function_gets_the_settings_the_app_reads():
    env = function_props()["Environment"]["Variables"]

    assert env["PAYMENTS_TABLE_NAME"] == {"!Ref": "PaymentsTable"}
    assert env["FAILURE_RATE"] == {"!Ref": "FailureRate"}
    assert load_template()["Parameters"]["FailureRate"]["Default"] == 0


def test_every_route_requires_iam_and_nothing_opts_out():
    auth = resource("MockPaymentApi")["Properties"]["Auth"]
    events = function_props()["Events"]

    assert auth == {"EnableIamAuthorizer": True, "DefaultAuthorizer": "AWS_IAM"}
    assert [e["Properties"]["Path"] for e in events.values()] == ["/v1/{proxy+}"]
    assert all("Auth" not in e["Properties"] for e in events.values())


def test_no_cors_because_browsers_never_call_it():
    assert "CorsConfiguration" not in resource("MockPaymentApi")["Properties"]


def test_table_is_on_demand_with_ttl_and_point_in_time_recovery():
    props = resource("PaymentsTable")["Properties"]

    assert props["BillingMode"] == "PAY_PER_REQUEST"
    assert props["TimeToLiveSpecification"] == {"AttributeName": "expiresAt", "Enabled": True}
    assert props["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True


def test_every_log_group_has_a_retention_limit():
    log_groups = [
        r for r in load_template()["Resources"].values() if r["Type"] == "AWS::Logs::LogGroup"
    ]

    assert len(log_groups) == 2
    assert all("RetentionInDays" in g["Properties"] for g in log_groups)


def test_api_is_throttled():
    settings = resource("MockPaymentApi")["Properties"]["DefaultRouteSettings"]

    assert settings["ThrottlingRateLimit"] > 0
    assert settings["ThrottlingBurstLimit"] > 0


def test_access_log_format_contains_no_caller_identity():
    log_format = resource("MockPaymentApi")["Properties"]["AccessLogSettings"]["Format"]

    for forbidden in ("sourceIp", "identity", "principalId"):
        assert forbidden not in log_format


def test_stack_publishes_url_and_api_id_for_callers():
    url = resource("MockPaymentApiUrlParameter")["Properties"]
    api_id = resource("MockPaymentApiIdParameter")["Properties"]

    assert url["Name"] == {"!Sub": "/tessera/${Env}/mock-payment/api-url"}
    assert api_id["Name"] == {"!Sub": "/tessera/${Env}/mock-payment/api-id"}
    assert api_id["Value"] == {"!Ref": "MockPaymentApi"}
