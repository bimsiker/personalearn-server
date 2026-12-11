"""Avatar video: the avatar library, custom photo avatars (with consent), lesson videos,
and the HeyGen webhook. Paths keep the /heygen prefix the frontend already uses."""

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from pymongo.errors import DuplicateKeyError

from app.core.config import Settings
from app.core.deps import get_current_user, get_settings_dep, get_videos
from app.core.errors import AppError
from app.core.rate_limit import rate_limit
from app.models.avatar import WebhookEvent
from app.models.user import User
from app.schemas.common import error_docs
from app.schemas.video import (
    AvatarListOut,
    AvatarOut,
    ChooseAvatarRequest,
    VideoStatusOut,
    VoiceOut,
)
from app.services import learning
from app.services.video import VideoState
from app.services.videos import VideoService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["avatar video"])


def _custom_out(videos: VideoService, avatar, request: Request) -> AvatarOut:
    return AvatarOut(
        id=str(avatar.id),
        name=avatar.name,
        preview_image_url=videos.photo_url(avatar, str(request.base_url)),
        default_voice_id=avatar.voice_id,
        is_custom=True,
        created_at=avatar.created_at,
    )


@router.get(
    "/heygen/avatars",
    response_model=AvatarListOut,
    summary="The avatar library plus your own custom (photo) avatars",
    responses=error_docs(401, 503),
)
async def list_avatars(
    request: Request,
    user: User = Depends(get_current_user),
    videos: VideoService = Depends(get_videos),
) -> AvatarListOut:
    library = await videos.library()
    custom = await videos.custom_avatars(user)
    return AvatarListOut(
        library=[
            AvatarOut(
                id=a.id,
                name=a.name,
                gender=a.gender,
                preview_image_url=a.preview_image_url,
                preview_video_url=a.preview_video_url,
                default_voice_id=a.default_voice_id,
            )
            for a in library
        ],
        custom=[_custom_out(videos, a, request) for a in custom],
    )


@router.get(
    "/heygen/voices",
    response_model=list[VoiceOut],
    summary="Voices an avatar can speak with",
    responses=error_docs(401, 503),
)
async def list_voices(
    user: User = Depends(get_current_user), videos: VideoService = Depends(get_videos)
) -> list[VoiceOut]:
    return [VoiceOut(**vars(v)) for v in await videos.voices()]


