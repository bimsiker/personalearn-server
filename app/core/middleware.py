"""Per-request logging: one line per request, plus a safe 500 for unexpected errors."""

import logging
import re
import uuid
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.logging import request_id_var

logger = logging.getLogger("app.request")
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9\-]{1,64}$")


def add_body_size_limit(app: FastAPI, max_bytes: int) -> None:
    """Refuse oversized requests up front (by Content-Length) instead of reading them."""

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            return JSONResponse(
                status_code=413,
                content={
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": f"Request is larger than {max_bytes // 1_000_000} MB.",
                },
            )
        return await call_next(request)


def add_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex[:12]
        token = request_id_var.set(request_id)
        start = perf_counter()
        # Path only: query strings can carry tokens and must not reach the logs.
        method, path = request.method, request.url.path
        try:
            try:
                response = await call_next(request)
            except Exception:
                elapsed = (perf_counter() - start) * 1000
                logger.exception("%s %s -> 500 unhandled error (%.0f ms)", method, path, elapsed)
                response = JSONResponse(
                    status_code=500,
                    content={
                        "code": "INTERNAL_ERROR",
                        "message": "Something went wrong on our side. Please try again.",
                        "requestId": request_id,
                    },
                )
            else:
                elapsed = (perf_counter() - start) * 1000
                status = response.status_code
                level = (
                    logging.ERROR
                    if status >= 500
                    else logging.WARNING
                    if status >= 400
                    else logging.INFO
                )
                user = getattr(request.state, "user_id", None)
                suffix = f" user={user}" if user else ""
                logger.log(level, "%s %s -> %s (%.0f ms)%s", method, path, status, elapsed, suffix)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            request_id_var.reset(token)


# Swagger UI and ReDoc load scripts and styles from a CDN, so they get a looser policy.
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
# Files the browser shows directly (PDFs, the sample video): no CSP, which can block
# the built-in PDF viewer. They still get nosniff and the other headers.
_FILE_PATHS = ("/download", "/static/")
_API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
_DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; frame-ancestors 'none'"
)


def add_security_headers(app: FastAPI, *, hsts: bool) -> None:
    """Standard hardening headers on every response (the API serves JSON, not pages)."""

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        path = request.url.path
        if not path.startswith(_FILE_PATHS):
            docs = path.startswith(_DOCS_PATHS)
            headers.setdefault("Content-Security-Policy", _DOCS_CSP if docs else _API_CSP)
        if hsts:
            headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        return response
