"""
Provider Registry — central factory that resolves the correct AI provider
based on runtime configuration stored in the database.

Usage:
    registry = ProviderRegistry(db_session)

    # Embedding (for document ingestion & search)
    emb = await registry.get_embedding()
    vectors = await emb.embed_batch(["hello", "world"])

    # Embedding for queries (with search_query task for Google)
    emb_query = await registry.get_embedding(task="search_query")
    query_vec = await emb_query.embed("what is the refund policy?")

    # LLM (for summarization, webhook gateway)
    llm = await registry.get_llm()
    summary = await llm.generate("Summarize this document...")

    # Vision (for image analysis during ingestion)
    vision = await registry.get_vision()
    if vision:
        caption = await vision.analyze_image(image_bytes)
"""

import json
from typing import TYPE_CHECKING, Optional

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.providers.base import (
    EmbeddingProvider,
    LLMProvider,
    ProviderConfig,
    ProviderType,
    VisionProvider,
)

if TYPE_CHECKING:
    from app.ai.connection_check import CheckResult
    from app.ai.llm_catalog import LLMModelSpec
    from app.ai.vision_catalog import VisionModelSpec

# ---------------------------------------------------------------------------
# Provider class mappings — add new providers here
# ---------------------------------------------------------------------------

def _get_embedding_class(provider: ProviderType) -> type[EmbeddingProvider]:
    if provider == ProviderType.GOOGLE:
        from app.ai.providers.google import GoogleEmbedding
        return GoogleEmbedding
    elif provider == ProviderType.OPENAI:
        from app.ai.providers.openai_provider import OpenAIEmbedding
        return OpenAIEmbedding
    raise ValueError(f"Unsupported embedding provider: {provider}")


def _get_llm_class(provider: ProviderType) -> type[LLMProvider]:
    if provider == ProviderType.GOOGLE:
        from app.ai.providers.google import GoogleLLM
        return GoogleLLM
    elif provider == ProviderType.OPENAI:
        from app.ai.providers.openai_provider import OpenAILLM
        return OpenAILLM
    elif provider == ProviderType.ANTHROPIC:
        from app.ai.providers.anthropic_provider import AnthropicLLM
        return AnthropicLLM
    raise ValueError(f"Unsupported LLM provider: {provider}")


def _get_vision_class(provider: ProviderType) -> type[VisionProvider]:
    if provider == ProviderType.GOOGLE:
        from app.ai.providers.google import GoogleVision
        return GoogleVision
    elif provider == ProviderType.OPENAI:
        from app.ai.providers.openai_provider import OpenAIVision
        return OpenAIVision
    raise ValueError(f"Unsupported vision provider: {provider}")


# ---------------------------------------------------------------------------
# Active models, from the values of `ai_connection_keys`
# ---------------------------------------------------------------------------

def _json_object(text: Optional[str], setting: str) -> dict:
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning(f"The setting {setting} is not readable and is ignored")
        return {}
    return data


def _active_spec(values: dict, capability: str, catalog, derive_spec_id, router_spec):
    """The model chosen from OmniRoute's list, or the catalog entry that is active."""
    spec_id = values[f"active_{capability}_model_spec_id"]
    if spec_id not in catalog:
        # Backward-compat: derive from legacy provider+model_id pair.
        provider, model_id = values[f"{capability}_provider"], values[f"{capability}_model_id"]
        spec_id = derive_spec_id(provider, model_id) if provider and model_id else None
    if spec_id is None:
        return None

    setting = f"router_{capability}_model"
    chosen = _json_object(values[setting], setting)
    # A switch made by a release that does not know the setting changes only the active ID
    if chosen and chosen.get("stand_in") == spec_id:
        try:
            return router_spec(chosen)
        except (KeyError, TypeError, ValueError):
            logger.warning(f"The setting {setting} is not complete and is ignored")
    return catalog[spec_id]


def _model_id(chosen: dict) -> str:
    if not isinstance(chosen["model_id"], str) or not chosen["model_id"]:
        raise ValueError("model_id")
    return chosen["model_id"]


