"""
Test calls to the AI providers and the error texts made from them. Real provider
classes, whose HTTP requests are answered here. Runs without a DB.
"""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from loguru import logger

from app import database, worker
from app.ai import connection_check as check
from app.ai.providers.base import ProviderConfig, ProviderType
from app.ai.providers.google import GoogleEmbedding, GoogleLLM
from app.ai.providers.openai_provider import OpenAIVision
from app.ai.router_models import ModelListError, fetch_models, parse_model
from app.mcp import logging as mcp_logging

KEY = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
PARTLY_MASKED = "sk-abcde***************6789"
URL = "http://ai.test/v1"


def config(**changes):
    values = dict(provider=ProviderType.OPENAI, api_key=KEY, model_id="m", base_url=URL)
    return ProviderConfig(**{**values, **changes})


@pytest.fixture
def network(monkeypatch):
    """Answers every request of clients created from now on, without changing their options."""
    state = SimpleNamespace(answer=None, requests=[])

    async def handle(request):
        state.requests.append(request)
        result = state.answer(request)
        return await result if asyncio.iscoroutine(result) else result

    monkeypatch.setattr("httpx._client.AsyncHTTPTransport", lambda **_: httpx.MockTransport(handle))
    return state


@pytest.fixture
def log():
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    yield lines
    logger.remove(sink)


def chat(content=None, tool=None):
    message = {"role": "assistant", "content": content}
    if tool:
        message["tool_calls"] = [{
            "id": "1", "type": "function", "function": {"name": tool, "arguments": '{"ready": true}'},
        }]
    return httpx.Response(200, json={
        "id": "1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    })


def vectors(size):
    return httpx.Response(200, json={
        "object": "list", "model": "m", "usage": {"prompt_tokens": 1, "total_tokens": 1},
        "data": [{"object": "embedding", "index": 0, "embedding": [0.1] * size}],
    })


def error(status, message="", **fields):
    return httpx.Response(status, json={"error": {"message": message, **fields}})


async def run(kind, provider_config=None):
    provider_config = provider_config or config()
    if kind == "embedding":
        return await check.check_embedding(provider_config, 1024)
    return await getattr(check, f"check_{kind}")(provider_config)


# --- What counts as working ------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("kind, answer, status", [
    ("llm", chat(tool="report_ready"), "ok"),
    ("llm", chat("I am ready."), "failed"),
    ("vision", chat("The number is 48 17."), "ok"),
    ("vision", chat("I cannot see an image."), "failed"),
    ("vision", chat(""), "failed"),
    ("embedding", vectors(1024), "ok"),
    ("embedding", vectors(768), "failed"),
])
async def test_a_model_must_do_what_arkon_needs(network, kind, answer, status):
    network.answer = lambda _: answer
    assert (await run(kind)).status == status


@pytest.mark.asyncio
async def test_the_image_test_sends_an_image_and_the_tool_test_no_limit(network):
    network.answer = lambda _: chat("4817", tool="report_ready")
    await run("vision")
    await run("llm")
    image, tool = (json.loads(r.content) for r in network.requests)
    assert image["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "max_tokens" not in tool


# --- Failures --------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("answer, message", [
    (error(401), "The AI service does not accept the API key."),
    (error(403), "The API key may not use this connection or model."),
    (error(404), "The AI service does not know this address or model."),
    (error(400, "Unknown  model\n'm'"), "The AI service refused the request (HTTP 400): Unknown model 'm'"),
    (httpx.Response(400, text="<html>no</html>"), "The AI service refused the request (HTTP 400)."),
    (error(502, "Upstream down"), "The AI service has a problem (HTTP 502): Upstream down"),
    (httpx.Response(503), "The AI service has a problem (HTTP 503)."),
])
@pytest.mark.parametrize("kind", ["llm", "vision", "embedding"])
async def test_each_failure_has_its_sentence_and_is_tried_once(network, kind, answer, message):
    network.answer = lambda _: answer
    assert await run(kind) == check.CheckResult("failed", message)
    assert len(network.requests) == 1


@pytest.mark.asyncio
async def test_a_used_up_quota_is_not_a_failure(network):
    reset_at = datetime.now(timezone.utc) + timedelta(hours=2)
    network.answer = lambda _: error(429, "blocked", reset_at=reset_at.isoformat())
    result = await run("llm")
    assert result == check.CheckResult("quota", f"The AI quota is used up until {reset_at:%Y-%m-%dT%H:%MZ}.")
    assert len(network.requests) == 1


@pytest.mark.asyncio
async def test_an_unreachable_service(network):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    network.answer = refuse
    assert (await run("llm")).message == "The AI service cannot be reached. Check the address."


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["llm", "vision", "embedding"])
async def test_redirects_are_not_followed(network, kind):
    network.answer = lambda _: httpx.Response(307, headers={"location": "http://other.test/v1"})
    result = await run(kind)
    assert result.message == "The AI service redirects to another address. Enter the final address."
    assert [r.url.host for r in network.requests] == ["ai.test"]


