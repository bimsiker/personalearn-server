"""Stand-in video provider: a small library, and lesson "videos" that finish after a delay.

Video ids encode their creation time, so status checks need no shared state (the
webhook-less polling path works across restarts). The finished video is a short sample
clip served by this server at /static/fake-lesson-video.webm.
"""

import asyncio
import time
import uuid
from urllib.parse import quote

from app.services.video import (
    LibraryAvatar,
    VideoProviderError,
    VideoSource,
    VideoState,
    Voice,
)

FAKE_VIDEO_PATH = "/static/fake-lesson-video.webm"
FAIL_MARKER = "#failvideo"  # put this in a lesson script (or avatar name) to test failures

_PEOPLE = [
    ("fake-ava", "Ava", "female", "#ff3f00"),
    ("fake-liam", "Liam", "male", "#1f9d68"),
    ("fake-zoe", "Zoe", "female", "#3a6ea5"),
    ("fake-kofi", "Kofi", "male", "#8a5cd6"),
    ("fake-priya", "Priya", "female", "#c2417e"),
    ("fake-noah", "Noah", "male", "#d9670a"),
]


def _portrait(initial: str, color: str) -> str:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'>"
        f"<rect width='300' height='300' fill='{color}'/>"
        "<circle cx='150' cy='120' r='60' fill='#fff' fill-opacity='.85'/>"
        "<rect x='60' y='195' width='180' height='120' rx='60' fill='#fff' fill-opacity='.85'/>"
        f"<text x='150' y='140' font-size='56' text-anchor='middle' font-family='sans-serif' "
        f"fill='{color}'>{initial}</text></svg>"
    )
    return "data:image/svg+xml;utf8," + quote(svg)


class FakeVideoProvider:
    name = "fake"

    def __init__(self, delay_seconds: float = 5) -> None:
        self.delay_seconds = delay_seconds

    async def list_avatars(self) -> list[LibraryAvatar]:
        return [
            LibraryAvatar(
                id=avatar_id,
                name=name,
                gender=gender,
                preview_image_url=_portrait(name[0], color),
                default_voice_id=f"fake-voice-{gender}",
            )
            for avatar_id, name, gender, color in _PEOPLE
        ]

    async def list_voices(self) -> list[Voice]:
        return [
            Voice(
                id="fake-voice-female", name="Warm (female)", language="English", gender="female"
            ),
            Voice(id="fake-voice-male", name="Calm (male)", language="English", gender="male"),
        ]

    async def upload_photo(self, data: bytes, *, content_type: str, filename: str) -> str:
        await asyncio.sleep(0)
        return f"fake-asset-{uuid.uuid4().hex[:12]}"

    async def create_video(
        self, *, script: str, source: VideoSource, voice_id: str, title: str, callback_id: str
    ) -> str:
        if not (source.avatar_id or source.image_asset_id):
            raise VideoProviderError("No avatar was chosen for this video.", retryable=False)
        failing = FAIL_MARKER in script or FAIL_MARKER in title
        return f"fake-{int(time.time() * 1000)}-{'f' if failing else 'o'}-{uuid.uuid4().hex[:8]}"

    async def get_video(self, video_id: str) -> VideoState:
        try:
            _, created_ms, outcome, _ = video_id.split("-", 3)
            created = int(created_ms) / 1000
        except ValueError as exc:
            raise VideoProviderError("Unknown video.", retryable=False) from exc
        if time.time() - created < self.delay_seconds:
            return VideoState(status="processing")
        if outcome == "f":
            return VideoState(status="failed", error="The video couldn't be made (test failure).")
        return VideoState(status="completed", url=FAKE_VIDEO_PATH, thumbnail_url=None, duration=3.0)
