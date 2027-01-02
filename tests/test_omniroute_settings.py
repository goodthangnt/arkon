"""
The connection to OmniRoute and the models: nothing is saved untested, a key never
reaches another address, and older releases can still read what is stored.

Real services and providers over a small stand-in for the database and for the network.
"""

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app import database, worker
from app.ai import router_models
from app.ai.llm_catalog import LLM_CATALOG
from app.ai.mrp import pipeline
from app.ai.registry import ProviderRegistry
from app.ai.vision_catalog import VISION_CATALOG
from app.database.models import AppConfig, AuditLog, EmbeddingJob
from app.routers import admin_embeddings, admin_models, admin_omniroute, admin_settings
from app.routers.admin_embeddings import EmbeddingSwitchBody
from app.routers.admin_models import SwitchBody
from app.routers.admin_omniroute import ConnectionBody, SaveBody
from app.services import omniroute_service as service
from app.services.config_service import ConfigService

URL, KEY = "http://router.test/v1", "sk-first-key-of-the-router"
NEW_URL, NEW_KEY = "http://second.test/v1", "sk-second-key-of-the-router"
LLM, VISION, SEARCH = "cc/claude-sonnet-5", "cc/claude-haiku-4-5-20251001", "P40/BAAI/bge-m3"
BGE, OPENAI_SEARCH, GOOGLE_SEARCH = f"openai/{SEARCH}", "openai/text-embedding-3-small", "google/gemini-embedding-001"
USER = SimpleNamespace(id=uuid.uuid4(), role="admin")

TODAY = {
    "active_llm_model_spec_id": f"openai/{LLM}", "llm_base_url": URL, "llm_api_key": KEY,
    "active_vision_model_spec_id": f"openai/{VISION}", "vision_base_url": URL, "vision_api_key": KEY,
    "active_embedding_model_spec_id": BGE, "embedding_base_url": URL, "embedding_api_key__openai": KEY,
}


# --- Stand-ins -------------------------------------------------------------

class Db:
    """Holds app_config, embedding jobs and audit entries, with commit and rollback."""

    def __init__(self, settings):
        self.rows, self.jobs, self.audit, self.sources = {}, [], [], []
        self.queries = self.locks = 0
        config = ConfigService(self)
        for key, value in settings.items():
            self.rows[key] = AppConfig(key=key, value=config._encrypt(value) if "api_key" in key else value)
        self.saved = self._snapshot()

    def _snapshot(self):
        return {key: row.value for key, row in self.rows.items()}

    @property
    def values(self):
        """The committed settings, decrypted."""
        config = ConfigService(self)
        secret = ("api_key", "pending")
        return {
            k: config._decrypt(v) if v and any(s in k for s in secret) else v for k, v in self.saved.items()
        }

    async def execute(self, statement):
        sql = str(statement.compile(dialect=postgresql.dialect()))
        params = statement.compile().params
        if "pg_advisory_xact_lock" in sql:
            self.locks += 1
            return None
        if "FROM app_config" in sql:
            self.queries += 1
            wanted = next(iter(params.values()))
            if isinstance(wanted, str):
                return SimpleNamespace(scalar_one_or_none=lambda: self.rows.get(wanted))
            return SimpleNamespace(all=lambda: [(k, self.rows[k].value) for k in wanted if k in self.rows])
        if "FROM embedding_jobs" in sql:
            open_jobs = [j for j in self.jobs if j.status in ("pending", "running")]
            return SimpleNamespace(scalar_one_or_none=lambda: open_jobs[0] if open_jobs else None)
        found = self.sources if "FROM sources" in sql else []
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: found))

    def add(self, row):
        if isinstance(row, AppConfig):
            self.rows[row.key] = row
        elif isinstance(row, AuditLog):
            self.audit.append(row.reason)
        else:
            row.id, row.total_pages, row.done_pages = uuid.uuid4(), 0, 0
            row.created_at = datetime.now(timezone.utc)
            self.jobs.append(row)

    async def get(self, _model, job_id, **_):
        return next((j for j in self.jobs if j.id == job_id), None)

    async def flush(self):
        pass

    async def commit(self):
        self.saved = self._snapshot()

    async def rollback(self):
        self.rows = {k: AppConfig(key=k, value=v) for k, v in self.saved.items()}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.rollback()


