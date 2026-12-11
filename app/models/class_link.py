"""A student's membership in a teacher's class (collection class_links)."""

from datetime import datetime

from beanie import Document, PydanticObjectId
from pydantic import Field
from pymongo import ASCENDING, IndexModel

from app.core.clock import utcnow


class ClassLink(Document):
    teacher_id: PydanticObjectId
    student_id: PydanticObjectId
    joined_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "class_links"
        indexes = [
            IndexModel(
                [("teacher_id", ASCENDING), ("student_id", ASCENDING)],
                unique=True,
                name="one_link_per_pair",
            ),
            IndexModel([("student_id", ASCENDING)], name="by_student"),
        ]
