"""The background tasks, by name. Used by the in-process runner and by the ARQ worker.

Arguments are strings (ids) so a job can be queued in Redis and run in another process.
"""

from collections.abc import Callable

from beanie import PydanticObjectId

from app.core.config import Settings
from app.services import learning
from app.services.ai import AIProvider
from app.services.jobs import TASK_NAMES, Handler
from app.services.videos import VideoService


def build_handlers(
    *, settings: Settings, get_ai: Callable[[], AIProvider], videos: VideoService
) -> dict[str, Handler]:
    """get_ai is called per job, so the API's current provider is always used."""

    async def generate_course(course_id: str, attempt: str = "") -> None:
        await learning.run_generation(
            PydanticObjectId(course_id),
            ai=get_ai(),
            settings=settings,
            on_ready=videos.on_course_ready,
        )

    async def render_videos(course_id: str, request: str = "") -> None:
        await videos.render(PydanticObjectId(course_id))

    async def poll_videos(course_id: str) -> None:
        await videos.poll(PydanticObjectId(course_id))

    async def video_detail(video_id: str) -> None:
        await videos.apply_from_provider(video_id)

    handlers: dict[str, Handler] = {
        "generate_course": generate_course,
        "render_videos": render_videos,
        "poll_videos": poll_videos,
        "video_detail": video_detail,
    }
    assert set(handlers) == set(TASK_NAMES)  # noqa: S101 - a programming error, not input
    return handlers
