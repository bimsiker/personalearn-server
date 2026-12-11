from datetime import datetime

from beanie import Document, PydanticObjectId
from pydantic import Field
from pymongo import ASCENDING, IndexModel

from app.core.clock import utcnow


class UsageEvent(Document):
    """One costly action (a course generation, a video course), for daily per-account limits.

    Kept for two days, then removed automatically.
    """

    user_id: PydanticObjectId
    kind: str
    at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "usage_events"
        indexes = [
            IndexModel(
                [("user_id", ASCENDING), ("kind", ASCENDING), ("at", ASCENDING)], name="count"
            ),
            IndexModel([("at", ASCENDING)], expireAfterSeconds=2 * 24 * 3600, name="ttl"),
        ]
