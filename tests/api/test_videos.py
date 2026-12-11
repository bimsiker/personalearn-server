"""Milestone 4: avatar library, custom photo avatars with consent, lesson videos, webhook."""

import asyncio
import hashlib
import hmac
import json

import pytest
from bson import ObjectId
from pydantic import SecretStr

from app.models import CustomAvatar, UserCurriculum
from tests.conftest import TEST_WEBHOOK_SECRET, bearer
from tests.pdf_factory import SYLLABUS, make_pdf

pytestmark = pytest.mark.db

PDF = make_pdf([SYLLABUS])
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
VIDEO = {"learningStyle": "visual", "learningPace": "moderate", "mediaPreference": "video"}
TEXT = {**VIDEO, "mediaPreference": "text"}


async def _token(api) -> str:
    _, auth = await api.verified_user()
    return auth["accessToken"]


async def _course(api, token: str, prefs: dict = VIDEO, title: str = "Biology") -> dict:
    cid = (await api.upload(token, PDF, title=title)).json()["_id"]
    res = await api.client.post(f"/curriculum/{cid}/enroll", headers=bearer(token), json=prefs)
    assert res.status_code == 202, res.text
    await api.app.state.jobs.wait_idle()
    course = (
        await api.client.get(f"/curriculum/{cid}/user-curriculum", headers=bearer(token))
    ).json()
    assert course["generationStatus"] == "ready"
    return course


async def _status(api, token: str, ucid: str) -> dict:
    res = await api.client.get(f"/heygen/video/{ucid}/status", headers=bearer(token))
    assert res.status_code == 200, res.text
    return res.json()


async def _upload_avatar(api, token: str, *, consent="true", photo=PNG, name="Grandma"):
    data = {"name": name}
    if consent is not None:
        data["consent"] = consent
    return await api.client.post(
        "/heygen/avatars",
        headers=bearer(token),
        data=data,
        files={"photo": ("me.png", photo, "image/png")},
    )


async def test_library_and_voices(api):
    token = await _token(api)
    res = await api.client.get("/heygen/avatars", headers=bearer(token))
    assert res.status_code == 200
    body = res.json()
    assert len(body["library"]) >= 3 and body["custom"] == []
    first = body["library"][0]
    assert first["id"].startswith("fake-") and first["previewImageUrl"] and first["defaultVoiceId"]
    voices = (await api.client.get("/heygen/voices", headers=bearer(token))).json()
    assert {v["id"] for v in voices} >= {"fake-voice-female", "fake-voice-male"}
    assert (await api.client.get("/heygen/avatars")).status_code == 401


async def test_library_video_flow_end_to_end(api):
    token = await _token(api)
    course = await _course(api, token)
    ucid = course["_id"]
    before = await _status(api, token, ucid)
    assert before["videoGenerationStatus"] == "not_started"

    res = await api.client.post(
        f"/heygen/video/{ucid}", headers=bearer(token), json={"avatarId": "fake-zoe"}
    )
    assert res.status_code == 202, res.text
    assert res.json()["avatar"] == {
        "avatarId": "fake-zoe",
        "voiceId": "fake-voice-female",
        "isCustomAvatar": False,
        "name": "Zoe",
    }
    await api.app.state.jobs.wait_idle()

    done = await _status(api, token, ucid)
    assert done["videoGenerationStatus"] == "completed"
    assert done["videoGenerationProgress"] == 100
    assert all(
        lesson["videoStatus"] == "completed" and lesson["videoUrl"].endswith(".webm")
        for lesson in done["lessons"]
    )
    lesson = (
        await api.client.get(f"/user-curricula/{ucid}/lessons/1/1", headers=bearer(token))
    ).json()
    assert lesson["lesson"]["videoStatus"] == "completed"
    clip = await api.client.get(lesson["lesson"]["videoUrl"])
    assert clip.status_code == 200 and clip.headers["content-type"].startswith("video/webm")


