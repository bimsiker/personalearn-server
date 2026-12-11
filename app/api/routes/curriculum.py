from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status

from app.core.config import Settings
from app.core.deps import get_current_user, get_learner, get_settings_dep, get_storage, require_role
from app.core.errors import AppError
from app.core.rate_limit import rate_limit
from app.models.curriculum import Assignment, Curriculum
from app.models.user import Role, User
from app.schemas.classes import AssignRequest
from app.schemas.common import error_docs
from app.schemas.curriculum import CurriculumOut, FileLinkResponse
from app.services import classes, learners, learning
from app.services import curriculum as service
from app.services.learners import LearnerContext
from app.services.storage import FileStorage

router = APIRouter(prefix="/curriculum", tags=["curriculum"])


async def _out(docs: list[Curriculum], ctx: LearnerContext) -> list[CurriculumOut]:
    enrolled = await learning.enrolled_curriculum_ids(ctx)
    names = await service.teacher_names(docs, ctx.user)
    return [
        CurriculumOut.from_doc(
            doc,
            has_lesson=doc.id in enrolled,
            assigned_by_name=names.get(doc.created_by),
            is_owner=doc.created_by == ctx.user.id,
        )
        for doc in docs
    ]


async def _assignments(
    user: User, assigned_to: list[str], child_id: str | None
) -> list[Assignment]:
    """Validate who an upload is shared with: a teacher's students or a parent's child."""
    student_ids = [i for raw in assigned_to for i in raw.split(",") if i.strip()]
    if student_ids and child_id:
        raise AppError(422, "INVALID_ASSIGNMENT", "Assign to students or to a child, not both.")
    if student_ids:
        if user.role is not Role.TEACHER:
            raise AppError(403, "FORBIDDEN", "Only teachers can assign material to students.")
        ids = await classes.validate_students(user, student_ids)
        return [Assignment(learner_type="user", learner_id=oid) for oid in ids]
    if child_id:
        if user.role is not Role.PARENT:
            raise AppError(403, "FORBIDDEN", "Only parents can upload for a child.")
        child = await learners.get_own_child(child_id, user)
        return [Assignment(learner_type="child", learner_id=child.id)]
    return []


@router.post(
    "/create",
    status_code=status.HTTP_201_CREATED,
    response_model=CurriculumOut,
    summary="Upload a curriculum (PDF, .docx or .doc; max 25 MB); its text is extracted",
    description=(
        "Teachers may share it with students in their class at once (`assignedTo`, repeated "
        "or comma-separated student ids). Parents may upload it for a child (`childId`)."
    ),
    responses=error_docs(401, 403, 404, 413, 422, 429),
    dependencies=[rate_limit("upload", limit=20, window_seconds=3600)],
)
async def create_curriculum(
    title: str = Form(min_length=1, max_length=200),
    description: str = Form(default="", max_length=2000),
    file: UploadFile = File(description="The curriculum: PDF, Word .docx or Word .doc"),
    assigned_to: list[str] = Form(default=[], alias="assignedTo"),
    child_id: str | None = Form(default=None, alias="childId"),
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings_dep),
    storage: FileStorage = Depends(get_storage),
) -> CurriculumOut:
    assignments = await _assignments(user, assigned_to, child_id)
    doc = await service.create_curriculum(
        owner=user,
        title=" ".join(title.split()),
        description=description.strip(),
        upload=file,
        settings=settings,
        storage=storage,
        assigned_to=assignments,
    )
    return CurriculumOut.from_doc(doc)


@router.get(
    "",
    response_model=list[CurriculumOut],
    summary="Your library, newest first: your uploads plus material assigned to you",
    description="With `?childId=` (parents): the material you assigned to that child.",
    responses=error_docs(401, 403, 404),
)
async def list_curricula(
    limit: int = Query(default=100, ge=1, le=200),
    ctx: LearnerContext = Depends(get_learner),
) -> list[CurriculumOut]:
    return await _out(await service.list_curricula(ctx, limit=limit), ctx)


@router.get(
    "/{curriculum_id}",
    response_model=CurriculumOut,
    summary="One material from your library",
    responses=error_docs(401, 403, 404),
)
async def get_curriculum(
    curriculum_id: str, ctx: LearnerContext = Depends(get_learner)
) -> CurriculumOut:
    doc = await service.get_accessible_curriculum(curriculum_id, ctx)
    return (await _out([doc], ctx))[0]


async def _file_link(
    curriculum_id: str,
    request: Request,
    ctx: LearnerContext,
    settings: Settings,
    storage: FileStorage,
) -> FileLinkResponse:
    doc = await service.get_accessible_curriculum(curriculum_id, ctx)
    url = storage.download_url(
        doc.file.key,
        filename=doc.file.original_filename,
        file_type=doc.file.file_type,
        base_url=str(request.base_url),
    )
    return FileLinkResponse(
        url=url,
        expires_in=settings.file_link_ttl_seconds,
        file_type=doc.file.file_type,
        opens_in_browser=doc.file.file_type == "pdf",
    )


@router.get(
    "/{curriculum_id}/file",
    response_model=FileLinkResponse,
    summary="A short-lived link to the original file (PDFs open in a new tab; Word downloads)",
    responses=error_docs(401, 403, 404),
)
async def file_link(
    curriculum_id: str,
    request: Request,
    ctx: LearnerContext = Depends(get_learner),
    settings: Settings = Depends(get_settings_dep),
    storage: FileStorage = Depends(get_storage),
) -> FileLinkResponse:
    return await _file_link(curriculum_id, request, ctx, settings, storage)


@router.get(
    "/{curriculum_id}/pdf",
    response_model=FileLinkResponse,
    summary="Alias of /{id}/file (kept because the frontend's TODOs reference it)",
    responses=error_docs(401, 403, 404),
)
async def pdf_link(
    curriculum_id: str,
    request: Request,
    ctx: LearnerContext = Depends(get_learner),
    settings: Settings = Depends(get_settings_dep),
    storage: FileStorage = Depends(get_storage),
) -> FileLinkResponse:
    return await _file_link(curriculum_id, request, ctx, settings, storage)


@router.post(
    "/{curriculum_id}/assign",
    response_model=CurriculumOut,
    summary="Teachers: share one of your materials with students in your class",
    description="Students already assigned are skipped, so this is safe to repeat.",
    responses=error_docs(401, 403, 404, 422),
)
async def assign(
    curriculum_id: str,
    body: AssignRequest,
    user: User = Depends(require_role(Role.TEACHER)),
) -> CurriculumOut:
    doc = await service.get_owned_curriculum(curriculum_id, user)
    doc = await classes.assign(doc, user, body.student_ids)
    return CurriculumOut.from_doc(doc)


@router.delete(
    "/{curriculum_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete one of your materials, its file and any course built from it",
    description="Material shared with you (e.g. by a teacher) can't be deleted by you: 403.",
    responses=error_docs(401, 403, 404),
)
async def delete_curriculum(
    curriculum_id: str,
    user: User = Depends(get_current_user),
    storage: FileStorage = Depends(get_storage),
) -> Response:
    doc = await service.get_owned_curriculum(curriculum_id, user)
    await service.delete_curriculum(doc, user, storage)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
