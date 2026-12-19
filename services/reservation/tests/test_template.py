"""Policy-as-tests for template.yaml: security and cost rules that must not regress."""

import importlib

from app.repository import BY_USER
from tests.cfn import load_template, resource

# Exactly the AWS calls the app makes (transaction items are authorised as
# their own Update/Put/Delete actions). A new call fails this test until the policy is updated.
EXPECTED_ACTIONS = {
    "dynamodb:GetItem",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:Query",
    "execute-api:Invoke",  # Mock Payment (app/payments.py)
}


def function_props() -> dict:
    return resource("ReservationFunction")["Properties"]


def policy_statements() -> list[dict]:
    return [s for policy in function_props()["Policies"] for s in policy["Statement"]]


def test_function_policy_is_least_privilege():
    statements = policy_statements()
    actions = {a for s in statements for a in s["Action"]}

    assert actions == EXPECTED_ACTIONS  # no Scan, no SSM, no other tables
    for statement in statements:
        assert statement["Effect"] == "Allow"
        assert "*" not in statement["Action"]
        assert statement["Resource"] != "*"


def test_only_the_mock_payment_payment_routes_can_be_invoked():
    [statement] = [s for s in policy_statements() if "execute-api:Invoke" in s["Action"]]

    assert statement["Action"] == ["execute-api:Invoke"]
    resource_arn = statement["Resource"]["!Sub"]
    assert ":${MockPaymentApiId}/*/*/v1/payments*" in resource_arn  # one API, payment paths only
    assert resource_arn.startswith("arn:${AWS::Partition}:execute-api:${AWS::Region}:")


def test_query_is_the_only_action_on_the_index():
    index_statements = [s for s in policy_statements() if "/index/" in str(s["Resource"])]

    assert [s["Action"] for s in index_statements] == [["dynamodb:Query"]]
    assert index_statements[0]["Resource"]["!Sub"].endswith(f"/index/{BY_USER}")


def test_handler_setting_points_at_real_lambda_entry_point():
    module_name, attr = function_props()["Handler"].rsplit(".", 1)

    assert function_props()["CodeUri"] == "src/"
    assert callable(getattr(importlib.import_module(module_name), attr))
    assert function_props()["Runtime"] == "python3.12"


def test_function_gets_the_settings_the_app_reads():
    env = function_props()["Environment"]["Variables"]

    assert env["RESERVATIONS_TABLE_NAME"] == {"!Ref": "ReservationsTable"}
    assert env["CATALOGUE_API_URL"] == {"!Ref": "CatalogueApiUrl"}
    assert env["HOLD_MINUTES"] == {"!Ref": "HoldMinutes"}
    assert env["MOCK_PAYMENT_API_URL"] == {"!Ref": "MockPaymentApiUrl"}
    params = load_template()["Parameters"]
    assert params["CatalogueApiUrl"]["Default"] == "/tessera/dev/catalogue/api-url"
    assert params["MockPaymentApiUrl"]["Default"] == "/tessera/dev/mock-payment/api-url"
    assert params["MockPaymentApiId"]["Default"] == "/tessera/dev/mock-payment/api-id"
    assert params["HoldMinutes"]["Default"] == 10


def test_table_keys_and_index_match_the_repository():
    props = resource("ReservationsTable")["Properties"]

    assert [k["AttributeName"] for k in props["KeySchema"]] == ["PK", "SK"]
    assert [i["IndexName"] for i in props["GlobalSecondaryIndexes"]] == [BY_USER]


def test_table_is_on_demand_with_point_in_time_recovery():
    props = resource("ReservationsTable")["Properties"]

    assert props["BillingMode"] == "PAY_PER_REQUEST"
    assert props["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True


def test_every_log_group_has_a_retention_limit():
    log_groups = [
        r for r in load_template()["Resources"].values() if r["Type"] == "AWS::Logs::LogGroup"
    ]

    assert len(log_groups) == 2
    assert all("RetentionInDays" in g["Properties"] for g in log_groups)


def test_only_health_and_preflight_skip_the_jwt_authorizer():
    api = resource("ReservationApi")["Properties"]
    events = function_props()["Events"]
    public = {
        (e["Properties"]["Method"], e["Properties"]["Path"])
        for e in events.values()
        if e["Properties"].get("Auth", {}).get("Authorizer") == "NONE"
    }

    assert api["Auth"]["DefaultAuthorizer"] == "CognitoJwt"
    assert public == {("GET", "/v1/health"), ("OPTIONS", "/v1/{proxy+}")}
    assert events["Api"]["Properties"].get("Auth") is None  # catch-all uses the default


def test_public_routes_match_the_apps_public_operations():
    from app.main import PUBLIC_OPERATIONS

    template_paths = {
        (e["Properties"]["Method"], e["Properties"]["Path"])
        for e in function_props()["Events"].values()
        if e["Properties"].get("Auth", {}).get("Authorizer") == "NONE"
        and e["Properties"]["Method"] != "OPTIONS"
    }
    assert template_paths == PUBLIC_OPERATIONS


def test_cors_allows_only_listed_origins_and_needed_headers():
    cors = resource("ReservationApi")["Properties"]["CorsConfiguration"]
    origins_param = load_template()["Parameters"]["AllowedOrigins"]

    assert cors["AllowOrigins"] == {"!Ref": "AllowedOrigins"}
    assert origins_param["Default"] == "http://localhost:5173"
    assert set(cors["AllowHeaders"]) == {"authorization", "content-type", "x-correlation-id"}
    assert {"x-correlation-id", "location"} <= set(cors["ExposeHeaders"])
    assert cors["AllowCredentials"] is False


def test_api_is_throttled():
    settings = resource("ReservationApi")["Properties"]["DefaultRouteSettings"]

    assert settings["ThrottlingRateLimit"] > 0
    assert settings["ThrottlingBurstLimit"] > 0


def test_access_log_format_contains_no_ip_or_user_identity():
    log_format = resource("ReservationApi")["Properties"]["AccessLogSettings"]["Format"]

    for forbidden in ("sourceIp", "identity", "claims", "principalId"):
        assert forbidden not in log_format


def test_stack_publishes_its_url_for_other_services():
    props = resource("ReservationApiUrlParameter")["Properties"]

    assert props["Name"] == {"!Sub": "/tessera/${Env}/reservation/api-url"}


def test_timeout_leaves_room_for_a_retried_payment_call_but_not_api_gateways_limit():
    from app.payments import TIMEOUT_SECONDS

    timeout = function_props()["Timeout"]
    assert 2 * TIMEOUT_SECONDS + 5 <= timeout < 30
