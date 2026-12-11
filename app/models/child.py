"""A child profile managed by a parent (collection children).

Children have no account of their own: no email, no password. They learn through the
parent's session in "child mode" (`?childId=` on the learning routes).
"""

from datetime import datetime

from beanie import Document, PydanticObjectId
from pydantic import Field
from pymongo import ASCENDING, IndexModel

from app.core.clock import utcnow


class Child(Document):
    parent_id: PydanticObjectId
    name: str
    avatar_color: str
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "children"
        indexes = [
            IndexModel([("parent_id", ASCENDING), ("created_at", ASCENDING)], name="by_parent")
        ]