def router_llm_spec(chosen: dict) -> "LLMModelSpec":
    from app.ai.llm_catalog import LLMModelSpec

    model_id = _model_id(chosen)
    return LLMModelSpec(
        id=f"openai/{model_id}",
        provider="openai",
        model_id=model_id,
        context_window_tokens=int(chosen["context_window_tokens"]),
        max_output_tokens=int(chosen["max_output_tokens"]),
        supports_tools=True,
        supports_vision=False,
        label=model_id,
        cost_per_1m_input_tokens=None,
        cost_per_1m_output_tokens=None,
        via_router=True,
    )


def router_vision_spec(chosen: dict) -> "VisionModelSpec":
    from app.ai.vision_catalog import VisionModelSpec

    model_id = _model_id(chosen)
    return VisionModelSpec(
        id=f"openai/{model_id}",
        provider="openai",
        model_id=model_id,
        max_image_size_mb=20,
        label=model_id,
        cost_per_1m_input_tokens=None,
        cost_per_image=None,
        via_router=True,
    )


def active_llm_spec(values: dict) -> Optional["LLMModelSpec"]:
    from app.ai.llm_catalog import LLM_CATALOG, derive_spec_id

    return _active_spec(values, "llm", LLM_CATALOG, derive_spec_id, router_llm_spec)


def active_vision_spec(values: dict) -> Optional["VisionModelSpec"]:
    from app.ai.vision_catalog import VISION_CATALOG, derive_spec_id

    return _active_spec(values, "vision", VISION_CATALOG, derive_spec_id, router_vision_spec)


def pending_embedding_connection(values: dict, spec_id: str) -> Optional[dict[str, str]]:
    """The connection stored for the switch to `spec_id`, if there is one."""
    from app.services.config_service import PENDING_EMBEDDING_KEY

    pending = _json_object(values[PENDING_EMBEDDING_KEY], PENDING_EMBEDDING_KEY)
    if pending.get("spec_id") != spec_id:
        return None
    return {"api_key": pending.get("api_key") or "", "base_url": pending.get("base_url") or ""}


