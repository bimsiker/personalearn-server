"""HeyGen API v3 (https://developers.heygen.com). v1/v2 were retired on 2026-10-31.

Endpoints used:
- GET  /v3/avatars/looks          library avatars (`id` is passed as `avatar_id`)
- GET  /v3/models/audio/voices    voices
- POST /v3/assets                 upload a face photo (multipart `file`) -> `asset_id`
- POST /v3/videos                 start a video -> `data.video_id`
- GET  /v3/videos/{video_id}      status: pending | processing | completed | failed

Error bodies from HeyGen are logged (never shown to learners) and turned into a
VideoProviderError with a safe message.
"""

import logging
from typing import Any

import httpx

from app.services.video import (
    LibraryAvatar,
    VideoProviderError,
    VideoSource,
    VideoState,
    Voice,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://api.heygen.com"
MAX_PAGES = 4
_STATUSES = {"pending", "processing", "completed", "failed"}


class HeyGenProvider:
    name = "heygen"

    def __init__(
        self,
        api_key: str,
        *,
        resolution: str = "720p",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._resolution = resolution
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=httpx.Timeout(30, connect=10),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            logger.warning("HeyGen %s %s failed: %s", method, url, type(exc).__name__)
            raise VideoProviderError("The video service is unreachable. Try again later.") from exc
        if response.status_code >= 400:
            logger.warning(
                "HeyGen %s %s -> %d %s", method, url, response.status_code, response.text[:500]
            )
            if response.status_code in (401, 403):
                raise VideoProviderError(
                    "The video service rejected our credentials.", retryable=False
                )
            if response.status_code == 429 or response.status_code >= 500:
                raise VideoProviderError("The video service is busy. Try again later.")
            raise VideoProviderError("The video service couldn't do that.", retryable=False)
        try:
            body = response.json()
        except ValueError as exc:
            raise VideoProviderError("The video service sent an unexpected answer.") from exc
        return body if isinstance(body, dict) else {}

    async def _paged(self, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            page = await self._request(
                "GET", url, params={**params, **({"token": token} if token else {})}
            )
            items.extend(x for x in page.get("data") or [] if isinstance(x, dict))
            token = page.get("next_token")
            if not page.get("has_more") or not token:
                break
        return items

    async def list_avatars(self) -> list[LibraryAvatar]:
        looks = await self._paged("/v3/avatars/looks", {"ownership": "public", "limit": 50})
        return [
            LibraryAvatar(
                id=str(look["id"]),
                name=str(look.get("name") or "Avatar"),
                gender=look.get("gender"),
                preview_image_url=look.get("preview_image_url"),
                preview_video_url=look.get("preview_video_url"),
                default_voice_id=look.get("default_voice_id"),
            )
            for look in looks
            if look.get("id") and look.get("status") in (None, "completed")
        ]

    async def list_voices(self) -> list[Voice]:
        voices = await self._paged(
            "/v3/models/audio/voices", {"type": "public", "limit": 50, "language": "English"}
        )
        return [
            Voice(
                id=str(v["voice_id"]),
                name=str(v.get("name") or v["voice_id"]),
                language=v.get("language"),
                gender=v.get("gender"),
                preview_audio_url=v.get("preview_audio_url"),
            )
            for v in voices
            if v.get("voice_id") and v.get("status") in (None, "ACTIVE")
        ]

    async def upload_photo(self, data: bytes, *, content_type: str, filename: str) -> str:
        body = await self._request(
            "POST", "/v3/assets", files={"file": (filename, data, content_type)}
        )
        asset_id = (body.get("data") or {}).get("asset_id")
        if not asset_id:
            raise VideoProviderError("The photo couldn't be uploaded.", retryable=False)
        return str(asset_id)

    async def create_video(
        self, *, script: str, source: VideoSource, voice_id: str, title: str, callback_id: str
    ) -> str:
        payload: dict[str, Any] = {
            "script": script,
            "voice_id": voice_id,
            "title": title[:200],
            "callback_id": callback_id,
            "resolution": self._resolution,
            "aspect_ratio": "16:9",
        }
        if source.avatar_id:
            payload |= {"type": "avatar", "avatar_id": source.avatar_id}
        elif source.image_asset_id:
            payload |= {
                "type": "image",
                "image": {"type": "asset_id", "asset_id": source.image_asset_id},
            }
        else:
            raise VideoProviderError("No avatar was chosen for this video.", retryable=False)
        body = await self._request(
            "POST", "/v3/videos", json=payload, headers={"Idempotency-Key": callback_id[:255]}
        )
        video_id = (body.get("data") or {}).get("video_id")
        if not video_id:
            raise VideoProviderError("The video couldn't be started.")
        return str(video_id)

    async def get_video(self, video_id: str) -> VideoState:
        body = await self._request("GET", f"/v3/videos/{video_id}")
        data = body.get("data") or {}
        status = data.get("status")
        if status not in _STATUSES:
            status = "processing"  # e.g. "waiting": not finished yet
        duration = data.get("duration")
        return VideoState(
            status=status,
            url=data.get("video_url"),
            thumbnail_url=data.get("thumbnail_url"),
            duration=float(duration) if isinstance(duration, int | float) else None,
            error="The video couldn't be made." if status == "failed" else None,
        )
