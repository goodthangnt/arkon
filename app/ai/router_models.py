"""The models that OmniRoute offers, and what Arkon can use them for."""

from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from app.ai.connection_check import describe_failure

LIST_TIMEOUT_SECONDS = 15
MIN_CONTEXT_TOKENS = 64_000
MAX_WORKING_CONTEXT_TOKENS = 200_000
UNKNOWN_WORKING_CONTEXT_TOKENS = 32_000
UNKNOWN_MAX_OUTPUT_TOKENS = 16_000
_OTHER_TYPES = {"audio", "embedding", "image", "rerank"}


class ModelListError(Exception):
    """The list could not be read. The text can be shown."""


@dataclass(frozen=True)
class Usability:
    usable: bool
    reason: Optional[str] = None  # a refusal, or a warning when usable


@dataclass(frozen=True)
class RouterModel:
    id: str
    context_length: Optional[int]
    max_output_tokens: Optional[int]
    llm: Usability
    vision: Usability
    entry: dict = field(default_factory=dict, repr=False, compare=False)  # as OmniRoute sent it


def _positive_int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def calls_tools(entry: dict) -> Optional[bool]:
    """None when OmniRoute does not say it."""
    capabilities = entry.get("capabilities")
    return capabilities.get("tool_calling") if isinstance(capabilities, dict) else None


def usable_for_text(
    entry: dict, context_length: Optional[int], min_context_tokens: int, needs_tools: bool,
    unknown_context: Usability,
) -> Usability:
    if str(entry.get("type")) in _OTHER_TYPES:
        return Usability(False, "This model does not write texts.")
    if needs_tools and calls_tools(entry) is False:
        return Usability(False, "This model cannot call tools.")
    if context_length and context_length < min_context_tokens:
        return Usability(False, "This model reads too little text at once.")
    if needs_tools and calls_tools(entry) is None:
        return Usability(True, "OmniRoute does not say whether this model can call tools.")
    if context_length is None:
        return unknown_context
    return Usability(True)


def _for_writing(entry: dict, context_length: Optional[int]) -> Usability:
    return usable_for_text(
        entry, context_length, MIN_CONTEXT_TOKENS, True,
        Usability(True, "OmniRoute does not say how much text this model reads. Arkon uses 32,000 tokens."),
    )


def usable_for_images(entry: dict) -> Usability:
    if str(entry.get("type")) in _OTHER_TYPES:
        return Usability(False, "This model does not describe images.")
    modalities = entry.get("input_modalities")
    if not isinstance(modalities, list):
        return Usability(True, "OmniRoute does not say whether this model reads images.")
    if "image" not in modalities:
        return Usability(False, "This model does not read images.")
    return Usability(True)


def working_context(context_length: Optional[int]) -> int:
    """Half of the reported size, because the writer counts four characters per token,
    which is too many for Vietnamese, and because the answer needs room too."""
    if not context_length:
        return UNKNOWN_WORKING_CONTEXT_TOKENS
    return min(context_length // 2, MAX_WORKING_CONTEXT_TOKENS)


def parse_model(entry: dict) -> RouterModel:
    context_length = _positive_int(entry.get("context_length"))
    return RouterModel(
        id=entry["id"],
        context_length=context_length,
        max_output_tokens=_positive_int(entry.get("max_output_tokens")),
        llm=_for_writing(entry, context_length),
        vision=usable_for_images(entry),
        entry=entry,
    )


async def fetch_models(base_url: str, api_key: str) -> list[RouterModel]:
    try:
        # The key must not follow a redirect to another host
        async with httpx.AsyncClient(timeout=LIST_TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = await client.get(
                f"{base_url}/models", headers={"Authorization": f"Bearer {api_key}"}
            )
        response.raise_for_status()  # also raises for redirects
    except (httpx.InvalidURL, UnicodeError):
        raise ModelListError("The address is not valid. It must look like http://router.example/v1.") from None
    except httpx.HTTPError as exc:
        raise ModelListError(describe_failure(exc, api_key)) from None

    try:
        entries = response.json()["data"]
    except (ValueError, KeyError, TypeError):
        entries = None
    if not isinstance(entries, list):
        raise ModelListError(
            "This address does not return a list of models. Check the address, which usually ends with /v1."
        )
    models = {
        entry["id"]: parse_model(entry)
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"]
    }
    return list(models.values())
