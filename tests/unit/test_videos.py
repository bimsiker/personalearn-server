"""HeyGen v3 client (mocked HTTP) and the video helpers."""

import json

import httpx
import pytest

from app.services.video import VideoProviderError, VideoSource
from app.services.video.fake import FakeVideoProvider
from app.services.video.heygen import HeyGenProvider
from app.services.videos import video_script


def _provider(handler) -> HeyGenProvider:
    return HeyGenProvider("key-123", transport=httpx.MockTransport(handler))


async def test_heygen_lists_avatars_across_pages_and_sends_key():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["X-Api-Key"] == "key-123"
        if "token" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "look1",
                            "name": "Ann",
                            "preview_image_url": "https://i/1",
                            "default_voice_id": "v1",
                            "gender": "female",
                        }
                    ],
                    "has_more": True,
                    "next_token": "t2",
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "look2", "name": "Bo", "status": "processing"},
                    {"id": "look3", "name": "Cy"},
                ],
                "has_more": False,
                "next_token": None,
            },
        )

    avatars = await _provider(handler).list_avatars()
    assert [a.id for a in avatars] == ["look1", "look3"]  # unfinished looks are skipped
    assert avatars[0].default_voice_id == "v1"
    assert seen[0].url.path == "/v3/avatars/looks"


async def test_heygen_voices_upload_and_create_video():
    calls = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls[request.url.path] = request
        if request.url.path == "/v3/models/audio/voices":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"voice_id": "v1", "name": "Warm", "status": "ACTIVE"},
                        {"voice_id": "v2", "name": "Broken", "status": "FAILED"},
                    ],
                    "has_more": False,
                },
            )
        if request.url.path == "/v3/assets":
            return httpx.Response(200, json={"data": {"asset_id": "asset-9"}})
        if request.url.path == "/v3/videos":
            return httpx.Response(200, json={"data": {"video_id": "vid-1", "status": "waiting"}})
        return httpx.Response(404)

    p = _provider(handler)
    assert [v.id for v in await p.list_voices()] == ["v1"]
    assert await p.upload_photo(b"img", content_type="image/png", filename="a.png") == "asset-9"
    assert b"multipart/form-data" in calls["/v3/assets"].headers["content-type"].encode()

    vid = await p.create_video(
        script="Hi",
        source=VideoSource(avatar_id="look1"),
        voice_id="v1",
        title="T",
        callback_id="c1",
    )
    body = json.loads(calls["/v3/videos"].content)
    assert vid == "vid-1"
    assert body["type"] == "avatar" and body["avatar_id"] == "look1" and body["voice_id"] == "v1"
    assert calls["/v3/videos"].headers["Idempotency-Key"] == "c1"

    await p.create_video(
        script="Hi",
        source=VideoSource(image_asset_id="asset-9"),
        voice_id="v1",
        title="T",
        callback_id="c2",
    )
    body = json.loads(calls["/v3/videos"].content)
    assert body["type"] == "image" and body["image"]["asset_id"] == "asset-9"
    with pytest.raises(VideoProviderError):
        await p.create_video(
            script="Hi", source=VideoSource(), voice_id="v", title="T", callback_id="c3"
        )


@pytest.mark.parametrize(
    ("status", "expected"),
    [("completed", "completed"), ("failed", "failed"), ("waiting", "processing")],
)
async def test_heygen_video_status(status, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v3/videos/vid-1"
        return httpx.Response(
            200,
            json={
                "data": {
                    "status": status,
                    "video_url": "https://v",
                    "thumbnail_url": "https://t",
                    "duration": 12,
                }
            },
        )

    state = await _provider(handler).get_video("vid-1")
    assert state.status == expected
    if expected == "completed":
        assert state.url == "https://v" and state.duration == 12.0
    if expected == "failed":
        assert state.error


@pytest.mark.parametrize(
    ("code", "retryable"), [(401, False), (400, False), (429, True), (503, True)]
)
async def test_heygen_errors_are_safe(code, retryable):
    p = _provider(lambda r: httpx.Response(code, text="secret upstream detail"))
    with pytest.raises(VideoProviderError) as info:
        await p.get_video("x")
    assert info.value.retryable is retryable
    assert "secret" not in info.value.message


async def test_heygen_network_error():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(VideoProviderError):
        await _provider(handler).list_voices()


async def test_fake_provider_lifecycle():
    p = FakeVideoProvider(delay_seconds=0)
    vid = await p.create_video(
        script="ok",
        source=VideoSource(avatar_id="fake-ava"),
        voice_id="v",
        title="t",
        callback_id="c",
    )
    assert (await p.get_video(vid)).status == "completed"
    bad = await p.create_video(
        script="#failvideo",
        source=VideoSource(avatar_id="fake-ava"),
        voice_id="v",
        title="t",
        callback_id="c",
    )
    assert (await p.get_video(bad)).status == "failed"
    slow = FakeVideoProvider(delay_seconds=60)
    assert (await slow.get_video(vid)).status == "processing"
    with pytest.raises(VideoProviderError):
        await p.get_video("garbage")


def test_video_script_respects_cost_guard():
    assert video_script("  Short   text. ", 500) == "Short text."
    long = "First sentence here. " * 50
    cut = video_script(long, 300)
    assert len(cut) <= 300 and cut.endswith(".")
