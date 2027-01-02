"""
Test calls to the AI providers, and error texts that are safe to show and store.

The text of a provider error may repeat the API key, and error texts of documents are
shown to every reader. So nothing outside this module should show or store `str(exc)`
of a provider error; use `safe_error`.
"""

import asyncio
import io
import re
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Iterator, Literal, Optional

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.ai import quota
from app.ai.providers.base import ProviderConfig

CHECK_TIMEOUT_SECONDS = 60
LONG_TEXT_TIMEOUT_SECONDS = 180  # a local model reads slowly
MAX_DETAIL_CHARS = 300

_PROVIDER_PACKAGES = {"openai", "anthropic", "google"}
_KEY_LIKE = re.compile(
    r"\bsk-[\w*.…-]{4,}"                 # OpenAI, Anthropic and routers, also partly masked
    r"|\bAIza[\w*.…-]{4,}"               # Google
    r"|(?i:\bbearer\s+)[^\s\"',}]+"
    r"|(?<![\w-])[\w-]*\*{3,}[\w*-]*"              # any other partly masked value
)


# ---------------------------------------------------------------------------
# Error texts
# ---------------------------------------------------------------------------

def _causes(exc: Optional[BaseException]) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _request_keys(exc: BaseException) -> set[str]:
    """The keys that were sent with the failed request."""
    keys = set()
    for error in _causes(exc):
        for holder in (error, getattr(error, "response", None)):
            try:
                headers = holder.request.headers  # type: ignore[union-attr]
            except (AttributeError, RuntimeError):  # httpx raises when it is not set
                continue
            for name in ("authorization", "x-api-key", "x-goog-api-key"):
                if value := headers.get(name):
                    keys.add(value.removeprefix("Bearer ").strip())
    return keys


def _hide_keys(text: str, keys: set[str]) -> str:
    for key in sorted(keys, key=len, reverse=True):
        if key:
            text = text.replace(key, "***")
    return _KEY_LIKE.sub("***", text)


def _status_code(exc: BaseException) -> Optional[int]:
    for value in (
        getattr(exc, "status_code", None),
        getattr(getattr(exc, "response", None), "status_code", None),
        getattr(exc, "code", None),  # Google
    ):
        if isinstance(value, int):
            return value
    return None


def _json_message(exc: BaseException) -> str:
    body = getattr(exc, "body", None) or getattr(exc, "details", None)
    if not isinstance(body, (dict, list)):
        try:
            body = exc.response.json()  # type: ignore[attr-defined]
        except Exception:
            return ""
    message: Any = quota._find(body, "message")
    return " ".join(message.split()) if isinstance(message, str) else ""


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or type(exc).__name__ == "APITimeoutError"


def _is_connection_error(exc: BaseException) -> bool:
    return (
        isinstance(exc, (httpx.TransportError, OSError))
        or type(exc).__name__ == "APIConnectionError"
        or type(exc).__module__.split(".")[0] == "aiohttp"
    )


def describe_failure(exc: Exception, *known_keys: str, detail_allowed: bool = True) -> str:
    """One sentence for a failed provider call, without any key. The provider's own message
    can repeat the text that was sent, so confidential calls leave it out."""
    if isinstance(exc, quota.QuotaExhausted):
        return f"The AI quota is used up until {exc.reset_at:%Y-%m-%dT%H:%MZ}."
    if _is_timeout(exc):
        return "The AI service did not answer in time."

    status = _status_code(exc)
    if status is None:
        if _is_connection_error(exc):
            return "The AI service cannot be reached. Check the address."
        return f"The AI service gave an answer that Arkon cannot use ({type(exc).__name__})."
    if status == 401:
        return "The AI service does not accept the API key."
    if status == 403:
        return "The API key may not use this connection or model."
    if status == 404:
        return "The AI service does not know this address or model."
    if status == 429:
        reset_at = quota.find_reset_time(exc)
        if reset_at is None:
            return "The AI quota is used up."
        return f"The AI quota is used up until {reset_at:%Y-%m-%dT%H:%MZ}."
    if 300 <= status < 400:
        return "The AI service redirects to another address. Enter the final address."

    detail = ""
    if detail_allowed:
        detail = _hide_keys(_json_message(exc), {*known_keys, *_request_keys(exc)})[:MAX_DETAIL_CHARS]
    if status >= 500:
        if detail:
            return f"The AI service has a problem (HTTP {status}): {detail}"
        return f"The AI service has a problem (HTTP {status})."
    if detail:
        return f"The AI service refused the request (HTTP {status}): {detail}"
    return f"The AI service refused the request (HTTP {status})."


def is_provider_error(exc: BaseException) -> bool:
    return isinstance(exc, Exception) and type(exc).__module__.split(".")[0] in _PROVIDER_PACKAGES


def describe_stop() -> str:
    """arq cancels a job in the same way at its time limit and when the worker shuts down."""
    return (
        "The job was stopped before it finished, because it reached its time limit or the server "
        "restarted. Press Retry."
    )


def safe_error(exc: BaseException, *known_keys: str) -> str:
    """The text of an exception for the database, the log or an answer.

    Errors of the provider SDKs become one sentence. Arkon's own messages stay as they
    are, except that anything that looks like a key is hidden.
    """
    if isinstance(exc, asyncio.CancelledError):  # has no text of its own
        return describe_stop()
    if is_provider_error(exc):
        return describe_failure(exc, *known_keys)  # type: ignore[arg-type]
    return _hide_keys(str(exc), {*known_keys, *_request_keys(exc)})


# ---------------------------------------------------------------------------
# Test calls
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CheckResult:
    status: Literal["ok", "quota", "failed"]
    message: str  # English, has a translation in the portal

    @property
    def ok(self) -> bool:
        return self.status == "ok"