def entry(model_id, **fields):
    return {
        "id": model_id, "context_length": 1_000_000, "max_output_tokens": 64_000,
        "input_modalities": ["text", "image"], "capabilities": {"tool_calling": True}, **fields,
    }


class Router:
    """OmniRoute at any address, and OpenAI itself."""

    def __init__(self):
        self.models = [entry(LLM), entry(VISION), entry("vendor/new", context_length=300_000),
                       entry(SEARCH, type="embedding"), entry("text-only", input_modalities=["text"])]
        self.requests = []
        self.errors = {}      # model -> response
        self.dimension = 1024
        self.during_call = lambda: None

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path.endswith("/models"):
            return self.errors.get("models") or httpx.Response(200, json={"data": self.models})
        self.during_call()
        body = json.loads(request.content)
        if body["model"] in self.errors:
            return self.errors[body["model"]]
        if "input" in body:
            size = body.get("dimensions", self.dimension)
            data = [{"object": "embedding", "index": 0, "embedding": [0.1] * size}]
            return httpx.Response(200, json={"object": "list", "model": "m", "data": data,
                                             "usage": {"prompt_tokens": 1, "total_tokens": 1}})
        message = {"role": "assistant", "content": "4817"}
        if "tools" in body:
            message["tool_calls"] = [{"id": "1", "type": "function",
                                      "function": {"name": "report_ready", "arguments": "{}"}}]
        return httpx.Response(200, json={
            "id": "1", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        })

    def used(self):
        """(host, key) of all requests."""
        return {(r.url.host, r.headers["authorization"].removeprefix("Bearer ")) for r in self.requests}


@pytest.fixture
def router(monkeypatch):
    stub = Router()
    monkeypatch.setattr("httpx._client.AsyncHTTPTransport", lambda **_: httpx.MockTransport(stub))
    return stub


@pytest.fixture
def google(monkeypatch):
    keys = []

    async def embed_content(**_):
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * 3072)])

    def client(config):
        keys.append(config.api_key)
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)))

    monkeypatch.setattr("app.ai.providers.google._new_client", client)
    return keys


@pytest.fixture
def queue(monkeypatch):
    jobs = []

    async def enqueue_job(name, *args):
        jobs.append((name, *args))

    async def pool():
        return SimpleNamespace(enqueue_job=enqueue_job)

    monkeypatch.setattr(worker, "get_arq_pool", pool)
    return jobs


def save(db, base_url=URL, **fields):
    return admin_omniroute.save_omniroute(SaveBody(base_url=base_url, **fields), db, USER)


async def refused(call):
    with pytest.raises(HTTPException) as raised:
        await call
    return raised.value.status_code, raised.value.detail


# --- Reading ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_settings_of_today_give_the_same_providers():
    registry = ProviderRegistry(Db(TODAY))
    llm, vision, search = (
        await registry._load_llm_config(), await registry._load_vision_config(), await registry._load_embedding_config()
    )
    assert [(c.provider.value, c.model_id, c.base_url, c.api_key) for c in (llm, vision, search)] == [
        ("openai", LLM, URL, KEY), ("openai", VISION, URL, KEY), ("openai", SEARCH, URL, KEY),
    ]
    assert llm.spec is LLM_CATALOG[f"openai/{LLM}"] and llm.spec.context_window_tokens == 200_000
    assert search.dimensions is None


@pytest.mark.asyncio
async def test_each_loader_makes_one_query():
    """With several, a save in between could combine the old key with the new address."""
    db = Db(TODAY)
    registry = ProviderRegistry(db)
    for load in (registry._load_llm_config, registry._load_vision_config, registry._load_embedding_config):
        db.queries = 0
        await load()
        assert db.queries == 1


CHOSEN = {"stand_in": f"openai/{LLM}", "model_id": "vendor/new",
          "context_window_tokens": 150_000, "max_output_tokens": 64_000}


