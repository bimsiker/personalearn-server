"""Teacher classes: class codes, students joining, the roster, and assigning material.

Privacy rule: teachers see a student's name and progress on material *they* assigned,
never the student's learning preferences, avatar choices, or their own uploads.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError

from app.core.errors import AppError
from app.models.class_link import ClassLink
from app.models.curriculum import Assignment, Curriculum, list_without_text
from app.models.user import Role, User
from app.models.user_curriculum import Learner, UserCurriculum
from app.services.learning import courses_for_learner

logger = logging.getLogger(__name__)


def normalize_code(code: str) -> str:
    return "".join(code.split()).upper()


def _code_not_found() -> AppError:
    return AppError(404, "CLASS_NOT_FOUND", "We couldn't find a class with that code.")


async def teacher_for_code(code: str) -> User:
    code = normalize_code(code)
    if not code:
        raise _code_not_found()
    teacher = await User.find_one({"class_code": code, "role": Role.TEACHER.value})
    if teacher is None:
        raise _code_not_found()
    return teacher


async def join(student: User, code: str) -> User:
    if student.role is not Role.STUDENT:
        raise AppError(403, "FORBIDDEN", "Only student accounts can join a class.")
    teacher = await teacher_for_code(code)
    try:
        await ClassLink(teacher_id=teacher.id, student_id=student.id).insert()
    except DuplicateKeyError as exc:
        raise AppError(409, "ALREADY_JOINED", "You're already in this class.") from exc
    logger.info("Student joined class teacher=%s student=%s", teacher.id, student.id)
    return teacher


async def leave(student: User, teacher_id: str) -> None:
    oid = _oid(teacher_id, "class")
    result = await ClassLink.find_one({"teacher_id": oid, "student_id": student.id}).delete()
    if not result or result.deleted_count == 0:
        raise AppError(404, "NOT_FOUND", "You're not in that class.")
    logger.info("Student left class teacher=%s student=%s", oid, student.id)


async def my_teachers(student: User) -> list[tuple[User, datetime]]:
    links = await ClassLink.find({"student_id": student.id}).sort("joined_at").to_list()
    teachers = {
        t.id: t
        for t in await User.find({"_id": {"$in": [link.teacher_id for link in links]}}).to_list()
    }
    return [
        (teachers[link.teacher_id], link.joined_at) for link in links if link.teacher_id in teachers
    ]


async def student_ids(teacher: User) -> list[PydanticObjectId]:
    links = await ClassLink.find({"teacher_id": teacher.id}).to_list()
    return [link.student_id for link in links]


def _oid(value: str, what: str) -> PydanticObjectId:
    try:
        return PydanticObjectId(value)
    except Exception as exc:
        raise AppError(404, "NOT_FOUND", f"We couldn't find that {what}.") from exc


async def linked_student(teacher: User, student_id: str) -> tuple[User, ClassLink]:
    """A student in this teacher's class; 404 otherwise (no existence leak)."""
    oid = _oid(student_id, "student")
    link = await ClassLink.find_one({"teacher_id": teacher.id, "student_id": oid})
    student = await User.get(oid) if link else None
    if link is None or student is None:
        raise AppError(404, "NOT_FOUND", "We couldn't find that student in your class.")
    return student, link


async def validate_students(teacher: User, ids: list[str]) -> list[PydanticObjectId]:
    """Parse and check that every id is a student in this teacher's class (422 otherwise)."""
    wanted: list[PydanticObjectId] = []
    for raw in dict.fromkeys(i.strip() for i in ids if i.strip()):
        try:
            wanted.append(PydanticObjectId(raw))
        except Exception as exc:
            raise AppError(
                422, "NOT_IN_CLASS", "Some of those students aren't in your class."
            ) from exc
    if not wanted:
        raise AppError(422, "NO_STUDENTS", "Choose at least one student.")
    linked = set(await student_ids(teacher))
    if any(oid not in linked for oid in wanted):
        raise AppError(422, "NOT_IN_CLASS", "Some of those students aren't in your class.")
    return wanted


async def assign(curriculum: Curriculum, teacher: User, ids: list[str]) -> Curriculum:
    """Add students to a material's assignments (already-assigned students are skipped)."""
    wanted = await validate_students(teacher, ids)
    current = {(a.learner_type, a.learner_id) for a in curriculum.assigned_to}
    new = [
        Assignment(learner_type="user", learner_id=oid)
        for oid in wanted
        if ("user", oid) not in current
    ]
    if new:
        await Curriculum.find_one({"_id": curriculum.id}).update(
            {
                "$push": {"assigned_to": {"$each": [a.model_dump() for a in new]}},
                "$set": {"assigned_by": teacher.id},
            }
        )
        curriculum.assigned_to.extend(new)
        curriculum.assigned_by = teacher.id
    logger.info(
        "Material assigned curriculum=%s teacher=%s new=%d", curriculum.id, teacher.id, len(new)
    )
    return curriculum


# ============================================================ roster and progress


@dataclass(frozen=True)
class AssignedItem:
    curriculum: Curriculum
    course: UserCurriculum | None


async def assigned_items(owner: User, learner: Learner) -> list[AssignedItem]:
    """Material `owner` assigned to `learner`, with the learner's course if they started one."""
    docs = await list_without_text(
        {
            "created_by": owner.id,
            "assigned_to": {"$elemMatch": {"learner_type": learner.type, "learner_id": learner.id}},
        },
    )
    courses = await courses_for_learner(learner, [d.id for d in docs])
    return [AssignedItem(curriculum=d, course=courses.get(d.id)) for d in docs]


@dataclass(frozen=True)
class RosterRow:
    student: User
    joined_at: datetime
    total_assigned: int
    completed_count: int


async def roster(teacher: User) -> list[RosterRow]:
    links = await ClassLink.find({"teacher_id": teacher.id}).sort("joined_at").to_list()
    students = {
        s.id: s
        for s in await User.find({"_id": {"$in": [link.student_id for link in links]}}).to_list()
    }
    rows: list[RosterRow] = []
    for link in links:
        student = students.get(link.student_id)
        if student is None:
            continue
        items = await assigned_items(teacher, Learner(type="user", id=student.id))
        rows.append(
            RosterRow(
                student=student,
                joined_at=link.joined_at,
                total_assigned=len(items),
                completed_count=sum(1 for i in items if i.course and i.course.is_completed),
            )
        )
    return rows


async def remove_student(teacher: User, student_id: str) -> None:
    student, link = await linked_student(teacher, student_id)
    await link.delete()
    # The teacher's material leaves the student's library. Courses the student already
    # built stay theirs (reachable by course id) but no longer count for the teacher.
    await Curriculum.get_pymongo_collection().update_many(
        {"created_by": teacher.id},
        {"$pull": {"assigned_to": {"learner_type": "user", "learner_id": student.id}}},
    )
    logger.info("Student removed from class teacher=%s student=%s", teacher.id, student.id)
