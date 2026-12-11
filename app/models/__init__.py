"""Beanie document models. Add each new Document class to DOCUMENT_MODELS."""

from beanie import Document

from app.models.avatar import CustomAvatar, WebhookEvent
from app.models.child import Child
from app.models.class_link import ClassLink
from app.models.curriculum import Curriculum
from app.models.quiz_attempt import QuizAttempt
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.models.user_curriculum import UserCurriculum

DOCUMENT_MODELS: list[type[Document]] = [
    User,
    RefreshSession,
    Curriculum,
    UserCurriculum,
    QuizAttempt,
    Child,
    ClassLink,
    CustomAvatar,
    WebhookEvent,
]

__all__ = [
    "DOCUMENT_MODELS",
    "Child",
    "ClassLink",
    "CustomAvatar",
    "WebhookEvent",
    "Curriculum",
    "QuizAttempt",
    "RefreshSession",
    "User",
    "UserCurriculum",
]