@pytest.mark.asyncio
@pytest.mark.parametrize("stored, model_id", [
    (json.dumps(CHOSEN), "vendor/new"),
    (json.dumps({**CHOSEN, "stand_in": "openai/gpt-4o"}), LLM),  # the previous release switched
    (json.dumps({**CHOSEN, "context_window_tokens": None}), LLM),
    ("{broken", LLM), ("[]", LLM), ("", LLM),
])
async def test_a_chosen_model_counts_only_with_its_stand_in(stored, model_id):
    spec = await ProviderRegistry(Db({**TODAY, "router_llm_model": stored})).get_active_llm_spec()
    assert spec.model_id == model_id and spec.via_router


@pytest.mark.asyncio
async def test_reading_shows_no_key():
    db = Db({**TODAY, "vision_base_url": NEW_URL})
    shown = await admin_omniroute.get_omniroute(db, USER)
    assert shown.model_dump() == {
        "base_url": URL, "key_configured": True, "same_connection": False,
        "llm": {"model_id": LLM, "label": "Claude Sonnet 5 (router)", "via_router": True,
                "context_window_tokens": 200_000},
        "vision": {"model_id": VISION, "label": "Claude Haiku 4.5 (router)", "via_router": True,
                   "context_window_tokens": None},
        "embedding": {"model_id": SEARCH, "dimension": 1024, "via_router": True},
    }
    settings = await admin_settings.get_settings(db, USER)
    assert settings["llm_api_key"] == "•" * 8
    assert not any("router_" in key or "pending" in key for key in settings)


# --- Suitability -----------------------------------------------------------

@pytest.mark.parametrize("fields, llm, vision", [
    ({}, (True, False), (True, False)),
    ({"type": "embedding"}, (False, True), (False, True)),
    ({"type": "rerank"}, (False, True), (False, True)),
    ({"capabilities": {"tool_calling": False}}, (False, True), (True, False)),
    ({"capabilities": {}}, (True, True), (True, False)),
    ({"capabilities": None}, (True, True), (True, False)),
    ({"context_length": 63_999}, (False, True), (True, False)),
    ({"context_length": 64_000}, (True, False), (True, False)),
    ({"context_length": None}, (True, True), (True, False)),
    ({"input_modalities": ["text"]}, (True, False), (False, True)),
    ({"input_modalities": None}, (True, False), (True, True)),
    ({"capabilities": {"tool_calling": True, "temperature": False}}, (True, False), (True, False)),
])
def test_suitability(fields, llm, vision):
    model = router_models.parse_model(entry("m", **fields))
    assert [(u.usable, u.reason is not None) for u in (model.llm, model.vision)] == [llm, vision]


@pytest.mark.parametrize("reported, used", [
    (1_000_000, 200_000), (200_000, 100_000), (64_000, 32_000), (None, 32_000),
])
def test_working_context(reported, used):
    assert router_models.working_context(reported) == used


@pytest.mark.asyncio
async def test_the_list_keeps_the_context_of_known_models(router):
    listed = await admin_omniroute.list_router_models(ConnectionBody(base_url=URL), Db(TODAY), USER)
    assert {m.id: m.working_context_tokens for m in listed.models if m.id in (LLM, "vendor/new")} == {
        LLM: 200_000, "vendor/new": 150_000,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, message", [
    (httpx.Response(302, headers={"location": "http://other.test/v1/models"}), "redirects"),
    (httpx.Response(200, text="<html>"), "list of models"),
    (httpx.Response(200, json={"models": []}), "list of models"),
    (httpx.Response(401, json={"error": {"message": KEY}}), "does not accept the API key"),
])
async def test_an_unusable_list_is_explained(router, answer, message):
    router.errors["models"] = answer
    status, detail = await refused(
        admin_omniroute.list_router_models(ConnectionBody(base_url=URL), Db(TODAY), USER)
    )
    assert status == 400 and message in detail and KEY not in detail
    assert router.used() == {("router.test", KEY)}


# --- Address and key -------------------------------------------------------

@pytest.mark.parametrize("given, used", [
    (" http://Router.test/v1/ ", "http://router.test/v1"), ("https://router.test", "https://router.test/v1"),
    ("http://router.test:20128/api/v1", "http://router.test:20128/api/v1"),
])
def test_addresses_are_normalised(given, used):
    assert service.normalise_url(given) == used


