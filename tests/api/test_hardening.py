"""Milestone 5: daily cost limits, the ARQ worker's startup, security headers, JSON logs."""

import json
import logging

import fakeredis
import pytest
from arq.connections import ArqRedis
from bson import ObjectId

from app import db, worker
from app.core.logging import JsonFormatter, RequestContextFilter
from app.models import UsageEvent, UserCurriculum
from tests.api.test_videos import PDF, VIDEO, _course, _token
from tests.conftest import bearer, make_settings


def _limit(api, **values) -> None:
    settings = api.settings.model_copy(update=values)
    api.app.state.settings = settings
    api.app.state.videos.settings = settings


@pytest.mark.db
async def test_daily_course_limit(api):
    _limit(api, max_course_generations_per_day=2)
    token = await _token(api)
    for _ in range(2):
        await _course(api, token)
    cid = (await api.upload(token, PDF)).json()["_id"]
    res = await api.client.post(f"/curriculum/{cid}/enroll", headers=bearer(token), json=VIDEO)
    assert res.status_code == 429
    assert res.json()["code"] == "DAILY_LIMIT"
    assert res.headers["Retry-After"] == str(24 * 3600)

    # Another account is not affected.
    other = await _token(api)
    assert (await _course(api, other))["generationStatus"] == "ready"


@pytest.mark.db
async def test_daily_video_limit_and_unlimited(api):
    _limit(api, max_video_courses_per_day=1)
    token = await _token(api)
    first, second = await _course(api, token), await _course(api, token)
    body = {"avatarId": "fake-ava"}
    res = await api.client.post(f"/heygen/video/{first['_id']}", headers=bearer(token), json=body)
    assert res.status_code == 202
    res = await api.client.post(f"/heygen/video/{second['_id']}", headers=bearer(token), json=body)
    assert res.status_code == 429 and res.json()["code"] == "DAILY_LIMIT"
    await api.app.state.jobs.wait_idle()

    _limit(api, max_video_courses_per_day=0)  # 0 = no limit
    res = await api.client.post(f"/heygen/video/{second['_id']}", headers=bearer(token), json=body)
    assert res.status_code == 202
    await api.app.state.jobs.wait_idle()
    assert await UsageEvent.find({"kind": "video_course"}).count() == 1


@pytest.mark.db
async def test_worker_startup_recovers_and_resumes(api, monkeypatch, caplog):
    async def _noop(*args, **kwargs):
        return None

    # Keep the test session's database connection.
    monkeypatch.setattr(db, "connect", _noop)
    monkeypatch.setattr(db, "disconnect", _noop)
    token = await _token(api)
    course = await _course(api, token)
    await UserCurriculum.find_one({"_id": ObjectId(course["_id"])}).update(
        {"$set": {"generation_status": "generating"}}
    )

    pool = ArqRedis(connection_pool=fakeredis.FakeAsyncRedis().connection_pool)
    settings = api.settings.model_copy(update={"job_backend": "redis"})
    ctx = {"redis": pool}
    with caplog.at_level(logging.INFO):
        await worker.startup(ctx, settings)
    assert set(ctx["handlers"]) == {
        "generate_course",
        "render_videos",
        "poll_videos",
        "video_detail",
    }
    assert "PersonaLearn worker starting" in caplog.text
    res = await api.client.get(
        f"/curriculum/{course['curriculumId']}/user-curriculum", headers=bearer(token)
    )
    assert res.json()["generationStatus"] == "failed"  # interrupted, the learner retries
    await worker.shutdown(ctx)
    await pool.aclose()


# ------------------------------------------------------------------ no database


async def test_security_headers(client):
    res = await client.get("/health")
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert res.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in res.headers["Content-Security-Policy"]
    assert "Strict-Transport-Security" not in res.headers  # only in production

    docs = await client.get("/docs")
    assert "cdn.jsdelivr.net" in docs.headers["Content-Security-Policy"]
    missing = await client.get("/download")
    assert "Content-Security-Policy" not in missing.headers  # PDFs open in the browser
    assert missing.headers["X-Content-Type-Options"] == "nosniff"


async def test_hsts_in_production():
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app

    app = create_app(make_settings(app_env="production"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        res = await c.get("/health")
    assert res.headers["Strict-Transport-Security"].startswith("max-age=")


def test_json_log_lines_are_redacted():
    record = logging.LogRecord(
        "app.test", logging.INFO, __file__, 1, "login token=%s", ("Bearer abc.def.ghi",), None
    )
    RequestContextFilter().filter(record)
    try:
        raise ValueError("mongodb://user:pw@host/db")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()
    line = json.loads(JsonFormatter().format(record))
    assert line["level"] == "INFO" and line["logger"] == "app.test"
    assert "abc.def" not in line["message"] and "Bearer ***" in line["message"]
    assert "pw@" not in line["exception"]
    assert line["request_id"] == "-"


def test_json_logging_is_installed(capsys):
    from app.core.logging import configure_logging

    configure_logging(make_settings(log_format="json"))
    try:
        logging.getLogger("app.test").warning("hello json")
        err = capsys.readouterr().err.strip().splitlines()[-1]
        assert json.loads(err)["message"] == "hello json"
    finally:
        configure_logging(make_settings())


def test_test_verification_code_is_refused_outside_dev():
    from app.core.config import Settings

    with pytest.raises(ValueError, match="TEST_VERIFICATION_CODE"):
        make_settings(app_env="production", test_verification_code="123456")
    with pytest.raises(ValueError, match="TEST_VERIFICATION_CODE"):
        make_settings(test_verification_code="123456", email_backend="resend")
    with pytest.raises(ValueError):
        Settings(_env_file=None, app_env="test", test_verification_code="12ab")


@pytest.mark.db
async def test_test_verification_code_is_used(api):
    api.app.state.settings = api.settings.model_copy(update={"test_verification_code": "424242"})
    email = await api.signup()
    assert "424242" in api.outbox.last_to(email).text
    res = await api.client.post("/users/verify-email", json={"email": email, "code": "424242"})
    assert res.status_code == 200