def _model_config(spec, api_key: Optional[str], base_url: Optional[str]) -> ProviderConfig:
    return ProviderConfig(
        provider=ProviderType(spec.provider),
        api_key=api_key or "",
        model_id=spec.model_id,
        base_url=base_url or None,
        extra={"spec_id": spec.id},
        spec=spec,
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class ProviderRegistry:
    """
    Resolves provider configs from DB and returns the correct implementation.

    Config keys in DB follow the pattern: {capability}_{field}
      - embedding_provider, embedding_model_id, embedding_api_key, ...
      - llm_provider, llm_model_id, llm_api_key, ...
      - vision_provider, vision_model_id, vision_api_key, ...
    """

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_embedding(
        self,
        task: str = "document",
        spec_id: Optional[str] = None,
    ) -> EmbeddingProvider:
        """
        Get an embedding provider for a specific catalog spec, or the active
        one configured in app_config.

        Args:
            task: Embedding task type (Google uses this for query vs document).
            spec_id: Override — load this specific catalog entry instead of
                     the system's active spec. Used by re-embed jobs that need
                     to embed against a NEW model while the active spec is
                     still pointing at the OLD one (atomic flip on completion).
        """
        config = await self._load_embedding_config(spec_id=spec_id)
        config.extra["task"] = task
        cls = _get_embedding_class(config.provider)
        return cls(config)

    async def get_active_embedding_spec_id(self) -> Optional[str]:
        """Return the spec_id currently active for search, or None if unset."""
        from app.ai.embedding_catalog import EMBEDDING_CATALOG
        from app.services.config_service import (
            ACTIVE_EMBEDDING_MODEL_KEY,
            ConfigService,
        )

        svc = ConfigService(self.db)
        spec_id = await svc.get(ACTIVE_EMBEDDING_MODEL_KEY)
        if spec_id and spec_id in EMBEDDING_CATALOG:
            return spec_id
        return None

    async def get_llm(self) -> LLMProvider:
        """Get the configured LLM provider."""
        config = await self._load_llm_config()
        cls = _get_llm_class(config.provider)
        return cls(config)

    async def _connection_values(self) -> dict[str, Optional[str]]:
        from app.services.config_service import ConfigService, ai_connection_keys

        return await ConfigService(self.db).get_many(ai_connection_keys())

    async def get_active_llm_spec(self) -> Optional["LLMModelSpec"]:
        """Return the spec currently active for LLM, or None if unset."""
        return active_llm_spec(await self._connection_values())

    async def get_active_llm_spec_id(self) -> Optional[str]:
        spec = await self.get_active_llm_spec()
        return spec.id if spec else None

    async def get_vision(self) -> Optional[VisionProvider]:
        """Get the configured vision provider. Returns None if not configured."""
        try:
            config = await self._load_vision_config()
        except ValueError:
            logger.debug("No vision provider configured, image analysis disabled")
            return None
        cls = _get_vision_class(config.provider)
        return cls(config)

    async def get_active_vision_spec(self) -> Optional["VisionModelSpec"]:
        """Return the spec currently active for vision, or None if unset."""
        return active_vision_spec(await self._connection_values())

    async def get_active_vision_spec_id(self) -> Optional[str]:
        spec = await self.get_active_vision_spec()
        return spec.id if spec else None

    async def get_chat_llm(self, model_id: str) -> LLMProvider:
        """A model of the chat's list. Raises ChatModelNotReady, never falls back."""
        from app.ai.chat_models import chat_config

        config = chat_config(await self._connection_values(), model_id)
        return _get_llm_class(config.provider)(config)

    async def get_chat_vision(self, model_id: str) -> VisionProvider:
        from app.ai.chat_models import chat_config

        config = chat_config(await self._connection_values(), model_id, images=True)
        return _get_vision_class(config.provider)(config)

    async def get_in_house_embedding(self, task: str = "search_query") -> Optional[EmbeddingProvider]:
        """The search model for confidential text, or None when the active model is not
        marked as in-house. The mark is compared with the connection that is returned,
        because a re-embedding job can change the active one at any time."""
        from app.ai.chat_models import fits_connection, stored_models

        try:
            provider = await self.get_embedding(task=task)
        except (ValueError, KeyError):
            return None
        entry = stored_models(await self._connection_values()).search
        config = provider.config
        fits = (
            getattr(config.spec, "via_router", False) and entry.get("in_house") is True
            and fits_connection(entry, config.model_id, config.base_url)
        )
        return provider if fits else None

    async def test(self, capability: str) -> "CheckResult":
        """Test "embedding", "llm" or "vision" as it is configured now."""
        from app.ai import connection_check as check

        try:
            if capability == "embedding":
                config = await self._load_embedding_config()
                return await check.check_embedding(config, config.spec.dimension)  # type: ignore[union-attr]
            if capability == "llm":
                return await check.check_llm(await self._load_llm_config())
            return await check.check_vision(await self._load_vision_config())
        except (ValueError, KeyError):  # no model, or one that the catalog does not know
            return check.CheckResult("failed", "No AI model is configured for this purpose.")

    async def test_all(self) -> dict[str, "CheckResult"]:
        """Test all configured providers."""
        return {c: await self.test(c) for c in ("embedding", "llm", "vision")}

    # --- Internal ---

    async def _load_embedding_config(
        self, spec_id: Optional[str] = None
    ) -> ProviderConfig:
        """
        Build a ProviderConfig for an embedding model from the catalog.

        Resolution order:
          1. Explicit spec_id argument (used by migration jobs).
          2. active_embedding_model_spec_id from app_config.

        A model that a re-embedding job is switching to uses the pending connection of
        that job, because the normal keys still belong to the active model.

        API key is loaded from the per-provider key
        (`embedding_api_key__<provider>`); falls back to the legacy single-key
        `embedding_api_key` for in-place upgrades.
        """
        from app.ai.embedding_catalog import get_spec
        from app.services.config_service import (
            ACTIVE_EMBEDDING_MODEL_KEY,
            embedding_api_key_for,
        )

        values = await self._connection_values()
        active_id = values[ACTIVE_EMBEDDING_MODEL_KEY]
        spec_id = spec_id or active_id
        if not spec_id:
            raise ValueError(
                "No active embedding model. Pick one in Settings → Embedding."
            )

        spec = get_spec(spec_id)  # raises UnknownEmbeddingModel if catalog miss
        api_key = (
            values[embedding_api_key_for(spec.provider)]
            or values["embedding_api_key"]  # legacy fallback
            or ""
        )
        base_url = values["embedding_base_url"]
        pending = pending_embedding_connection(values, spec_id)
        if pending and spec_id != active_id:
            api_key, base_url = pending["api_key"], pending["base_url"]

        return ProviderConfig(
            provider=ProviderType(spec.provider),
            api_key=api_key,
            model_id=spec.model_id,
            base_url=base_url or None,
            dimensions=spec.dimension if spec.supports_dimensions else None,
            extra={"spec_id": spec.id},
            spec=spec,
        )

    async def _load_llm_config(self) -> ProviderConfig:
        """
        Build a ProviderConfig for the active LLM.
        Raises ValueError if no LLM is configured at all.
        """
        values = await self._connection_values()
        spec = active_llm_spec(values)
        if not spec:
            raise ValueError("No active LLM. Pick one in Settings → LLM.")
        return _model_config(spec, values["llm_api_key"], values["llm_base_url"])

    async def _load_vision_config(self) -> ProviderConfig:
        """Build a ProviderConfig for the active vision model."""
        values = await self._connection_values()
        spec = active_vision_spec(values)
        if not spec:
            raise ValueError("No active vision model. Pick one in Settings → Vision.")
        return _model_config(spec, values["vision_api_key"], values["vision_base_url"])


# ---------------------------------------------------------------------------
# Catalog-derived listings (for admin UI dropdowns)
# ---------------------------------------------------------------------------

_PROVIDER_LABELS = {
    "google": "Google Gemini",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Ollama",
    "voyage": "Voyage AI",
    "cohere": "Cohere",
}


def supported_providers() -> dict:
    """
    Build the {capability: [{id, name, models}]} dict from the catalogs so
    the admin UI never sees a stale hard-coded model list. Each model entry
    carries enough metadata (label, cost, context window) for the UI to
    render an informed dropdown.
    """
    from app.ai.embedding_catalog import EMBEDDING_CATALOG
    from app.ai.llm_catalog import LLM_CATALOG
    from app.ai.vision_catalog import VISION_CATALOG

    def _group(catalog: dict) -> list[dict]:
        by_provider: dict[str, list[dict]] = {}
        for spec in catalog.values():
            entry: dict = {
                "id": spec.id,
                "model_id": spec.model_id,
                "label": spec.label,
            }
            # Add capability-specific fields when present on the spec.
            for field_name in (
                "context_window_tokens",
                "max_output_tokens",
                "supports_tools",
                "supports_vision",
                "dimension",
                "max_input_tokens",
                "cost_per_1m_input_tokens",
                "cost_per_1m_output_tokens",
                "cost_per_1m_tokens",
                "cost_per_image",
                "notes",
            ):
                if hasattr(spec, field_name):
                    entry[field_name] = getattr(spec, field_name)
            by_provider.setdefault(spec.provider, []).append(entry)
        return [
            {
                "id": pid,
                "name": _PROVIDER_LABELS.get(pid, pid.title()),
                "models": models,
            }
            for pid, models in by_provider.items()
        ]

    return {
        "embedding": _group(EMBEDDING_CATALOG),
        "llm": _group(LLM_CATALOG),
        "vision": _group(VISION_CATALOG),
    }


# Backward-compat alias for any external code that imported SUPPORTED_PROVIDERS
# as a constant. Equivalent to calling supported_providers() once at import,
# but callers that need fresh data should call supported_providers() directly.
SUPPORTED_PROVIDERS = supported_providers()
