"""
The models of the chat: the label "in-house" counts only for the exact address and model it
was given for, and nothing falls back to another model.
"""

import json
import re

import httpx
import pytest

from app.ai import connection_check
from app.ai.chat_models import ChatModelNotReady, max_input_chars
from app.ai.json_answer import parse_json_object
from app.ai.registry import ProviderRegistry
from app.routers import admin_chat_models as api
from app.routers import admin_models, admin_omniroute
from app.routers.admin_chat_models import MarkBody, SaveChatModelBody
from app.routers.admin_models import SwitchBody
from app.routers.admin_omniroute import SaveBody
from app.services.config_service import ConfigService
from tests.test_omniroute_settings import (
    BGE,
    GOOGLE_PAIR,
    GOOGLE_SEARCH,
    KEY,
    LLM,
    NEW_KEY,
    NEW_URL,
    SEARCH,
    TODAY,
    URL,
    USER,
    VISION,
    Db,
    Router,
    entry,
    refused,
)

LOCAL = "local/small"


class ReadingRouter(Router):
    """Answers the long test text. `limit` cuts a request as some servers do silently."""

    def __init__(self):
        super().__init__()
        self.models.append(entry(LOCAL, context_length=20_000, capabilities={"tool_calling": False}))
        self.limit = None
        self.most = None  # characters; a longer request is refused
        self.wrap = "{}"

    def __call__(self, request):
        answer = super().__call__(request)
        if request.url.path.endswith("/models") or answer.status_code != 200:
            return answer
        body = json.loads(request.content)
        content = body.get("messages", [{}])[-1].get("content")
        if not isinstance(content, str) or "Mã đầu văn bản" not in content:
            return answer
        if self.most and len(content) > self.most:
            return httpx.Response(400, json={"error": {"message": "exceeds the available context size"}})
        question = content[-300:]
        seen = content[:self.limit] + question
        codes = re.findall(r"Mã (?:đầu|cuối) văn bản: (\d+)", seen)
        arguments = json.dumps({"first": codes[0], "last": codes[-1]})
        if self.limit:
            arguments = json.dumps({"first": codes[0], "last": "?"})
        message = {"role": "assistant", "content": self.wrap.replace("{}", arguments)}
        if "tools" in body:
            message["tool_calls"] = [
                {"id": "1", "type": "function", "function": {"name": "report_codes", "arguments": message["content"]}}
            ]
        data = answer.json()
        data["choices"][0]["message"] = message
        return httpx.Response(200, json=data)


@pytest.fixture
def router(monkeypatch):
    stub = ReadingRouter()
    monkeypatch.setattr("httpx._client.AsyncHTTPTransport", lambda **_: httpx.MockTransport(stub))
    return stub


def save(db, model_id, in_house=False, name="", default=False):
    return api.save_chat_model(
        SaveChatModelBody(model_id=model_id, in_house=in_house, name=name, default=default), db, USER)


async def not_ready(db, model_id):
    with pytest.raises(ChatModelNotReady) as raised:
        await ProviderRegistry(db).get_chat_llm(model_id)
    return str(raised.value)


async def listed(db):
    return {m.model_id: m for m in (await api.get_chat_models(db, USER)).models}


def stored(db):
    return json.loads(db.values["chat_models"])


@pytest.mark.asyncio
@pytest.mark.parametrize("most, expected", [(130_000, 48_000), (60_000, 16_000), (30_000, 16_000), (None, 64_000)])
async def test_a_model_of_unknown_size_is_tried_step_by_step(router, most, expected):
    router.models.append(entry("local/unknown", context_length=None))
    router.most = most
    db = Db(TODAY)
    assert (await save(db, "local/unknown", in_house=True)).saved
    assert stored(db)["models"]["local/unknown"]["context_window_tokens"] == expected


@pytest.mark.asyncio
async def test_a_chat_uses_exactly_the_chosen_model(router):
    db = Db(TODAY)
    assert (await save(db, "vendor/new", name=" Nhanh ")).saved
    assert (await save(db, LOCAL, in_house=True)).saved
    registry = ProviderRegistry(db)
    used = {m: (await registry.get_chat_llm(m)).config for m in ("vendor/new", LOCAL)}
    assert {m: (c.model_id, c.base_url, c.api_key) for m, c in used.items()} == {
        "vendor/new": ("vendor/new", URL, KEY), LOCAL: (LOCAL, URL, KEY),
    }
    assert used["vendor/new"].spec.context_window_tokens == 64_000
    assert used[LOCAL].spec.context_window_tokens == 20_000
    assert (await registry._load_llm_config()).model_id == LLM  # the wiki is unchanged
    shown = await listed(db)
    assert (shown["vendor/new"].name, shown["vendor/new"].in_house, shown["vendor/new"].tools) == ("Nhanh", False, True)
    assert (shown[LOCAL].name, shown[LOCAL].in_house, shown[LOCAL].tools) == (LOCAL, True, False)
    assert "Chat model local/small: runs in-house: yes" in db.audit[1]