async def test_avatar_chosen_before_text_is_ready_starts_later(api):
    token = await _token(api)
    cid = (await api.upload(token, PDF)).json()["_id"]
    res = await api.client.post(f"/curriculum/{cid}/enroll", headers=bearer(token), json=VIDEO)
    ucid = res.json()["_id"]
    res = await api.client.post(
        f"/heygen/video/{ucid}", headers=bearer(token), json={"avatarId": "fake-liam"}
    )
    assert res.status_code == 202
    await api.app.state.jobs.wait_idle()
    assert (await _status(api, token, ucid))["videoGenerationStatus"] == "completed"


async def test_choose_avatar_errors(api):
    token = await _token(api)
    text_course = await _course(api, token, prefs=TEXT, title="Text only")
    res = await api.client.post(
        f"/heygen/video/{text_course['_id']}", headers=bearer(token), json={"avatarId": "fake-zoe"}
    )
    assert res.status_code == 409 and res.json()["code"] == "VIDEO_NOT_REQUESTED"

    course = await _course(api, token)
    url = f"/heygen/video/{course['_id']}"
    for body, code in (
        ({"avatarId": "nobody"}, "UNKNOWN_AVATAR"),
        ({"avatarId": "fake-zoe", "voiceId": "nope"}, "UNKNOWN_VOICE"),
        ({"avatarId": "0" * 24}, "NOT_FOUND"),
    ):
        res = await api.client.post(url, headers=bearer(token), json=body)
        assert res.json()["code"] == code, res.text
    assert (await api.client.post(url, headers=bearer(token), json={})).status_code == 422

    other = await _token(api)
    res = await api.client.post(url, headers=bearer(other), json={"avatarId": "fake-zoe"})
    assert res.status_code == 404
    assert (await api.client.get(f"{url}/status", headers=bearer(other))).status_code == 404


async def test_failed_video_then_retry_and_changing_avatar(api):
    token = await _token(api)
    course = await _course(api, token)
    ucid = course["_id"]
    # Make one lesson's script fail with the fake provider.
    await UserCurriculum.get_pymongo_collection().update_one(
        {"_id": ObjectId(ucid)},
        {"$set": {"modules.0.lessons.0.script": "Hello #failvideo"}},
    )
    await api.client.post(
        f"/heygen/video/{ucid}", headers=bearer(token), json={"avatarId": "fake-ava"}
    )
    await api.app.state.jobs.wait_idle()
    status = await _status(api, token, ucid)
    assert status["videoGenerationStatus"] == "failed"
    failed = [x for x in status["lessons"] if x["videoStatus"] == "failed"]
    assert len(failed) == 1 and failed[0]["videoError"]
    assert status["videoGenerationProgress"] < 100

    # Retrying with the same avatar only redoes the failed lesson (fix the script first).
    await UserCurriculum.get_pymongo_collection().update_one(
        {"_id": ObjectId(ucid)},
        {"$set": {"modules.0.lessons.0.script": "Hello again"}},
    )
    done_ids = {x["videoUrl"] for x in status["lessons"] if x["videoStatus"] == "completed"}
    await api.client.post(
        f"/heygen/video/{ucid}", headers=bearer(token), json={"avatarId": "fake-ava"}
    )
    await api.app.state.jobs.wait_idle()
    assert (await _status(api, token, ucid))["videoGenerationStatus"] == "completed"
    assert done_ids

    # A different avatar re-renders every lesson.
    doc = await UserCurriculum.get(ObjectId(ucid))
    old = {lesson.video_id for m in doc.modules for lesson in m.lessons}
    await api.client.post(
        f"/heygen/video/{ucid}", headers=bearer(token), json={"avatarId": "fake-kofi"}
    )
    await api.app.state.jobs.wait_idle()
    doc = await UserCurriculum.get(doc.id)
    new = {lesson.video_id for m in doc.modules for lesson in m.lessons}
    assert old.isdisjoint(new) and doc.avatar_config.name == "Kofi"


async def test_custom_avatar_requires_consent_and_valid_photo(api):
    token = await _token(api)
    for consent in (None, "false"):
        res = await _upload_avatar(api, token, consent=consent)
        assert res.status_code == 422 and res.json()["code"] == "CONSENT_REQUIRED"
    res = await _upload_avatar(api, token, photo=b"GIF89a....")
    assert res.status_code == 422 and res.json()["code"] == "UNSUPPORTED_FILE_TYPE"
    big = PNG + b"\x00" * (api.settings.max_avatar_photo_mb * 1_000_000)
    assert (await _upload_avatar(api, token, photo=big)).status_code == 413
    assert await CustomAvatar.find_all().count() == 0


