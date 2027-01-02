"""
The switch from the search over whole pages to the search over passages.

Endpoints:
  GET /api/settings/search — which search is used, and how much of the new data is ready
  PUT /api/settings/search — switch; to the new search only when its data is complete
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.registry import ProviderRegistry
from app.database import get_db
from app.database.models import Employee
from app.services.audit_service import log_audit
from app.services.auth_service import require_admin
from app.services.config_service import ConfigService
from app.services.knowledge_query import uses_passages
from app.services.passages import SEARCH_ENGINE_KEY, coverage

router = APIRouter()


class SearchEngineOut(BaseModel):
    engine: Literal["pages", "passages"]
    complete: bool
    texts: int
    texts_missing: int
    passages: int
    vectors_missing: int


class SearchEngineBody(BaseModel):
    engine: Literal["pages", "passages"]


@router.get("/settings/search", response_model=SearchEngineOut)
async def get_search_engine(db: AsyncSession = Depends(get_db), _user: Employee = Depends(require_admin)):
    state = await coverage(db, await ProviderRegistry(db).get_active_embedding_spec_id())
    return SearchEngineOut(
        engine="passages" if await uses_passages(db) else "pages", complete=state.complete, texts=state.texts,
        texts_missing=state.texts_missing, passages=state.passages, vectors_missing=state.vectors_missing,
    )


@router.put("/settings/search", response_model=SearchEngineOut)
async def switch_search_engine(
    body: SearchEngineBody, db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    current = await get_search_engine(db, user)
    if body.engine == "passages" and not current.complete:
        raise HTTPException(status_code=409, detail="The search data is not complete yet. Wait until it is finished.")
    await ConfigService(db).set(SEARCH_ENGINE_KEY, body.engine)
    await log_audit(db, user, "update_search_engine", "settings", "global", reason=f"Search: {body.engine}")
    await db.commit()
    return current.model_copy(update={"engine": body.engine})
