"""Sources router — CRUD + upload + arq ingestion pipeline (compiles into wiki).

Who may see or change a document is decided in app/services/access.py.
"""

import asyncio
import uuid
from typing import Optional
from urllib.parse import urlsplit

from arq.connections import ArqRedis, create_pool
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, exists, false, func, select, update
from sqlalchemy import delete as sql_delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from app.config import settings
from app.database import get_db
from app.database.models import (
    Department,
    Employee,
    KnowledgeType,
    ScopeType,
    Source,
    SourceDepartment,
    WikiPage,
)
from app.database.repository import Repository
from app.services import notification_service
from app.services.access import (
    AWAITING_REVIEW,
    REFUSED,
    UNAPPROVED,
    Access,
    access_of,
    document_departments,
    document_reviewers_of,
    listed_document_clause,
    may_edit,
    may_resubmit,
    may_review,
    page_clause,
    require_document,
    require_listed_document,
)
from app.services.audit_service import log_audit
from app.services.auth_service import (
    get_current_user,
    require_manager,
    require_submitter,
)
from app.services.notification_service import NotificationType
from app.utils.job_priority import queue_time

router = APIRouter()

# A link works without a login, also after the right was taken away
DOWNLOAD_LINK_HOURS = 1

_arq_pool: Optional[ArqRedis] = None


async def get_arq_pool() -> ArqRedis:
    """Lazy-init arq Redis connection pool."""
    global _arq_pool
    if _arq_pool is None:
        from app.worker import ARQ_JOB_TTL_MS, _get_redis_settings
        _arq_pool = await create_pool(_get_redis_settings(), expires_extra_ms=ARQ_JOB_TTL_MS)
    return _arq_pool


class SourceResponse(BaseModel):
    id: uuid.UUID
    title: Optional[str]
    source_type: Optional[str]
    file_name: Optional[str]
    url: Optional[str]
    file_size: Optional[int] = None
    status: str
    error_message: Optional[str] = None
    progress: int = 0
    progress_message: Optional[str] = None
    job_id: Optional[str] = None
    page_count: int = 0
    wiki_page_count: int = 0
    extracted_token_count: Optional[int] = None
    image_count: int = 0
    auto_recover_count: int = 0
    knowledge_type_id: Optional[uuid.UUID] = None
    knowledge_type_name: Optional[str] = None
    knowledge_type_color: Optional[str] = None
    # Multi-department (v2)
    department_ids: list[str] = []
    department_names: list[str] = []
    contributed_by_employee_id: Optional[uuid.UUID] = None
    contributed_by_name: Optional[str] = None
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    preserve_verbatim: bool = False
    can_edit: bool = False
    # Approve or refuse a document that waits; send a refused one again
    can_review: bool = False
    can_resubmit: bool = False
    created_at: str
    updated_at: str

    model_config = {"from_attributes": True}


class SourceDetail(SourceResponse):
    full_text: Optional[str] = None
    outline: Optional[list] = None
    download_url: Optional[str] = None


class SourceCreateURL(BaseModel):
    url: str
    title: Optional[str] = None
    knowledge_type_id: Optional[uuid.UUID] = None
    department_ids: list[uuid.UUID] = []
    preserve_verbatim: bool = False


class SourceUpdate(BaseModel):
    title: Optional[str] = None
    knowledge_type_id: Optional[uuid.UUID] = None
    department_ids: Optional[list[uuid.UUID]] = None
    # Moving a document leaves its text in pages that it shares with other documents
    accept_shared_pages: bool = False


async def _wiki_page_count(session: AsyncSession, access: Access, source_id: uuid.UUID) -> int:
    """How many wiki pages that the reader may see were made from this source."""
    stmt = select(func.count()).select_from(WikiPage).where(
        WikiPage.source_ids.any(source_id), page_clause(access, "view"),  # type: ignore[arg-type]
    )
    return (await session.execute(stmt)).scalar_one()


async def _image_count(session: AsyncSession, source_id: uuid.UUID) -> int:
    """How many SourceImage rows exist for this source."""
    from app.database.models import SourceImage
    stmt = select(func.count()).select_from(SourceImage).where(SourceImage.source_id == source_id)
    return (await session.execute(stmt)).scalar_one()


def _to_response(
    source: Source, access: Access, wiki_page_count: int = 0, image_count: int = 0,
) -> SourceResponse:
    # A document can also be in departments that the reader may not know about
    shown = [
        sd for sd in source.departments
        if access.is_admin or sd.department_id in access.departments("view")
    ]

    departments = [sd.department_id for sd in source.departments]
    return SourceResponse(
        id=source.id,
        title=source.title,
        source_type=source.source_type,
        file_name=source.file_name,
        url=source.url,
        file_size=source.file_size,
        status=source.status,
        error_message=source.error_message,
        progress=source.progress,
        progress_message=source.progress_message,
        job_id=source.job_id,
        page_count=len(source.page_offsets or []),
        wiki_page_count=wiki_page_count,
        extracted_token_count=source.extracted_token_count,
        image_count=image_count,
        auto_recover_count=source.auto_recover_count or 0,
        knowledge_type_id=source.knowledge_type_id,
        knowledge_type_name=source.knowledge_type.name if source.knowledge_type else None,
        knowledge_type_color=source.knowledge_type.color if source.knowledge_type else None,
        department_ids=[str(sd.department_id) for sd in shown],
        department_names=[sd.department.name for sd in shown],
        contributed_by_employee_id=source.contributed_by_employee_id,
        contributed_by_name=source.contributor.name if source.contributor else None,
        scope_type=source.scope_type or "global",
        scope_id=source.scope_id,
        preserve_verbatim=bool(source.preserve_verbatim),
        can_edit=may_edit(access, source, departments),
        can_review=may_review(access, source, departments),
        can_resubmit=may_resubmit(access, source, departments),
        created_at=source.created_at.isoformat(),
        updated_at=source.updated_at.isoformat(),
    )


