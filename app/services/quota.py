"""Daily per-account limits on costly work (AI generation, avatar videos)."""

import logging
from datetime import timedelta

from beanie import PydanticObjectId

from app.core.clock import utcnow
from app.core.errors import AppError
from app.models.usage import UsageEvent

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)

COURSE_GENERATION = "course_generation"
VIDEO_COURSE = "video_course"

_MESSAGES = {
    COURSE_GENERATION: "You've built {limit} courses in the last 24 hours, the daily limit. "
    "Please try again tomorrow.",
    VIDEO_COURSE: "You've started videos for {limit} courses in the last 24 hours, the daily "
    "limit. Please try again tomorrow.",
}


async def consume(user_id: PydanticObjectId, kind: str, limit: int) -> None:
    """Record one use, or raise 429 DAILY_LIMIT if the account is at its limit (0 = none)."""
    if limit <= 0:
        return
    since = utcnow() - WINDOW
    used = await UsageEvent.find({"user_id": user_id, "kind": kind, "at": {"$gte": since}}).count()
    if used >= limit:
        logger.warning("Daily limit reached user=%s kind=%s limit=%d", user_id, kind, limit)
        raise AppError(
            429,
            "DAILY_LIMIT",
            _MESSAGES[kind].format(limit=limit),
            headers={"Retry-After": str(int(WINDOW.total_seconds()))},
        )
    await UsageEvent(user_id=user_id, kind=kind).insert()