@pytest.mark.parametrize("address", [
    "", "router.test/v1", "ftp://router.test", "http://", "http://me:x@router.test/v1", "http://router.test/v1?a=1",
    "http://router.test/v1#a", "http://router.test:port/v1", "http://router.test/a b", "http://router.test\\@x",
])
def test_other_addresses_are_refused(address):
    with pytest.raises(HTTPException) as raised:
        service.normalise_url(address)
    assert raised.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [
    lambda db: admin_omniroute.list_router_models(ConnectionBody(base_url=NEW_URL), db, USER),
    lambda db: admin_omniroute.test_omniroute(SaveBody(base_url=NEW_URL), db, USER),
    lambda db: save(db, NEW_URL),
    lambda db: admin_embeddings.switch_embedding_model(
        EmbeddingSwitchBody(model_spec_id=BGE, base_url=NEW_URL), db, USER),
])
async def test_a_changed_address_never_gets_the_saved_key(router, call):
    db = Db({**TODAY, "active_embedding_model_spec_id": GOOGLE_SEARCH})
    status, detail = await refused(call(db))
    assert (status, detail) == (400, "Enter the API key again, because the address changed.")
    assert router.requests == []


@pytest.mark.asyncio
async def test_a_saved_key_is_used_for_its_own_address_only(router):
    db = Db({**TODAY, "vision_base_url": NEW_URL, "vision_api_key": NEW_KEY})
    await admin_omniroute.list_router_models(ConnectionBody(base_url=NEW_URL), db, USER)
    assert router.used() == {("second.test", NEW_KEY)}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["with space", "đ", "a\nb"])
async def test_keys_with_wrong_characters_are_refused(router, key):
    status, _ = await refused(save(Db(TODAY), api_key=key))
    assert status == 400 and router.requests == []


# --- Saving ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_new_connection_is_saved_for_all_uses(router):
    db = Db(TODAY)
    result = await save(db, NEW_URL, api_key=NEW_KEY)
    assert result.saved and result.warnings == []
    assert {c: r.status for c, r in result.results.items()} == {"llm": "ok", "vision": "ok", "embedding": "ok"}
    values = db.values
    assert {values[k] for k in ("llm_base_url", "vision_base_url", "embedding_base_url")} == {NEW_URL}
    assert {values[k] for k in ("llm_api_key", "vision_api_key", "embedding_api_key__openai")} == {NEW_KEY}
    assert router.used() == {("second.test", NEW_KEY)}
    assert db.locks == 1
    assert "address changed: yes, key changed: yes" in db.audit[0] and "sk-" not in db.audit[0]


@pytest.mark.asyncio
async def test_only_changes_are_tested_and_a_new_model_gets_a_stand_in(router):
    db = Db(TODAY)
    result = await save(db, llm_model="vendor/new", vision_model=VISION)
    assert result.saved and list(result.results) == ["llm"]
    assert db.values["active_llm_model_spec_id"] == f"openai/{LLM}"  # known to the previous release
    assert json.loads(db.values["router_llm_model"]) == CHOSEN
    config = await ProviderRegistry(db)._load_llm_config()
    assert (config.model_id, config.spec.context_window_tokens) == ("vendor/new", 150_000)

    await save(db, llm_model=LLM)
    assert db.values["router_llm_model"] == ""
    assert (await ProviderRegistry(db)._load_llm_config()).model_id == LLM


def test_stand_ins_are_known_to_the_previous_release():
    assert service._stand_in(LLM_CATALOG) == f"openai/{LLM}"
    assert service._stand_in(VISION_CATALOG) == f"openai/{VISION}"


@pytest.mark.asyncio
async def test_a_missing_stand_in_is_reported(router):
    router.models = [m for m in router.models if m["id"] != LLM]
    result = await save(Db(TODAY), llm_model="vendor/new")
    assert result.saved and result.warnings == ["rollback_model_missing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model, answer", [
    (LLM, httpx.Response(401)), (VISION, httpx.Response(403)), (SEARCH, httpx.Response(500)),
    (SEARCH, httpx.Response(429)),
])
async def test_one_failure_leaves_every_value_unchanged(router, model, answer):
    db, router.errors[model] = Db(TODAY), answer
    before = dict(db.saved)
    result = await save(db, NEW_URL, api_key=NEW_KEY, accept_quota=True)
    assert not result.saved and not result.needs_confirmation
    assert db.saved == before and db.audit == [] and db.locks == 0
    assert "sk-" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_a_wrong_vector_size_blocks_a_new_address(router):
    db, router.dimension = Db(TODAY), 768
    before = dict(db.saved)
    result = await save(db, NEW_URL, api_key=NEW_KEY)
    assert not result.saved and db.saved == before
    assert result.results["embedding"].message == "The search model returns 768 dimensions instead of 1024."


