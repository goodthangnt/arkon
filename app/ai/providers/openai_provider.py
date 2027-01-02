"""
OpenAI provider — embedding, LLM, and vision.

Supports:
  - Embedding: text-embedding-3-small, text-embedding-3-large, text-embedding-ada-002
  - LLM: gpt-4o, gpt-4o-mini, gpt-3.5-turbo, etc.
  - Vision: gpt-4o (multimodal)

Also works with any OpenAI-compatible API (Azure, Together, Groq, etc.)
by setting a custom base_url.
"""

import asyncio
import base64
import json
from typing import AsyncIterator, Optional, Union

import openai
from loguru import logger

from app.ai import quota
from app.ai.agent_protocol import (
    AssistantTurn,
    ToolCall,
    neutral_to_openai_messages,
)
from app.ai.providers.base import (
    EmbeddingProvider,
    LLMProvider,
    ProviderConfig,
    VisionProvider,
)


class _NoRedirectClient(openai.DefaultAsyncHttpxClient):
    """A redirect would send the text of documents to another host."""

    def __init__(self):
        super().__init__(follow_redirects=False)

    def __del__(self):
        # Like the SDK's own client: providers are created per job and never closed
        try:
            if not self.is_closed:
                asyncio.get_running_loop().create_task(self.aclose())
        except Exception:
            pass


def _new_client(config: ProviderConfig) -> openai.AsyncOpenAI:
    options: dict = {}
    if config.base_url:
        options["http_client"] = _NoRedirectClient()
    if "max_retries" in config.extra:
        options["max_retries"] = config.extra["max_retries"]
    # An empty base_url means OpenAI itself
    return openai.AsyncOpenAI(api_key=config.api_key, base_url=config.base_url or None, **options)


class OpenAIEmbedding(EmbeddingProvider):
    """OpenAI embedding provider."""

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _new_client(self.config)
        return self._client

    async def embed(self, text: str) -> list[float]:
        kwargs: dict = {
            "model": self.config.model_id,
            "input": text,
        }
        # text-embedding-3-* supports custom dimensions
        if self.config.dimensions:
            kwargs["dimensions"] = self.dimensions

        with quota.watch():
            response = await self.client.embeddings.create(**kwargs)
        return response.data[0].embedding

    async def embed_batch(
        self, texts: list[str], concurrency: int = 5
    ) -> list[list[float]]:
        # OpenAI supports batch input natively (up to 2048 items)
        # Split into batches of 100 for safety
        batch_size = 100
        all_embeddings: list[list[float]] = []

        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            kwargs = {
                "model": self.config.model_id,
                "input": batch,
            }
            if self.config.dimensions:
                kwargs["dimensions"] = self.dimensions

            with quota.watch():
                response = await self.client.embeddings.create(**kwargs)
            # Sort by index to maintain order
            sorted_data = sorted(response.data, key=lambda x: x.index)
            all_embeddings.extend([d.embedding for d in sorted_data])

        logger.debug(f"OpenAI: embedded {len(texts)} texts in batches of {batch_size}")
        return all_embeddings


_FINISH_REASONS = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}


def _tool_call(call_id: str, name: str, arguments: Optional[str]) -> ToolCall:
    args: dict = {}
    error = None
    if arguments:
        try:
            args = json.loads(arguments)
        except Exception:
            error = "The arguments are not valid JSON."
        else:
            if not isinstance(args, dict):
                error = "The arguments are not a JSON object."
                args = {}
    return ToolCall(id=call_id, name=name, arguments=args, error=error)


class OpenAILLM(LLMProvider):
    """OpenAI LLM provider."""

    def _temperature(self, value: float) -> float:
        """Some routers hold a finished response open for over a minute when the
        temperature is exactly 0, which runs into the callers' timeouts."""
        return 0.01 if value == 0 and self.config.base_url else value

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _new_client(self.config)
        return self._client

    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: float = 0.7,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        kwargs: dict = {
            "model": self.config.model_id,
            "messages": messages,
            "temperature": self._temperature(temperature),
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        with quota.watch():
            response = await self.client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""

    async def generate_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
    ) -> AssistantTurn:
        openai_messages = []
        if system:
            openai_messages.append({"role": "system", "content": system})
        openai_messages.extend(neutral_to_openai_messages(messages))

        kwargs: dict = {
            "model": self.config.model_id,
            "messages": openai_messages,
            "tools": tools,
            "temperature": self._temperature(temperature),
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        with quota.watch():
            response = await self.client.chat.completions.create(**kwargs)

        choice = response.choices[0]
        message = choice.message
        text = message.content
        tool_calls = [
            _tool_call(tc.id, tc.function.name, tc.function.arguments) for tc in message.tool_calls or []
        ]

        finish_reason = _FINISH_REASONS.get(choice.finish_reason or "stop", "end_turn")

        return AssistantTurn(
            text=text or None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )

    async def stream(
        self,
        messages: list[dict],
        tools: list[dict],
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        may_call: bool = True,
    ) -> AsyncIterator[Union[str, AssistantTurn]]:
        kwargs: dict = {
            "model": self.config.model_id,
            "messages": [
                *([{"role": "system", "content": system}] if system else []),
                *neutral_to_openai_messages(messages),
            ],
            "temperature": 0.2,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            if not may_call:
                kwargs["tool_choice"] = "none"
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

        text: list[str] = []
        calls: dict[int, dict] = {}
        finish_reason = None
        with quota.watch():
            response = await self.client.chat.completions.create(**kwargs)
            async with response:
                async for chunk in response:
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish_reason = choice.finish_reason or finish_reason
                    if choice.delta is None:
                        continue
                    for part in choice.delta.tool_calls or []:
                        # Some servers leave the index out and send each call in one piece
                        index = part.index if part.index is not None else len(calls)
                        call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        call["id"] = part.id or call["id"]
                        if part.function:
                            call["name"] = part.function.name or call["name"]
                            call["arguments"] += part.function.arguments or ""
                    if choice.delta.content:
                        text.append(choice.delta.content)
                    # Some models send their thoughts separately for minutes. The empty
                    # piece tells that they are still working
                    yield choice.delta.content or ""
        yield AssistantTurn(
            text="".join(text) or None,
            tool_calls=[
                _tool_call(c["id"] or f"call_{i}", c["name"], c["arguments"]) for i, c in sorted(calls.items())
            ],
            # Without a reason the service was cut off; a filter stops in the middle as well
            finish_reason="incomplete" if finish_reason in (None, "content_filter")
            else _FINISH_REASONS.get(finish_reason, "end_turn"),
        )


class OpenAIVision(VisionProvider):
    """OpenAI Vision provider (GPT-4o multimodal)."""

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _new_client(self.config)
        return self._client

    async def describe_image(self, image_data: bytes, mime_type: str, prompt: str) -> str:
        b64_image = base64.b64encode(image_data).decode("utf-8")
        data_url = f"data:{mime_type};base64,{b64_image}"

        with quota.watch():
            response = await self.client.chat.completions.create(
                model=self.config.model_id,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": data_url, "detail": self.config.extra.get("image_detail", "low")},
                            },
                        ],
                    }
                ],
                temperature=0.2,
            )
        return response.choices[0].message.content or ""
