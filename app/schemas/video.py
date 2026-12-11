from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models.user_curriculum import UserCurriculum, VideoGenerationStatus, VideoStatus
from app.schemas.common import CamelModel
from app.schemas.learning import AvatarConfigOut


class AvatarOut(CamelModel):
    """A library avatar or one of your custom (photo) avatars."""

    id: str = Field(description="Pass as avatarId to POST /heygen/video/{ucId}")
    name: str
    gender: str | None = None
    preview_image_url: str | None = None
    preview_video_url: str | None = None
    default_voice_id: str | None = None
    is_custom: bool = False
    created_at: datetime | None = None


class AvatarListOut(CamelModel):
    library: list[AvatarOut]
    custom: list[AvatarOut]


class VoiceOut(CamelModel):
    id: str
    name: str
    language: str | None = None
    gender: str | None = None
    preview_audio_url: str | None = None


class ChooseAvatarRequest(CamelModel):
    avatar_id: str = Field(min_length=1, max_length=200)
    voice_id: str | None = Field(default=None, max_length=200)


class LessonVideoOut(CamelModel):
    module_number: int
    lesson_number: int
    lesson_title: str
    video_status: VideoStatus | None = None
    video_url: str | None = None
    video_thumbnail: str | None = None
    video_duration: float | None = None
    video_error: str | None = None


class VideoStatusOut(CamelModel):
    user_curriculum_id: str
    media_preference: Literal["video", "audio", "text", "mixed"]
    generation_status: str
    avatar: AvatarConfigOut
    video_generation_status: VideoGenerationStatus
    video_generation_progress: int
    lessons: list[LessonVideoOut]

    @classmethod
    def from_doc(cls, doc: UserCurriculum) -> "VideoStatusOut":
        return cls(
            user_curriculum_id=str(doc.id),
            media_preference=doc.preferences.media_preference,
            generation_status=doc.generation_status.value,
            avatar=AvatarConfigOut(**doc.avatar_config.model_dump()),
            video_generation_status=doc.video_generation_status,
            video_generation_progress=doc.video_generation_progress,
            lessons=[
                LessonVideoOut(
                    module_number=m.module_number,
                    lesson_number=lesson.lesson_number,
                    lesson_title=lesson.lesson_title,
                    video_status=lesson.video_status,
                    video_url=lesson.video_url,
                    video_thumbnail=lesson.video_thumbnail,
                    video_duration=lesson.video_duration,
                    video_error=lesson.video_error,
                )
                for m in doc.modules
                for lesson in m.lessons
            ],
        )
