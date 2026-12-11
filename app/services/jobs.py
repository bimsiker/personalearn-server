"""Background jobs for slow work: course generation and lesson videos.

Jobs are named tasks with string arguments (see app/services/tasks.py), so they can run
in two ways, chosen with JOB_BACKEND:

- `inprocess` (default): asyncio tasks inside the API process. Simple, no Redis. A job
  lost to a restart is marked failed at the next startup (learning.recover_interrupted)
  and video polling resumes (VideoService.resume_all).
- `redis`: jobs are queued in Redis and run by a separate ARQ worker process
  (`arq app.worker.WorkerSettings`). They survive API restarts and deploys, and the
  API stays responsive while generation runs. Jobs are deduplicated by name + arguments.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

logger = logging.getLogger(__name__)

Handler = Callable[..., Awaitable[None]]

# Every task a job may name. The worker registers exactly these.
TASK_NAMES = ("generate_course", "render_videos", "poll_videos", "video_detail")


def job_key(task: str, args: tuple[str, ...]) -> str:
    return ":".join((task, *args))


class JobQueue(Protocol):
    name: str

    async def start(self) -> None: ...

    async def submit(self, task: str, *args: str) -> None: ...

    async def shutdown(self) -> None: ...


class InProcessJobs:
    """Runs each job as an asyncio task in this process."""

    name = "inprocess"

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._handlers: dict[str, Handler] = {}
        self._running: set[str] = set()  # job keys queued or running, like ARQ's job ids

    def register(self, handlers: dict[str, Handler]) -> None:
        self._handlers.update(handlers)

    async def start(self) -> None:
        return None

    async def submit(self, task: str, *args: str) -> None:
        handler = self._handlers.get(task)
        if handler is None:
            raise ValueError(f"Unknown job task: {task}")
        key = job_key(task, args)
        if key in self._running:
            logger.info("Job already queued job=%s", key)
            return
        self._running.add(key)

        async def _run() -> None:
            try:
                await handler(*args)
            except asyncio.CancelledError:
                logger.warning("Job cancelled job=%s", key)
                raise
            except Exception:
                # Jobs record their own failures; this is the last-resort safety net.
                logger.exception("Job crashed job=%s", key)
            finally:
                self._running.discard(key)

        running = asyncio.create_task(_run(), name=key)
        self._tasks.add(running)  # keep a reference so the task isn't garbage-collected
        running.add_done_callback(self._tasks.discard)

    @property
    def pending(self) -> int:
        return len(self._tasks)

    async def wait_idle(self, timeout: float = 30) -> None:
        """Wait until every job (including ones submitted meanwhile) has finished."""
        async with asyncio.timeout(timeout):
            while self._tasks:
                await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for running in list(self._tasks):
            running.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)


class RedisJobs:
    """Queues jobs in Redis for the ARQ worker (`arq app.worker.WorkerSettings`)."""

    name = "redis"

    def __init__(self, redis_url: str, *, pool=None) -> None:
        self.redis_url = redis_url
        self._pool = pool  # an arq.ArqRedis; tests pass one backed by fakeredis

    async def start(self) -> None:
        if self._pool is None:
            from arq import create_pool
            from arq.connections import RedisSettings

            self._pool = await create_pool(RedisSettings.from_dsn(self.redis_url))

    async def submit(self, task: str, *args: str) -> None:
        if task not in TASK_NAMES:
            raise ValueError(f"Unknown job task: {task}")
        if self._pool is None:
            await self.start()
        key = job_key(task, args)
        job = await self._pool.enqueue_job(task, *args, _job_id=key)
        if job is None:
            logger.info("Job already queued job=%s", key)
        else:
            logger.info("Job queued job=%s", key)

    async def shutdown(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None


def build_job_queue(settings) -> JobQueue:
    if settings.job_backend == "redis":
        return RedisJobs(settings.redis_url.get_secret_value())
    return InProcessJobs()