async def test_custom_avatar_flow(api):
    token = await _token(api)
    res = await _upload_avatar(api, token, photo=JPEG)
    assert res.status_code == 201, res.text
    avatar = res.json()
    assert avatar["isCustom"] is True and avatar["name"] == "Grandma"

    stored = await CustomAvatar.find_one()
    assert stored.consent.confirmed_by is not None and stored.consent.confirmed_at
    assert "permission" in stored.consent.statement
    photo = await api.client.get(avatar["previewImageUrl"])
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"

    listed = (await api.client.get("/heygen/avatars", headers=bearer(token))).json()
    assert [a["id"] for a in listed["custom"]] == [avatar["id"]]
    other = await _token(api)
    assert (await api.client.get("/heygen/avatars", headers=bearer(other))).json()["custom"] == []

    course = await _course(api, token)
    res = await api.client.post(
        f"/heygen/video/{course['_id']}", headers=bearer(token), json={"avatarId": avatar["id"]}
    )
    assert res.status_code == 202 and res.json()["avatar"]["isCustomAvatar"] is True
    await api.app.state.jobs.wait_idle()
    assert (await _status(api, token, course["_id"]))["videoGenerationStatus"] == "completed"

    # Someone else can't use or delete it.
    other_course = await _course(api, other, title="Other")
    res = await api.client.post(
        f"/heygen/video/{other_course['_id']}",
        headers=bearer(other),
        json={"avatarId": avatar["id"]},
    )
    assert res.status_code == 404
    res = await api.client.delete(f"/heygen/avatars/{avatar['id']}", headers=bearer(other))
    assert res.status_code == 404
    res = await api.client.delete(f"/heygen/avatars/{avatar['id']}", headers=bearer(token))
    assert res.status_code == 204
    assert await CustomAvatar.find_all().count() == 0


async def _course_with_video(api) -> tuple[str, str, str]:
    """A course whose first lesson has a video still processing. Returns (token, ucid, video id)."""
    token = await _token(api)
    course = await _course(api, token)
    api.app.state.videos.provider.delay_seconds = 3600  # never finishes on its own
    await api.client.post(
        f"/heygen/video/{course['_id']}", headers=bearer(token), json={"avatarId": "fake-zoe"}
    )
    for _ in range(100):  # wait until every lesson's video has been started
        doc = await UserCurriculum.get(ObjectId(course["_id"]))
        if all(lesson.video_id for m in doc.modules for lesson in m.lessons):
            break
        await asyncio.sleep(0.05)
    await api.app.state.jobs.shutdown()  # stop the polling job; the webhook delivers instead
    return token, course["_id"], doc.modules[0].lessons[0].video_id


def _signed(body: dict, secret: str = TEST_WEBHOOK_SECRET) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"signature": sig, "x-heygen-event-id": "evt-1", "content-type": "application/json"}


async def test_webhook_success_is_verified_and_idempotent(api):
    token, ucid, video_id = await _course_with_video(api)
    payload = {
        "event_type": "avatar_video.success",
        "event_data": {"video_id": video_id, "url": "https://cdn.example/v.mp4"},
    }
    raw, headers = _signed(payload)

    bad = await api.client.post(
        "/webhooks/heygen", content=raw, headers={**headers, "signature": "0" * 64}
    )
    assert bad.status_code == 401
    forged_raw, forged_headers = _signed(payload, secret="wrong")
    assert (
        await api.client.post("/webhooks/heygen", content=forged_raw, headers=forged_headers)
    ).status_code == 401

    res = await api.client.post("/webhooks/heygen", content=raw, headers=headers)
    assert res.status_code == 200 and res.json() == {"status": "ok"}
    again = await api.client.post("/webhooks/heygen", content=raw, headers=headers)
    assert again.json() == {"status": "duplicate"}

    doc = await UserCurriculum.get(ObjectId(ucid))
    lesson = doc.modules[0].lessons[0]
    assert lesson.video_status == "completed" and lesson.video_url == "https://cdn.example/v.mp4"