@pytest.mark.asyncio
async def test_a_used_up_quota_needs_confirmation(router):
    db, router.errors["vendor/new"] = Db(TODAY), httpx.Response(429)
    before = dict(db.saved)
    result = await save(db, llm_model="vendor/new")
    assert not result.saved and result.needs_confirmation and db.saved == before
    assert (await save(db, llm_model="vendor/new", accept_quota=True)).saved
    assert "saved although the quota is used up: yes" in db.audit[0]


@pytest.mark.asyncio
async def test_the_test_button_tests_everything_and_saves_nothing(router):
    db = Db(TODAY)
    before = dict(db.saved)
    result = await admin_omniroute.test_omniroute(SaveBody(base_url=URL), db, USER)
    assert not result.saved and set(result.results) == {"llm", "vision", "embedding"}
    assert db.saved == before


@pytest.mark.asyncio
@pytest.mark.parametrize("fields, text", [
    ({"llm_model": "gone"}, "does not offer the model 'gone'"),
    ({"llm_model": SEARCH}, "cannot write the wiki"),
    ({"vision_model": "text-only"}, "cannot read images"),
])
async def test_unsuitable_models_are_refused_by_the_server(router, fields, text):
    status, detail = await refused(save(Db(TODAY), **fields))
    assert status == 400 and text in detail


@pytest.mark.asyncio
async def test_models_in_use_may_be_missing_from_the_list(router):
    router.models = [entry("vendor/new")]
    db = Db(TODAY)
    result = await admin_omniroute.test_omniroute(SaveBody(base_url=URL), db, USER)
    assert {c: r.status for c, r in result.results.items()} == {"llm": "ok", "vision": "ok", "embedding": "ok"}

    # A new key is tested with them, and the test decides
    router.errors[LLM] = httpx.Response(404)
    before = dict(db.saved)
    assert not (await save(db, api_key=NEW_KEY)).saved and db.saved == before
    del router.errors[LLM]
    assert (await save(db, api_key=NEW_KEY)).saved
    assert db.values["llm_api_key"] == NEW_KEY and db.values["active_llm_model_spec_id"] == f"openai/{LLM}"


@pytest.mark.asyncio
async def test_direct_providers_are_left_alone(router):
    direct = {"active_llm_model_spec_id": "anthropic/claude-sonnet-4-6", "llm_api_key": "anthropic-key",
              "llm_base_url": "", "active_embedding_model_spec_id": OPENAI_SEARCH,
              "embedding_api_key__openai": "openai-key", "embedding_base_url": ""}
    db = Db({**TODAY, **direct})
    assert (await save(db, NEW_URL, api_key=NEW_KEY)).saved
    assert {k: db.values[k] for k in direct} == direct
    assert db.values["vision_base_url"] == NEW_URL


@pytest.mark.asyncio
async def test_a_change_during_the_tests_is_not_overwritten(router):
    db = Db(TODAY)

    def someone_else_saves():
        db.rows["vision_base_url"].value = NEW_URL

    router.during_call = someone_else_saves
    status, _ = await refused(save(db, llm_model="vendor/new"))
    assert status == 409 and "router_llm_model" not in db.values


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "during the tests"])
async def test_no_save_while_search_data_is_rebuilt(router, when):
    db, job = Db(TODAY), EmbeddingJob(id=uuid.uuid4(), model_spec_id=BGE, status="running")
    if when == "before":
        db.jobs.append(job)
    else:
        router.during_call = lambda: db.jobs.append(job)
    status, _ = await refused(save(db, llm_model="vendor/new"))
    assert status == 409 and "router_llm_model" not in db.values


