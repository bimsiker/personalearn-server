"""Custom avatars: a photo a user uploads to be taught by (collection custom_avatars).

A photo of a real person needs that person's permission, so every upload stores an
explicit, timestamped consent record (who confirmed, what they agreed to, when, from where).
"""

from datetime import datetime

from beanie import Document, PydanticObjectId
from pydantic import BaseModel, Field
from pymongo import ASCENDING, IndexModel

from app.core.clock import utcnow

CONSENT_STATEMENT = (
    "I am the person in this photo, or I have their permission to use their likeness to "
    "create an AI avatar that teaches lessons on PersonaLearn."
)


class AvatarConsent(BaseModel):
    confirmed_by: PydanticObjectId
    statement: str
    confirmed_at: datetime
    ip_address: str | None = None
    user_agent: str | None = None


class CustomAvatar(Document):
    owner_id: PydanticObjectId
    name: str
    photo_key: str  # in file storage, under a random key
    photo_content_type: str
    photo_size_bytes: int
    provider: str  # "fake" | "heygen"
    provider_asset_id: str
    voice_id: str | None = None
    consent: AvatarConsent
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "custom_avatars"
        indexes = [
            IndexModel([("owner_id", ASCENDING), ("created_at", ASCENDING)], name="by_owner")
        ]


class WebhookEvent(Document):
    """Provider webhook deliveries already handled (makes retries idempotent)."""

    provider: str
    event_id: str
    event_type: str
    received_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "webhook_events"
        indexes = [
            IndexModel(
                [("provider", ASCENDING), ("event_id", ASCENDING)], unique=True, name="once"
            ),
            IndexModel([("received_at", ASCENDING)], expireAfterSeconds=30 * 24 * 3600, name="ttl"),
        ]