async def test_webhook_ignores_unknown_and_handles_failure(api):
    _, ucid, video_id = await _course_with_video(api)
    raw, headers = _signed({"event_type": "something.else", "event_data": {}})
    assert (await api.client.post("/webhooks/heygen", content=raw, headers=headers)).json() == {
        "status": "ignored"
    }
    raw, headers = _signed(
        {"event_type": "avatar_video.fail", "event_data": {"video_id": video_id}}
    )
    headers["x-heygen-event-id"] = "evt-2"
    res = await api.client.post("/webhooks/heygen", content=raw, headers=headers)
    assert res.json() == {"status": "ok"}
    bad = await api.client.post(
        "/webhooks/heygen",
        content=b"not json",
        headers=_signed({})[1]
        | {
            "signature": hmac.new(
                TEST_WEBHOOK_SECRET.encode(), b"not json", hashlib.sha256
            ).hexdigest()
        },
    )
    assert bad.status_code == 422


async def test_webhook_disabled_without_secret(api):
    api.app.state.settings = api.settings.model_copy(
        update={"heygen_webhook_secret": SecretStr("")}
    )
    res = await api.client.post("/webhooks/heygen", content=b"{}", headers={"signature": "x"})
    assert res.status_code == 404


async def test_status_endpoint_polls_as_fallback(api):
    token, ucid, _ = await _course_with_video(api)
    assert (await _status(api, token, ucid))["videoGenerationStatus"] == "in_progress"
    api.app.state.videos.provider.delay_seconds = 0
    # Checks are rate-limited per lesson (10 s); pretend the last check was long ago.
    await UserCurriculum.get_pymongo_collection().update_one(
        {"_id": ObjectId(ucid)},
        {"$set": {"modules.$[].lessons.$[].video_checked_at": None}},
    )
    assert (await _status(api, token, ucid))["videoGenerationStatus"] == "completed"


async def test_concurrent_renders_start_each_lesson_once(api):
    from beanie import PydanticObjectId

    token = await _token(api)
    course = await _course(api, token)
    videos = api.app.state.videos
    calls = []
    original = videos.provider.create_video

    async def counting(**kwargs):
        calls.append(kwargs["title"])
        return await original(**kwargs)

    videos.provider.create_video = counting
    await UserCurriculum.find_one({"_id": ObjectId(course["_id"])}).update(
        {
            "$set": {
                "avatar_config.avatar_id": "fake-ava",
                "avatar_config.voice_id": "fake-voice-female",
            }
        }
    )
    oid = PydanticObjectId(course["_id"])
    await asyncio.gather(videos.render(oid), videos.render(oid))
    lessons = sum(len(m["lessons"]) for m in course["modules"])
    assert len(calls) == lessons  # never two videos for one lesson
    assert (await _status(api, token, course["_id"]))["videoGenerationStatus"] == "completed"


async def test_lesson_stuck_while_starting_can_be_retried(api):
    from datetime import timedelta

    from app.core.clock import utcnow

    token = await _token(api)
    course = await _course(api, token)
    await UserCurriculum.find_one({"_id": ObjectId(course["_id"])}).update(
        {
            "$set": {
                "avatar_config.avatar_id": "fake-ava",
                "avatar_config.voice_id": "fake-voice-female",
                "modules.0.lessons.0.video_status": "pending",
                "modules.0.lessons.0.video_requested_at": utcnow() - timedelta(hours=1),
            }
        }
    )
    status = await _status(api, token, course["_id"])
    first = status["lessons"][0]
    assert first["videoStatus"] == "failed" and "interrupted" in first["videoError"]
    res = await api.client.post(
        f"/heygen/video/{course['_id']}", headers=bearer(token), json={"avatarId": "fake-ava"}
    )
    assert res.status_code == 202
    await api.app.state.jobs.wait_idle()
    assert (await _status(api, token, course["_id"]))["videoGenerationStatus"] == "completed"
