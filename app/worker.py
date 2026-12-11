"""The background worker for JOB_BACKEND=redis.

Run it next to the API (same code, same .env):

    arq app.worker.WorkerSettings

It runs course generation and lesson videos from the Redis queue. At startup it marks
generations interrupted by a crash as failed (the learner retries) and resumes polling
for videos still being made. Run a single worker: recovery assumes no other worker is
mid-job.
"""

import logging
from typing import Any

from arq.connections import RedisSettings
from arq.worker import func

from app import db
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.services import learning
from app.services.ai import build_ai_provider
from app.services.jobs import TASK_NAMES, RedisJobs
from app.services.storage import build_storage
from app.services.tasks import build_handlers
from app.services.video import build_video_provider
from app.services.videos import VideoService

logger = logging.getLogger("app.worker")


async def startup(ctx: dict[str, Any], settings: Settings | None = None) -> None:
    settings = settings or ctx.get("settings") or get_settings()
    configure_logging(settings)
    await db.connect(settings)
    jobs = RedisJobs(settings.redis_url.get_secret_value(), pool=ctx.get("redis"))
    videos = VideoService(build_video_provider(settings), settings, jobs, build_storage(settings))
    ctx["settings"] = settings
    ai = build_ai_provider(settings)
    ctx["handlers"] = build_handlers(settings=settings, get_ai=lambda: ai, videos=videos)
    logger.info(
        "PersonaLearn worker starting env=%s ai=%s video=%s",
        settings.app_env,
        settings.ai_provider,
        settings.video_provider,
    )
    if await db.ping():
        await learning.recover_interrupted()
        await videos.resume_all()
    else:
        logger.error("MongoDB is NOT reachable at worker startup")


async def shutdown(ctx: dict[str, Any]) -> None:
    await db.disconnect()
    logger.info("PersonaLearn worker stopped")


def _task(name: str):
    async def run(ctx: dict[str, Any], *args: str) -> None:
        await ctx["handlers"][name](*args)

    run.__name__ = name
    run.__qualname__ = name
    return run


def worker_functions(settings: Settings) -> list:
    # Rendering polls the provider until the videos finish, so it gets the poll window.
    long_timeout = settings.video_poll_max_minutes * 60 + 600
    timeouts = {"generate_course": 15 * 60, "video_detail": 120}
    return [
        func(_task(name), name=name, timeout=timeouts.get(name, long_timeout), max_tries=1)
        for name in TASK_NAMES
    ]


def _redis_settings(settings: Settings) -> RedisSettings:
    url = settings.redis_url.get_secret_value()
    return RedisSettings.from_dsn(url) if url else RedisSettings()


_settings = get_settings()


class WorkerSettings:
    functions = worker_functions(_settings)
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = _redis_settings(_settings)
    max_jobs = _settings.worker_max_jobs
    # No stored results: jobs write their outcome to MongoDB, and a finished job's id can
    # be queued again (a retry after a failure).
    keep_result = 0
    # Jobs record their own failures; a crashed job is not retried automatically.
    max_tries = 1
