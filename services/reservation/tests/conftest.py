import uuid
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app.auth import Caller, get_caller
from app.catalogue import CatalogueEvent, CatalogueUnavailableError
from app.dependencies import get_hold_service
from app.holds import HoldService
from app.main import create_app
from app.repository import ReservationRepository
from tests.cfn import reservations_table_definition

# Synthetic callers.
ATTENDEE = Caller(user_id="att-0001", groups=frozenset({"attendee"}))
OTHER_ATTENDEE = Caller(user_id="att-0002", groups=frozenset({"attendee"}))
ORGANISER = Caller(user_id="org-0001", groups=frozenset({"organiser"}))

HOLD = timedelta(minutes=10)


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
        yield dynamodb.create_table(
            TableName="test-reservations", **reservations_table_definition()
        )


@pytest.fixture
def repo(table):
    return ReservationRepository(table)


class FakeCatalogue:
    """Stands in for CatalogueClient: known events, a call count, and an outage switch."""

    def __init__(self) -> None:
        self.events: dict[str, CatalogueEvent] = {}
        self.available = True
        self.calls = 0

    def add(
        self, *, capacity: int = 100, status: str = "PUBLISHED", starts_in=timedelta(days=7)
    ) -> str:
        event_id = str(uuid.uuid4())
        self.events[event_id] = CatalogueEvent(
            event_id=event_id,
            status=status,
            capacity=capacity,
            starts_at=(datetime.now(UTC) + starts_in).replace(microsecond=0),
        )
        return event_id

    def get_event(self, event_id: str) -> CatalogueEvent | None:
        self.calls += 1
        if not self.available:
            raise CatalogueUnavailableError("simulated outage")
        return self.events.get(event_id)


@pytest.fixture
def catalogue():
    return FakeCatalogue()


class Clock:
    """A clock tests can move forward: clock.advance(minutes=11) to let holds expire."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def holds(repo, catalogue, clock):
    return HoldService(repo, catalogue, HOLD, clock=clock, sleep=lambda _: None)


@pytest.fixture
def app(holds):
    application = create_app()
    application.dependency_overrides[get_hold_service] = lambda: holds
    # Stands in for API Gateway's verified JWT claims. Default: a signed-in attendee.
    application.dependency_overrides[get_caller] = lambda: ATTENDEE
    return application


@pytest.fixture
def act_as(app):
    """act_as(OTHER_ATTENDEE) switches the caller; act_as(None) means no identity (-> 401)."""

    def _act_as(caller: Caller | None) -> None:
        if caller is None:
            app.dependency_overrides.pop(get_caller, None)  # real extraction: no claims
        else:
            app.dependency_overrides[get_caller] = lambda: caller

    return _act_as


@pytest.fixture
def client(app):
    return TestClient(app)
