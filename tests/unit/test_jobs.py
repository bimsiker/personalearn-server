import asyncio
import logging

import arq.worker
import fakeredis
import pytest
from arq.connections import ArqRedis
from arq.worker import Worker

from app.core.config import Settings
from app.services.jobs import TASK_NAMES, InProcessJobs, RedisJobs, build_job_queue, job_key
from app.worker import _task, worker_functions
from tests.conftest import make_settings


def _runner(**handlers) -> InProcessJobs:
    runner = InProcessJobs()
    runner.register(handlers)
    return runner


async def test_job_runs_and_runner_goes_idle():
    done = []

    async def ok(x):
        await asyncio.sleep(0)
        done.append(x)

    runner = _runner(ok=ok)
    await runner.submit("ok", "1")
    assert runner.pending == 1
    await runner.wait_idle()
    assert done == ["1"] and runner.pending == 0


async def test_unknown_task_is_refused():
    with pytest.raises(ValueError):
        await InProcessJobs().submit("nope")


async def test_crashing_job_is_logged_not_raised(caplog):
    async def bad(x):
        raise ValueError("boom")

    runner = _runner(bad=bad)
    with caplog.at_level(logging.ERROR, logger="app.services.jobs"):
        await runner.submit("bad", "7")
        await runner.wait_idle()
    assert "Job crashed job=bad:7" in caplog.text


async def test_wait_idle_includes_jobs_submitted_by_jobs():
    order = []
    runner = InProcessJobs()

    async def child():
        order.append("child")

    async def parent():
        order.append("parent")
        await runner.submit("child")

    runner.register({"child": child, "parent": parent})
    await runner.submit("parent")
    await runner.wait_idle()
    assert order == ["parent", "child"]


async def test_shutdown_cancels_running_jobs():
    started = asyncio.Event()

    async def forever():
        started.set()
        await asyncio.sleep(3600)

    runner = _runner(forever=forever)
    await runner.submit("forever")
    await started.wait()
    await runner.shutdown()
    assert runner.pending == 0


async def test_wait_idle_times_out():
    gate = asyncio.Event()

    async def blocked():
        await gate.wait()

    runner = _runner(blocked=blocked)
    await runner.submit("blocked")
    with pytest.raises(TimeoutError):
        await runner.wait_idle(timeout=0.05)
    gate.set()
    await runner.wait_idle()


# ------------------------------------------------------------------ Redis / ARQ


@pytest.fixture
async def pool():
    fake = fakeredis.FakeAsyncRedis()
    pool = ArqRedis(connection_pool=fake.connection_pool)
    yield pool
    await pool.aclose()


@pytest.fixture
def no_redis_info(monkeypatch):
    # The worker logs Redis INFO at startup, which fakeredis doesn't implement.
    async def _skip(*args, **kwargs):
        return None

    monkeypatch.setattr(arq.worker, "log_redis_info", _skip)


async def test_redis_queue_dedupes_and_worker_runs_jobs(pool, no_redis_info, caplog):
    jobs = RedisJobs("redis://unused", pool=pool)
    with caplog.at_level(logging.INFO, logger="app.services.jobs"):
        await jobs.submit("generate_course", "abc")
        await jobs.submit("generate_course", "abc")  # already queued: not doubled
    assert "Job already queued job=generate_course:abc" in caplog.text

    ran = []

    async def generate_course(course_id):
        ran.append(course_id)

    worker = Worker(
        functions=worker_functions(make_settings()),
        redis_pool=pool,
        burst=True,
        keep_result=0,
        poll_delay=0.01,
        on_startup=lambda ctx: _set(ctx, {"generate_course": generate_course}),
        handle_signals=False,
    )
    await worker.main()
    await worker.close()
    assert ran == ["abc"]

    # Finished jobs can be queued again (a retry after a failure).
    await jobs.submit("generate_course", "abc")
    assert await pool.zcard("arq:queue") == 1


async def _set(ctx, handlers):
    ctx["handlers"] = handlers


async def test_redis_queue_refuses_unknown_tasks(pool):
    with pytest.raises(ValueError):
        await RedisJobs("redis://unused", pool=pool).submit("drop_database")


async def test_redis_shutdown_closes_pool(pool):
    jobs = RedisJobs("redis://unused", pool=pool)
    await jobs.shutdown()
    await jobs.shutdown()  # twice is fine


def test_build_job_queue_and_keys():
    assert isinstance(build_job_queue(make_settings()), InProcessJobs)
    queue = build_job_queue(make_settings(job_backend="redis", redis_url="redis://x:6379/0"))
    assert isinstance(queue, RedisJobs) and queue.redis_url == "redis://x:6379/0"
    assert job_key("poll_videos", ("1",)) == "poll_videos:1"


def test_redis_backend_needs_a_url():
    with pytest.raises(ValueError, match="REDIS_URL"):
        Settings(_env_file=None, app_env="test", job_backend="redis")


def test_worker_registers_every_task_with_timeouts():
    funcs = {f.name: f for f in worker_functions(make_settings(video_poll_max_minutes=10))}
    assert set(funcs) == set(TASK_NAMES)
    assert funcs["generate_course"].timeout_s == 900
    assert funcs["poll_videos"].timeout_s == 10 * 60 + 600
    assert _task("poll_videos").__name__ == "poll_videos"


async def test_duplicate_job_is_dropped_while_running():
    gate = asyncio.Event()
    runs = []

    async def render(course_id):
        runs.append(course_id)
        await gate.wait()

    runner = _runner(render=render)
    await runner.submit("render", "c1")
    await runner.submit("render", "c1")  # same job still running: dropped
    await runner.submit("render", "c2")
    gate.set()
    await runner.wait_idle()
    assert sorted(runs) == ["c1", "c2"]
    await runner.submit("render", "c1")  # finished: can run again
    await runner.wait_idle()
    assert runs.count("c1") == 2
