"""Mock Payment service entry point.

Locally:   uvicorn app.main:app --reload --port 8004 --app-dir src   (no signing needed)
On Lambda: API Gateway checks the caller's SigV4 signature and IAM permission (ADR 0004),
           then Mangum translates the event into an ASGI request for FastAPI.
"""

import logging
import os
import time
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.openapi.utils import get_openapi
from mangum import Mangum

from app.correlation import HEADER, resolve_correlation_id, set_correlation_id
from app.errors import error_response, register_error_handlers
from app.logging_config import configure_logging
from app.routes import router as payments_router

SERVICE_NAME = "mock-payment"
logger = logging.getLogger(SERVICE_NAME)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Tessera Mock Payment API",
        version="0.1.0",
        description=(
            "Sandbox payment provider for Reservation: test payment methods, idempotent "
            "charges and refunds. Internal: every request must be signed with AWS SigV4."
        ),
    )
    register_error_handlers(app)
    _document_iam_security(app)

    @app.middleware("http")
    async def correlation_and_access_log(request: Request, call_next) -> Response:
        correlation_id = resolve_correlation_id(request.headers.get(HEADER))
        set_correlation_id(correlation_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Last line of defence: log the stack trace, but never send it to the client.
            logger.exception("Unhandled error")
            response = error_response(500, "INTERNAL_ERROR", "Internal server error")
        response.headers[HEADER] = correlation_id
        logger.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "durationMs": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response

    @app.get("/v1/health", tags=["ops"])
    def health() -> dict[str, str]:
        """Liveness check: the function is up and can serve requests."""
        return {"status": "ok", "service": SERVICE_NAME}

    app.include_router(payments_router)
    return app


def _document_iam_security(app: FastAPI) -> None:
    """Mark every operation in the OpenAPI spec as needing a SigV4-signed request.

    API Gateway checks the signature before the app runs, so FastAPI can't infer this."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title,
                version=app.version,
                description=app.description,
                routes=app.routes,
            )
            schema.setdefault("components", {})["securitySchemes"] = {
                "awsSigV4": {
                    "type": "apiKey",
                    "name": "Authorization",
                    "in": "header",
                    "description": "AWS Signature Version 4 (service execute-api); checked by "
                    "API Gateway's IAM authorizer.",
                }
            }
            for operations in schema["paths"].values():
                for operation in operations.values():
                    operation["security"] = [{"awsSigV4": []}]
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


configure_logging(SERVICE_NAME, os.environ.get("LOG_LEVEL", "INFO"))
app = create_app()
handler = Mangum(app, lifespan="off")