def _source_load_options():
    """Common selectinload options for Source queries."""
    return [
        selectinload(Source.knowledge_type),
        selectinload(Source.departments).selectinload(SourceDepartment.department),
        selectinload(Source.contributor),
    ]


async def _load_source(db: AsyncSession, source_id: uuid.UUID) -> Optional[Source]:
    return (await db.execute(
        select(Source).options(*_source_load_options()).where(Source.id == source_id)
    )).scalar_one_or_none()


_MISSING_REFERENCE = "The selected knowledge type or department no longer exists"


async def _require_references(
    db: AsyncSession, knowledge_type_id: Optional[uuid.UUID], department_ids: list[uuid.UUID],
) -> None:
    """Refuse unknown references before a file is stored for a document that cannot exist."""
    if knowledge_type_id and not await db.get(KnowledgeType, knowledge_type_id):
        raise HTTPException(400, _MISSING_REFERENCE)
    for department_id in set(department_ids):
        if not await db.get(Department, department_id):
            raise HTTPException(400, _MISSING_REFERENCE)


async def _require_target(
    db: AsyncSession, user: Employee, department_ids: list[uuid.UUID], knowledge_type_id: Optional[uuid.UUID],
) -> None:
    """The user may put a document in these departments with this type.

    The right is checked first, so an unknown and a forbidden department look the same.
    """
    if not access_of(user).covers_target(department_ids, knowledge_type_id):
        raise HTTPException(403, "You may not upload documents of this knowledge type to this department")
    await _require_references(db, knowledge_type_id, department_ids)


async def _notify_reviewers(db: AsyncSession, actor: Employee, source: Source, department_ids) -> None:
    await notification_service.notify_many(
        db,
        recipient_ids=await document_reviewers_of(db, source, department_ids),
        type=NotificationType.DOCUMENT_SUBMITTED,
        subject=f"Document waits for approval: {source.title or source.file_name}",
        body=f"Submitted by {actor.name or actor.email}",
        target_type="source",
        target_id=str(source.id),
        actor_id=actor.id,
    )


async def _notify_sender(db: AsyncSession, actor: Employee, source: Source, type: str, subject: str, body: str) -> None:
    sender = await db.get(Employee, source.contributed_by_employee_id) if source.contributed_by_employee_id else None
    # The title goes to mail as well, so it must not reach somebody who lost the right meanwhile
    if sender and sender.is_active and access_of(sender).covers_document(
        "view", [d.department_id for d in source.departments], source.knowledge_type_id,
    ):
        await notification_service.notify_many(
            db, recipient_ids=[sender.id], type=type, subject=subject, body=body,
            target_type="source", target_id=str(source.id), actor_id=actor.id,
        )


def document_filters(
    knowledge_type_id: Optional[uuid.UUID] = Query(None),
    department_id: Optional[uuid.UUID] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    user: Employee = Depends(get_current_user),
) -> ColumnElement[bool]:
    """The documents that the user may see, with those that wait for an approval by or for
    the user, narrowed by the filters of the document list."""
    access = access_of(user)
    conditions = [listed_document_clause(access)]
    if knowledge_type_id:
        conditions.append(Source.knowledge_type_id == knowledge_type_id)
    if department_id:
        if access.is_admin or department_id in access.departments("view"):
            conditions.append(exists(
                select(SourceDepartment.source_id).where(
                    SourceDepartment.source_id == Source.id,
                    SourceDepartment.department_id == department_id,
                )
            ))
        else:
            # Or the filter would tell that a visible document is also in a hidden department
            conditions.append(false())
    if status:
        conditions.append(Source.status == status)
    if search:
        like = f"%{search}%"
        conditions.append(Source.title.ilike(like) | Source.file_name.ilike(like))
    return and_(*conditions)


# A fixed order, also for documents of the same moment, so that no page repeats or skips one
_NEWEST_FIRST = (Source.created_at.desc(), Source.id)


