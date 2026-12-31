"""
Google Gemini provider — embedding, LLM, and vision.

Supports:
  - Embedding: gemini-embedding-2 (with task-prefix formatting)
  - LLM: gemini-2.5-flash, gemini-2.0-flash, etc.
  - Vision: gemini-2.0-flash (multimodal)
"""

import asyncio
import uuid
from typing import Optional

from loguru import logger

from app.ai import quota
from app.ai.agent_protocol import (
    AssistantTurn,
    ToolCall,
    neutral_to_gemini_contents,
    openai_tools_to_gemini,
)
from app.ai.providers.base import (
    EmbeddingProvider,
    LLMProvider,
    ProviderConfig,
    VisionProvider,
)


def _new_client(config: ProviderConfig):
    from google import genai

    return genai.Client(api_key=config.api_key)


class GoogleEmbedding(EmbeddingProvider):
    """Google Gemini embedding provider."""

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _new_client(self.config)
        return self._client

    async def embed(self, text: str) -> list[float]:
        from google.genai import types

        formatted = self._format_for_task(text)
        with quota.watch():
            result = await self.client.aio.models.embed_content(
                model=self.config.model_id,
                contents=formatted,
                config=types.EmbedContentConfig(
                    output_dimensionality=self.dimensions,
                ),
            )
        return list(result.embeddings[0].values)  # type: ignore[index,union-attr]

    async def embed_batch(
        self, texts: list[str], concurrency: int = 5
    ) -> list[list[float]]:
        semaphore = asyncio.Semaphore(concurrency)

        async def _embed_one(text: str) -> list[float]:
            async with semaphore:
                return await self.embed(text)

        tasks = [_embed_one(t) for t in texts]
        results = await asyncio.gather(*tasks)
        logger.debug(f"Google: embedded {len(texts)} texts (concurrency={concurrency})")
        return list(results)

    def _format_for_task(self, text: str) -> str:
        """
        Format text with task prefix for gemini-embedding-2.
        Default to document-style for ingestion.
        """
        task = self.config.extra.get("task", "document")
        if task == "search_query":
            return f"task: search result | query: {text}"
        elif task == "question_answering":
            return f"task: question answering | query: {text}"
        elif task == "document":
            return f"title: none | text: {text}"
        elif task == "classification":
            return f"task: classification | query: {text}"
        elif task == "clustering":
            return f"task: clustering | query: {text}"
        elif task == "similarity":
            return f"task: sentence similarity | query: {text}"
        return text

    def with_task(self, task: str) -> "GoogleEmbedding":
        """Return a copy with a different task type for query vs document."""
        new_config = ProviderConfig(
            provider=self.config.provider,
            api_key=self.config.api_key,
            model_id=self.config.model_id,
            base_url=self.config.base_url,
            dimensions=self.config.dimensions,
            extra={**self.config.extra, "task": task},
        )
        provider = GoogleEmbedding(new_config)
        provider._client = self._client  # Share the client
        return provider


class GoogleLLM(LLMProvider):
    """Google Gemini LLM provider."""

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
        from google.genai import types

        with quota.watch():
            response = await self.client.aio.models.generate_content(
                model=self.config.model_id,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    max_output_tokens=max_tokens,
                    temperature=temperature,
                ),
            )
        return response.text or ""

    async def generate_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
    ) -> AssistantTurn:
        from google.genai import types as gtypes

        contents = neutral_to_gemini_contents(messages)
        gemini_tools = openai_tools_to_gemini(tools)

        config = gtypes.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_tokens,
            temperature=temperature,
            tools=gemini_tools,  # type: ignore[arg-type]
            tool_config=gtypes.ToolConfig(
                function_calling_config=gtypes.FunctionCallingConfig(mode="AUTO")  # type: ignore[arg-type]
            ),
        )

        with quota.watch():
            response = await self.client.aio.models.generate_content(
                model=self.config.model_id,
                contents=contents,
                config=config,
            )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        if response.candidates:
            for part in (response.candidates[0].content.parts or []):  # type: ignore[union-attr]
                if hasattr(part, "text") and part.text:
                    text_parts.append(part.text)
                elif hasattr(part, "function_call") and part.function_call:
                    fc = part.function_call
                    args = dict(fc.args) if fc.args else {}
                    # Gemini doesn't assign IDs — generate a stable one
                    tc_id = f"fc_{fc.name}_{uuid.uuid4().hex[:8]}"
                    tool_calls.append(ToolCall(id=tc_id, name=fc.name or "", arguments=args))

        finish_reason = "tool_use" if tool_calls else "end_turn"
        if response.candidates:
            fr = str(response.candidates[0].finish_reason or "")
            if "MAX_TOKENS" in fr:
                finish_reason = "max_tokens"

        # Store raw Gemini Content so neutral_to_gemini_contents can replay it
        # with thought_signature intact (required by gemini-2.5 thinking models).
        raw_content = response.candidates[0].content if response.candidates else None

        return AssistantTurn(
            text="\n".join(text_parts) or None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            raw_provider_content=raw_content,
        )


class GoogleVision(VisionProvider):
    """Google Gemini Vision provider."""

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _new_client(self.config)
        return self._client

    async def describe_image(self, image_data: bytes, mime_type: str, prompt: str) -> str:
        from google.genai import types

        with quota.watch():
            response = await self.client.aio.models.generate_content(
                model=self.config.model_id,
                contents=[
                    types.Part.from_bytes(data=image_data, mime_type=mime_type),
                    prompt,
                ],
                config=types.GenerateContentConfig(
                    temperature=0.2,
                ),
            )
        return response.text.strip() if response.text else ""
