"""Child profiles managed by a parent, and the parent's view of each child's progress."""

import logging

from app.core.clock import utcnow
from app.core.errors import AppError
from app.models.child import Child
from app.models.curriculum import Curriculum
from app.models.user import User
from app.models.user_curriculum import Learner
from app.services import learning, quizzes
from app.services.classes import AssignedItem, assigned_items
from app.services.learners import get_own_child

logger = logging.getLogger(__name__)

MAX_CHILDREN = 10


async def list_children(parent: User) -> list[tuple[Child, list[AssignedItem]]]:
    children = await Child.find({"parent_id": parent.id}).sort("created_at").to_list()
    return [(c, await assigned_items(parent, Learner(type="child", id=c.id))) for c in children]


async def create_child(parent: User, name: str, avatar_color: str) -> Child:
    if await Child.find({"parent_id": parent.id}).count() >= MAX_CHILDREN:
        raise AppError(
            409, "TOO_MANY_CHILDREN", f"You can add up to {MAX_CHILDREN} child profiles."
        )
    child = Child(parent_id=parent.id, name=" ".join(name.split()), avatar_color=avatar_color)
    await child.insert()
    logger.info("Child profile created child=%s parent=%s", child.id, parent.id)
    return child


async def update_child(
    child: Child, *, name: str | None = None, avatar_color: str | None = None
) -> Child:
    if name is not None:
        child.name = " ".join(name.split())
    if avatar_color is not None:
        child.avatar_color = avatar_color
    child.updated_at = utcnow()
    await child.save()
    return child


async def delete_child(child: Child) -> None:
    """Remove the profile and everything learned under it. The parent's uploads stay."""
    learner = Learner(type="child", id=child.id)
    courses = await learning.delete_for_learner(learner)
    attempts = await quizzes.delete_attempts_for_learner(learner)
    await Curriculum.get_pymongo_collection().update_many(
        {"created_by": child.parent_id},
        {"$pull": {"assigned_to": {"learner_type": "child", "learner_id": child.id}}},
    )
    await child.delete()
    logger.info(
        "Child profile deleted child=%s parent=%s courses=%d attempts=%d",
        child.id,
        child.parent_id,
        courses,
        attempts,
    )


async def child_items(parent: User, child_id: str) -> tuple[Child, list[AssignedItem]]:
    child = await get_own_child(child_id, parent)
    return child, await assigned_items(parent, Learner(type="child", id=child.id))
