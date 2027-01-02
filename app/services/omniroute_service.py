"""
Reads, tests and saves the OmniRoute connection.

One address and one key serve writing, images and search, but they are stored once per
capability, as every release expects. A capability can also use a provider directly; its
settings are then left alone. Nothing is written before the test calls have passed.
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import connection_check as check
from app.ai.chat_models import CHAT_API_KEY, CHAT_URL_KEY, stored_models
from app.ai.embedding_catalog import EMBEDDING_CATALOG, EmbeddingModelSpec
from app.ai.llm_catalog import LLM_CATALOG, LLMModelSpec
from app.ai.providers.base import ProviderConfig, ProviderType
from app.ai.registry import (
    active_llm_spec,
    active_vision_spec,
    router_llm_spec,
    router_vision_spec,
)
from app.ai.router_models import (
    UNKNOWN_MAX_OUTPUT_TOKENS,
    ModelListError,
    RouterModel,
    fetch_models,
    working_context,
)
from app.ai.vision_catalog import VISION_CATALOG, VisionModelSpec
from app.database.models import EmbeddingJob, Employee
from app.services.audit_service import log_audit
from app.services.config_service import (
    ACTIVE_EMBEDDING_MODEL_KEY,
    ConfigService,
    ai_connection_keys,
    lock_ai_connection,
)

# Where each capability keeps its address and key
CONNECTION_KEYS = {
    "llm": ("llm_base_url", "llm_api_key"),
    "vision": ("vision_base_url", "vision_api_key"),
    "embedding": ("embedding_base_url", "embedding_api_key__openai"),
}


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str = field(repr=False)


# ---------------------------------------------------------------------------
# Stored state
# ---------------------------------------------------------------------------

async def load_values(db: AsyncSession) -> dict[str, Optional[str]]:
    return await ConfigService(db).get_many(ai_connection_keys())


def active_embedding_spec(values: dict) -> Optional[EmbeddingModelSpec]:
    return EMBEDDING_CATALOG.get(values[ACTIVE_EMBEDDING_MODEL_KEY] or "")


def active_specs(values: dict) -> dict:
    return {
        "llm": active_llm_spec(values),
        "vision": active_vision_spec(values),
        "embedding": active_embedding_spec(values),
    }


def capability_connection(values: dict, capability: str) -> Optional[Connection]:
    """The connection of a capability that runs through OmniRoute, address normalised."""
    spec = active_specs(values)[capability]
    base_url, api_key = (values[key] for key in CONNECTION_KEYS[capability])
    if not spec or not spec.via_router or not base_url:
        return None
    try:
        return Connection(normalise_url(base_url), api_key or "")
    except HTTPException:
        return Connection(base_url, api_key or "")


def saved_connection(values: dict) -> Optional[Connection]:
    """That of the first capability that runs through OmniRoute."""
    saved = (capability_connection(values, capability) for capability in CONNECTION_KEYS)
    return next((connection for connection in saved if connection), None)


async def current_embedding_job(db: AsyncSession) -> Optional[EmbeddingJob]:
    return (
        await db.execute(
            select(EmbeddingJob)
            .where(EmbeddingJob.status.in_(["pending", "running"]))
            .order_by(EmbeddingJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def refuse_during_embedding_job(db: AsyncSession) -> None:
    if await current_embedding_job(db) is not None:
        raise HTTPException(
            status_code=409,
            detail="The search data is being rebuilt. Wait until it is finished, or cancel it first.",
        )


async def lock_unchanged(db: AsyncSession, before: dict) -> None:
    """Take the lock for writing after the test calls. They can take a minute, and what
    was tested is only right as long as the stored values are the same."""
    await lock_ai_connection(db)
    if await load_values(db) != before:
        raise HTTPException(
            status_code=409,
            detail="The AI settings were changed in the meantime. Reload the page and try again.",
        )


# ---------------------------------------------------------------------------
# Address and key
# ---------------------------------------------------------------------------

def normalise_url(base_url: str) -> str:
    text = base_url.strip()
    try:
        parts = urlsplit(text)
        parts.port  # raises for an invalid port
        valid = (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and "@" not in parts.netloc
            and not any(c in "?#\\" or c.isspace() or not c.isprintable() for c in text)
        )
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(
            status_code=400,
            detail="The address is not valid. It must look like http://router.example/v1.",
        )
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/') or '/v1'}"


def clean_key(api_key: Optional[str]) -> str:
    key = (api_key or "").strip()
    if not key.isascii() or not key.isprintable() or " " in key:
        raise HTTPException(
            status_code=400,
            detail="The API key contains characters that are not allowed. Copy it again.",
        )
    return key


def resolve(values: dict, base_url: str, api_key: Optional[str]) -> Connection:
    """The connection that a request means. A saved key is used only for the address it
    was saved with, so that a changed address never receives it."""
    url, key = normalise_url(base_url), clean_key(api_key)
    if not key:
        for capability in CONNECTION_KEYS:
            saved = capability_connection(values, capability)
            if saved and saved.base_url == url and saved.api_key:
                key = saved.api_key
                break
        else:
            if saved_connection(values):
                raise HTTPException(
                    status_code=400,
                    detail="Enter the API key again, because the address changed.",
                )
            raise HTTPException(status_code=400, detail="Enter the API key of OmniRoute.")
    return Connection(url, key)


async def list_models(connection: Connection) -> list[RouterModel]:
    try:
        return await fetch_models(connection.base_url, connection.api_key)
    except ModelListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


# ---------------------------------------------------------------------------
# Test and save
# ---------------------------------------------------------------------------

@dataclass
class Target:
    """What one capability will use after saving."""

    spec: LLMModelSpec | VisionModelSpec | EmbeddingModelSpec
    changed: bool
    active_id: Optional[str] = None  # for the setting active_..._model_spec_id
    chosen: Optional[dict] = None    # for the setting router_..._model


@dataclass
class Outcome:
    saved: bool
    needs_confirmation: bool
    results: dict[str, check.CheckResult]
    warnings: list[str]


def _stand_in(catalog: dict) -> str:
    return next(spec.id for spec in catalog.values() if spec.via_router)


def context_in_use(model_id: str) -> Optional[int]:
    """The context size of a model that the catalog knows, which wins over OmniRoute's."""
    known = LLM_CATALOG.get(f"openai/{model_id}")
    return known.context_window_tokens if known and known.via_router else None


