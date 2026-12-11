"""FastAPI application factory. Run with: python -m uvicorn app.main:app --reload"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import db
from app.api.routes import auth, classes, curriculum, files, health, parent, users, videos
from app.api.routes import learning as learning_routes
from app.core.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import add_body_size_limit, add_request_logging, add_security_headers
from app.core.rate_limit import RateLimiter
from app.services import learning
from app.services.ai import build_ai_provider
from app.services.email import build_email_sender
from app.services.jobs import InProcessJobs, build_job_queue
from app.services.storage import build_storage
from app.services.tasks import build_handlers
from app.services.video import build_video_provider
from app.services.videos import VideoService

logger = logging.getLogger("app")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "PersonaLearn API starting env=%s storage=%s ai=%s email=%s video=%s jobs=%s",
            settings.app_env,
            settings.storage_backend,
            settings.ai_provider,
            settings.email_backend,
            settings.video_provider,
            settings.job_backend,
        )
        await db.connect(settings)
        if await db.ping():
            logger.info("MongoDB reachable")
            await app.state.jobs.start()
            # With the Redis queue the worker owns recovery (jobs outlive the API).
            if isinstance(app.state.jobs, InProcessJobs):
                await learning.recover_interrupted()
                await app.state.videos.resume_all()
        else:
            logger.error("MongoDB is NOT reachable at startup; /health will report degraded")
        try:
            yield
        finally:
            await app.state.jobs.shutdown()
            await db.disconnect()
            logger.info("PersonaLearn API stopped")

    app = FastAPI(
        title="PersonaLearn API",
        version="0.1.0",
        description="Backend for PersonaLearn. Use **Authorize** with an `accessToken` "
        "from /users/login to call protected endpoints.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.email_sender = build_email_sender(settings)
    app.state.rate_limiter = RateLimiter(enabled=settings.rate_limit_enabled)
    app.state.storage = build_storage(settings)
    app.state.ai = build_ai_provider(settings)
    app.state.jobs = build_job_queue(settings)
    app.state.videos = VideoService(
        build_video_provider(settings), settings, app.state.jobs, app.state.storage
    )
    if isinstance(app.state.jobs, InProcessJobs):
        app.state.jobs.register(
            build_handlers(settings=settings, get_ai=lambda: app.state.ai, videos=app.state.videos)
        )

    # Order matters: the last middleware added runs first. CORS is outermost so even
    # 500 responses from the logging middleware carry CORS headers.
    # Body limit: upload size + 1 MB headroom for the multipart form fields.
    add_body_size_limit(app, settings.max_upload_bytes + 1_000_000)
    add_request_logging(app)
    add_security_headers(app, hsts=settings.app_env == "production")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(users.router)
    app.include_router(auth.router)
    app.include_router(classes.router)
    app.include_router(parent.router)
    app.include_router(curriculum.router)
    app.include_router(learning_routes.router)
    app.include_router(files.router)
    app.include_router(videos.router)
    if settings.video_provider == "fake":
        # The fake provider's sample lesson video.
        static_dir = Path(__file__).parent / "static"
        app.mount("/static", StaticFiles(directory=static_dir), name="static")
    return app


app = create_app()
