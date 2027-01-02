"""
Tests and saves the models of the chat (see `app/ai/chat_models.py`).

The chat has its own copy of the OmniRoute connection. Otherwise a switch of the wiki to
another provider would silently change where conversations go.
"""

from dataclasses import replace
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import connection_check as check
from app.ai.chat_models import (
    CHAT_API_KEY,
    CHAT_MODELS_KEY,
    CHAT_URL_KEY,
    MIN_CONTEXT_TOKENS,
    StoredModels,
    fits_connection,
    stored_models,
    working_context,
)
from app.ai.providers.base import ProviderConfig, ProviderType
from app.ai.registry import router_llm_spec, router_vision_spec
from app.ai.router_models import (
    UNKNOWN_MAX_OUTPUT_TOKENS,
    RouterModel,
    Usability,
    calls_tools,
    usable_for_images,
    usable_for_text,
)
from app.database.models import Employee
from app.services.audit_service import log_audit
from app.services.config_service import ConfigService
from app.services.omniroute_service import (
    Connection,
    active_embedding_spec,
    list_models,
    load_values,
    lock_unchanged,
    saved_connection,
)

# Tried one after the other for a model of unknown size
MORE_CONTEXT_TOKENS = (32_000, 48_000, 64_000, 128_000)


def chat_connection(values: dict) -> Optional[Connection]:
    """The stored one, or that of the OmniRoute section while the chat has no model."""
    if values[CHAT_URL_KEY]:
        return Connection(values[CHAT_URL_KEY], values[CHAT_API_KEY] or "")
    return saved_connection(values)


def _connection(values: dict) -> Connection:
    connection = chat_connection(values)
    if connection is None:
        raise HTTPException(status_code=400, detail="Set up the connection to OmniRoute first.")
    return connection


def search_mark(values: dict) -> tuple[Optional[str], bool]:
    """The search model and whether it is marked as in-house. The mark is gone as soon as
    another model or address is active."""
    spec = active_embedding_spec(values)
    if spec is None:
        return None, False
    entry = stored_models(values).search
    marked = (
        spec.via_router and entry.get("in_house") is True
        and fits_connection(entry, spec.model_id, values["embedding_base_url"])
    )
    return spec.model_id, marked


def usability(model: RouterModel) -> Usability:
    fitness = usable_for_text(
        model.entry, model.context_length, MIN_CONTEXT_TOKENS, False,
        Usability(True, "OmniRoute does not say how much text this model reads. The test sends a long text."),
    )
    if fitness.usable and calls_tools(model.entry) is False:
        return Usability(True, "This model cannot call tools, so the chat searches only once for each question.")
    return fitness


async def offered_models(db: AsyncSession) -> list[RouterModel]:
    values = await load_values(db)
    await db.commit()
    return await list_models(_connection(values))


async def _test(model: RouterModel, connection: Connection) -> tuple[dict, check.CheckResult]:
    """The new entry, with what the model can really do, and the result for the page."""
    entry: dict = {
        "model_id": model.id, "base_url": connection.base_url,
        "context_window_tokens": working_context(model.context_length),
        "max_output_tokens": model.max_output_tokens or UNKNOWN_MAX_OUTPUT_TOKENS,
        "tools": calls_tools(model.entry) is not False, "images": False,
    }

    def config(spec) -> ProviderConfig:
        return ProviderConfig(
            provider=ProviderType.OPENAI, api_key=connection.api_key, model_id=spec.model_id,
            base_url=connection.base_url, spec=spec,
        )

    result = await check.check_long_text(
        config(router_llm_spec(entry)), entry["context_window_tokens"], entry["tools"])
    if result.ok and model.context_length is None:
        # OmniRoute often does not know the limit of a local model, so try how far it goes.
        # Prices and tables need more tokens than the test text, so the last step is not used
        worked = [entry["context_window_tokens"]]
        for tokens in MORE_CONTEXT_TOKENS:
            larger = {**entry, "context_window_tokens": tokens}
            if not (await check.check_long_text(config(router_llm_spec(larger)), tokens, entry["tools"])).ok:
                break
            worked.append(tokens)
        entry["context_window_tokens"] = worked[-2] if len(worked) > 1 else worked[0]
    if result.ok and usable_for_images(model.entry).usable:
        entry["images"] = (await check.check_vision(config(router_vision_spec(entry)))).ok
    return entry, result


async def save(
    db: AsyncSession, user: Employee, model_id: str, name: str, in_house: bool, default: bool
) -> Optional[check.CheckResult]:
    """Add or change a model of the list. A new model or address is tested first, and a
    failed test is returned without saving. Returns None when no test was needed."""
    values = await load_values(db)
    await db.commit()  # give the connection back while waiting for the AI service
    stored = stored_models(values)
    connection = _connection(values)
    entry = stored.models.get(model_id, {})
    result: Optional[check.CheckResult] = None
    if not fits_connection(entry, model_id, connection.base_url):
        model = next((m for m in await list_models(connection) if m.id == model_id), None)
        if model is None:
            raise HTTPException(status_code=400, detail=f"OmniRoute does not offer the model '{model_id}'.")
        fitness = usability(model)
        if not fitness.usable:
            raise HTTPException(
                status_code=400, detail=f"The model '{model_id}' does not fit the chat: {fitness.reason}"
            )
        entry, result = await _test(model, connection)
        if not result.ok:
            return result

    models = {**stored.models, model_id: {**entry, "name": name.strip() or model_id, "in_house": in_house}}
    await _store(db, values, replace(stored, models=models, default=model_id if default else stored.default))
    await ConfigService(db).set(CHAT_URL_KEY, connection.base_url)
    await ConfigService(db).set(CHAT_API_KEY, connection.api_key)
    marked = "yes" if in_house else "no"
    await log_audit(
        db, user, "update_chat_models", "settings", "global",
        reason=f"Chat model {model_id}: runs in-house: {marked}",
    )
    await db.commit()
    return result


async def remove(db: AsyncSession, user: Employee, model_id: str) -> None:
    values = await load_values(db)
    stored = stored_models(values)
    if model_id not in stored.models:
        raise HTTPException(status_code=404, detail="This AI model is no longer offered. Choose another one.")
    await _store(db, values, replace(stored, models={k: v for k, v in stored.models.items() if k != model_id}))
    await log_audit(
        db, user, "update_chat_models", "settings", "global",
        reason=f"Chat model {model_id}: removed",
    )
    await db.commit()


async def mark_search(db: AsyncSession, user: Employee, in_house: bool) -> None:
    """State whether the active search model runs in-house."""
    values = await load_values(db)
    spec = active_embedding_spec(values)
    if in_house and not (spec and spec.via_router and values["embedding_base_url"]):
        raise HTTPException(status_code=400, detail="Only a search model that runs through OmniRoute can be marked.")
    mark = {}
    if in_house and spec:
        mark = {"model_id": spec.model_id, "base_url": values["embedding_base_url"], "in_house": True}
    await _store(db, values, replace(stored_models(values), search=mark))
    marked = "yes" if in_house else "no"
    await log_audit(
        db, user, "update_chat_models", "settings", "global",
        reason=f"Search model {spec.model_id if spec else '-'}: runs in-house: {marked}",
    )
    await db.commit()


async def _store(db: AsyncSession, values: dict, stored: StoredModels) -> None:
    await lock_unchanged(db, values)
    await ConfigService(db).set(CHAT_MODELS_KEY, stored.dump())