@router.post(
    "/heygen/avatars",
    status_code=status.HTTP_201_CREATED,
    response_model=AvatarOut,
    summary="Upload a photo to be taught by (JPEG/PNG). Requires consent to use the likeness",
    description=(
        "Multipart: `name`, `photo`, `consent=true` (you are the person, or have their "
        "permission), optional `voiceId`. The consent is stored with a timestamp."
    ),
    responses=error_docs(401, 409, 413, 422, 429, 502),
    dependencies=[rate_limit("avatar-upload", limit=10, window_seconds=3600)],
)
async def create_avatar(
    request: Request,
    name: str = Form(min_length=1, max_length=60),
    photo: UploadFile = File(description="A clear, front-facing photo (JPEG or PNG)"),
    consent: bool = Form(default=False),
    voice_id: str | None = Form(default=None, alias="voiceId", max_length=200),
    user: User = Depends(get_current_user),
    videos: VideoService = Depends(get_videos),
) -> AvatarOut:
    avatar = await videos.create_custom_avatar(
        user,
        name=name,
        photo=photo,
        consent=consent,
        voice_id=voice_id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return _custom_out(videos, avatar, request)


@router.delete(
    "/heygen/avatars/{avatar_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete one of your custom avatars and its photo",
    responses=error_docs(401, 404),
)
async def delete_avatar(
    avatar_id: str,
    user: User = Depends(get_current_user),
    videos: VideoService = Depends(get_videos),
) -> Response:
    await videos.delete_custom_avatar(user, avatar_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/heygen/video/{user_curriculum_id}",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=VideoStatusOut,
    summary="Choose the avatar for a video course and start its lesson videos",
    description=(
        "Videos start now if the course text is ready, otherwise as soon as it is. Calling "
        "this again retries failed lessons; a different avatar re-renders every lesson. "
        "409 VIDEO_NOT_REQUESTED for text/audio courses."
    ),
    responses=error_docs(401, 404, 409, 422, 429, 503),
    dependencies=[rate_limit("video-start", limit=20, window_seconds=3600)],
)
async def choose_avatar(
    user_curriculum_id: str,
    body: ChooseAvatarRequest,
    user: User = Depends(get_current_user),
    videos: VideoService = Depends(get_videos),
) -> VideoStatusOut:
    course = await learning.owned_course(user_curriculum_id, user)
    config = await videos.resolve(user, body.avatar_id, body.voice_id)
    return VideoStatusOut.from_doc(await videos.choose(course, user, config))


@router.get(
    "/heygen/video/{user_curriculum_id}/status",
    response_model=VideoStatusOut,
    summary="Video progress for a course, per lesson (poll while in_progress)",
    responses=error_docs(401, 404),
)
async def video_status(
    user_curriculum_id: str,
    user: User = Depends(get_current_user),
    videos: VideoService = Depends(get_videos),
) -> VideoStatusOut:
    course = await learning.owned_course(user_curriculum_id, user)
    refreshed = await videos.refresh(course)  # polling fallback; rate-limited per lesson
    return VideoStatusOut.from_doc(refreshed or course)


# ============================================================ webhook

SUCCESS_EVENTS = {"avatar_video.success", "video_generation.success"}
FAIL_EVENTS = {"avatar_video.fail", "video_generation.fail"}


@router.post(
    "/webhooks/heygen",
    summary="HeyGen delivery of video results (signature-verified, idempotent)",
    include_in_schema=True,
    responses=error_docs(401, 404),
)
async def heygen_webhook(
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    videos: VideoService = Depends(get_videos),
) -> dict[str, str]:
    secret = settings.heygen_webhook_secret.get_secret_value()
    if not secret:
        raise AppError(404, "NOT_FOUND", "Webhooks are not enabled.")
    raw = await request.body()
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    signature = request.headers.get("signature", "")
    if not hmac.compare_digest(signature.strip().lower(), expected):
        logger.warning("HeyGen webhook rejected: bad signature")
        raise AppError(401, "INVALID_SIGNATURE", "Invalid signature.")
    try:
        payload = json.loads(raw)
        event_type = str(payload.get("event_type", ""))
        data = payload.get("event_data") or {}
        video_id = str(data.get("video_id") or "")
    except (ValueError, AttributeError) as exc:
        raise AppError(422, "INVALID_PAYLOAD", "Invalid payload.") from exc

    event_id = request.headers.get("x-heygen-event-id") or hashlib.sha256(raw).hexdigest()
    try:
        await WebhookEvent(provider="heygen", event_id=event_id, event_type=event_type).insert()
    except DuplicateKeyError:
        return {"status": "duplicate"}

    if not video_id or event_type not in SUCCESS_EVENTS | FAIL_EVENTS:
        logger.info("HeyGen webhook ignored type=%s", event_type)
        return {"status": "ignored"}
    if event_type in SUCCESS_EVENTS and data.get("url"):
        found = await videos.apply(video_id, VideoState(status="completed", url=data["url"]))
        # Fetch thumbnail and duration in the background (answer HeyGen within 5 s).
        if found:
            videos.jobs.submit(
                f"video-detail:{video_id}", lambda: videos.apply_from_provider(video_id)
            )
    else:
        videos.jobs.submit(f"video-detail:{video_id}", lambda: videos.apply_from_provider(video_id))
    logger.info("HeyGen webhook handled type=%s video=%s", event_type, video_id)
    return {"status": "ok"}
