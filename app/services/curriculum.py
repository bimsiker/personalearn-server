"""Curriculum uploads: validate the document (PDF/Word), extract text, store, manage library."""

import asyncio
import hashlib
import logging
import re
import unicodedata

from beanie import PydanticObjectId
from fastapi import UploadFile

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError
from app.models.curriculum import (
    Assignment,
    Curriculum,
    CurriculumMetadata,
    StoredFile,
    list_without_text,
)
from app.models.user import User
from app.services import learning, quizzes
from app.services.documents import (
    CONTENT_TYPES,
    EXTENSIONS,
    DocumentError,
    extract_document,
    extract_metadata,
)
from app.services.learners import LearnerContext
from app.services.storage import FileStorage

logger = logging.getLogger(__name__)

_CHUNK = 1024 * 1024


def _not_found() -> AppError:
    return AppError(404, "NOT_FOUND", "We couldn't find that material.")


def safe_filename(name: str | None, extension: str = ".pdf") -> str:
    """Display-only name: basename, no control/path characters, sensible length, and an
    extension matching the *detected* type (a .docx renamed to .pdf is shown as .docx)."""
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[\x00-\x1f\x7f\"<>|:*?]", "", name).strip(" .")
    stem = re.sub(r"\.(pdf|docx|docm|doc)$", "", name, flags=re.IGNORECASE).strip(" .")
    stem = stem or "document"
    return stem[-(150 - len(extension)) :] + extension


async def _read_limited(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                413, "FILE_TOO_LARGE", f"That file is larger than {max_bytes // 1_000_000} MB."
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def create_curriculum(
    *,
    owner: User,
    title: str,
    description: str,
    upload: UploadFile,
    settings: Settings,
    storage: FileStorage,
    assigned_to: list[Assignment] | None = None,
) -> Curriculum:
    """Store an upload. `assigned_to` (already validated by the caller) shares it with a
    teacher's students or a parent's child."""
    data = await _read_limited(upload, settings.max_upload_bytes)
    if not data:
        raise AppError(422, "EMPTY_FILE", "That file is empty.")

    try:
        extracted = await asyncio.to_thread(
            extract_document, data, max_chars=settings.max_extracted_chars
        )
    except DocumentError as exc:
        logger.warning("Upload rejected (%s) user=%s", exc.code, owner.id)
        raise AppError(422, exc.code, exc.message) from exc

    extension = EXTENSIONS[extracted.file_type]
    filename = safe_filename(upload.filename, extension)
    key = await storage.save(data, folder="curricula", extension=extension)
    doc = Curriculum(
        title=title,
        description=description,
        file=StoredFile(
            backend=storage.backend,
            key=key,
            size_bytes=len(data),
            file_type=extracted.file_type,
            content_type=CONTENT_TYPES[extracted.file_type],
            original_filename=filename,
            sha256=hashlib.sha256(data).hexdigest(),
        ),
        extracted_text=extracted.text,
        text_truncated=extracted.truncated,
        page_count=extracted.page_count,
        metadata=CurriculumMetadata(**extract_metadata(extracted.text)),
        created_by=owner.id,
        assigned_to=assigned_to or [],
        assigned_by=owner.id if assigned_to else None,
    )
    try:
        await doc.insert()
    except Exception:
        await storage.delete(key)  # don't leave an orphaned file behind
        raise
    await User.find_one({"_id": owner.id}).update({"$inc": {"curricula_created": 1}})

    if not extracted.text:
        logger.warning("Upload has no readable text (scanned/image-only?) curriculum=%s", doc.id)
    logger.info(
        "Curriculum uploaded curriculum=%s user=%s type=%s pages=%s size=%dKB truncated=%s",
        doc.id,
        owner.id,
        extracted.file_type,
        extracted.page_count,
        len(data) // 1024,
        extracted.truncated,
    )
    return doc


def _assigned_to(ctx: LearnerContext) -> dict:
    learner = ctx.learner
    return {"assigned_to": {"$elemMatch": {"learner_type": learner.type, "learner_id": learner.id}}}


def _library_query(ctx: LearnerContext) -> dict:
    """What a learner can see: in child mode, the parent's material assigned to that child;
    otherwise their own uploads plus material assigned to them (e.g. by a teacher)."""
    if ctx.is_child:
        return {"created_by": ctx.user.id, **_assigned_to(ctx)}
    return {"$or": [{"created_by": ctx.user.id}, _assigned_to(ctx)]}


async def list_curricula(ctx: LearnerContext, *, limit: int) -> list[Curriculum]:
    return await list_without_text(_library_query(ctx), limit=limit)


def _parse_id(curriculum_id: str) -> PydanticObjectId:
    try:
        return PydanticObjectId(curriculum_id)
    except Exception as exc:
        raise _not_found() from exc


async def get_accessible_curriculum(curriculum_id: str, ctx: LearnerContext) -> Curriculum:
    """Material this learner may read and personalize. 404 otherwise (no existence leak)."""
    doc = await Curriculum.find_one({"_id": _parse_id(curriculum_id), **_library_query(ctx)})
    if doc is None:
        raise _not_found()
    return doc


async def get_owned_curriculum(curriculum_id: str, owner: User) -> Curriculum:
    """Material this user uploaded (needed to delete or assign it). Material that is only
    assigned to them is a 403; anything else is a 404."""
    oid = _parse_id(curriculum_id)
    doc = await Curriculum.find_one({"_id": oid, "created_by": owner.id})
    if doc is None:
        if await Curriculum.find_one(
            {"_id": oid, **_assigned_to(LearnerContext(user=owner))}
        ).count():
            raise AppError(
                403,
                "NOT_OWNER",
                "This material was shared with you, so only its owner can change it.",
            )
        raise _not_found()
    return doc


async def teacher_names(docs: list[Curriculum], viewer: User) -> dict[PydanticObjectId, str]:
    """Names of whoever assigned material that the viewer didn't upload themselves."""
    ids = {d.created_by for d in docs if d.created_by != viewer.id}
    if not ids:
        return {}
    users = await User.find({"_id": {"$in": list(ids)}}).to_list()
    return {u.id: u.name for u in users}


async def delete_curriculum(doc: Curriculum, owner: User, storage: FileStorage) -> None:
    await doc.delete()
    try:
        await storage.delete(doc.file.key)
    except Exception:
        logger.exception("Could not delete stored file for curriculum=%s", doc.id)
    await User.find_one({"_id": owner.id, "curricula_created": {"$gt": 0}}).update(
        {"$inc": {"curricula_created": -1}}
    )
    await learning.delete_for_curriculum(doc.id)
    await quizzes.delete_attempts_for_curriculum(doc.id)
    logger.info("Curriculum deleted curriculum=%s user=%s", doc.id, owner.id)


def touch(doc: Curriculum) -> None:
    doc.updated_at = utcnow()