def _choose(capability: str, model: RouterModel) -> tuple:
    """(spec, active_id, chosen) for a model of the list."""
    catalog: dict = LLM_CATALOG if capability == "llm" else VISION_CATALOG
    known = catalog.get(f"openai/{model.id}")
    if known and known.via_router:
        return known, known.id, None
    chosen: dict = {"stand_in": _stand_in(catalog), "model_id": model.id}
    if capability == "llm":
        chosen["context_window_tokens"] = working_context(model.context_length)
        chosen["max_output_tokens"] = model.max_output_tokens or UNKNOWN_MAX_OUTPUT_TOKENS
        return router_llm_spec(chosen), chosen["stand_in"], chosen
    return router_vision_spec(chosen), chosen["stand_in"], chosen


def _targets(
    values: dict, connection: Connection, models: list[RouterModel], wanted: dict[str, Optional[str]]
) -> dict[str, Target]:
    by_id = {model.id: model for model in models}
    targets = {}
    for capability, spec in active_specs(values).items():
        requested = wanted.get(capability)
        if not requested and not (spec and spec.via_router):
            continue  # not configured, or uses a provider directly
        model_id = requested or spec.model_id
        in_use = bool(spec and spec.via_router and spec.model_id == model_id)
        changed = not in_use or capability_connection(values, capability) != connection
        model = by_id.get(model_id)
        if model is None and in_use:
            # The list can leave out models that work, so the test call decides
            targets[capability] = Target(spec, changed)
            continue
        if model is None:
            raise HTTPException(status_code=400, detail=f"OmniRoute does not offer the model '{model_id}'.")
        if capability == "llm" and not model.llm.usable:
            raise HTTPException(
                status_code=400,
                detail=f"The model '{model_id}' cannot write the wiki: {model.llm.reason}",
            )
        if capability == "vision" and not model.vision.usable:
            raise HTTPException(
                status_code=400,
                detail=f"The model '{model_id}' cannot read images: {model.vision.reason}",
            )
        if requested:
            new_spec, active_id, chosen = _choose(capability, model)
            targets[capability] = Target(new_spec, changed, active_id, chosen)
        else:
            targets[capability] = Target(spec, changed)
    return targets


