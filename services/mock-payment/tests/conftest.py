from datetime import UTC, datetime, timedelta

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app.dependencies import get_payment_service
from app.main import create_app
from app.payments import PaymentService
from app.repository import PaymentRepository
from tests.cfn import payments_table_definition


@pytest.fixture(autouse=True)
def fake_aws_credentials(monkeypatch):
    """Fake credentials for every test, so nothing can ever reach a real AWS account."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")


@pytest.fixture
def table():
    """The table exactly as template.yaml defines it, in moto."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="eu-west-1")
        yield dynamodb.create_table(TableName="test-payments", **payments_table_definition())


@pytest.fixture
def repo(table):
    return PaymentRepository(table)


class Clock:
    """A clock tests can move forward: clock.advance(seconds=61)."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class Sleeps:
    """Records requested sleeps instead of sleeping; `on_sleep` lets a test look around then."""

    def __init__(self) -> None:
        self.calls: list[float] = []
        self.on_sleep = None

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        if self.on_sleep:
            self.on_sleep()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def sleeps():
    return Sleeps()


@pytest.fixture
def make_service(repo, clock, sleeps):
    def _make(**kwargs) -> PaymentService:
        return PaymentService(repo, clock=clock, sleep=sleeps, **kwargs)

    return _make


@pytest.fixture
def service(make_service):
    return make_service()


@pytest.fixture
def app(service):
    application = create_app()
    application.dependency_overrides[get_payment_service] = lambda: service
    return application


@pytest.fixture
def use_service(app):
    """use_service(make_service(failure_rate=1)) swaps the service behind the API."""

    def _use(service: PaymentService) -> None:
        app.dependency_overrides[get_payment_service] = lambda: service

    return _use


@pytest.fixture
def client(app):
    return TestClient(app)