# --- Direct providers ------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("switch, spec_id", [
    (admin_models.switch_llm_model, "anthropic/claude-sonnet-4-6"),
    (admin_models.switch_llm_model, "openai/gpt-4o"),
    (admin_models.switch_vision_model, "google/gemini-3.5-flash"),
    (admin_models.switch_vision_model, "openai/gpt-4o"),
])
async def test_the_router_key_never_goes_to_a_provider(router, switch, spec_id):
    status, detail = await refused(switch(SwitchBody(model_spec_id=spec_id), Db(TODAY), USER))
    assert (status, detail) == (400, "Enter the API key of this provider.")
    assert router.requests == []


@pytest.mark.asyncio
async def test_a_direct_provider_is_tested_and_saved_together(router):
    db = Db({**TODAY, "router_llm_model": json.dumps(CHOSEN)})
    body = SwitchBody(model_spec_id="openai/gpt-4o", api_key="openai-key")
    router.errors["gpt-4o"] = httpx.Response(401)
    before = dict(db.saved)
    assert await refused(admin_models.switch_llm_model(body, db, USER)) == (
        400, "The AI service does not accept the API key.")
    assert db.saved == before

    router.errors.clear()
    await admin_models.switch_llm_model(body, db, USER)
    assert {k: db.values[k] for k in ("llm_api_key", "llm_base_url", "active_llm_model_spec_id", "router_llm_model")} == {
        "llm_api_key": "openai-key", "llm_base_url": "", "active_llm_model_spec_id": "openai/gpt-4o",
        "router_llm_model": "",
    }
    assert router.used() == {("api.openai.com", "openai-key")}
    assert db.values["vision_api_key"] == KEY

    # Another model of the same provider, and a new key for the model in use
    await admin_models.switch_llm_model(SwitchBody(model_spec_id="openai/gpt-4o-mini"), db, USER)
    await admin_models.switch_llm_model(SwitchBody(model_spec_id="openai/gpt-4o-mini", api_key="k2"), db, USER)
    assert db.values["llm_api_key"] == "k2"
    catalog = await admin_models.get_llm_catalog(db, USER)
    assert not catalog.active_via_router
    assert {s.id for s in catalog.specs if s.api_key_configured} == {
        s.id for s in LLM_CATALOG.values() if s.provider == "openai" and not s.via_router}


@pytest.mark.asyncio
async def test_router_models_belong_to_the_other_section(router):
    for switch, spec_id in ((admin_models.switch_llm_model, LLM), (admin_models.switch_vision_model, VISION)):
        status, _ = await refused(switch(SwitchBody(model_spec_id=f"openai/{spec_id}", api_key="k"), Db(TODAY), USER))
        assert status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [
    "active_llm_model_spec_id", "active_vision_model_spec_id", "active_embedding_model_spec_id", "llm_base_url",
    "embedding_base_url", "vision_base_url", "llm_api_key", "vision_api_key", "embedding_api_key",
    "embedding_api_key__openai",
])
async def test_the_general_endpoint_refuses_ai_settings(key):
    db = Db(TODAY)
    before = dict(db.saved)
    body = admin_settings.SettingsUpdate(settings={"session_timeout_minutes": "5", key: "x"})
    status, _ = await refused(admin_settings.update_settings(body, db, USER))
    assert status == 400 and db.saved == before
    body.settings.pop(key)
    assert (await admin_settings.update_settings(body, db, USER))["updated"] == {"session_timeout_minutes": True}


@pytest.mark.asyncio
async def test_a_broken_image_model_is_reported(router):
    """The former test swallowed the error and always passed."""
    router.errors[VISION] = httpx.Response(500)
    assert not (await admin_settings.test_vision(Db(TODAY), USER)).success
    results = await admin_settings.test_all_providers(Db(TODAY), USER)
    assert {c: r.success for c, r in results.items()} == {"embedding": True, "llm": True, "vision": False}
    empty = await admin_settings.test_llm(Db({}), USER)
    assert (empty.success, empty.message) == (False, "No AI model is configured for this purpose.")


# --- Search model ----------------------------------------------------------