@pytest.mark.asyncio
async def test_a_hanging_google_call_ends(monkeypatch):
    monkeypatch.setattr(check, "CHECK_TIMEOUT_SECONDS", 0.1)
    models = SimpleNamespace(embed_content=lambda **_: asyncio.sleep(30), generate_content=lambda **_: asyncio.sleep(30))
    monkeypatch.setattr(
        "app.ai.providers.google._new_client", lambda _: SimpleNamespace(aio=SimpleNamespace(models=models))
    )
    google = config(provider=ProviderType.GOOGLE, base_url=None, dimensions=3072)
    started = time.monotonic()
    result = await check.check_embedding(google, 3072)
    assert result == check.CheckResult("failed", "The AI service did not answer in time.")
    for call in (GoogleLLM(google).generate("a"), GoogleEmbedding(google).embed("a")):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(call, 0.1)
    assert time.monotonic() - started < 5


# --- Keys in error texts ---------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 500])
@pytest.mark.parametrize("shown", [KEY, PARTLY_MASKED])
@pytest.mark.parametrize("before", [0, 280, 290, 299])
async def test_no_key_in_answers_and_logs(network, log, monkeypatch, status, shown, before):
    async def no_wait(_):
        pass

    monkeypatch.setattr("app.ai.providers.base.asyncio.sleep", no_wait)
    network.answer = lambda _: error(status, "x" * (before - 1) + " " + shown)
    message = (await run("llm")).message
    assert "sk-" not in message and "6789" not in message
    assert len(message) < 400
    vision = OpenAIVision(config(extra={"max_retries": 0}))
    assert await vision.analyze_image(b"x") == ""
    assert len(log) == 3 and all(f"status={status}" in line for line in log)
    assert "sk-" not in "".join(log)


@pytest.mark.asyncio
async def test_a_key_of_an_unknown_form_is_hidden_too(network):
    network.answer = lambda _: error(400, "Key my+odd/key= is wrong")
    assert "my+odd" not in (await run("llm", config(api_key="my+odd/key="))).message


@pytest.mark.parametrize("text", [
    "2 of 9 parts of the document could not be extracted (TimeoutError: ). Retry processes only the missing parts.",
    "Unable to fetch risk-based content", "",
])
def test_own_messages_are_stored_unchanged(text):
    assert check.safe_error(ValueError(text)) == text


def test_the_key_is_not_printed_with_the_configuration():
    assert KEY not in repr(config())


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [KEY, PARTLY_MASKED])
async def test_documents_store_no_key(network, log, monkeypatch, shown):
    """The error of a document is shown to every reader."""
    network.answer = lambda _: error(401, f"Incorrect API key provided: {shown}")
    source = SimpleNamespace(
        id="1", full_text="x", preserve_verbatim=False, knowledge_type_id=None, status="", error_message=None,
        progress=0, progress_message="", job_id="",
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, *_, **__):
            return source

        async def commit(self):
            pass

    async def pipeline(**_):
        from app.ai.providers.openai_provider import OpenAILLM
        await OpenAILLM(config(extra={"max_retries": 0})).generate("a")

    monkeypatch.setattr(database, "async_session_factory", Session)
    monkeypatch.setattr("app.ai.mrp.pipeline.run_refine_pipeline", pipeline)
    with pytest.raises(RuntimeError) as raised:
        await worker.ingest_refine_task({}, "00000000-0000-0000-0000-000000000001")
    assert source.status == "error"
    assert source.error_message == "The AI service does not accept the API key."
    assert source.progress_message == f"Error: {source.error_message}"
    # arq writes this exception to the log
    assert str(raised.value) == source.error_message and raised.value.__suppress_context__
    assert "sk-" not in "".join(log)


@pytest.mark.asyncio
async def test_mcp_clients_and_their_log_get_no_key(network, monkeypatch):
    rows = []

    async def store(**row):
        rows.append(row)

    monkeypatch.setattr(mcp_logging, "_persist_log", store)
    network.answer = lambda _: httpx.Response(401, json={"error": {"message": f"Incorrect key {KEY}"}})

    @mcp_logging.logged_tool("search_wiki", query_arg="query")
    async def search_wiki(query):
        return await OpenAIVision(config(extra={"max_retries": 0})).describe_image(b"", "image/png", query)

    with pytest.raises(RuntimeError, match="does not accept the API key") as caught:
        await search_wiki("leave")
    await asyncio.sleep(0)
    assert KEY not in str(caught.value) + rows[0]["error_message"]
    assert "does not accept the API key" in rows[0]["error_message"]


def test_hiding_keys_in_a_long_text_is_fast():
    started = time.monotonic()
    check.safe_error(ValueError("a" * 200_000))
    assert time.monotonic() - started < 1


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["http://xn--a/v1", "http://\u00fc..de/v1"])
async def test_an_impossible_host_name_is_explained(address):
    with pytest.raises(ModelListError, match="address is not valid"):
        await fetch_models(address, KEY)


def test_a_strange_entry_does_not_break_the_model_list():
    assert parse_model({"id": "m", "type": ["chat"]}).llm.usable