async def _run(
    call: Awaitable[CheckResult], api_key: str, timeout: Optional[int] = None
) -> CheckResult:
    try:
        return await asyncio.wait_for(call, timeout or CHECK_TIMEOUT_SECONDS)
    except Exception as exc:
        used_up = isinstance(exc, quota.QuotaExhausted) or quota.find_reset_time(exc) is not None
        return CheckResult("quota" if used_up else "failed", describe_failure(exc, api_key))


def _without_retries(config: ProviderConfig) -> ProviderConfig:
    """A repeated call would turn a short quota refusal into a timeout."""
    return replace(config, extra={**config.extra, "max_retries": 0})


_CHECK_TOOL = {
    "type": "function",
    "function": {
        "name": "report_ready",
        "description": "Report that you are ready.",
        "parameters": {
            "type": "object",
            "properties": {"ready": {"type": "boolean"}},
            "required": ["ready"],
        },
    },
}


async def check_llm(config: ProviderConfig) -> CheckResult:
    """The wiki writer works only with models that call tools."""

    async def call() -> CheckResult:
        from app.ai.registry import _get_llm_class

        llm = _get_llm_class(config.provider)(_without_retries(config))
        turn = await llm.generate_with_tools(
            messages=[{"role": "user", "content": "Call the tool report_ready with ready=true."}],
            tools=[_CHECK_TOOL],
        )
        if any(tool_call.name == "report_ready" for tool_call in turn.tool_calls):
            return CheckResult("ok", "The model works.")
        return CheckResult(
            "failed",
            "The model did not call the tool that Arkon needs for writing. Test again or choose another model.",
        )

    return await _run(call(), config.api_key)


_CODES = {"first": "4817", "last": "2953"}
_CODES_TOOL = {
    "type": "function",
    "function": {
        "name": "report_codes",
        "description": "Report the two codes of the text.",
        "parameters": {
            "type": "object",
            "properties": {"first": {"type": "string"}, "last": {"type": "string"}},
            "required": ["first", "last"],
        },
    },
}


def _long_text(context_tokens: int) -> str:
    from app.ai.chat_models import max_input_chars

    filler = "Điều khoản này chỉ dùng để kiểm tra và không có giá trị áp dụng. "
    size = max_input_chars(context_tokens) - 500
    return (
        f"Mã đầu văn bản: {_CODES['first']}.\n{(filler * (size // len(filler) + 1))[:size]}\n"
        f"Mã cuối văn bản: {_CODES['last']}."
    )


async def check_long_text(config: ProviderConfig, context_tokens: int, with_tools: bool) -> CheckResult:
    """A request of the full size that the chat will send. Some servers cut a text that
    is too long without saying so, which the code at its beginning or end reveals."""

    async def call() -> CheckResult:
        from app.ai.json_answer import parse_json_object
        from app.ai.registry import _get_llm_class

        llm = _get_llm_class(config.provider)(_without_retries(config))
        text = _long_text(context_tokens)
        answer: Optional[dict] = None
        if with_tools:
            turn = await llm.generate_with_tools(
                messages=[{"role": "user", "content": f"{text}\n\nCall the tool report_codes with the first "
                           "code and the last code of this text."}],
                tools=[_CODES_TOOL],
            )
            calls = [c for c in turn.tool_calls if c.name == "report_codes"]
            if not calls or calls[0].error:
                return CheckResult(
                    "failed",
                    "The model did not call the tool that Arkon needs for this function. Test again or choose another model.",
                )
            answer = calls[0].arguments
        else:
            answer = parse_json_object(await llm.generate(
                f"{text}\n\nAnswer only with this JSON object, filled with the two codes of this text: "
                '{"first": "...", "last": "..."}',
                temperature=0,
            ))
            if answer is None:
                return CheckResult(
                    "failed", "The model did not answer in the fixed form that Arkon needs. Test again or choose another model."
                )
        if all(str(answer.get(name)) == code for name, code in _CODES.items()):
            return CheckResult("ok", "The model works, also with a long text.")
        return CheckResult("failed", "The model lost a part of a long text. Choose a model that reads more text at once.")

    return await _run(call(), config.api_key, LONG_TEXT_TIMEOUT_SECONDS)


_IMAGE_NUMBER = "4817"


def _test_image() -> bytes:
    image = Image.new("RGB", (480, 200), "white")
    ImageDraw.Draw(image).text((60, 30), _IMAGE_NUMBER, fill="black", font=ImageFont.load_default(size=130))
    data = io.BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


async def check_vision(config: ProviderConfig) -> CheckResult:
    """Some models drop images silently, so the answer must show what is in the image."""

    async def call() -> CheckResult:
        from app.ai.registry import _get_vision_class

        vision = _get_vision_class(config.provider)(_without_retries(config))
        answer = await vision.describe_image(
            _test_image(), "image/png", "Which number is in this image? Answer with the digits only."
        )
        if _IMAGE_NUMBER in re.sub(r"\D", "", answer):
            return CheckResult("ok", "The model reads images.")
        return CheckResult("failed", "The model did not read the test image. Choose a model that reads images.")

    return await _run(call(), config.api_key)


async def check_embedding(config: ProviderConfig, dimension: int) -> CheckResult:
    async def call() -> CheckResult:
        from app.ai.registry import _get_embedding_class

        embedding = _get_embedding_class(config.provider)(_without_retries(config))
        size = len(await embedding.embed("test connection"))
        if size == dimension:
            return CheckResult("ok", f"The search model works with {size} dimensions.")
        return CheckResult("failed", f"The search model returns {size} dimensions instead of {dimension}.")

    return await _run(call(), config.api_key)
