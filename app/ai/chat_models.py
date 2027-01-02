"""
The AI models that people can choose in the chat.

An administrator keeps the list and states which models run on the company's own servers.
People rely on that label when they attach confidential files. So it is valid only for the
exact address and model it was given for, and a chat never falls back to another model.
"""

import json
from dataclasses import dataclass
from typing import Optional

from app.ai.providers.base import ProviderConfig, ProviderType

CHAT_MODELS_KEY = "chat_models"
CHAT_URL_KEY = "chat_base_url"
CHAT_API_KEY = "chat_api_key"

MIN_CONTEXT_TOKENS = 16_000
MAX_CONTEXT_TOKENS = 64_000  # never sends more, so a test of this size proves that it works

# Vietnamese needs more tokens than English. Texts are measured with this cautious value
CHARS_PER_TOKEN = 2
ANSWER_TOKENS = 4_000


class ChatModelNotReady(Exception):
    """The model may not be used now. The text can be shown."""


@dataclass(frozen=True)
class ChatModel:
    model_id: str
    name: str
    in_house: bool
    images: bool
    tools: bool
    context_tokens: int
    ready: bool  # tested at the address that is in use now


@dataclass(frozen=True)
class StoredModels:
    models: dict[str, dict]
    default: Optional[str]
    search: dict  # the mark of the search model; the model itself is chosen elsewhere

    def dump(self) -> str:
        default = self.default if self.default in self.models else next(iter(self.models), None)
        return json.dumps({"models": self.models, "default": default, "search": self.search})


def working_context(reported: Optional[int]) -> int:
    return min(reported or MIN_CONTEXT_TOKENS, MAX_CONTEXT_TOKENS)


def max_input_chars(context_tokens: int) -> int:
    """How much text one request may contain in total."""
    return (context_tokens - ANSWER_TOKENS) * CHARS_PER_TOKEN


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def stored_models(values: dict) -> StoredModels:
    """An unreadable setting counts as nothing chosen."""
    try:
        data = _dict(json.loads(values[CHAT_MODELS_KEY] or "{}"))
    except ValueError:
        data = {}
    models = {k: v for k, v in _dict(data.get("models")).items() if isinstance(v, dict)}
    return StoredModels(models, data.get("default"), _dict(data.get("search")))


def fits_connection(entry: dict, model_id: Optional[str], base_url: Optional[str]) -> bool:
    """Whether the entry was made for this model at this address. An empty address would
    mean OpenAI itself, so it never fits."""
    return bool(base_url and model_id) and (entry.get("base_url"), entry.get("model_id")) == (base_url, model_id)


def chat_models(values: dict) -> list[ChatModel]:
    """All models of the list, the default first."""
    stored = stored_models(values)
    shown = [
        ChatModel(
            model_id, str(entry.get("name") or model_id), entry.get("in_house") is True,
            entry.get("images") is True, entry.get("tools") is True,
            entry.get("context_window_tokens") or MIN_CONTEXT_TOKENS,
            fits_connection(entry, model_id, values[CHAT_URL_KEY]),
        )
        for model_id, entry in stored.models.items()
    ]
    return sorted(shown, key=lambda m: (m.model_id != stored.default, m.name.lower()))


def chat_config(values: dict, model_id: str, images: bool = False) -> ProviderConfig:
    """The connection for one call, or ChatModelNotReady."""
    from app.ai.registry import router_llm_spec, router_vision_spec

    entry = stored_models(values).models.get(model_id)
    if not entry:
        raise ChatModelNotReady("This AI model is no longer offered. Choose another one.")
    base_url = values[CHAT_URL_KEY]
    if not fits_connection(entry, model_id, base_url):
        raise ChatModelNotReady("An administrator must test this AI model again in Settings. Choose another one until then.")
    if images and entry.get("images") is not True:
        raise ChatModelNotReady("This AI model does not read images.")
    try:
        spec = router_vision_spec(entry) if images else router_llm_spec(entry)
    except (KeyError, TypeError, ValueError):
        raise ChatModelNotReady("An administrator must test this AI model again in Settings. Choose another one until then.") from None
    return ProviderConfig(
        provider=ProviderType.OPENAI, api_key=values[CHAT_API_KEY] or "", model_id=spec.model_id,
        base_url=base_url, spec=spec,
    )
