"""Wiki image resolver — turn `image://<uuid>` references in wiki content_md
into short-lived presigned MinIO URLs that the browser can fetch directly.

Only images of documents that the user may see are resolved. Hidden and unknown
ids are both left out, so the answer does not tell them apart.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.database.models import Employee, Source, SourceImage
from app.services.access import access_of, document_clause
from app.services.auth_service import get_current_user
from app.services.storage_service import storage_service

router = APIRouter()


MAX_IDS_PER_REQUEST = 100
PRESIGN_EXPIRY_HOURS = 1


class ResolveRequest(BaseModel):
    ids: list[uuid.UUID] = Field(default_factory=list)


class ResolveResponse(BaseModel):
    resolved: dict[str, str]   # uuid -> presigned URL
    denied: list[str]          # always empty; kept for older clients


@router.post("/wiki/images/resolve", response_model=ResolveResponse)
async def resolve_wiki_images(
    body: ResolveRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
) -> ResolveResponse:
    if not body.ids:
        return ResolveResponse(resolved={}, denied=[])
    if len(body.ids) > MAX_IDS_PER_REQUEST:
        raise HTTPException(
            status_code=400,
            detail=f"Too many ids (max {MAX_IDS_PER_REQUEST} per request)",
        )

    rows = (await db.execute(
        select(SourceImage)
        .join(Source, Source.id == SourceImage.source_id)
        .where(SourceImage.id.in_(set(body.ids)), document_clause(access_of(user), "view"))
    )).scalars().all()

    resolved: dict[str, str] = {}
    for img in rows:
        try:
            url = storage_service.get_presigned_url(img.minio_key, expiry_hours=PRESIGN_EXPIRY_HOURS)
            resolved[str(img.id)] = url
        except Exception as e:
            logger.warning(f"Failed to presign image {img.id} ({img.minio_key}): {e}")
            # Fall through — frontend treats it as unknown/broken.

    return ResolveResponse(resolved=resolved, denied=[])
