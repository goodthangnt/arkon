"""
The AI models that people can choose in the chat.

Endpoints:
  GET    /api/settings/chat-models          — the list, and the mark of the search model
  GET    /api/settings/chat-models/offered  — the models of OmniRoute, and whether they fit
  PUT    /api/settings/chat-models          — test and save one model
  DELETE /api/settings/chat-models          — take one model off the list
  PUT    /api/settings/chat-models/search   — whether the search model runs in-house
  GET    /api/settings/chat-models/usage    — answers and ratings of the last 30 days, as counts
"""

from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_models import chat_models, stored_models
from app.database import get_db
from app.database.models import Employee
from app.routers.admin_omniroute import CheckOut, UsabilityOut
from app.services import chat_model_service as service
from app.services.auth_service import require_admin
from app.services.chat import store as chat_store
from app.services.omniroute_service import load_values

router = APIRouter()


class ChatModelOut(BaseModel):
    model_id: str
    name: str
    in_house: bool
    images: bool
    tools: bool
    context_tokens: int
    ready: bool
    default: bool


class SearchModelOut(BaseModel):
    model_id: Optional[str]
    in_house: bool


class ChatModelsOut(BaseModel):
    base_url: Optional[str]
    models: list[ChatModelOut]
    search: SearchModelOut


class OfferedModelOut(BaseModel):
    id: str
    context_length: Optional[int]
    fitness: UsabilityOut


class OfferedModelsOut(BaseModel):
    models: list[OfferedModelOut]


class SaveChatModelBody(BaseModel):
    model_id: str = Field(min_length=1, max_length=300)
    name: str = Field(default="", max_length=60)
    in_house: bool = False
    default: bool = False


class MarkBody(BaseModel):
    in_house: bool


class SavedOut(BaseModel):
    saved: bool
    result: Optional[CheckOut] = None


@router.get("/settings/chat-models", response_model=ChatModelsOut)
async def get_chat_models(db: AsyncSession = Depends(get_db), _user: Employee = Depends(require_admin)):
    values = await load_values(db)
    connection = service.chat_connection(values)
    default = stored_models(values).default
    search_model, marked = service.search_mark(values)
    return ChatModelsOut(
        base_url=connection.base_url if connection else None,
        models=[ChatModelOut(**asdict(m), default=m.model_id == default) for m in chat_models(values)],
        search=SearchModelOut(model_id=search_model, in_house=marked),
    )


@router.get("/settings/chat-models/offered", response_model=OfferedModelsOut)
async def list_offered_models(db: AsyncSession = Depends(get_db), _user: Employee = Depends(require_admin)):
    return OfferedModelsOut(models=[
        OfferedModelOut(
            id=model.id, context_length=model.context_length,
            fitness=UsabilityOut(**asdict(service.usability(model))),
        )
        for model in await service.offered_models(db)
    ])


@router.get("/settings/chat-models/usage")
async def get_usage(db: AsyncSession = Depends(get_db), _user: Employee = Depends(require_admin)):
    return {"models": await chat_store.usage(db)}


@router.put("/settings/chat-models/search", response_model=SavedOut)
async def mark_search_model(
    body: MarkBody, db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    await service.mark_search(db, user, body.in_house)
    return SavedOut(saved=True)


@router.put("/settings/chat-models", response_model=SavedOut)
async def save_chat_model(
    body: SaveChatModelBody, db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    result = await service.save(db, user, body.model_id, body.name, body.in_house, body.default)
    return SavedOut(
        saved=result is None or result.ok,
        result=CheckOut(status=result.status, message=result.message) if result else None,
    )


@router.delete("/settings/chat-models", response_model=SavedOut)
async def remove_chat_model(
    model_id: str = Query(max_length=300),
    db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    await service.remove(db, user, model_id)
    return SavedOut(saved=True)