@pytest.mark.asyncio
async def test_a_missing_model_never_becomes_another_one(router):
    db = Db(TODAY)
    await save(db, LLM, in_house=True)
    router.requests.clear()
    assert "no longer offered" in await not_ready(db, LOCAL)
    with pytest.raises(ChatModelNotReady):
        await ProviderRegistry(db).get_chat_vision(LOCAL)
    assert router.requests == []


@pytest.mark.asyncio
async def test_the_first_model_is_preselected_until_another_one_is(router):
    db = Db(TODAY)
    await save(db, "vendor/new")
    await save(db, LOCAL)
    assert stored(db)["default"] == "vendor/new"
    await save(db, LOCAL, default=True)
    assert stored(db)["default"] == LOCAL
    assert [m.model_id for m in (await api.get_chat_models(db, USER)).models] == [LOCAL, "vendor/new"]
    await api.remove_chat_model(LOCAL, db, USER)
    assert stored(db)["default"] == "vendor/new" and LOCAL not in await listed(db)
    status, _ = await refused(api.remove_chat_model(LOCAL, db, USER))
    assert status == 404


@pytest.mark.asyncio
async def test_name_and_mark_change_without_a_new_test(router):
    db = Db(TODAY)
    await save(db, LLM)
    router.requests.clear()
    assert (await save(db, LLM, in_house=True, name="Mới")).saved
    assert router.requests == []
    assert (await listed(db))[LLM].in_house and (await listed(db))[LLM].name == "Mới"


@pytest.mark.asyncio
async def test_only_true_counts_as_in_house(router):
    db = Db(TODAY)
    await save(db, LOCAL, in_house=True)
    data = stored(db)
    data["models"][LOCAL]["in_house"] = "true"
    db.rows["chat_models"].value = json.dumps(data)
    assert not (await listed(db))[LOCAL].in_house


@pytest.mark.asyncio
async def test_reading_images_is_tested(router):
    db = Db(TODAY)
    await save(db, VISION)
    await save(db, "text-only")
    shown = await listed(db)
    assert shown[VISION].images and not shown["text-only"].images
    assert (await ProviderRegistry(db).get_chat_vision(VISION)).config.model_id == VISION
    with pytest.raises(ChatModelNotReady, match="does not read images"):
        await ProviderRegistry(db).get_chat_vision("text-only")


@pytest.mark.asyncio
async def test_a_new_address_stops_every_model_until_it_is_tested_again(router):
    db = Db(TODAY)
    await save(db, "vendor/new")
    await save(db, LOCAL, in_house=True)
    saved = await admin_omniroute.save_omniroute(SaveBody(base_url=NEW_URL, api_key=NEW_KEY), db, USER)
    assert saved.saved and saved.warnings == ["chat_models_need_test"]
    assert "test this AI model again" in await not_ready(db, LOCAL)
    assert not (await listed(db))["vendor/new"].ready

    assert (await save(db, LOCAL, in_house=True)).saved
    config = (await ProviderRegistry(db).get_chat_llm(LOCAL)).config
    assert (config.base_url, config.api_key) == (NEW_URL, NEW_KEY)
    assert "test this AI model again" in await not_ready(db, "vendor/new")


@pytest.mark.asyncio
async def test_a_new_key_keeps_the_models_working(router):
    db = Db(TODAY)
    await save(db, LOCAL, in_house=True)
    saved = await admin_omniroute.save_omniroute(SaveBody(base_url=URL, api_key=NEW_KEY), db, USER)
    assert saved.warnings == []
    assert (await ProviderRegistry(db).get_chat_llm(LOCAL)).config.api_key == NEW_KEY


@pytest.mark.asyncio
async def test_moving_the_wiki_to_a_direct_provider_does_not_change_the_chat(router):
    db = Db({**TODAY, "embedding_base_url": NEW_URL})
    await save(db, LOCAL, in_house=True)
    await admin_models.switch_llm_model(SwitchBody(model_spec_id="openai/gpt-4o", api_key="k"), db, USER)
    config = (await ProviderRegistry(db).get_chat_llm(LOCAL)).config
    assert (config.base_url, config.api_key) == (URL, KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["", "http://other.test/v1"])
async def test_an_empty_or_other_address_is_never_used(router, address):
    """An empty address would mean OpenAI itself."""
    db = Db(TODAY)
    await save(db, LOCAL, in_house=True)
    db.rows["chat_base_url"].value = address
    assert "test this AI model again" in await not_ready(db, LOCAL)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["{broken", "[]", '{"models": []}', '{"models": {"local/small": []}}', '{"search": 1}'])
async def test_a_damaged_setting_counts_as_empty(value):
    db = Db({**TODAY, "chat_base_url": URL, "chat_models": value})
    assert "no longer offered" in await not_ready(db, LOCAL)
    assert await listed(db) == {}


