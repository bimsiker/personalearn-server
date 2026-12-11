"""Avatar video for lessons (Milestone 4): avatars, consent, rendering, polling, webhooks.

Flow: the learner personalizes with media "video" or "mixed", then picks an avatar
(POST /heygen/video/{ucId}). Once the course text is ready, one video per lesson is
started with the provider. Results arrive by webhook (HeyGen) and by polling, which is
also the fallback when webhooks can't reach us (local development). Every write to a
course bumps `revision`, so concurrent quiz-progress saves retry instead of overwriting.
"""

import asyncio
import logging
import re
import time
import uuid
from typing import Any

from beanie import PydanticObjectId
from fastapi import UploadFile

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError
from app.models.avatar import CONSENT_STATEMENT, AvatarConsent, CustomAvatar
from app.models.user import User
from app.models.user_curriculum import (
    AvatarConfig,
    GenerationStatus,
    MicroLesson,
    UserCurriculum,
)
from app.services import quota
from app.services.jobs import JobQueue
from app.services.storage import FileStorage
from app.services.video import (
    LibraryAvatar,
    VideoProvider,
    VideoProviderError,
    VideoSource,
    VideoState,
    Voice,
)

logger = logging.getLogger(__name__)

CACHE_SECONDS = 3600
MAX_CUSTOM_AVATARS = 10
URL_REFRESH_SECONDS = 6 * 3600  # provider download links expire; re-fetch older ones
_ACTIVE = ("pending", "processing")
# A lesson stuck "pending" with no video this long was cut off mid-start.
STUCK_START_SECONDS = 600
INTERRUPTED_VIDEO = "Making this video was interrupted. Please try again."
_IMAGE_SIGNATURES = {
    b"\x89PNG\r\n\x1a\n": ("png", "image/png"),
    b"\xff\xd8\xff": ("jpeg", "image/jpeg"),
}


def _collection():
    return UserCurriculum.get_pymongo_collection()


def _lessons(course: UserCurriculum) -> list[tuple[int, MicroLesson]]:
    return [(m.module_number, lesson) for m in course.modules for lesson in m.lessons]


def video_script(script: str, max_chars: int) -> str:
    """The lesson script, cut at a sentence end if it's longer than the cost guard."""
    text = " ".join(script.split())
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > max_chars // 2 else cut.rstrip() + "…"


def summarize(course: UserCurriculum) -> tuple[str, int]:
    """Course-level (video_generation_status, video_generation_progress) from its lessons."""
    statuses = [lesson.video_status for _, lesson in _lessons(course)]
    requested = [s for s in statuses if s is not None]
    if not statuses or not requested:
        return "not_started", 0
    done = sum(1 for s in statuses if s == "completed")
    progress = round(done * 100 / len(statuses))
    if any(s in _ACTIVE for s in requested) or len(requested) < len(statuses):
        return "in_progress", progress
    if any(s == "failed" for s in requested):
        return "failed", progress
    return "completed", progress


