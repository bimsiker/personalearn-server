"""Who is learning on this request: the signed-in user, or (parents only) one of their children.

Learning and curriculum routes take an optional `?childId=`. Without it the learner is the
user. With it the user must be a parent and the child must be theirs.
"""

import logging
from dataclasses import dataclass

from beanie import PydanticObjectId

from app.core.errors import AppError
from app.models.child import Child
from app.models.user import Role, User
from app.models.user_curriculum import Learner

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LearnerContext:
    user: User  # the account making the request (owner of anything created)
    child: Child | None = None

    @property
    def learner(self) -> Learner:
        if self.child is not None:
            return Learner(type="child", id=self.child.id)
        return Learner(type="user", id=self.user.id)

    @property
    def is_child(self) -> bool:
        return self.child is not None


def child_not_found() -> AppError:
    return AppError(404, "CHILD_NOT_FOUND", "We couldn't find that child profile.")


async def get_own_child(child_id: str, parent: User) -> Child:
    """A parent's own child. 404 for bad or missing ids; 403 for another family's child."""
    try:
        oid = PydanticObjectId(child_id)
    except Exception as exc:
        raise child_not_found() from exc
    child = await Child.get(oid)
    if child is None:
        raise child_not_found()
    if child.parent_id != parent.id:
        logger.warning("Forbidden: child=%s is not a child of user=%s", oid, parent.id)
        raise AppError(403, "FORBIDDEN", "You don't have access to this child profile.")
    return child


async def resolve(user: User, child_id: str | None) -> LearnerContext:
    if not child_id:
        return LearnerContext(user=user)
    if user.role is not Role.PARENT:
        raise AppError(403, "FORBIDDEN", "Only parents can learn as a child profile.")
    return LearnerContext(user=user, child=await get_own_child(child_id, user))
