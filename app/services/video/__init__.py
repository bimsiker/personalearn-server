"""Avatar video behind a switch (VIDEO_PROVIDER): `fake` for local work, `heygen` (API v3).

A provider only talks to the video service. `services/videos.py` owns the business rules:
which lessons get a video, consent for custom photos, polling, webhooks and storage.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

from app.core.config import Settings

ProviderVideoStatus = Literal["pending", "processing", "completed", "failed"]


class VideoProviderError(Exception):
    """A provider call failed. `message` is safe to show to a learner."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class LibraryAvatar:
    id: str
    name: str
    gender: str | None = None
    preview_image_url: str | None = None
    preview_video_url: str | None = None
    default_voice_id: str | None = None


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    language: str | None = None
    gender: str | None = None
    preview_audio_url: str | None = None


@dataclass(frozen=True)
class VideoSource:
    """Who appears in the video: a library avatar look, or an uploaded photo asset."""

    avatar_id: str | None = None
    image_asset_id: str | None = None


@dataclass(frozen=True)
class VideoState:
    status: ProviderVideoStatus
    url: str | None = None
    thumbnail_url: str | None = None
    duration: float | None = None
    error: str | None = None


class VideoProvider(Protocol):
    name: str

    async def list_avatars(self) -> list[LibraryAvatar]: ...

    async def list_voices(self) -> list[Voice]: ...

    async def upload_photo(self, data: bytes, *, content_type: str, filename: str) -> str:
        """Upload a face photo; returns the provider's asset id."""
        ...

    async def create_video(
        self, *, script: str, source: VideoSource, voice_id: str, title: str, callback_id: str
    ) -> str:
        """Start rendering one video; returns the provider's video id."""
        ...

    async def get_video(self, video_id: str) -> VideoState: ...


def build_video_provider(settings: Settings) -> VideoProvider:
    if settings.video_provider == "heygen":
        from app.services.video.heygen import HeyGenProvider

        return HeyGenProvider(
            api_key=settings.heygen_api_key.get_secret_value(),
            resolution=settings.heygen_resolution,
        )
    from app.services.video.fake import FakeVideoProvider

    return FakeVideoProvider(delay_seconds=settings.fake_video_delay_seconds)
