"""/v1/cover-photos: organisers search Unsplash for event cover photos.

The server proxies the search so the Unsplash key never reaches the browser and only signed-in
organisers can spend the (small) hourly Unsplash allowance.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.auth import OrganiserCaller
from app.dependencies import Unsplash
from app.errors import APIError, error_responses
from app.models import Cover, CoverSearchPage
from app.unsplash import CoverServiceUnavailableError, PhotoNotFoundError, UnsplashClient

router = APIRouter(prefix="/v1/cover-photos", tags=["cover photos"])


@router.get("", response_model=CoverSearchPage, responses=error_responses(401, 403, 422, 503))
def search_cover_photos(
    caller: OrganiserCaller,
    unsplash: Unsplash,
    query: Annotated[str, Query(min_length=1, max_length=100)],
    page: Annotated[int, Query(ge=1, le=50)] = 1,
) -> CoverSearchPage:
    """Landscape photos from Unsplash matching `query` (24 per page). Credit the photographer
    wherever a photo is shown."""
    if not query.strip():
        raise APIError(422, "VALIDATION_ERROR", "query.query: must not be blank")
    try:
        return unsplash.search(query.strip(), page)
    except CoverServiceUnavailableError as exc:
        raise cover_service_unavailable() from exc


def lookup_cover(unsplash: UnsplashClient, photo_id: str) -> tuple[Cover, str]:
    """The cover for a photo ID chosen by an organiser, plus its download-ping URL."""
    try:
        return unsplash.get_photo(photo_id)
    except PhotoNotFoundError as exc:
        # Phrased like a validation error so the form shows it under the cover field.
        raise APIError(
            422, "VALIDATION_ERROR", "body.coverPhotoId: Unsplash has no photo with this ID"
        ) from exc
    except CoverServiceUnavailableError as exc:
        raise cover_service_unavailable() from exc


def cover_service_unavailable() -> APIError:
    return APIError(
        503,
        "COVER_SERVICE_UNAVAILABLE",
        "Cover photos are unavailable right now; try again later or keep the generated cover",
    )
