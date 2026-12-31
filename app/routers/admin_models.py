"""
Admin model-selection router for LLM and Vision capabilities.

Endpoints:
  GET  /api/settings/llm/catalog       — supported LLM models + active spec
  POST /api/settings/llm/switch        — test and use an LLM directly at its provider
  GET  /api/settings/vision/catalog    — supported vision models + active spec
  POST /api/settings/vision/switch     — test and use a vision model directly at its provider

Mirrors the embedding catalog endpoints in admin_embeddings.py so the
settings UI can use the same dropdown pattern for all three capabilities.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import connection_check as check
from app.ai import llm_catalog, registry, vision_catalog
from app.ai.providers.base import ProviderConfig, ProviderType
from app.database import get_db
from app.database.models import Employee
from app.services import omniroute_service as service
from app.services.audit_service import log_audit
from app.services.auth_service import require_permission
from app.services.config_service import ConfigService

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class LLMSpecOut(BaseModel):
    id: str
    provider: str
    model_id: str
    context_window_tokens: int
    max_output_tokens: int
    supports_tools: bool
    supports_vision: bool
    label: str
    cost_per_1m_input_tokens: Optional[float]
    cost_per_1m_output_tokens: Optional[float]
    notes: Optional[str]
    api_key_configured: bool  # a switch to this entry needs no new key
    via_router: bool


class LLMCatalogOut(BaseModel):
    active_spec_id: Optional[str]
    active_via_router: bool
    specs: list[LLMSpecOut]


class VisionSpecOut(BaseModel):
    id: str
    provider: str
    model_id: str
    max_image_size_mb: int
    label: str
    cost_per_1m_input_tokens: Optional[float]
    cost_per_image: Optional[float]
    notes: Optional[str]
    api_key_configured: bool  # a switch to this entry needs no new key
    via_router: bool


class VisionCatalogOut(BaseModel):
    active_spec_id: Optional[str]
    active_via_router: bool
    specs: list[VisionSpecOut]


class SwitchBody(BaseModel):
    model_spec_id: str
    api_key: Optional[str] = Field(default=None, max_length=2000, repr=False)


# ---------------------------------------------------------------------------
# Models that are used directly at their provider
# ---------------------------------------------------------------------------

def _can_reuse_key(values: dict, capability: str, active, spec) -> bool:
    """The saved key belongs to the service that is in use now."""
    return bool(
        active
        and active.provider == spec.provider
        and active.via_router == spec.via_router
        and values[f"{capability}_api_key"]
    )


async def _switch_to_provider(db: AsyncSession, capability: str, spec, api_key: Optional[str]) -> None:
    """Test the model, then write key, address and model together. The caller commits."""
    if spec.via_router:
        raise HTTPException(status_code=400, detail="Choose this model in the OmniRoute section.")

    values = await service.load_values(db)
    await db.commit()  # give the connection back while waiting for the AI service
    key = service.clean_key(api_key)
    base_url = ""
    if _can_reuse_key(values, capability, service.active_specs(values)[capability], spec):
        key = key or values[f"{capability}_api_key"]
        base_url = values[f"{capability}_base_url"] or ""
    if not key:
        # The key of another service must not be sent to this one
        raise HTTPException(status_code=400, detail="Enter the API key of this provider.")

    config = ProviderConfig(
        provider=ProviderType(spec.provider), api_key=key, model_id=spec.model_id,
        base_url=base_url or None, spec=spec,
    )
    run_check = check.check_llm if capability == "llm" else check.check_vision
    result = await run_check(config)
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.message)

    await service.lock_unchanged(db, values)
    svc = ConfigService(db)
    await svc.set(f"{capability}_api_key", key)
    await svc.set(f"{capability}_base_url", base_url)
    await svc.set(f"active_{capability}_model_spec_id", spec.id)
    await svc.set(f"router_{capability}_model", "")


# ---------------------------------------------------------------------------
# LLM endpoints
# ---------------------------------------------------------------------------

@router.get("/settings/llm/catalog", response_model=LLMCatalogOut)
async def get_llm_catalog(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    values = await service.load_values(db)
    active = registry.active_llm_spec(values)

    specs = [
        LLMSpecOut(
            id=s.id,
            provider=s.provider,
            model_id=s.model_id,
            context_window_tokens=s.context_window_tokens,
            max_output_tokens=s.max_output_tokens,
            supports_tools=s.supports_tools,
            supports_vision=s.supports_vision,
            label=s.label,
            cost_per_1m_input_tokens=s.cost_per_1m_input_tokens,
            cost_per_1m_output_tokens=s.cost_per_1m_output_tokens,
            notes=s.notes,
            api_key_configured=_can_reuse_key(values, "llm", active, s),
            via_router=s.via_router,
        )
        for s in llm_catalog.list_specs()
    ]
    return LLMCatalogOut(
        active_spec_id=active.id if active else None,
        active_via_router=bool(active and active.via_router),
        specs=specs,
    )


@router.post("/settings/llm/switch")
async def switch_llm_model(
    body: SwitchBody,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    spec = llm_catalog.LLM_CATALOG.get(body.model_spec_id)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"Arkon does not know the model '{body.model_spec_id}'.")

    await _switch_to_provider(db, "llm", spec, body.api_key)
    await log_audit(
        db, _user, "switch_llm_model", "settings", "global",
        reason=f"Switching active LLM to {spec.id}",
    )
    await db.commit()
    return {"active_spec_id": spec.id}


# ---------------------------------------------------------------------------
# Vision endpoints
# ---------------------------------------------------------------------------

@router.get("/settings/vision/catalog", response_model=VisionCatalogOut)
async def get_vision_catalog(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    values = await service.load_values(db)
    active = registry.active_vision_spec(values)

    specs = [
        VisionSpecOut(
            id=s.id,
            provider=s.provider,
            model_id=s.model_id,
            max_image_size_mb=s.max_image_size_mb,
            label=s.label,
            cost_per_1m_input_tokens=s.cost_per_1m_input_tokens,
            cost_per_image=s.cost_per_image,
            notes=s.notes,
            api_key_configured=_can_reuse_key(values, "vision", active, s),
            via_router=s.via_router,
        )
        for s in vision_catalog.list_specs()
    ]
    return VisionCatalogOut(
        active_spec_id=active.id if active else None,
        active_via_router=bool(active and active.via_router),
        specs=specs,
    )


@router.post("/settings/vision/switch")
async def switch_vision_model(
    body: SwitchBody,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    spec = vision_catalog.VISION_CATALOG.get(body.model_spec_id)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"Arkon does not know the model '{body.model_spec_id}'.")

    await _switch_to_provider(db, "vision", spec, body.api_key)
    await log_audit(
        db, _user, "switch_vision_model", "settings", "global",
        reason=f"Switching active vision model to {spec.id}",
    )
    await db.commit()
    return {"active_spec_id": spec.id}
