"""Teacher classes: students join with a class code; teachers see their roster and progress."""

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.deps import require_role
from app.core.rate_limit import rate_limit
from app.models.user import Role, User
from app.models.user_curriculum import Learner
from app.schemas.classes import (
    AssignedItemDetail,
    ClassInfo,
    JoinClassRequest,
    StudentDetail,
    TeacherStudentSummary,
)
from app.schemas.common import error_docs
from app.services import classes as service

router = APIRouter(tags=["teacher classes"])


@router.get(
    "/classes/lookup",
    response_model=ClassInfo,
    summary="Students: check a class code before joining (shows the teacher's name)",
    responses=error_docs(401, 403, 404, 422, 429),
    dependencies=[rate_limit("class-lookup", limit=30, window_seconds=600)],
)
async def lookup(
    code: str = Query(min_length=4, max_length=20),
    user: User = Depends(require_role(Role.STUDENT)),
) -> ClassInfo:
    teacher = await service.teacher_for_code(code)
    return ClassInfo(
        teacher_id=str(teacher.id), teacher_name=teacher.name, class_code=teacher.class_code
    )


@router.post(
    "/users/join-class",
    status_code=status.HTTP_201_CREATED,
    response_model=ClassInfo,
    summary="Students: join a teacher's class with their class code",
    responses=error_docs(401, 403, 404, 409, 422, 429),
    dependencies=[rate_limit("join-class", limit=20, window_seconds=600)],
)
async def join_class(
    body: JoinClassRequest, user: User = Depends(require_role(Role.STUDENT))
) -> ClassInfo:
    teacher = await service.join(user, body.class_code)
    return ClassInfo(
        teacher_id=str(teacher.id), teacher_name=teacher.name, class_code=teacher.class_code
    )


@router.get(
    "/users/classes",
    response_model=list[ClassInfo],
    summary="Students: the classes you've joined",
    responses=error_docs(401, 403),
)
async def my_classes(user: User = Depends(require_role(Role.STUDENT))) -> list[ClassInfo]:
    return [
        ClassInfo(
            teacher_id=str(t.id), teacher_name=t.name, class_code=t.class_code, joined_at=joined
        )
        for t, joined in await service.my_teachers(user)
    ]


@router.delete(
    "/users/classes/{teacher_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Students: leave a class",
    responses=error_docs(401, 403, 404),
)
async def leave_class(
    teacher_id: str, user: User = Depends(require_role(Role.STUDENT))
) -> Response:
    await service.leave(user, teacher_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/curriculum/teacher/students",
    response_model=list[TeacherStudentSummary],
    summary="Teachers: your roster with progress on the material you assigned",
    responses=error_docs(401, 403),
)
async def roster(user: User = Depends(require_role(Role.TEACHER))) -> list[TeacherStudentSummary]:
    return [
        TeacherStudentSummary(
            student_id=str(row.student.id),
            name=row.student.name,
            joined_at=row.joined_at,
            total_assigned=row.total_assigned,
            completed_count=row.completed_count,
        )
        for row in await service.roster(user)
    ]


@router.get(
    "/curriculum/teacher/students/{student_id}",
    response_model=StudentDetail,
    summary="Teachers: one student's progress on your material (never their preferences)",
    responses=error_docs(401, 403, 404),
)
async def student_detail(
    student_id: str, user: User = Depends(require_role(Role.TEACHER))
) -> StudentDetail:
    student, link = await service.linked_student(user, student_id)
    items = await service.assigned_items(user, Learner(type="user", id=student.id))
    return StudentDetail(
        student_id=str(student.id),
        name=student.name,
        joined_at=link.joined_at,
        items=[AssignedItemDetail.from_item(i) for i in items],
    )


@router.delete(
    "/curriculum/teacher/students/{student_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Teachers: remove a student from your class (your material is unassigned)",
    responses=error_docs(401, 403, 404),
)
async def remove_student(
    student_id: str, user: User = Depends(require_role(Role.TEACHER))
) -> Response:
    await service.remove_student(user, student_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
