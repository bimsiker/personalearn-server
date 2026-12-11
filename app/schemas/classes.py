from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import Field

from app.schemas.common import CamelModel

if TYPE_CHECKING:
    from app.services.classes import AssignedItem


class JoinClassRequest(CamelModel):
    class_code: str = Field(min_length=4, max_length=20, examples=["K7QPM2XD"])


class ClassInfo(CamelModel):
    """A teacher's class as a student sees it (name only, never the teacher's email)."""

    teacher_id: str
    teacher_name: str
    class_code: str
    joined_at: datetime | None = None


class AssignRequest(CamelModel):
    student_ids: list[str] = Field(min_length=1, max_length=200)


class TeacherStudentSummary(CamelModel):
    """Mirrors the frontend's TeacherStudentSummary (src/types/classes.ts)."""

    student_id: str
    name: str
    joined_at: datetime
    total_assigned: int
    completed_count: int


class AssignedItemDetail(CamelModel):
    """Progress on one assigned material. Deliberately excludes the learner's preferences."""

    curriculum_id: str
    title: str
    course_title: str | None = None
    generation_status: str | None = Field(
        default=None, description="None until the learner personalizes it"
    )
    overall_progress: int = 0
    is_completed: bool = False
    enrolled_at: datetime | None = None
    last_activity_at: datetime | None = None

    @classmethod
    def from_item(cls, item: "AssignedItem") -> "AssignedItemDetail":
        course = item.course
        base = cls(curriculum_id=str(item.curriculum.id), title=item.curriculum.title)
        if course is None:
            return base
        return base.model_copy(
            update={
                "course_title": course.course_title or None,
                "generation_status": course.generation_status.value,
                "overall_progress": course.overall_progress,
                "is_completed": course.is_completed,
                "enrolled_at": course.enrolled_at,
                "last_activity_at": course.last_activity_at,
            }
        )


class StudentDetail(CamelModel):
    student_id: str
    name: str
    joined_at: datetime
    items: list[AssignedItemDetail]


class ChildIn(CamelModel):
    name: str = Field(min_length=1, max_length=60)
    avatar_color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$", examples=["#1f9d68"])


class ChildPatch(CamelModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    avatar_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


class ChildProfile(CamelModel):
    """Mirrors the frontend's ChildProfile, plus a progress summary for the dashboard."""

    child_id: str
    name: str
    avatar_color: str
    created_at: datetime
    total_assigned: int = 0
    completed_count: int = 0
