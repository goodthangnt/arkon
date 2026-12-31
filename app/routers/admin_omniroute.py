"""
OmniRoute connection and models.

Endpoints:
  GET  /api/settings/omniroute         — address, models, whether a key is stored
  POST /api/settings/omniroute/models  — the models that the router offers
  POST /api/settings/omniroute/test    — test without saving
  PUT  /api/settings/omniroute         — test what changes, then save everything or nothing
"""

from dataclasses import asdict
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.router_models import working_context
from app.database import get_db
from app.database.models import Employee
from app.services import omniroute_service as service
from app.services.auth_service import require_permission

router = APIRouter()


class ActiveModelOut(BaseModel):
    model_id: str
    label: str
    via_router: bool
    context_window_tokens: Optional[int] = None


class ActiveEmbeddingOut(BaseModel):
    model_id: str
    dimension: int
    via_router: bool


class OmniRouteOut(BaseModel):
    base_url: Optional[str]
    key_configured: bool
    same_connection: bool
    llm: Optional[ActiveModelOut]
    vision: Optional[ActiveModelOut]
    embedding: Optional[ActiveEmbeddingOut]


class ConnectionBody(BaseModel):
    base_url: str = Field(max_length=2000)
    api_key: Optional[str] = Field(default=None, max_length=2000, repr=False)


class SaveBody(ConnectionBody):
    llm_model: Optional[str] = Field(default=None, max_length=300)
    vision_model: Optional[str] = Field(default=None, max_length=300)
    accept_quota: bool = False


class UsabilityOut(BaseModel):
    usable: bool
    reason: Optional[str]


class RouterModelOut(BaseModel):
    id: str
    context_length: Optional[int]
    working_context_tokens: int
    llm: UsabilityOut
    vision: UsabilityOut


class ModelsOut(BaseModel):
    models: list[RouterModelOut]


class CheckOut(BaseModel):
    status: Literal["ok", "quota", "failed"]
    message: str


class OutcomeOut(BaseModel):
    saved: bool
    needs_confirmation: bool
    results: dict[str, CheckOut]
    warnings: list[str]


@router.get("/settings/omniroute", response_model=OmniRouteOut)
async def get_omniroute(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    values = await service.load_values(db)
    specs = service.active_specs(values)
    saved = service.saved_connection(values)
    routed = [c for c, spec in specs.items() if spec and spec.via_router]
    return OmniRouteOut(
        base_url=saved.base_url if saved else None,
        key_configured=bool(saved and saved.api_key),
        same_connection=all(service.capability_connection(values, c) == saved for c in routed),
        llm=ActiveModelOut.model_validate(specs["llm"], from_attributes=True) if specs["llm"] else None,
        vision=ActiveModelOut.model_validate(specs["vision"], from_attributes=True) if specs["vision"] else None,
        embedding=(
            ActiveEmbeddingOut.model_validate(specs["embedding"], from_attributes=True)
            if specs["embedding"] else None
        ),
    )


@router.post("/settings/omniroute/models", response_model=ModelsOut)
async def list_router_models(
    body: ConnectionBody,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    connection = service.resolve(await service.load_values(db), body.base_url, body.api_key)
    models = await service.list_models(connection)
    return ModelsOut(models=[
        RouterModelOut(
            id=m.id,
            context_length=m.context_length,
            working_context_tokens=service.context_in_use(m.id) or working_context(m.context_length),
            llm=UsabilityOut(**asdict(m.llm)),
            vision=UsabilityOut(**asdict(m.vision)),
        )
        for m in models
    ])


def _to_out(outcome: service.Outcome) -> OutcomeOut:
    return OutcomeOut(
        saved=outcome.saved,
        needs_confirmation=outcome.needs_confirmation,
        results={c: CheckOut(status=r.status, message=r.message) for c, r in outcome.results.items()},
        warnings=outcome.warnings,
    )


@router.post("/settings/omniroute/test", response_model=OutcomeOut)
async def test_omniroute(
    body: SaveBody,
    db: AsyncSession = Depends(get_db),
    user: Employee = require_permission("org:settings:manage"),
):
    return _to_out(await service.apply(db, user, save=False, **body.model_dump()))


@router.put("/settings/omniroute", response_model=OutcomeOut)
async def save_omniroute(
    body: SaveBody,
    db: AsyncSession = Depends(get_db),
    user: Employee = require_permission("org:settings:manage"),
):
    return _to_out(await service.apply(db, user, **body.model_dump()))
