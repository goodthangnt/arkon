"""
Admin settings router — provider config, connection testing, dashboard stats.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.connection_check import CheckResult
from app.ai.registry import ProviderRegistry, supported_providers
from app.database import get_db
from app.database.models import Department, Employee, Source
from app.database.repository import Repository
from app.services.audit_service import log_audit
from app.services.auth_service import get_current_user, require_permission

router = APIRouter()


# ---------------------------------------------------------------------------
# Dashboard stats
# ---------------------------------------------------------------------------

class DashboardStats(BaseModel):
    total_sources: int
    total_departments: int
    total_employees: int


@router.get("/dashboard/stats", response_model=DashboardStats)
async def dashboard_stats(
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(get_current_user),
):
    repo = Repository(db)
    return DashboardStats(
        total_sources=await repo.count(Source),
        total_departments=await repo.count(Department),
        total_employees=await repo.count(Employee),
    )


# ---------------------------------------------------------------------------
# Settings CRUD
# ---------------------------------------------------------------------------

class SettingsUpdate(BaseModel):
    """Batch update config values."""
    settings: dict[str, str]


class TestConnectionResult(BaseModel):
    success: bool
    message: str
    details: Optional[dict] = None


def _needs_test(key: str) -> bool:
    """Settings that have their own endpoints. Written here, they would be untested, and
    a changed address would receive the saved key."""
    from app.services.config_service import (
        ACTIVE_EMBEDDING_MODEL_KEY,
        ACTIVE_LLM_MODEL_KEY,
        ACTIVE_VISION_MODEL_KEY,
    )

    return (
        key in {
            ACTIVE_EMBEDDING_MODEL_KEY, ACTIVE_LLM_MODEL_KEY, ACTIVE_VISION_MODEL_KEY,
            "llm_api_key", "vision_api_key",
        }
        or key.startswith("embedding_api_key")
        or key.endswith("_base_url")
    )


@router.get("/settings")
async def get_settings(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:read"),
):
    """Get current app settings (masked sensitive values for UI)."""
    from app.services.config_service import ConfigService

    svc = ConfigService(db)
    ui_config = await svc.get_all_for_ui()
    return ui_config


@router.put("/settings")
async def update_settings(
    body: SettingsUpdate,
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    """Update config values in database."""
    from app.services.config_service import ConfigService

    if any(_needs_test(key) for key in body.settings):
        raise HTTPException(
            status_code=400,
            detail=(
                "AI models, addresses and keys cannot be changed here. "
                "Use the OmniRoute section or the model cards on the Settings page, which test them first."
            ),
        )

    svc = ConfigService(db)
    results = await svc.set_batch(body.settings)
    
    # Audit log
    keys_updated = list(body.settings.keys())
    await log_audit(db, _user, "update", "settings", "global", reason=f"Updated keys: {', '.join(keys_updated)}")
    await db.commit()
    return {"updated": results}


# ---------------------------------------------------------------------------
# Provider connection testing
# ---------------------------------------------------------------------------

def _to_result(result: CheckResult) -> TestConnectionResult:
    return TestConnectionResult(success=result.ok, message=result.message)


@router.post("/settings/test-providers", response_model=dict[str, TestConnectionResult])
async def test_all_providers(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    """Test all configured AI providers (embedding, LLM, vision)."""
    results = await ProviderRegistry(db).test_all()
    return {capability: _to_result(result) for capability, result in results.items()}


@router.post("/settings/test-embedding", response_model=TestConnectionResult)
async def test_embedding(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    """Test the configured embedding provider."""
    return _to_result(await ProviderRegistry(db).test("embedding"))


@router.post("/settings/test-llm", response_model=TestConnectionResult)
async def test_llm(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    """Test the configured LLM provider."""
    return _to_result(await ProviderRegistry(db).test("llm"))


@router.post("/settings/test-vision", response_model=TestConnectionResult)
async def test_vision(
    db: AsyncSession = Depends(get_db),
    _user: Employee = require_permission("org:settings:manage"),
):
    """Test the configured vision provider."""
    return _to_result(await ProviderRegistry(db).test("vision"))


# ---------------------------------------------------------------------------
# Supported providers list (for admin UI dropdowns)
# ---------------------------------------------------------------------------

@router.get("/settings/providers")
async def list_providers(_user: Employee = Depends(get_current_user)):
    """
    Catalog-derived listing of supported providers per capability. Each model
    entry includes spec_id, label, cost, and capability metadata so the UI can
    render rich dropdowns.
    """
    return supported_providers()