class VideoService:
    def __init__(
        self, provider: VideoProvider, settings: Settings, jobs: JobQueue, storage: FileStorage
    ) -> None:
        self.provider = provider
        self.settings = settings
        self.jobs = jobs
        self.storage = storage
        self._cache: dict[str, tuple[float, list[Any]]] = {}

    # ------------------------------------------------------------ library

    async def _cached(self, key: str, load) -> list[Any]:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        try:
            value = await load()
        except VideoProviderError as exc:
            if hit:  # serve stale data rather than nothing
                logger.warning("Using stale %s list: %s", key, exc.message)
                return hit[1]
            raise AppError(503, "VIDEO_SERVICE_UNAVAILABLE", exc.message) from exc
        self._cache[key] = (time.monotonic(), value)
        return value

    async def library(self) -> list[LibraryAvatar]:
        return await self._cached("avatars", self.provider.list_avatars)

    async def voices(self) -> list[Voice]:
        return await self._cached("voices", self.provider.list_voices)

    async def custom_avatars(self, user: User) -> list[CustomAvatar]:
        return await CustomAvatar.find({"owner_id": user.id}).sort("created_at").to_list()

    def photo_url(self, avatar: CustomAvatar, base_url: str) -> str:
        file_type = "png" if avatar.photo_content_type == "image/png" else "jpeg"
        return self.storage.download_url(
            avatar.photo_key, filename=f"avatar.{file_type}", file_type=file_type, base_url=base_url
        )

    # ------------------------------------------------------------ custom avatars

    async def create_custom_avatar(
        self,
        user: User,
        *,
        name: str,
        photo: UploadFile,
        consent: bool,
        voice_id: str | None,
        ip_address: str | None,
        user_agent: str | None,
    ) -> CustomAvatar:
        if not consent:
            raise AppError(
                422,
                "CONSENT_REQUIRED",
                "Please confirm you have permission to use this person's likeness.",
            )
        if await CustomAvatar.find({"owner_id": user.id}).count() >= MAX_CUSTOM_AVATARS:
            raise AppError(
                409, "TOO_MANY_AVATARS", f"You can keep up to {MAX_CUSTOM_AVATARS} custom avatars."
            )
        max_bytes = self.settings.max_avatar_photo_mb * 1_000_000
        data = await photo.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise AppError(
                413,
                "FILE_TOO_LARGE",
                f"Photos can be up to {self.settings.max_avatar_photo_mb} MB.",
            )
        kind = next((v for sig, v in _IMAGE_SIGNATURES.items() if data.startswith(sig)), None)
        if kind is None:
            raise AppError(422, "UNSUPPORTED_FILE_TYPE", "Please upload a JPEG or PNG photo.")
        extension, content_type = kind
        if voice_id and voice_id not in {v.id for v in await self.voices()}:
            raise AppError(422, "UNKNOWN_VOICE", "We couldn't find that voice.")

        try:
            asset_id = await self.provider.upload_photo(
                data, content_type=content_type, filename=f"avatar.{extension}"
            )
        except VideoProviderError as exc:
            raise AppError(502, "VIDEO_SERVICE_ERROR", exc.message) from exc
        key = await self.storage.save(data, folder="avatars", extension=f".{extension}")
        avatar = CustomAvatar(
            owner_id=user.id,
            name=" ".join(name.split()),
            photo_key=key,
            photo_content_type=content_type,
            photo_size_bytes=len(data),
            provider=self.provider.name,
            provider_asset_id=asset_id,
            voice_id=voice_id or None,
            consent=AvatarConsent(
                confirmed_by=user.id,
                statement=CONSENT_STATEMENT,
                confirmed_at=utcnow(),
                ip_address=ip_address,
                user_agent=(user_agent or "")[:300] or None,
            ),
        )
        try:
            await avatar.insert()
        except Exception:
            await self.storage.delete(key)
            raise
        logger.info(
            "Custom avatar created avatar=%s user=%s (consent recorded)", avatar.id, user.id
        )
        return avatar

    async def own_custom_avatar(self, user: User, avatar_id: str) -> CustomAvatar:
        try:
            oid = PydanticObjectId(avatar_id)
        except Exception as exc:
            raise AppError(404, "NOT_FOUND", "We couldn't find that avatar.") from exc
        avatar = await CustomAvatar.find_one({"_id": oid, "owner_id": user.id})
        if avatar is None:
            raise AppError(404, "NOT_FOUND", "We couldn't find that avatar.")
        return avatar

    async def delete_custom_avatar(self, user: User, avatar_id: str) -> None:
        avatar = await self.own_custom_avatar(user, avatar_id)
        await avatar.delete()
        try:
            await self.storage.delete(avatar.photo_key)
        except Exception:
            logger.exception("Could not delete avatar photo avatar=%s", avatar.id)
        logger.info("Custom avatar deleted avatar=%s user=%s", avatar.id, user.id)

    # ------------------------------------------------------------ choosing an avatar

    async def resolve(self, user: User, avatar_id: str, voice_id: str | None) -> AvatarConfig:
        """Check an avatar choice (library look or the user's own photo) and pick a voice."""
        if re.fullmatch(r"[a-f0-9]{24}", avatar_id):
            custom = await self.own_custom_avatar(user, avatar_id)
            voice = voice_id or custom.voice_id or self.settings.heygen_default_voice_id
            if not voice and self.provider.name == "fake":
                voice = "fake-voice-female"
            if not voice:
                raise AppError(422, "VOICE_REQUIRED", "Choose a voice for your custom avatar.")
            config = AvatarConfig(
                avatar_id=str(custom.id), voice_id=voice, is_custom_avatar=True, name=custom.name
            )
        else:
            look = next((a for a in await self.library() if a.id == avatar_id), None)
            if look is None:
                raise AppError(422, "UNKNOWN_AVATAR", "We couldn't find that avatar.")
            voice = voice_id or look.default_voice_id or self.settings.heygen_default_voice_id
            if not voice:
                raise AppError(422, "VOICE_REQUIRED", "Choose a voice for this avatar.")
            config = AvatarConfig(avatar_id=look.id, voice_id=voice, name=look.name)
        if voice_id and voice_id not in {v.id for v in await self.voices()}:
            raise AppError(422, "UNKNOWN_VOICE", "We couldn't find that voice.")
        return config

    async def choose(
        self, course: UserCurriculum, user: User, config: AvatarConfig
    ) -> UserCurriculum:
        """Save the avatar for a course and start its videos (now, or once the text is ready)."""
        if not course.preferences.wants_video:
            raise AppError(
                409,
                "VIDEO_NOT_REQUESTED",
                "This course was personalized as text or audio. Personalize it with video to "
                "get video lessons.",
            )
        status, _ = summarize(course)
        if status == "in_progress" and any(
            lesson.video_status in _ACTIVE for _, lesson in _lessons(course)
        ):
            raise AppError(409, "VIDEO_IN_PROGRESS", "Your videos are still being made.")
        await quota.consume(user.id, quota.VIDEO_COURSE, self.settings.max_video_courses_per_day)
        changed = config.model_dump() != course.avatar_config.model_dump()
        update: dict[str, Any] = {"avatar_config": config.model_dump(), "updated_at": utcnow()}
        if changed:  # a new avatar re-renders every lesson
            for m_index, module in enumerate(course.modules):
                for l_index, _ in enumerate(module.lessons):
                    prefix = f"modules.{m_index}.lessons.{l_index}."
                    for field in (
                        "video_url",
                        "video_id",
                        "video_status",
                        "video_thumbnail",
                        "video_duration",
                        "video_error",
                        "video_requested_at",
                        "video_checked_at",
                    ):
                        update[prefix + field] = None
            update |= {"video_generation_status": "not_started", "video_generation_progress": 0}
        await _collection().update_one(
            {"_id": course.id}, {"$set": update, "$inc": {"revision": 1}}
        )
        logger.info(
            "Avatar chosen course=%s user=%s custom=%s changed=%s",
            course.id,
            user.id,
            config.is_custom_avatar,
            changed,
        )
        # Re-read: the text may have finished while the avatar was being saved, and the
        # "course ready" hook may have missed the avatar. Starting twice is harmless
        # (the job queue drops a duplicate render).
        updated = await UserCurriculum.get(course.id)
        if updated is not None and updated.generation_status == GenerationStatus.READY:
            await self.start(course.id)
        return updated

    async def start(self, course_id: PydanticObjectId) -> None:
        # A unique key per request: a retry must run even while an earlier render is still
        # polling. Two renders can't double-start a lesson (see _claim_lesson).
        await self.jobs.submit("render_videos", str(course_id), uuid.uuid4().hex[:12])

    async def on_course_ready(self, course_id: PydanticObjectId) -> None:
        """Called when a course's text is ready: start videos if an avatar was chosen."""
        course = await UserCurriculum.get(course_id)
        if course and course.preferences.wants_video and course.avatar_config.avatar_id:
            await self.start(course_id)

    async def resume_all(self) -> int:
        """At startup: keep polling videos that were rendering before a restart."""
        ids = await _collection().distinct(
            "_id", {"modules.lessons.video_status": {"$in": list(_ACTIVE)}}
        )
        for course_id in ids:
            await self.jobs.submit("poll_videos", str(course_id))
        if ids:
            logger.info("Resumed polling for %d course(s) with videos in progress", len(ids))
        return len(ids)

    # ------------------------------------------------------------ rendering

    async def _source(self, config: AvatarConfig) -> VideoSource:
        if not config.is_custom_avatar:
            return VideoSource(avatar_id=config.avatar_id)
        avatar = await CustomAvatar.get(PydanticObjectId(config.avatar_id))
        if avatar is None:
            raise VideoProviderError(
                "This course's custom avatar was deleted. Choose another avatar.", retryable=False
            )
        return VideoSource(image_asset_id=avatar.provider_asset_id)

    async def _set_lesson(
        self, course_id: PydanticObjectId, module_number: int, lesson_number: int, fields: dict
    ) -> None:
        await _collection().update_one(
            {"_id": course_id},
            {
                "$set": {f"modules.$[m].lessons.$[l].{k}": v for k, v in fields.items()},
                "$inc": {"revision": 1},
            },
            array_filters=[{"m.module_number": module_number}, {"l.lesson_number": lesson_number}],
        )

    async def _claim_lesson(
        self, course_id: PydanticObjectId, module_number: int, lesson_number: int
    ) -> bool:
        """Atomically mark a lesson's video as starting; False if another render has it."""
        free = {"$in": [None, "failed"]}
        result = await _collection().update_one(
            # The condition must be in the query: "$inc" alone would count as a change.
            {
                "_id": course_id,
                "modules": {
                    "$elemMatch": {
                        "module_number": module_number,
                        "lessons": {
                            "$elemMatch": {"lesson_number": lesson_number, "video_status": free}
                        },
                    }
                },
            },
            {
                "$set": {
                    "modules.$[m].lessons.$[l].video_status": "pending",
                    "modules.$[m].lessons.$[l].video_error": None,
                    "modules.$[m].lessons.$[l].video_requested_at": utcnow(),
                },
                "$inc": {"revision": 1},
            },
            array_filters=[
                {"m.module_number": module_number},
                {"l.lesson_number": lesson_number, "l.video_status": free},
            ],
        )
        return result.modified_count == 1

    async def _recompute(self, course_id: PydanticObjectId) -> UserCurriculum | None:
        course = await UserCurriculum.get(course_id)
        if course is None:
            return None
        status, progress = summarize(course)
        if (status, progress) != (course.video_generation_status, course.video_generation_progress):
            await _collection().update_one(
                {"_id": course_id},
                {
                    "$set": {
                        "video_generation_status": status,
                        "video_generation_progress": progress,
                    },
                    "$inc": {"revision": 1},
                },
            )
            course.video_generation_status, course.video_generation_progress = status, progress
        return course

    async def render(self, course_id: PydanticObjectId) -> None:
        """Start a video for every lesson that has none (or whose video failed), then poll."""
        course = await UserCurriculum.get(course_id)
        if (
            course is None
            or course.generation_status != GenerationStatus.READY
            or not course.preferences.wants_video
            or not course.avatar_config.avatar_id
        ):
            return
        config = course.avatar_config
        try:
            source = await self._source(config)
        except VideoProviderError as exc:
            source, source_error = None, exc.message
        else:
            source_error = None

        started = 0
        for module_number, lesson in _lessons(course):
            if lesson.video_status in ("completed", *_ACTIVE):
                continue
            if not await self._claim_lesson(course.id, module_number, lesson.lesson_number):
                continue  # another render started it meanwhile
            fields: dict[str, Any]
            try:
                if source is None:
                    raise VideoProviderError(source_error or "No avatar.", retryable=False)
                video_id = await self.provider.create_video(
                    script=video_script(lesson.script, self.settings.max_video_script_chars),
                    source=source,
                    voice_id=config.voice_id or "",
                    title=f"{course.course_title} {module_number}.{lesson.lesson_number} "
                    f"{lesson.lesson_title}",
                    callback_id=f"{course.id}:{module_number}:{lesson.lesson_number}:"
                    f"{uuid.uuid4().hex[:8]}",
                )
                fields = {
                    "video_id": video_id,
                    "video_status": "processing",
                    "video_url": None,
                    "video_error": None,
                    "video_requested_at": utcnow(),
                }
                started += 1
            except VideoProviderError as exc:
                logger.warning(
                    "Video start failed course=%s lesson=%d.%d: %s",
                    course.id,
                    module_number,
                    lesson.lesson_number,
                    exc.message,
                )
                fields = {"video_status": "failed", "video_error": exc.message}
            await self._set_lesson(course.id, module_number, lesson.lesson_number, fields)
        await self._recompute(course.id)
        logger.info("Videos started course=%s count=%d", course.id, started)
        if started:
            await self.poll(course.id)

    async def poll(self, course_id: PydanticObjectId) -> None:
        """Poll the provider until every video is finished (fallback for webhooks)."""
        deadline = time.monotonic() + self.settings.video_poll_max_minutes * 60
        while time.monotonic() < deadline:
            await asyncio.sleep(self.settings.video_poll_interval_seconds)
            course = await UserCurriculum.get(course_id)
            if course is None:
                return
            course = await self.refresh(course, force=True)
            if course is None or course.video_generation_status != "in_progress":
                return
        logger.warning(
            "Stopped polling videos after %d min course=%s",
            self.settings.video_poll_max_minutes,
            course_id,
        )

    async def refresh(
        self, course: UserCurriculum, *, force: bool = False
    ) -> UserCurriculum | None:
        """Check unfinished videos (and expiring download links) with the provider."""
        now = utcnow()
        for module_number, lesson in _lessons(course):
            if not lesson.video_id:
                # Claimed but never sent (the process stopped mid-start): let it be retried.
                requested = lesson.video_requested_at
                if (
                    lesson.video_status == "pending"
                    and requested is not None
                    and (now - requested).total_seconds() > STUCK_START_SECONDS
                ):
                    await self._set_lesson(
                        course.id,
                        module_number,
                        lesson.lesson_number,
                        {"video_status": "failed", "video_error": INTERRUPTED_VIDEO},
                    )
                continue
            checked = lesson.video_checked_at
            age = (now - checked).total_seconds() if checked else None
            due = (lesson.video_status in _ACTIVE and (force or age is None or age >= 10)) or (
                lesson.video_status == "completed"
                and self.provider.name != "fake"
                and age is not None
                and age >= URL_REFRESH_SECONDS
            )
            if not due:
                continue
            try:
                state = await self.provider.get_video(lesson.video_id)
            except VideoProviderError as exc:
                logger.warning(
                    "Video status check failed video=%s: %s", lesson.video_id, exc.message
                )
                continue
            await self._set_lesson(
                course.id, module_number, lesson.lesson_number, self._fields(state, now)
            )
        return await self._recompute(course.id)

    @staticmethod
    def _fields(state: VideoState, now) -> dict[str, Any]:
        fields: dict[str, Any] = {"video_status": state.status, "video_checked_at": now}
        if state.status == "completed":
            fields |= {
                "video_url": state.url,
                "video_thumbnail": state.thumbnail_url,
                "video_duration": state.duration,
                "video_error": None,
            }
        elif state.status == "failed":
            fields["video_error"] = state.error or "The video couldn't be made."
        return fields

    async def apply(self, video_id: str, state: VideoState) -> bool:
        """Record a result for one video (from a webhook). False if no lesson has that video."""
        course = await UserCurriculum.find_one({"modules.lessons.video_id": video_id})
        if course is None:
            return False
        for module_number, lesson in _lessons(course):
            if lesson.video_id == video_id:
                if lesson.video_status == "completed" and state.status in _ACTIVE:
                    continue  # a stale answer never undoes a finished video
                await self._set_lesson(
                    course.id, module_number, lesson.lesson_number, self._fields(state, utcnow())
                )
        await self._recompute(course.id)
        return True

    async def apply_from_provider(self, video_id: str) -> None:
        try:
            state = await self.provider.get_video(video_id)
        except VideoProviderError as exc:
            logger.warning("Video status fetch failed video=%s: %s", video_id, exc.message)
            return
        await self.apply(video_id, state)
