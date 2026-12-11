"""Parents: child profiles (no accounts of their own) and their progress."""

from fastapi import APIRouter, Depends, Response, status

from app.core.deps import require_role
from app.models.child import Child
from app.models.user import Role, User
from app.schemas.classes import AssignedItemDetail, ChildIn, ChildPatch, ChildProfile
from app.schemas.common import error_docs
from app.services import parent as service
from app.services.classes import AssignedItem
from app.services.learners import get_own_child

router = APIRouter(prefix="/parent/children", tags=["parent"])


def child_out(child: Child, items: list[AssignedItem] | None = None) -> ChildProfile:
    items = items or []
    return ChildProfile(
        child_id=str(child.id),
        name=child.name,
        avatar_color=child.avatar_color,
        created_at=child.created_at,
        total_assigned=len(items),
        completed_count=sum(1 for i in items if i.course and i.course.is_completed),
    )


@router.get(
    "",
    response_model=list[ChildProfile],
    summary="Your child profiles with a progress summary",
    responses=error_docs(401, 403),
)
async def list_children(user: User = Depends(require_role(Role.PARENT))) -> list[ChildProfile]:
    return [child_out(c, items) for c, items in await service.list_children(user)]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ChildProfile,
    summary="Add a child profile (a name and a colour; no email or password)",
    responses=error_docs(401, 403, 409, 422),
)
async def create_child(
    body: ChildIn, user: User = Depends(require_role(Role.PARENT))
) -> ChildProfile:
    return child_out(await service.create_child(user, body.name, body.avatar_color))


@router.get(
    "/{child_id}",
    response_model=ChildProfile,
    summary="One of your child profiles",
    responses=error_docs(401, 403, 404),
)
async def get_child(child_id: str, user: User = Depends(require_role(Role.PARENT))) -> ChildProfile:
    child, items = await service.child_items(user, child_id)
    return child_out(child, items)


@router.patch(
    "/{child_id}",
    response_model=ChildProfile,
    summary="Rename a child profile or change its colour",
    responses=error_docs(401, 403, 404, 422),
)
async def update_child(
    child_id: str, body: ChildPatch, user: User = Depends(require_role(Role.PARENT))
) -> ChildProfile:
    child = await get_own_child(child_id, user)
    child = await service.update_child(child, name=body.name, avatar_color=body.avatar_color)
    _, items = await service.child_items(user, child_id)
    return child_out(child, items)


@router.delete(
    "/{child_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a child profile and its courses and quiz history (your uploads stay)",
    responses=error_docs(401, 403, 404),
)
async def delete_child(child_id: str, user: User = Depends(require_role(Role.PARENT))) -> Response:
    await service.delete_child(await get_own_child(child_id, user))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{child_id}/curricula",
    response_model=list[AssignedItemDetail],
    summary="The material you set for a child, with their progress on each",
    responses=error_docs(401, 403, 404),
)
async def child_curricula(
    child_id: str, user: User = Depends(require_role(Role.PARENT))
) -> list[AssignedItemDetail]:
    _, items = await service.child_items(user, child_id)
    return [AssignedItemDetail.from_item(i) for i in items]