ROUTER_PAIR = {"embedding_base_url": URL, "embedding_api_key__openai": KEY}
OPENAI_PAIR = {"embedding_base_url": "", "embedding_api_key__openai": "openai-key"}
GOOGLE_PAIR = {"embedding_api_key__google": "google-key"}
START = {
    BGE: {**TODAY},
    OPENAI_SEARCH: {**TODAY, "active_embedding_model_spec_id": OPENAI_SEARCH, **OPENAI_PAIR},
    GOOGLE_SEARCH: {**TODAY, "active_embedding_model_spec_id": GOOGLE_SEARCH, **OPENAI_PAIR, **GOOGLE_PAIR},
}


@pytest.fixture
def reembed(monkeypatch, queue):
    """Runs the job that the last switch queued."""
    used = []

    async def index_verbatim_source(session, _source, spec_id):
        provider = await ProviderRegistry(session).get_embedding(spec_id=spec_id)
        used.append((provider.config.base_url, provider.config.api_key))
        await provider.embed("x")

    async def cleanup(*_, **__):
        return 0

    monkeypatch.setattr("app.services.verbatim_service.index_verbatim_source", index_verbatim_source)
    monkeypatch.setattr("app.services.embedding_storage.cleanup_stale_embeddings", cleanup)
    monkeypatch.setattr("app.services.embedding_storage.cleanup_stale_source_chunk_embeddings", cleanup)

    # The passages have their own tests with a real database
    monkeypatch.setattr("app.services.passages.count_without_vector", cleanup)
    monkeypatch.setattr("app.services.passages.fill_vectors", cleanup)

    async def run(db):
        db.sources = [SimpleNamespace(id="s1")]
        monkeypatch.setattr(database, "async_session_factory", lambda: db)
        name, job_id = queue[-1]
        assert name == "reembed_all_pages_task"
        await worker.reembed_all_pages_task({}, job_id)

    run.used = used
    return run


def switch(db, spec_id, **fields):
    return admin_embeddings.switch_embedding_model(EmbeddingSwitchBody(model_spec_id=spec_id, **fields), db, USER)


async def search_connection(db, spec_id=None):
    config = await ProviderRegistry(db)._load_embedding_config(spec_id)
    return config.model_id, config.base_url, config.api_key


@pytest.mark.asyncio
@pytest.mark.parametrize("start, target, fields, expected", [
    (BGE, OPENAI_SEARCH, {"api_key": "openai-new"}, (None, "openai-new")),
    (BGE, GOOGLE_SEARCH, {"api_key": "google-new"}, (None, "google-new")),
    (OPENAI_SEARCH, BGE, {}, (URL, KEY)),
    (OPENAI_SEARCH, GOOGLE_SEARCH, {"api_key": "google-new"}, (None, "google-new")),
    (GOOGLE_SEARCH, BGE, {}, (URL, KEY)),
    (GOOGLE_SEARCH, BGE, {"base_url": NEW_URL, "api_key": NEW_KEY}, (NEW_URL, NEW_KEY)),
    (GOOGLE_SEARCH, OPENAI_SEARCH, {"api_key": "openai-new"}, (None, "openai-new")),
])
async def test_search_changes_its_connection_when_the_job_is_finished(
    router, google, queue, reembed, start, target, fields, expected,
):
    db = Db(START[start])
    before = await search_connection(db)
    assert (await switch(db, target, **fields)).job_id
    assert await search_connection(db) == before  # search still works
    base_url, key = (await search_connection(db, target))[1:]
    assert ((base_url if target != GOOGLE_SEARCH else None), key) == expected

    await reembed(db)
    assert db.jobs[-1].status == "completed"
    assert db.values["active_embedding_model_spec_id"] == target
    assert db.values["embedding_pending_connection"] == ""
    base_url, key = (await search_connection(db))[1:]
    assert ((base_url if target != GOOGLE_SEARCH else None), key) == expected
    assert reembed.used[0][1] == expected[1]  # documents kept word for word use it too
    if target == GOOGLE_SEARCH:
        assert db.values["embedding_api_key__openai"] == START[start]["embedding_api_key__openai"]