def _config(spec, connection: Connection) -> ProviderConfig:
    sends_dimensions = getattr(spec, "supports_dimensions", False)
    return ProviderConfig(
        provider=ProviderType.OPENAI,
        api_key=connection.api_key,
        model_id=spec.model_id,
        base_url=connection.base_url or None,
        dimensions=spec.dimension if sends_dimensions else None,
        spec=spec,
    )


async def _check(capability: str, target: Target, connection: Connection) -> check.CheckResult:
    config = _config(target.spec, connection)
    if capability == "llm":
        return await check.check_llm(config)
    if capability == "vision":
        return await check.check_vision(config)
    return await check.check_embedding(config, target.spec.dimension)  # type: ignore[union-attr]


async def apply(
    db: AsyncSession,
    user: Employee,
    base_url: str,
    api_key: Optional[str] = None,
    llm_model: Optional[str] = None,
    vision_model: Optional[str] = None,
    accept_quota: bool = False,
    save: bool = True,
) -> Outcome:
    """Test the settings, and save them if `save` is set and the tests passed."""
    if save:
        await refuse_during_embedding_job(db)
    values = await load_values(db)
    await db.commit()  # give the connection back while waiting for the AI service

    connection = resolve(values, base_url, api_key)
    models = await list_models(connection)
    targets = _targets(values, connection, models, {"llm": llm_model, "vision": vision_model})
    if not targets:
        raise HTTPException(status_code=400, detail="Choose a model for writing the wiki or for reading images.")

    # Saving tests what would change; the test button tests everything
    tested = [capability for capability, target in targets.items() if target.changed or not save]
    results = dict(zip(tested, await asyncio.gather(*[
        _check(capability, targets[capability], connection) for capability in tested
    ])))

    # Search cannot be saved untested: only the test shows the size of the vectors
    confirmable = [c for c, r in results.items() if r.status == "quota" and c != "embedding"]
    blocked = [c for c, r in results.items() if not r.ok and c not in confirmable]
    offered = {model.id for model in models}
    outcome = Outcome(
        saved=False,
        needs_confirmation=bool(confirmable) and not blocked and not accept_quota,
        results=results,
        # The previous release would use the stand-in model with this connection
        warnings=["rollback_model_missing"] if any(
            target.chosen and target.chosen["stand_in"].removeprefix("openai/") not in offered
            for target in targets.values()
        ) else [],
    )
    if not save or blocked or outcome.needs_confirmation:
        return outcome

    if values[CHAT_URL_KEY] and values[CHAT_URL_KEY] != connection.base_url:
        if stored_models(values).models:
            outcome.warnings.append("chat_models_need_test")
    await lock_unchanged(db, values)
    await refuse_during_embedding_job(db)
    await _write(db, user, values, connection, targets, saved_despite_quota=bool(confirmable))
    await db.commit()
    outcome.saved = True
    return outcome


async def _write(
    db: AsyncSession, user: Employee, values: dict, connection: Connection,
    targets: dict[str, Target], saved_despite_quota: bool,
) -> None:
    before = [capability_connection(values, capability) for capability in targets]
    config = ConfigService(db)
    for capability, target in targets.items():
        url_setting, key_setting = CONNECTION_KEYS[capability]
        await config.set(url_setting, connection.base_url)
        await config.set(key_setting, connection.api_key)
        if target.active_id:
            await config.set(f"active_{capability}_model_spec_id", target.active_id)
            await config.set(f"router_{capability}_model", json.dumps(target.chosen) if target.chosen else "")

    if values[CHAT_URL_KEY]:
        # The models and in-house marks stay stored with the old address, so after a move
        # every chat model waits for a new test
        await config.set(CHAT_URL_KEY, connection.base_url)
        await config.set(CHAT_API_KEY, connection.api_key)

    specs = {**active_specs(values), **{capability: target.spec for capability, target in targets.items()}}
    writing, images = (specs[c].model_id if specs[c] else "-" for c in ("llm", "vision"))
    address_changed = "yes" if any(not c or c.base_url != connection.base_url for c in before) else "no"
    key_changed = "yes" if any(not c or c.api_key != connection.api_key for c in before) else "no"
    untested = "yes" if saved_despite_quota else "no"
    await log_audit(
        db, user, "update_omniroute", "settings", "global",
        reason=(
            f"OmniRoute: writing {writing}, images {images}, address changed: {address_changed}, "
            f"key changed: {key_changed}, saved although the quota is used up: {untested}"
        ),
    )
