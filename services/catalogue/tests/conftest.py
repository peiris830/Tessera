import uuid
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app.auth import Caller, get_caller
from app.dependencies import get_repository, get_unsplash
from app.main import create_app
from app.models import Cover, CoverSearchPage, Currency, Event, EventStatus, Price, Venue
from app.repository import EventRepository
from app.unsplash import CoverServiceUnavailableError, PhotoNotFoundError
from tests.cfn import events_table_definition

# Synthetic callers. ORGANISER owns events made by make_event() unless told otherwise.
ATTENDEE = Caller(user_id="att-0001", groups=frozenset({"attendee"}))
ORGANISER = Caller(user_id="org-0001", groups=frozenset({"organiser"}))
OTHER_ORGANISER = Caller(user_id="org-0002", groups=frozenset({"organiser"}))


@pytest.fixture(autouse=True)
def fake_aws_credentials(monkeypatch):
    """Fake credentials for every test, so nothing can ever reach a real AWS account."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")


def create_events_table(dynamodb, name: str):
    """Create the table from template.yaml's own definition: one source of truth, so the
    table moto builds in tests is exactly the table CloudFormation builds on AWS."""
    return dynamodb.create_table(TableName=name, **events_table_definition())


@pytest.fixture
def repo():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="eu-west-1")
        yield EventRepository(create_events_table(dynamodb, "test-events"))


def make_cover(photo_id: str = "photo-aaa") -> Cover:
    return Cover(
        photo_id=photo_id,
        url=f"https://images.unsplash.com/{photo_id}?ixid=x",
        alt="A synthetic stage",
        color="#334455",
        photographer_name="Synthetic Photographer",
        photographer_url="https://unsplash.com/@synthetic?utm_source=tessera&utm_medium=referral",
    )


class FakeUnsplash:
    """Stands in for UnsplashClient in API tests: known photos, recorded calls, and a switch
    to simulate Unsplash being unavailable."""

    def __init__(self) -> None:
        self.photos = {pid: make_cover(pid) for pid in ("photo-aaa", "photo-bbb")}
        self.available = True
        self.lookups: list[str] = []
        self.downloads: list[str] = []
        self.searches: list[tuple[str, int]] = []

    def _check(self) -> None:
        if not self.available:
            raise CoverServiceUnavailableError("simulated outage")

    def search(self, query: str, page: int) -> CoverSearchPage:
        self._check()
        self.searches.append((query, page))
        return CoverSearchPage(items=list(self.photos.values()), page=page, total_pages=1)

    def get_photo(self, photo_id: str) -> tuple[Cover, str]:
        self._check()
        self.lookups.append(photo_id)
        if photo_id not in self.photos:
            raise PhotoNotFoundError(photo_id)
        return self.photos[photo_id], f"https://api.unsplash.com/photos/{photo_id}/download"

    def track_download(self, download_location: str) -> None:
        self.downloads.append(download_location)


@pytest.fixture
def unsplash():
    return FakeUnsplash()


@pytest.fixture
def app(repo, unsplash):
    application = create_app()
    application.dependency_overrides[get_repository] = lambda: repo
    application.dependency_overrides[get_unsplash] = lambda: unsplash
    # Stands in for API Gateway's verified JWT claims. Default: a signed-in attendee.
    application.dependency_overrides[get_caller] = lambda: ATTENDEE
    return application


@pytest.fixture
def act_as(app):
    """act_as(ORGANISER) switches the caller; act_as(None) means no identity (-> 401)."""

    def _act_as(caller: Caller | None) -> None:
        if caller is None:
            app.dependency_overrides.pop(get_caller, None)  # real extraction: no claims
        else:
            app.dependency_overrides[get_caller] = lambda: caller

    return _act_as


@pytest.fixture
def client(app):
    return TestClient(app)


GBP_25 = Price(amount_minor=2500, currency=Currency.GBP)


def make_event(
    *,
    starts_in: timedelta = timedelta(days=7),
    status: EventStatus = EventStatus.PUBLISHED,
    title: str = "Synthetic Jazz Night",
    organiser_id: str = "org-0001",
    price: Price | None = GBP_25,
) -> Event:
    now = datetime.now(UTC)
    return Event(
        event_id=str(uuid.uuid4()),
        organiser_id=organiser_id,
        title=title,
        description="A synthetic test event.",
        venue=Venue(name="Test Hall", city="Testville"),
        starts_at=now + starts_in,
        capacity=100,
        price=price,
        status=status,
        created_at=now,
        updated_at=now,
    )
