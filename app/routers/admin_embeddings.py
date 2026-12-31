"""
Admin embedding-management router.

Endpoints:
  GET  /api/settings/embeddings/catalog    — supported models + active spec
  GET  /api/settings/embeddings/status     — counts and current job
  POST /api/settings/embeddings/switch     — start re-embed migration to a new model
  GET  /api/settings/embeddings/jobs/{id}  — poll job progress
  POST /api/settings/embeddings/jobs/{id}/cancel
"""

import json
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import connection_check as check
from app.ai.embedding_catalog import (
    EMBEDDING_CATALOG,
    EmbeddingModelSpec,
    get_spec,
    list_specs,
)
from app.ai.providers.base import ProviderConfig, ProviderType
from app.database import get_db
from app.database.models import (
    EmbeddingJob,
    Employee,
    WikiPage,
    get_embedding_model_for_dim,
)
from app.services import omniroute_service as service
from app.services.audit_service import log_audit
from app.services.auth_service import require_permission
from app.services.config_service import (
    PENDING_EMBEDDING_KEY,
    ConfigService,
    embedding_api_key_for,
    lock_ai_connection,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class EmbeddingSpecOut(BaseModel):
    id: str
    provider: str
    model_id: str
    dimension: int
    label: str
    cost_per_1m_tokens: Optional[float]
    notes: Optional[str]
    api_key_configured: bool  # a switch to this entry needs no new key
    via_router: bool


class EmbeddingCatalogOut(BaseModel):
    active_spec_id: Optional[str]
    specs: list[EmbeddingSpecOut]


class EmbeddingJobOut(BaseModel):
    id: uuid.UUID
    model_spec_id: str
    status: str
    total_pages: int
    done_pages: int
    error_message: Optional[str]
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    created_at: datetime


class EmbeddingStatusOut(BaseModel):
    active_spec_id: Optional[str]
    total_pages: int
    embedded_pages: int  # rows in active spec's table
    current_job: Optional[EmbeddingJobOut]


class EmbeddingSwitchBody(BaseModel):
    model_spec_id: str
    api_key: Optional[str] = Field(default=None, max_length=2000, repr=False)
    base_url: Optional[str] = Field(default=None, max_length=2000)  # only through OmniRoute
    reembed: bool = True  # False only replaces the key of the model in use


class EmbeddingSwitchOut(BaseModel):
    job_id: Optional[uuid.UUID]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _spec_to_out(spec: EmbeddingModelSpec, values: dict) -> EmbeddingSpecOut:
    active = service.active_embedding_spec(values)
    if spec.via_router:
        saved = service.saved_connection(values)
        configured = bool(saved and saved.api_key)
    else:
        same_service = active and active.provider == spec.provider and not active.via_router
        configured = bool(
            (same_service or spec.provider == "google") and values[embedding_api_key_for(spec.provider)]
        )
    return EmbeddingSpecOut(
        id=spec.id,
        provider=spec.provider,
        model_id=spec.model_id,
        dimension=spec.dimension,
        label=spec.label,
        cost_per_1m_tokens=spec.cost_per_1m_tokens,
        notes=spec.notes,
        api_key_configured=configured,
        via_router=spec.via_router,
    )


def _job_to_out(job: EmbeddingJob) -> EmbeddingJobOut:
    return EmbeddingJobOut(
        id=job.id,
        model_spec_id=job.model_spec_id,
        status=job.status,
        total_pages=job.total_pages,
        done_pages=job.done_pages,
        error_message=job.error_message,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
    )


def _connection_for(
    values: dict, spec: EmbeddingModelSpec, base_url: Optional[str], api_key: Optional[str]
) -> service.Connection:
    """The address and key that the search model `spec` will use."""
    active = service.active_embedding_spec(values)
    key = service.clean_key(api_key)
    saved_key = values[embedding_api_key_for(spec.provider)] or ""
    if active == spec:
        saved_key = saved_key or values["embedding_api_key"] or ""  # stored by an old release

    if spec.via_router:
        if active == spec:
            if base_url or key:
                raise HTTPException(
                    status_code=400,
                    detail="Change the address and key of the search model in the OmniRoute section.",
                )
            return service.Connection(values["embedding_base_url"] or "", saved_key)
        saved = service.saved_connection(values)
        if not base_url and not saved:
            raise HTTPException(status_code=400, detail="Enter the address and the API key of OmniRoute.")
        return service.resolve(values, base_url or saved.base_url, api_key)

    if base_url:
        raise HTTPException(
            status_code=400,
            detail="Only a model that runs through OmniRoute can have an address.",
        )
    # A stored OpenAI key can be the key of OmniRoute, which OpenAI must not receive
    same_service = active and active.provider == spec.provider and not active.via_router
    if not key and (same_service or spec.provider == "google"):
        key = saved_key
    if not key:
        raise HTTPException(status_code=400, detail="Enter the API key of this provider.")
    address = values["embedding_base_url"] if same_service and spec.provider == "openai" else ""
    return service.Connection(address or "", key)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/settings/embeddings/catalog", response_model=EmbeddingCatalogOut)
async def get_catalog(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    values = await service.load_values(db)
    active = service.active_embedding_spec(values)
    return EmbeddingCatalogOut(
        active_spec_id=active.id if active else None,
        specs=[_spec_to_out(s, values) for s in list_specs()],
    )


@router.get("/settings/embeddings/status", response_model=EmbeddingStatusOut)
async def get_status(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    from app.ai.registry import ProviderRegistry

    registry = ProviderRegistry(db)
    active = await registry.get_active_embedding_spec_id()

    total_pages = (
        await db.execute(
            select(func.count(WikiPage.id)).where(
                WikiPage.slug.notin_(["_index", "_log"])
            )
        )
    ).scalar_one()

    embedded = 0
    if active:
        spec = get_spec(active)
        Emb = get_embedding_model_for_dim(spec.dimension)
        embedded = (
            await db.execute(
                select(func.count(Emb.page_id)).where(
                    Emb.model_spec_id == active
                )
            )
        ).scalar_one()

    # A failed job stays visible until the next one, so that people see why it failed
    job = (
        await db.execute(select(EmbeddingJob).order_by(EmbeddingJob.created_at.desc()).limit(1))
    ).scalar_one_or_none()
    if job and job.status not in ("pending", "running", "failed"):
        job = None
    return EmbeddingStatusOut(
        active_spec_id=active,
        total_pages=int(total_pages),
        embedded_pages=int(embedded),
        current_job=_job_to_out(job) if job else None,
    )


@router.post("/settings/embeddings/switch", response_model=EmbeddingSwitchOut)
async def switch_embedding_model(
    body: EmbeddingSwitchBody,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    spec = EMBEDDING_CATALOG.get(body.model_spec_id)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"Arkon does not know the model '{body.model_spec_id}'.")

    await service.refuse_during_embedding_job(db)
    values = await service.load_values(db)
    await db.commit()  # give the connection back while waiting for the AI service
    is_active = service.active_embedding_spec(values) == spec
    if not body.reembed and (not is_active or spec.via_router or not body.api_key):
        raise HTTPException(
            status_code=400,
            detail="Without a rebuild, only the API key of the search model in use can be replaced.",
        )

    connection = _connection_for(values, spec, body.base_url, body.api_key)
    result = await check.check_embedding(
        ProviderConfig(
            provider=ProviderType(spec.provider),
            api_key=connection.api_key,
            model_id=spec.model_id,
            base_url=connection.base_url or None,
            dimensions=spec.dimension if spec.supports_dimensions else None,
            spec=spec,
        ),
        spec.dimension,
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.message)

    await service.lock_unchanged(db, values)
    await service.refuse_during_embedding_job(db)
    svc = ConfigService(db)
    if is_active:
        if body.api_key:
            await svc.set(embedding_api_key_for(spec.provider), connection.api_key)
    else:
        # Search uses the normal keys until the job is finished
        await svc.set(PENDING_EMBEDDING_KEY, json.dumps({
            "spec_id": spec.id, "base_url": connection.base_url, "api_key": connection.api_key,
        }))
    if not body.reembed:
        await log_audit(
            db, _user, "update_embedding_key", "settings", "global",
            reason=f"Replaced the API key of the search model {spec.id}",
        )
        await db.commit()
        return EmbeddingSwitchOut(job_id=None)

    job = EmbeddingJob(model_spec_id=spec.id, status="pending")
    db.add(job)
    await db.flush()
    job_id = job.id

    await log_audit(
        db,
        _user,
        "switch_embedding_model",
        "settings",
        "global",
        reason=f"Switching active embedding model to {spec.id}",
    )
    await db.commit()

    # Enqueue arq job.
    try:
        from app.worker import get_arq_pool

        pool = await get_arq_pool()
        await pool.enqueue_job("reembed_all_pages_task", str(job_id))
    except Exception as e:
        # Mark job as failed so the UI doesn't poll forever.
        async with db.begin():
            await db.execute(
                update(EmbeddingJob)
                .where(EmbeddingJob.id == job_id)
                .values(status="failed", error_message=f"Enqueue failed: {e}")
            )
        logger.exception("Failed to enqueue reembed_all_pages_task")
        raise HTTPException(status_code=500, detail=f"Failed to enqueue job: {e}")

    return EmbeddingSwitchOut(job_id=job_id)


@router.get(
    "/settings/embeddings/jobs/{job_id}", response_model=EmbeddingJobOut
)
async def get_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    job = await db.get(EmbeddingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_to_out(job)


@router.post(
    "/settings/embeddings/jobs/{job_id}/cancel",
    response_model=EmbeddingJobOut,
)
async def cancel_job(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    await lock_ai_connection(db)  # the job takes it too before it switches the model
    job = await db.get(EmbeddingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status not in ("pending", "running"):
        raise HTTPException(
            status_code=400, detail=f"Job is {job.status}, cannot cancel"
        )
    job.status = "cancelled"
    job.finished_at = datetime.utcnow()
    await ConfigService(db).set(PENDING_EMBEDDING_KEY, "")
    await db.commit()
    return _job_to_out(job)