# --- Search model ----------------------------------------------------------

def mark(db, in_house=True):
    return api.mark_search_model(MarkBody(in_house=in_house), db, USER)


@pytest.mark.asyncio
async def test_confidential_text_is_searched_only_with_a_marked_model(router):
    db = Db(TODAY)
    registry = ProviderRegistry(db)
    assert await registry.get_in_house_embedding() is None
    await mark(db)
    assert (await registry.get_in_house_embedding()).config.model_id == SEARCH
    assert (await api.get_chat_models(db, USER)).search.in_house
    await mark(db, False)
    assert await registry.get_in_house_embedding() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"embedding_base_url": NEW_URL},
    {"active_embedding_model_spec_id": GOOGLE_SEARCH, **GOOGLE_PAIR},
    {"active_embedding_model_spec_id": "openai/text-embedding-3-small", "embedding_base_url": ""},
])
async def test_the_search_mark_ends_when_a_job_switches_the_model(router, change):
    """The re-embedding job writes these values itself, outside the settings page."""
    db = Db(TODAY)
    await mark(db)
    config = ConfigService(db)
    for key, value in change.items():
        await config.set(key, value)
    assert await ProviderRegistry(db).get_in_house_embedding() is None
    assert not (await api.get_chat_models(db, USER)).search.in_house


@pytest.mark.asyncio
async def test_a_direct_search_model_cannot_be_marked():
    status, _ = await refused(mark(Db({**TODAY, "active_embedding_model_spec_id": GOOGLE_SEARCH})))
    assert status == 400
    assert BGE != GOOGLE_SEARCH


# --- Choice and test -------------------------------------------------------

@pytest.mark.asyncio
async def test_offered_models_are_judged(router):
    offered = {m.id: m.fitness for m in (await api.list_offered_models(Db(TODAY), USER)).models}
    assert offered["text-only"].usable and not offered[SEARCH].usable
    assert offered[LOCAL].usable and "cannot call tools" in offered[LOCAL].reason


@pytest.mark.asyncio
@pytest.mark.parametrize("model, text", [(SEARCH, "does not fit the chat"), ("gone", "does not offer")])
async def test_unfit_models_are_refused_by_the_server(router, model, text):
    status, detail = await refused(save(Db(TODAY), model))
    assert status == 400 and text in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("model, tokens", [("text-only", 64_000), (LOCAL, 20_000)])
async def test_the_test_has_the_full_size(router, model, tokens):
    await save(Db(TODAY), model)
    texts = [m["content"] for r in router.requests if r.content for m in json.loads(r.content).get("messages", [])]
    sent = max(len(x) for x in texts if isinstance(x, str))
    assert max_input_chars(tokens) - 500 < sent <= max_input_chars(tokens)


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["vendor/new", LOCAL])
async def test_a_model_that_loses_text_is_not_saved(router, model):
    router.limit = 5_000
    db = Db(TODAY)
    before = dict(db.saved)
    answer = await save(db, model)
    assert not answer.saved and "lost a part" in answer.result.message and db.saved == before


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["vendor/new", LOCAL])
async def test_damaged_answers_are_not_saved(router, model):
    router.wrap = "{ {}"
    answer = await save(Db(TODAY), model)
    assert not answer.saved and answer.result.status == "failed"


@pytest.mark.asyncio
async def test_a_used_up_quota_is_not_saved(router):
    router.errors["vendor/new"] = httpx.Response(429)
    db = Db(TODAY)
    answer = await save(db, "vendor/new")
    assert not answer.saved and answer.result.status == "quota" and "chat_models" not in db.values


@pytest.mark.asyncio
async def test_without_omniroute_nothing_can_be_chosen():
    status, detail = await refused(save(Db({}), "vendor/new"))
    assert status == 400 and "OmniRoute first" in detail


@pytest.mark.asyncio
async def test_no_key_is_shown_or_stored_in_plain_text(router):
    db = Db(TODAY)
    await save(db, "vendor/new")
    assert KEY not in (await api.get_chat_models(db, USER)).model_dump_json()
    assert KEY not in json.dumps(db.saved)


@pytest.mark.parametrize("text, expected", [
    ('{"a": 1}', {"a": 1}), ('```json\n{"a": {"b": 2}}\n```', {"a": {"b": 2}}),
    ('<think>{"x": 0}</think>Kết quả: {"a": 1}.', {"a": 1}), ("[1]", None), ("{a}", None), ("", None), ("} {", None),
])
def test_json_answers(text, expected):
    assert parse_json_object(text) == expected


def test_the_codes_are_not_in_the_question():
    """Otherwise a model could pass without reading the text."""
    assert connection_check._CODES["first"] in connection_check._long_text(16_000)[:100]
    assert connection_check._CODES["last"] in connection_check._long_text(16_000)[-50:]