@router.get("/sources")
async def list_sources(
    wanted: ColumnElement[bool] = Depends(document_filters),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """One page of the documents that the user may see."""
    access = access_of(user)
    total = (await db.execute(select(func.count(Source.id)).where(wanted))).scalar() or 0

    stmt = (
        select(Source).options(*_source_load_options()).where(wanted)
        .order_by(*_NEWEST_FIRST).offset((page - 1) * page_size).limit(page_size)
    )
    sources = (await db.execute(stmt)).scalars().all()

    items: list[SourceResponse] = []
    for s in sources:
        items.append(_to_response(s, access, await _wiki_page_count(db, access, s.id)))

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, -(-total // page_size)),
    }


# Declared before the document itself, whose path would match this one as well
@router.get("/sources/selectable")
async def list_selectable_sources(
    wanted: ColumnElement[bool] = Depends(document_filters),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """All documents of the filter that the user may change or delete, without pages."""
    access = access_of(user)
    rows = (await db.execute(
        select(Source)
        .options(
            load_only(
                Source.id, Source.title, Source.file_name, Source.status,
                Source.knowledge_type_id, Source.contributed_by_employee_id,
            ),
            selectinload(Source.departments),
        )
        .where(wanted).order_by(*_NEWEST_FIRST)
    )).scalars().all()
    return {"items": [
        {"id": s.id, "title": s.title or s.file_name or "", "status": s.status}
        for s in rows if may_edit(access, s, [d.department_id for d in s.departments])
    ]}


@router.get("/sources/{source_id}")
async def get_source(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    source = await require_listed_document(db, user, source_id, *_source_load_options())
    access = access_of(user)
    wiki_count = await _wiki_page_count(db, access, source_id)
    img_count = await _image_count(db, source_id)
    download_url = None
    if source.minio_key:
        try:
            from app.services.storage_service import storage_service
            download_url = storage_service.get_presigned_url(source.minio_key, expiry_hours=DOWNLOAD_LINK_HOURS)
        except Exception:
            pass

    base = _to_response(source, access, wiki_count, img_count)
    return SourceDetail(
        **base.model_dump(),
        full_text=source.full_text,
        outline=source.outline_json,
        download_url=download_url,
    )


@router.get("/sources/{source_id}/progress")
async def get_source_progress(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    source = await require_listed_document(db, user, source_id)
    wiki_count = await _wiki_page_count(db, access_of(user), source_id)
    return {
        "id": str(source.id),
        "status": source.status,
        "progress": source.progress,
        "progress_message": source.progress_message,
        "page_count": len(source.page_offsets or []),
        "wiki_page_count": wiki_count,
    }


@router.post("/sources/upload", response_model=SourceResponse)
async def upload_source(
    file: UploadFile = File(...),
    title: Optional[str] = Form(None),
    knowledge_type_id: Optional[str] = Form(None),
    department_ids: Optional[str] = Form(None),  # comma-separated UUIDs
    preserve_verbatim: bool = Form(False),
    upload_id: Optional[uuid.UUID] = Form(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_submitter),
):
    """Store a file and queue it. The file of a contributor waits for an approval instead."""
    # Parse department_ids
    dept_uuids: list[uuid.UUID] = []
    if department_ids:
        for d in department_ids.split(","):
            d = d.strip()
            if d:
                try:
                    dept_uuids.append(uuid.UUID(d))
                except ValueError:
                    raise HTTPException(400, f"Invalid department_id: {d}")

    try:
        type_id = uuid.UUID(knowledge_type_id) if knowledge_type_id else None
    except ValueError:
        raise HTTPException(400, f"Invalid knowledge_type_id: {knowledge_type_id}")

    # Before anything is stored, and also when a stored upload is repeated
    await _require_target(db, user, dept_uuids, type_id)
    approved = access_of(user).covers_document("upload", dept_uuids, type_id)

    from app.services.kb_service import _guess_content_type
    from app.services.storage_service import storage_service

    file_name = file.filename or "unknown"
    # The browser names the upload, so a repeat finds the first attempt. Mixing in the
    # user keeps one person from choosing the id of another person's document.
    source_id = uuid.uuid5(user.id, str(upload_id)) if upload_id else uuid.uuid4()
    # The suffix is new for every attempt to ingest: arq ignores an id it has already run.
    job_prefix = f"ingest-{source_id}-"
    job_id = job_prefix + uuid.uuid4().hex[:8]
    details = {
        "file_name": file_name,
        "file_size": file.size or 0,
        "knowledge_type_id": type_id,
        "contributed_by_employee_id": user.id,
        "scope_type": ScopeType.GLOBAL.value,
        "scope_id": None,
        "preserve_verbatim": preserve_verbatim,
    }

    source = await _load_source(db, source_id) if upload_id else None
    repeated = source is not None
    if source is None:
        # Store the file first: a storage failure must not leave a document without one.
        minio_key = f"sources/{source_id}/original/{file_name}"
        await storage_service.upload_stream_async(
            minio_key, file.file, details["file_size"], _guess_content_type(file_name),
        )
        try:
            async with db.begin_nested():
                new = Source(
                    id=source_id,
                    title=title or file.filename,
                    source_type="file",
                    status="pending" if approved else AWAITING_REVIEW,
                    progress=0,
                    progress_message="Queued for ingestion..." if approved else None,
                    minio_key=minio_key,
                    job_id=job_id if approved else None,
                    **details,
                )
                db.add(new)
                await db.flush()
                for did in set(dept_uuids):
                    db.add(SourceDepartment(source_id=source_id, department_id=did))
                await log_audit(db, user, "create", "source", str(source_id), reason=title or file.filename)
                if not approved:
                    await _notify_reviewers(db, user, new, dept_uuids)
                await db.flush()
            await db.commit()
        except IntegrityError:
            pass  # another attempt with this id was faster, or a reference has just gone
        source = await _load_source(db, source_id)
        if source is None:
            await asyncio.to_thread(storage_service.delete_object, minio_key)
            raise HTTPException(400, _MISSING_REFERENCE)

    same = all(getattr(source, name) == value for name, value in details.items())
    if not same or {d.department_id for d in source.departments} != set(dept_uuids):
        raise HTTPException(409, "This file was already uploaded with different settings. Check the document list.")

    if not approved:
        # The approval queues the document, also when a contributor repeats the upload after it
        return _to_response(source, access_of(user))

    # A retry from the document list replaces job_id; then there is nothing left to do here.
    if repeated and (source.job_id or "").startswith(job_prefix):
        # Each update names the state it expects, so parallel repeats agree on one job.
        waiting = update(Source).where(Source.id == source_id, Source.job_id == source.job_id)
        if source.status == "pending":
            # Looks fresh again, so the sweep leaves it alone while the job is queued below.
            await db.execute(waiting.where(Source.status == "pending").values(updated_at=func.now()))
        elif (
            source.status == "error"
            and source.extracted_token_count is None
            and (source.auto_recover_count or 0) < settings.max_auto_recover_attempts
        ):
            # The file was stored but never read, for example because its job was lost.
            await db.execute(waiting.where(Source.status == "error").values(
                status="pending", progress=0, progress_message="Queued for ingestion...",
                error_message=None, job_id=job_id,
            ))
        await db.commit()
        await db.refresh(source, [
            "status", "progress", "progress_message", "error_message", "job_id", "updated_at",
        ])

    if source.status == "pending" and (source.job_id or "").startswith(job_prefix):
        pool = await get_arq_pool()
        await pool.enqueue_job("ingest_file_task", str(source_id), _job_id=source.job_id)
        logger.info(f"Ingestion queued as {source.job_id}")
    return _to_response(source, access_of(user))


@router.post("/sources/url", response_model=SourceResponse)
async def add_url_source(
    req: SourceCreateURL,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_submitter),
):
    """Store an address and queue it. That of a contributor is opened only after an approval."""
    # Other people open the address in the portal, where a script address would run with their rights
    req.url = req.url.strip()
    try:
        parts = urlsplit(req.url)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(400, "Enter a full web address that begins with http:// or https://")
    await _require_target(db, user, req.department_ids, req.knowledge_type_id)
    approved = access_of(user).covers_document("upload", req.department_ids, req.knowledge_type_id)

    repo = Repository(db)
    source = Source(
        title=req.title or req.url,
        source_type="url",
        url=req.url,
        status="pending" if approved else AWAITING_REVIEW,
        progress=0,
        progress_message="Queued for ingestion..." if approved else None,
        knowledge_type_id=req.knowledge_type_id,
        contributed_by_employee_id=user.id,
        scope_type=ScopeType.GLOBAL.value,
        preserve_verbatim=req.preserve_verbatim,
    )
    source = await repo.create(source)
    await db.flush()

    # Create M2M department links
    for did in set(req.department_ids):
        db.add(SourceDepartment(source_id=source.id, department_id=did))
    await db.flush()

    await log_audit(db, user, "create", "source", str(source.id), reason=source.title)
    if not approved:
        await _notify_reviewers(db, user, source, req.department_ids)
    await db.commit()
    await db.refresh(source)

    if approved:
        pool = await get_arq_pool()
        job = await pool.enqueue_job("ingest_url_task", str(source.id))
        if job:
            source.job_id = job.job_id
        await db.commit()
        logger.info(f"Enqueued URL ingestion job {job.job_id if job else 'N/A'} for source {source.id}")

    source = (await db.execute(
        select(Source)
        .options(*_source_load_options())
        .where(Source.id == source.id)
    )).scalar_one()

    return _to_response(source, access_of(user))


async def _lock_document(db: AsyncSession, source_id: uuid.UUID, user: Employee) -> None:
    """A change of place and a new run of the compiler must not both start from the same state.

    Reads the rights again, because an administrator can take them away while this waits.
    """
    await db.execute(select(Source.id).where(Source.id == source_id).with_for_update())
    found = (await db.execute(
        select(Employee).where(Employee.id == user.id, Employee.is_active.is_(True))
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if found is None:
        raise HTTPException(401, "Account not found or deactivated")


# ---------------------------------------------------------------------------
# Approval of documents that contributors sent
# ---------------------------------------------------------------------------

class UploadDecision(BaseModel):
    """`updated_at` of the document that the reviewer looked at."""
    updated_at: str


class UploadRejectRequest(UploadDecision):
    reason: str


async def _require_review(db: AsyncSession, user: Employee, source_id: uuid.UUID, seen: str) -> Source:
    """A locked document that the user may approve or refuse now, and that is still as they saw it."""
    await _lock_document(db, source_id, user)
    source = await require_listed_document(db, user, source_id, *_source_load_options(), change=True)
    if source.status != AWAITING_REVIEW:
        raise HTTPException(409, "This document does not wait for an approval any more. Reload the list.")
    if not may_review(access_of(user), source, [d.department_id for d in source.departments]):
        raise HTTPException(403, "You cannot approve your own document. Ask another person to review it.")
    if source.updated_at.isoformat() != seen:
        raise HTTPException(409, "The sender changed this document meanwhile. Open it again before you decide.")
    return source


@router.post("/sources/{source_id}/approve-upload", response_model=SourceResponse)
async def approve_upload(
    source_id: uuid.UUID,
    body: UploadDecision,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Accept the document of a contributor and queue it like an own upload."""
    source = await _require_review(db, user, source_id, body.updated_at)
    # The job id is stored before the job exists: if queueing fails, the sweep
    # finds the document in "pending" and offers a retry
    source.status = "pending"
    source.progress_message = "Queued for ingestion..."
    source.error_message = None
    source.job_id = f"ingest-{source_id}-{uuid.uuid4().hex[:8]}"
    await log_audit(db, user, "approve", "source_upload", str(source.id), reason=source.title)
    await _notify_sender(
        db, user, source, NotificationType.DOCUMENT_APPROVED,
        subject=f"Your document was approved: {source.title or source.file_name}",
        body=f"Approved by {user.name or user.email}",
    )
    await db.commit()

    pool = await get_arq_pool()
    task_name = "ingest_url_task" if source.source_type == "url" else "ingest_file_task"
    await pool.enqueue_job(
        task_name, str(source_id), _job_id=source.job_id, _defer_until=queue_time(task_name),
    )
    logger.info(f"Upload {source_id} approved by user {user.id}, queued as {source.job_id}")
    return await _reload_response(db, user, source_id)


@router.post("/sources/{source_id}/reject-upload", response_model=SourceResponse)
async def reject_upload(
    source_id: uuid.UUID,
    body: UploadRejectRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Refuse the document of a contributor. The sender reads the reason and may send it again."""
    reason = body.reason.strip()[:2000]
    if not reason:
        raise HTTPException(400, "Give a reason, so that the sender knows what to change")
    source = await _require_review(db, user, source_id, body.updated_at)
    source.status = REFUSED
    source.error_message = reason
    await log_audit(db, user, "reject", "source_upload", str(source.id), reason=f"{source.title} — {reason}")
    await _notify_sender(
        db, user, source, NotificationType.DOCUMENT_REJECTED,
        subject=f"Your document was refused: {source.title or source.file_name}", body=reason,
    )
    await db.commit()
    return await _reload_response(db, user, source_id)


@router.post("/sources/{source_id}/resubmit", response_model=SourceResponse)
async def resubmit_upload(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_submitter),
):
    """Send a refused document again. Only its sender may do that."""
    await _lock_document(db, source_id, user)
    source = await require_listed_document(db, user, source_id, *_source_load_options())
    departments = [d.department_id for d in source.departments]
    if source.contributed_by_employee_id != user.id:
        raise HTTPException(403, "Only the sender can send this document again")
    if source.status != REFUSED:
        raise HTTPException(409, "Only a refused document can be sent again")
    await _require_target(db, user, departments, source.knowledge_type_id)
    source.status = AWAITING_REVIEW
    source.error_message = None
    await log_audit(db, user, "resubmit", "source_upload", str(source.id), reason=source.title)
    await _notify_reviewers(db, user, source, departments)
    await db.commit()
    return await _reload_response(db, user, source_id)


async def _reload_response(db: AsyncSession, user: Employee, source_id: uuid.UUID) -> SourceResponse:
    source = (await db.execute(
        select(Source)
        .options(*_source_load_options())
        .where(Source.id == source_id)
        .execution_options(populate_existing=True)
    )).scalar_one()
    access = access_of(user)
    return _to_response(source, access, await _wiki_page_count(db, access, source_id))


def _wanted_departments(access: Access, body: SourceUpdate, old: set[uuid.UUID]) -> set[uuid.UUID]:
    """The departments after a change. Those that the person cannot see are never offered
    for removal, so a list without them keeps them."""
    if body.department_ids is None:
        return old
    hidden = set() if access.is_admin else old - access.departments("view")
    return set(body.department_ids) | hidden


async def _update_unapproved(db: AsyncSession, user: Employee, source: Source, body: SourceUpdate) -> None:
    """Nothing was read from the document yet, so only its own row and departments change."""
    old_departments = await document_departments(db, source.id)
    departments = _wanted_departments(access_of(user), body, old_departments)
    type_id = body.knowledge_type_id or source.knowledge_type_id
    moved = departments != old_departments or type_id != source.knowledge_type_id
    if moved:
        await _require_target(db, user, list(departments), type_id)
        source.knowledge_type_id = type_id
        await db.execute(sql_delete(SourceDepartment).where(SourceDepartment.source_id == source.id))
        db.add_all(SourceDepartment(source_id=source.id, department_id=d) for d in departments)
    if body.title is not None:
        source.title = body.title
    source.updated_at = func.now()  # also when only its departments change, for a reviewer who looks at it now
    await log_audit(db, user, "update", "source", str(source.id), reason=source.title)
    if moved and source.status == AWAITING_REVIEW:
        await _notify_reviewers(db, user, source, departments)
    await db.commit()


@router.patch("/sources/{source_id}", response_model=SourceResponse)
async def update_source(
    source_id: uuid.UUID,
    body: SourceUpdate,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_submitter),
):
    from app.ai.mrp.pipeline import _resolve_wiki_scopes
    from app.services import wiki_service

    await _lock_document(db, source_id, user)
    source = await require_listed_document(db, user, source_id, change=True)
    if source.status in UNAPPROVED:
        await _update_unapproved(db, user, source, body)
        return await _reload_response(db, user, source_id)
    access = access_of(user)
    old_departments = await document_departments(db, source_id)
    new_departments = _wanted_departments(access, body, old_departments)
    new_type_id = body.knowledge_type_id or source.knowledge_type_id
    moved = new_departments != old_departments
    retyped = new_type_id != source.knowledge_type_id
    shared: list[WikiPage] = []

    if moved or retyped:
        # The worker reads departments and type while it runs. A change now could
        # write pages where people without the right can read them.
        if source.status in ("pending", "processing", "awaiting_approval", "plan_ready"):
            raise HTTPException(
                409,
                "Cannot change the department or knowledge type while the document "
                "is being processed. Wait until it finishes (or fails) and try again.",
            )
        await _require_target(db, user, list(new_departments), new_type_id)

    old_slug = await wiki_service.type_slug_of(db, source_id)
    if moved:
        shared = await wiki_service.pages_that_keep_text(
            db, source_id, old_slug, old_departments - new_departments,
        )
        if not all(access.covers_page("upload", p.scope_type, p.scope_id, p.knowledge_type_slugs) for p in shared):
            raise HTTPException(
                403,
                "The text of this document is also in wiki pages that you may not change. "
                "Ask an administrator to move it.",
            )
        if shared and not body.accept_shared_pages:
            raise HTTPException(409, {
                "message": "The text of this document stays in wiki pages that it shares with other content.",
                "pages": [{"slug": p.slug, "title": p.title} for p in shared],
            })

    if body.title is not None:
        source.title = body.title
    if retyped:
        source.knowledge_type_id = new_type_id
        await db.flush()
        await wiki_service.retype_source_pages(
            db, source_id, old_slug, await wiki_service.type_slug_of(db, source_id),
        )

    if moved:
        old_scopes = await _resolve_wiki_scopes(db, source)
        await wiki_service.detach_source_from_wiki(
            db, source_id, await wiki_service.type_slug_of(db, source_id),
        )
        for st, sid in old_scopes:
            await wiki_service.regenerate_index(db, scope_type=st, scope_id=sid)
        await db.execute(sql_delete(SourceDepartment).where(SourceDepartment.source_id == source_id))
        for did in new_departments:
            db.add(SourceDepartment(source_id=source_id, department_id=did))

    if moved or retyped:
        await wiki_service.forget_other_pages(db, source_id)

    reason = source.title or ""
    if shared:
        reason = f"{reason} — text stays in: {', '.join(p.slug for p in shared)}"
    await log_audit(db, user, "update", "source", str(source.id), reason=reason)
    await db.flush()

    # A verbatim document has no wiki pages to write again, and a failed one is written by its retry
    if moved and source.status == "ready" and not source.preserve_verbatim:
        source.status = "processing"
        source.progress = 0
        source.progress_message = "Re-queued after department change..."
        source.error_message = None
        # Save first: the worker reads the departments to decide where pages go.
        await db.commit()

        # A compiled document only needs its saved pages written to the new scopes.
        # The map-reduce task would skip it and leave it in 'processing' forever.
        compiled = source.pipeline_phase in ("refine", "verify", "commit")
        pool = await get_arq_pool()
        task_name = "ingest_refine_task" if compiled else "ingest_map_reduce_task"
        job = await pool.enqueue_job(task_name, str(source_id), _defer_until=queue_time(task_name))
        if job:
            source.job_id = job.job_id

    await db.commit()
    return await _reload_response(db, user, source_id)


@router.post("/sources/{source_id}/retry", response_model=SourceResponse)
async def retry_source(
    source_id: uuid.UUID,
    failed_only: bool = Query(False, description="Refuse a document that waits for the review of its plan"),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """
    Retry ingestion for a source whose previous attempt failed.

    Only allowed when the source is in `error` status — successful sources
    cannot be re-ingested.
    """
    await _lock_document(db, source_id, user)
    source = await require_document(db, user, source_id, "upload")
    if failed_only and source.status != "error":
        raise HTTPException(409, "This document is not in the failed state any more.")
    allowed_statuses = ("error", "plan_ready")
    if source.status not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Retry is only allowed for sources in {allowed_statuses} status",
        )
    # Block runaway loops: if the sweep cron has flipped this source back to
    # 'error' too many times in a row, the failure is almost certainly
    # deterministic (bad provider key, malformed file). Force human review.
    cap = settings.max_auto_recover_attempts
    if (source.auto_recover_count or 0) >= cap and user.role != "admin":
        raise HTTPException(
            status_code=409,
            detail=(
                f"This source has failed {source.auto_recover_count} consecutive "
                f"auto-recoveries (cap={cap}). Check LLM provider config and the "
                f"source file, then ask an admin to reset and retry."
            ),
        )
    if source.source_type == "url" and not source.url:
        raise HTTPException(status_code=400, detail="Source has no URL to retry")
    if source.source_type == "file" and not source.minio_key:
        raise HTTPException(status_code=400, detail="Source file not found in storage")

    source.status = "pending"
    source.progress = 0
    source.progress_message = "Queued for retry..."
    source.error_message = None
    await db.flush()

    pool = await get_arq_pool()
    # Route to the right task based on pipeline phase
    pipeline_phase = source.pipeline_phase
    if pipeline_phase in ("refine", "verify", "commit"):
        task_name = "ingest_refine_task"
    elif pipeline_phase in ("map", "reduce", "plan_review") or source.status == "plan_ready":
        task_name = "ingest_map_reduce_task"
    else:
        task_name = "ingest_url_task" if source.source_type == "url" else "ingest_file_task"
    job = await pool.enqueue_job(task_name, str(source_id), _defer_until=queue_time(task_name))

    if job:
        source.job_id = job.job_id
    await db.commit()
    await db.refresh(source)

    source = (await db.execute(
        select(Source)
        .options(*_source_load_options())
        .where(Source.id == source_id)
    )).scalar_one()
    logger.info(f"Queued retry job {job.job_id if job else 'N/A'} for source {source_id}")
    return _to_response(source, access_of(user))


# ---------------------------------------------------------------------------
# Compilation Plan review endpoints (MRP Phase 2.5)
# ---------------------------------------------------------------------------

class PlanApproveRequest(BaseModel):
    note: Optional[str] = None


class PlanRejectRequest(BaseModel):
    note: str


class PlanRegenerateRequest(BaseModel):
    note: str


@router.get("/sources/{source_id}/plan")
async def get_compilation_plan(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Return the current compilation plan for a source (MRP Phase 2.5).

    A plan names pages of every department of the document, so it needs the right
    to change the document.
    """
    from app.database.models import SourceCompilationPlan
    await require_document(db, user, source_id, "upload")
    plan = (await db.execute(
        select(SourceCompilationPlan).where(SourceCompilationPlan.source_id == source_id)
    )).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="No compilation plan found for this source")

    plan_json = dict(plan.plan_json or {})
    # Strip internal keys before returning
    plan_json.pop("_claims", None)
    plan_json.pop("_entities", None)
    plan_json.pop("_concepts", None)
    plan_json.pop("_page_drafts", None)

    return {
        "id": str(plan.id),
        "source_id": str(plan.source_id),
        "status": plan.status,
        "plan": plan_json,
        "created_at": plan.created_at.isoformat(),
        "reviewed_at": plan.reviewed_at.isoformat() if plan.reviewed_at else None,
        "review_note": plan.review_note,
    }


@router.post("/sources/{source_id}/approve-extraction")
async def approve_extraction(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Resume the pipeline for a source paused at status='awaiting_approval'.

    Triggered after a human reviews the extracted token count + image count and
    decides to spend AI tokens on it. Enqueues caption_images_task (if images
    exist) or ingest_map_reduce_task directly.
    """
    from app.worker import enqueue_post_extraction_pipeline

    source = await require_document(db, user, source_id, "upload")
    if source.status != "awaiting_approval":
        raise HTTPException(
            400,
            f"Source is not awaiting approval (status={source.status})",
        )

    has_images = (await _image_count(db, source_id)) > 0
    job_id = await enqueue_post_extraction_pipeline(str(source_id), has_images=has_images)

    source.status = "processing"
    source.progress = 56
    source.progress_message = (
        "Waiting to caption images..." if has_images
        else "Extraction queued..."
    )
    if job_id:
        source.job_id = job_id

    await log_audit(db, user, "approve", "source_extraction", str(source.id))
    await db.commit()

    return {
        "status": "processing",
        "job_id": job_id,
        "has_images": has_images,
        "token_count": source.extracted_token_count,
    }


@router.post("/sources/{source_id}/plan/approve")
async def approve_compilation_plan(
    source_id: uuid.UUID,
    body: PlanApproveRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Approve (and optionally modify) the compilation plan, then enqueue REFINE task."""
    from datetime import datetime, timezone

    from app.database.models import SourceCompilationPlan

    source = await require_document(db, user, source_id, "upload")
    plan = (await db.execute(
        select(SourceCompilationPlan)
        .where(SourceCompilationPlan.source_id == source_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="No plan found for this source")
    if plan.status == "regenerating":
        raise HTTPException(
            status_code=409,
            detail="Plan is being regenerated. Wait for it to finish before approving.",
        )
    if plan.status != "pending_review":
        raise HTTPException(
            status_code=400,
            detail=f"Plan is not pending review (status={plan.status})",
        )

    plan.status = "approved"
    plan.reviewed_by = user.id
    plan.review_note = body.note
    plan.reviewed_at = datetime.now(timezone.utc)
    await log_audit(db, user, "approve", "compilation_plan", str(plan.id), reason=body.note or None)

    source.status = "processing"
    source.progress = 78
    source.progress_message = "Plan approved — waiting to write wiki pages..."

    await db.flush()

    pool = await get_arq_pool()
    task_name = "ingest_refine_task"
    job = await pool.enqueue_job(task_name, str(source_id), _defer_until=queue_time(task_name))

    if job:
        source.job_id = job.job_id
    await db.commit()

    logger.info(f"Plan approved for source {source_id} by user {user.id}, refine job: {job.job_id if job else 'N/A'}")
    return {"approved": True, "job_id": job.job_id if job else None}


@router.post("/sources/{source_id}/plan/regenerate")
async def regenerate_compilation_plan(
    source_id: uuid.UUID,
    body: PlanRegenerateRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """
    Enqueue a background task to re-run planning with reviewer feedback.

    Plan status transitions: pending_review/rejected → regenerating → pending_review.
    Frontend should poll GET /sources/{id}/plan to detect completion (status flips
    back to pending_review and plan content updates).
    """
    from app.database.models import SourceCompilationPlan

    await require_document(db, user, source_id, "upload")
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="Note is required to regenerate plan")

    # SELECT FOR UPDATE — atomic state transition, prevents concurrent regenerate/approve.
    plan = (await db.execute(
        select(SourceCompilationPlan)
        .where(SourceCompilationPlan.source_id == source_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="No plan found for this source")
    if plan.status not in ("pending_review", "rejected"):
        raise HTTPException(
            status_code=400,
            detail=f"Plan cannot be regenerated (status={plan.status})",
        )

    plan.status = "regenerating"
    plan.review_note = body.note[:1000]
    await log_audit(db, user, "regenerate", "compilation_plan", str(plan.id), reason=body.note[:200])
    await db.commit()

    pool = await get_arq_pool()
    task_name = "regenerate_plan_task"
    job = await pool.enqueue_job(
        task_name, str(source_id), body.note, _defer_until=queue_time(task_name),
    )

    logger.info(f"Plan regenerate queued for source {source_id} by user {user.id}, job: {job.job_id if job else 'N/A'}")
    return {
        "queued": True,
        "status": plan.status,
        "job_id": job.job_id if job else None,
    }


@router.post("/sources/{source_id}/plan/reject")
async def reject_compilation_plan(
    source_id: uuid.UUID,
    body: PlanRejectRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Reject the compilation plan. Source moves to error status."""
    from datetime import datetime, timezone

    from app.database.models import SourceCompilationPlan

    source = await require_document(db, user, source_id, "upload")
    plan = (await db.execute(
        select(SourceCompilationPlan)
        .where(SourceCompilationPlan.source_id == source_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="No plan found for this source")
    if plan.status == "regenerating":
        raise HTTPException(
            status_code=409,
            detail="Plan is being regenerated. Wait for it to finish before rejecting.",
        )
    if plan.status != "pending_review":
        raise HTTPException(
            status_code=400,
            detail=f"Plan is not pending review (status={plan.status})",
        )

    plan.status = "rejected"
    plan.reviewed_by = user.id
    plan.review_note = body.note
    plan.reviewed_at = datetime.now(timezone.utc)
    await log_audit(db, user, "reject", "compilation_plan", str(plan.id), reason=body.note)

    source.status = "error"
    source.error_message = f"Compilation plan rejected: {body.note}"

    await db.commit()
    logger.info(f"Plan rejected for source {source_id} by user {user.id}: {body.note}")
    return {"rejected": True}


@router.delete("/sources/{source_id}")
async def delete_source(
    source_id: uuid.UUID,
    seen_status: str | None = Query(None, description="State in which the person saw the document"),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_submitter),
):
    # An approval at the same moment must not find the document half deleted
    await _lock_document(db, source_id, user)
    source = await require_listed_document(db, user, source_id, change=True)
    # A document leaves these states only when a person approves, sends or retries it
    if seen_status in (*UNAPPROVED, "error") and source.status != seen_status:
        raise HTTPException(409, "This document changed after you selected it. Look at it again before you delete it.")

    # Detach from wiki — pages made only from this document are deleted. The index names
    # nothing but pages, so it changes only where that happened.
    from app.services import wiki_service
    for scope_type, scope_id in await wiki_service.detach_source_from_wiki(
        db, source_id, await wiki_service.type_slug_of(db, source_id),
    ):
        await wiki_service.regenerate_index(db, scope_type=scope_type, scope_id=scope_id)

    await log_audit(db, user, "delete", "source", str(source.id), reason=source.title)
    await Repository(db).delete_by_id(Source, source_id)
    # `get_db` commits after the answer was sent. Then a failure would still look like
    # a success, and the files of a document that stays would be gone.
    await db.commit()

    try:
        from app.services.storage_service import storage_service
        await asyncio.to_thread(storage_service.delete_prefix, f"sources/{source_id}/")
    except Exception as e:
        logger.warning(f"Failed to clean MinIO files for source {source_id}: {e}")
    return {"deleted": True}