@pytest.mark.asyncio
async def test_a_cancelled_switch_changes_nothing(router, google, queue, reembed):
    db = Db(START[GOOGLE_SEARCH])
    before = await search_connection(db)
    job_id = (await switch(db, BGE)).job_id
    assert db.values["embedding_pending_connection"]
    await admin_embeddings.cancel_job(job_id, db, USER)
    assert db.values["embedding_pending_connection"] == ""
    await reembed(db)
    assert await search_connection(db) == before
    assert db.values["active_embedding_model_spec_id"] == GOOGLE_SEARCH


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [KEY, "sk-first***outer"])
async def test_a_document_that_cannot_be_indexed_stops_the_switch(router, google, queue, reembed, shown):
    db = Db(START[GOOGLE_SEARCH])
    await switch(db, BGE)
    router.errors[SEARCH] = httpx.Response(400, json={"error": {"message": f"Bad key {shown}"}})
    await reembed(db)
    job = db.jobs[-1]
    assert job.status == "failed" and "sk-" not in job.error_message
    assert job.error_message.startswith("A document kept word for word could not be indexed: ")
    assert db.values["active_embedding_model_spec_id"] == GOOGLE_SEARCH


@pytest.mark.asyncio
async def test_a_failed_test_starts_no_job(router, queue):
    db, router.dimension = Db(START[OPENAI_SEARCH]), 768
    before = dict(db.saved)
    status, _ = await refused(switch(db, BGE))
    assert status == 400 and db.saved == before and not db.jobs and not queue


@pytest.mark.asyncio
async def test_a_save_during_the_test_stops_the_switch(router, queue):
    db = Db(START[OPENAI_SEARCH])
    router.during_call = lambda: setattr(db.rows["llm_api_key"], "value", "other")
    status, _ = await refused(switch(db, BGE))
    assert status == 409 and not db.jobs


@pytest.mark.asyncio
async def test_the_model_in_use(router, queue, reembed):
    db = Db(START[OPENAI_SEARCH])
    result = await switch(db, OPENAI_SEARCH, api_key="openai-new", reembed=False)
    assert result.job_id is None and not queue
    assert db.values["embedding_api_key__openai"] == "openai-new"

    # Building the vectors again is the only way to repair missing ones
    assert (await switch(db, OPENAI_SEARCH)).job_id
    await reembed(db)
    assert db.jobs[-1].status == "completed" and db.values["embedding_api_key__openai"] == "openai-new"


@pytest.mark.asyncio
@pytest.mark.parametrize("start, target, fields", [
    (BGE, OPENAI_SEARCH, {}),                           # would send OmniRoute's key to OpenAI
    (BGE, GOOGLE_SEARCH, {}),
    (BGE, BGE, {"api_key": NEW_KEY}),                   # belongs to the OmniRoute section
    (BGE, OPENAI_SEARCH, {"api_key": "k", "base_url": NEW_URL}),
    (OPENAI_SEARCH, BGE, {"reembed": False}),
    (OPENAI_SEARCH, OPENAI_SEARCH, {"reembed": False}),
    (OPENAI_SEARCH, "openai/unknown", {}),
])
async def test_refused_switches_send_nothing(router, queue, start, target, fields):
    db = Db(START[start])
    status, _ = await refused(switch(db, target, **fields))
    assert status == 400 and router.requests == [] and not db.jobs


@pytest.mark.asyncio
async def test_pages_are_committed_with_the_current_search_connection(monkeypatch):
    """The key can be replaced while a document is being written."""
    events = []

    async def step(*_, **options):
        events.append(options.get("embedding_provider"))
        return []

    async def load(_registry):
        return f"provider {len(events)}", "spec"

    async def nothing(*_):
        return None

    plan = SimpleNamespace(status="approved")

    async def get_plan(*_):
        return plan

    for name in ("run_refine_phase", "run_verify_phase", "run_commit_phase"):
        monkeypatch.setattr(pipeline, name, step)
    monkeypatch.setattr(pipeline, "_get_embedding_spec", load)
    monkeypatch.setattr(pipeline, "_load_plan", get_plan)
    monkeypatch.setattr(pipeline, "_load_chunk_extracts", nothing)
    await pipeline.run_refine_pipeline(
        session=SimpleNamespace(get=nothing, commit=nothing), source=SimpleNamespace(id=1, pipeline_phase=None),
        full_text="", tracker=None, registry=SimpleNamespace(get_llm=nothing),
        kt_slug=None, kt_name=None, kt_desc=None,
    )
    assert events == ["provider 0", "provider 0", "provider 2"]
