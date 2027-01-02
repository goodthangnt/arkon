"""
The chat: a model that asks for everything gets only what the person may see, an answer
disappears with the right for one of its sources, and files of a conversation reach only
the model that the person chose.
"""

import asyncio
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from loguru import logger
from sqlalchemy import delete, func, select, update

from app import worker
from app.ai.agent_protocol import AssistantTurn, ToolCall
from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import (
    AccessGrant,
    AuditLog,
    ChatConversation,
    ChatMessage,
    Employee,
    SearchPassage,
    Skill,
    Source,
    SourceDepartment,
)
from app.routers import chat as chat_router
from app.services import skill_content
from app.services.chat import answer as answers
from app.services.chat import files, store
from app.services.config_service import ConfigService
from app.services.storage_service import chat_storage
from tests.access.test_knowledge_query import prepare
from tests.access.test_no_leaks import assert_clean
from tests.access.world import EVERYTHING, PEOPLE, SEES, VECTOR, marker

pytestmark = pytest.mark.asyncio(loop_scope="session")

URL = "http://router.example/v1"
SECRET = "zqsecretfilezq"
MODELS = {
    "local": {"in_house": True, "images": True, "tools": True, "name": "Small"},
    "public": {"in_house": False, "images": False, "tools": True, "name": "Large"},
    "plain": {"in_house": True, "images": False, "tools": False, "name": "Plain"},
}


def call(name, **arguments):
    return ToolCall(uuid.uuid4().hex, name, arguments)


class Model:
    """Plays a list of turns: tool calls, or a text. A function gets the messages."""

    def __init__(self):
        self.turns, self.requests, self.asked_for, self.systems = [], [], [], []

    async def stream(self, messages, tools, system=None, max_tokens=None, may_call=True):
        self.requests.append(json.dumps(messages, default=lambda c: c.arguments, ensure_ascii=False))
        self.systems.append(system or "")
        turn = self.turns.pop(0) if self.turns else "Done."
        if callable(turn):
            turn = turn(messages)
        if isinstance(turn, Exception):
            raise turn
        if asyncio.iscoroutine(turn):
            turn = await turn
        if isinstance(turn, list):
            assert may_call
            yield AssistantTurn(None, turn, "tool_use")
            return
        for i in range(0, len(turn), 3):
            yield turn[i:i + 3]
        yield AssistantTurn(turn)


@pytest.fixture
def stored(monkeypatch):
    objects = {}

    def remove(prefix):
        for name in [n for n in objects if n.startswith(prefix)]:
            del objects[name]

    monkeypatch.setattr(chat_storage, "upload_file", lambda name, data, *_: objects.__setitem__(name, data))
    monkeypatch.setattr(chat_storage, "download_file", lambda name, *_: objects[name])
    monkeypatch.setattr(chat_storage, "delete_prefix", remove)
    monkeypatch.setattr(chat_storage, "delete_object", lambda name: objects.pop(name))
    monkeypatch.setattr(chat_storage, "list_objects", lambda prefix: [
        SimpleNamespace(object_name=n, last_modified=datetime.now(timezone.utc) - timedelta(days=2)) for n in objects])
    return objects


@pytest.fixture
def model(monkeypatch, stored):
    model = Model()

    async def get_chat_llm(_self, model_id):
        model.asked_for.append(model_id)
        return model

    async def get_in_house_embedding(*_):
        return None

    monkeypatch.setattr(ProviderRegistry, "get_chat_llm", get_chat_llm)
    monkeypatch.setattr(ProviderRegistry, "get_in_house_embedding", get_in_house_embedding)
    monkeypatch.setattr(chat_router, "get_arq_pool", worker.get_arq_pool)
    return model


async def offer(search_in_house=False, context=64_000):
    entries = {k: {**v, "model_id": k, "base_url": URL, "context_window_tokens": context, "max_output_tokens": 8_000}
               for k, v in MODELS.items()}
    async with async_session_factory() as db:
        config = ConfigService(db)
        await config.set("chat_models", json.dumps({
            "models": entries, "default": "local", "search": {"in_house": search_in_house}}))
        await config.set("chat_base_url", URL)
        await db.commit()
    await prepare()


@pytest.fixture
def chat_world(world, model, monkeypatch):
    monkeypatch.setattr(chat_router, "get_arq_pool", worker.get_arq_pool)
    return world


async def open_conversation(world, person):
    answer = await world.api(person, "POST", "/chat/conversations")
    assert answer.status_code == 201
    return answer.json()["id"]


def events(answer):
    found = []
    for block in answer.text.strip().split("\n\n"):
        if block.startswith("event: "):
            kind, data = block.split("\n", 1)
            found.append((kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return found


async def ask(world, person, conversation, text="What applies?", model_id="local", file_ids=(), status=200, **more):
    answer = await world.api(person, "POST", f"/chat/conversations/{conversation}/messages", json={
        "text": text, "model_id": model_id, "in_house": MODELS[model_id]["in_house"], "file_ids": list(file_ids), **more})
    assert answer.status_code == status, answer.text
    return events(answer) if status == 200 else answer.json()["detail"]


async def read(world, person, conversation):
    answer = await world.api(person, "GET", f"/chat/conversations/{conversation}")
    assert answer.status_code == 200
    return answer.json()


async def attach(world, person, conversation, name="contract.docx", data=None):
    if data is None:
        data = docx(f"The notice period is 30 days. {SECRET}")
    answer = await world.api(person, "POST", f"/chat/conversations/{conversation}/files", files={"file": (name, data)})
    assert answer.status_code == 201, answer.text
    await files.read_file(uuid.UUID(answer.json()["id"]))
    return answer.json()["id"]


def docx(*paragraphs):
    from docx import Document

    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# Rights
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("person", PEOPLE)
async def test_a_model_that_asks_for_everything_gets_only_what_the_person_may_see(chat_world, model, person):
    world = chat_world
    await offer(context=1_000_000)  # room for everything that it asks for
    words = [marker(kind, key) for kind in ("document", "page", "skill") for key in EVERYTHING[kind]]
    searches = [call("search", query=w) for w in [*words, "Common words of", "Text of Page"]]
    model.turns = [
        *(searches[i:i + 6] for i in range(0, len(searches), 6)),
        [call("list_skills"), *(call("read", source=f"S{n}") for n in range(1, 6))],
        *([call("read_skill", slug=marker("skill", k).lower())] for k in sorted(EVERYTHING["skill"])[:2]),
        [call("read_skill", slug=marker("skill", k).lower()) for k in sorted(EVERYTHING["skill"])[2:]],
        lambda _: "Everything " + " ".join(f"[S{n}]" for n in range(1, 200)),
    ]
    conversation = await open_conversation(world, person)
    answer = await world.api(person, "POST", f"/chat/conversations/{conversation}/messages", json={
        "text": "All?", "model_id": "local", "in_house": True})
    asked = "|".join(w.lower() for w in words)
    message = events(answer)[-1][1]["message"]
    assert message["state"] == "done" and model.turns == []

    # What the tools returned, without the words that the model asked for itself
    results = [r["content"] for m in json.loads(model.requests[-1]) for r in m.get("tool_results", [])]
    for kind in ("document", "page"):
        for key in EVERYTHING[kind] - SEES[person][kind]:
            assert marker(kind, key) not in "".join(results), (person, kind, key)
    for key in EVERYTHING["skill"] - SEES[person]["skill"]:
        assert marker("skill", key) not in "".join(results), (person, key)
    for key in SEES[person]["document"] & {"as", "bs", "abs"}:
        assert marker("document", key) in "".join(results)
    page = await read(world, person, conversation)
    assert_clean(world, person, "chat", answer.text + json.dumps(page), asked)
    for source in message["sources"]:
        shown = await world.api(person, "GET", f"/chat/messages/{message['id']}/sources/{source['n']}")
        assert shown.status_code == 200 and any(p["cited"] for p in shown.json()["passages"])
        assert_clean(world, person, "source", shown.text)


async def test_an_answer_goes_with_the_right_for_a_source_that_it_does_not_cite(chat_world, model):
    world = chat_world
    await offer()
    word = marker("document", "as")
    conversation = await open_conversation(world, "viewer")
    model.turns = [[call("search", query=word)], f"It says {word}."]  # no mark
    done = (await ask(world, "viewer", conversation))[-1][1]["message"]
    assert word in done["text"] and done["sources"] == []
    await ask(world, "viewer", conversation, "And then?")  # built on the first answer
    assert word in model.requests[-1]

    async with async_session_factory() as db:
        await db.execute(delete(AccessGrant).where(AccessGrant.employee_id == world.id["person"]["viewer"]))
        await db.commit()
    page = await read(world, "viewer", conversation)
    assert [m["hidden"] for m in page["messages"]] == [False, True, False, True]
    assert word not in json.dumps(page)
    await ask(world, "viewer", conversation, "Repeat it")
    assert word not in model.requests[-1]


async def test_an_answer_goes_with_the_right_for_a_page_that_it_knows_only_from_a_link(chat_world, model):
    world = chat_world
    await offer()
    own, linked = marker("page", "as"), marker("page", "at")
    conversation = await open_conversation(world, "lead")
    for tool in (call("search", query=own), call("read", source="S1")):
        model.turns = [*([[call("search", query=own)]] if tool.name == "read" else []), [tool], f"See {linked}"]
        await ask(world, "lead", conversation)
    assert linked in model.requests[-1]
    async with async_session_factory() as db:
        used = (await db.scalars(select(ChatMessage.used).where(ChatMessage.role == "assistant"))).all()
        assert all(f"page:{world.id['page']['at']}" in u for u in used)
        await db.execute(delete(AccessGrant).where(
            AccessGrant.employee_id == world.id["person"]["lead"], AccessGrant.knowledge_type_id == world.id["type"]["t"]))
        await db.commit()
    page = await read(world, "lead", conversation)
    assert [m["hidden"] for m in page["messages"]] == [False, True, False, True] and linked not in json.dumps(page)


async def test_a_right_that_ends_during_an_answer_ends_the_reading(chat_world, model):
    world = chat_world
    await offer()

    async def lose():
        async with async_session_factory() as db:
            await db.execute(delete(SourceDepartment).where(SourceDepartment.source_id == world.id["document"]["as"]))
            await db.commit()
        return [call("read", source="S1")]

    model.turns = [[call("search", query=marker("document", "as"))], lambda _: lose()]
    conversation = await open_conversation(world, "viewer")
    await ask(world, "viewer", conversation)
    assert "not available any more" in model.requests[-1]


@pytest.mark.parametrize("other", ["admin", "manager"])
async def test_nobody_else_reaches_a_conversation(chat_world, model, other):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation)
    answer = (await ask(world, "lead", conversation, file_ids=[file_id]))[-1][1]["message"]["id"]
    for method, path, body in [
        ("GET", f"/chat/conversations/{conversation}", None), ("DELETE", f"/chat/conversations/{conversation}", None),
        ("GET", f"/chat/files/{file_id}", None), ("DELETE", f"/chat/files/{file_id}", None),
        ("POST", f"/chat/messages/{answer}/stop", None), ("PUT", f"/chat/messages/{answer}/rating", {"rating": 1}),
        ("GET", f"/chat/messages/{answer}/sources/1", None),
        ("POST", f"/chat/conversations/{conversation}/messages",
         {"text": "x", "model_id": "local", "in_house": True}),
    ]:
        assert (await world.api(other, method, path, json=body)).status_code == 404, path
    upload = await world.api(other, "POST", f"/chat/conversations/{conversation}/files", files={"file": ("a.pdf", b"x")})
    assert upload.status_code == 404
    assert conversation not in (await world.api(other, "GET", "/chat/conversations")).text
    assert len((await read(world, "lead", conversation))["messages"]) == 2


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("search_in_house", [True, False])
async def test_a_file_reaches_only_the_chosen_model(chat_world, model, monkeypatch, search_in_house):
    world = chat_world
    await offer(search_in_house)
    searched = []

    async def embed(text):
        searched.append(text)
        return VECTOR

    async def get_embedding(*_, **__):
        return SimpleNamespace(embed=embed, config=SimpleNamespace(extra={"spec_id": "x"}))

    async def in_house(*_):
        return await get_embedding() if search_in_house else None

    monkeypatch.setattr(ProviderRegistry, "get_embedding", get_embedding)
    monkeypatch.setattr(ProviderRegistry, "get_in_house_embedding", in_house)
    lines = []
    sink = logger.add(lines.append, level=0)
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation)
    model.turns = [[call("search", query=f"Notice {SECRET}")], "30 days [S1]"]
    await ask(world, "lead", conversation, "Does it fit?", file_ids=[file_id])
    assert SECRET in model.requests[0] and set(model.asked_for) == {"local"}
    assert searched == ([f"Notice {SECRET}"] if search_in_house else [])

    class Refused(Exception):
        status_code = 400
        body = {"message": f"bad text {SECRET}"}

    Refused.__module__ = "openai"
    model.turns = [Refused(SECRET)]
    failed = (await ask(world, "lead", conversation, "Again?"))[-1][1]["message"]
    logger.remove(sink)
    assert failed["state"] == "failed" and SECRET not in failed["error"]
    assert set(model.asked_for) == {"local"}
    assert SECRET not in "".join(lines)
    async with async_session_factory() as db:
        kept = [*await db.scalars(select(AuditLog.reason)), *await db.scalars(select(SearchPassage.text)),
                *await db.scalars(select(Source.title))]
    assert SECRET not in " ".join(filter(None, kept)) and "contract.docx" not in " ".join(filter(None, kept))


async def test_files_for_a_public_model_are_noted_once(chat_world, model):
    world = chat_world
    await offer()

    async def noted():
        async with async_session_factory() as db:
            return await db.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.resource_type == "chat_conversation"))

    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation)
    await ask(world, "lead", conversation, file_ids=[file_id])
    assert await noted() == 0
    await ask(world, "lead", conversation, model_id="public", public_ok=True)
    await ask(world, "lead", conversation, model_id="public")
    assert await noted() == 1


async def test_a_label_that_changed_since_the_page_was_opened_stops_the_question(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    answer = await world.api("lead", "POST", f"/chat/conversations/{conversation}/messages", json={
        "text": "x", "model_id": "public", "in_house": True})
    assert answer.status_code == 409 and model.requests == []


async def test_a_question_waits_for_its_files(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    answer = await world.api(
        "lead", "POST", f"/chat/conversations/{conversation}/files", files={"file": ("a.pdf", b"not a pdf")})
    file_id = answer.json()["id"]
    assert ("read_chat_file_task", file_id) in world.jobs
    assert "still being read" in await ask(world, "lead", conversation, file_ids=[file_id], status=409)
    assert "have changed" in await ask(world, "lead", conversation, status=409)
    await files.read_file(uuid.UUID(file_id))
    assert (await read(world, "lead", conversation))["files"][0]["state"] == "failed"
    assert "Remove it" in await ask(world, "lead", conversation, file_ids=[file_id], status=409)
    assert (await world.api("lead", "DELETE", f"/chat/files/{file_id}")).status_code == 204
    await ask(world, "lead", conversation)


async def test_wrong_files_are_refused(chat_world, model, stored):
    world = chat_world
    conversation = await open_conversation(world, "lead")
    for name, data, status in [
        ("a.exe", b"x", 400), ("a.pdf", b"", 400), ("a.pdf", b"x" * (files.MAX_FILE_BYTES + 1), 413)]:
        answer = await world.api("lead", "POST", f"/chat/conversations/{conversation}/files", files={"file": (name, data)})
        assert answer.status_code == status
    assert stored == {}


async def test_deleting_removes_the_stored_files(chat_world, model, stored):
    world = chat_world
    await offer()
    first, second = await open_conversation(world, "lead"), await open_conversation(world, "lead")
    for conversation in (first, second):
        file_id = await attach(world, "lead", conversation)
        await ask(world, "lead", conversation, file_ids=[file_id])
    assert (await world.api("lead", "DELETE", f"/chat/files/{file_id}")).status_code == 409
    assert (await world.api("lead", "DELETE", f"/chat/conversations/{first}")).status_code == 204
    assert stored and all(name.startswith(second) for name in stored)
    assert (await world.api("admin", "DELETE", f"/employees/{world.id['person']['lead']}")).status_code == 200
    assert stored == {}


async def test_the_nightly_job_removes_what_nobody_needs(chat_world, model, stored):
    world = chat_world
    await offer()
    kept, empty = await open_conversation(world, "lead"), await open_conversation(world, "lead")
    file_id = await attach(world, "lead", kept)
    await ask(world, "lead", kept, file_ids=[file_id])
    await attach(world, "lead", empty)
    stored[f"{uuid.uuid4()}/{uuid.uuid4()}/original"] = b"left over"
    async with async_session_factory() as db:
        await db.execute(update(ChatConversation).values(created_at=datetime.now(timezone.utc) - timedelta(days=2)))
        await db.commit()
    await worker.chat_cleanup_cron({})
    assert stored and all(name.startswith(kept) for name in stored)
    async with async_session_factory() as db:
        assert [str(i) for i in await db.scalars(select(ChatConversation.id))] == [kept]


async def test_pictures_are_read_by_the_chosen_model_once(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    read_pages = []

    class Vision:
        config = SimpleNamespace(extra={})

        async def describe_image(self, _data, _type, _prompt):
            read_pages.append(self.config.extra["image_detail"])
            return f"Scanned {SECRET}"

    async def get_chat_vision(_self, model_id):
        assert model_id == "local"
        return Vision()

    monkeypatch.setattr(ProviderRegistry, "get_chat_vision", get_chat_vision)
    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(picture, "PNG")
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation, "scan.png", picture.getvalue())

    message = (await ask(world, "lead", conversation, model_id="public", file_ids=[file_id]))[-1][1]["message"]
    assert message["notices"] == [{"kind": "no_images", "file": "scan.png", "pages": [1]}] and read_pages == []
    message = (await ask(world, "lead", conversation))[-1][1]["message"]
    assert read_pages == ["high"] and message["notices"] == []
    assert SECRET in model.requests[-1]
    await ask(world, "lead", conversation)
    assert read_pages == ["high"] and SECRET in model.requests[-1]


async def test_a_long_file_is_read_in_parts_and_the_answer_says_how_much(chat_world, model):
    world = chat_world
    await offer()
    text = [f"Clause {i}. " + "Long sentence about delivery. " * 60 for i in range(120)]
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation, data=docx(*text, f"Penalty {SECRET}"))
    model.turns = [[call("search_file", file="contract.docx", query="penalty")], "Found [S1]"]
    message = (await ask(world, "lead", conversation, file_ids=[file_id]))[-1][1]["message"]
    assert SECRET in model.requests[-1]
    assert message["notices"][0]["kind"] == "partly" and 0 < message["notices"][0]["percent"] < 50
    shown = (await world.api("lead", "GET", f"/chat/messages/{message['id']}/sources/1")).json()
    assert SECRET in next(p["text"] for p in shown["passages"] if p["cited"])


async def test_a_model_without_tools_gets_the_search_and_the_fitting_parts(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    word = marker("document", "as")
    file_id = await attach(world, "lead", conversation, data=docx(
        *["Nothing here. " * 100 for _ in range(200)], f"Penalty {SECRET}"))
    await ask(world, "lead", conversation, f"Penalty {word}?", model_id="plain", file_ids=[file_id])
    assert len(model.requests) == 1
    assert SECRET in model.requests[0] and f"Common words of {word}" in model.requests[0]


async def test_a_model_without_tools_gets_the_beginning_of_a_file_when_no_word_fits(chat_world, model):
    world = chat_world
    await offer(context=16_000)
    conversation = await open_conversation(world, "lead")
    ids = [await attach(world, "lead", conversation, f"{i}.docx", docx(f"Start {SECRET}{i}x", *["Delivery text. " * 100] * 60))
           for i in range(9)]
    await ask(world, "lead", conversation, "Qqq?", model_id="plain", file_ids=ids)
    assert f"{SECRET}0x" in model.requests[0] and "no room for these files" in model.requests[0]


async def test_a_source_stays_right_when_scanned_pages_get_their_text_later(chat_world, model, stored, monkeypatch):
    import fitz

    world = chat_world
    await offer()
    with fitz.open() as doc:
        for i in range(4):
            page = doc.new_page()
            for line in range(40):
                page.insert_text((50, 50 + line * 15), f"{SECRET if i == 2 else 'other'} page {i + 1} line {line} with some words")
        data = doc.tobytes()
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation, "a.pdf", data)
    model.turns = [lambda messages: "It is [" + messages[-1]["content"].split(SECRET)[0].rsplit("[S", 1)[1].split("]")[0].join(["S", "]"])]
    message = (await ask(world, "lead", conversation, file_ids=[file_id]))[-1][1]["message"]
    path = f"/chat/messages/{message['id']}/sources/1"

    async def cited():
        return next(p["text"] for p in (await world.api("lead", "GET", path)).json()["passages"] if p["cited"])

    assert SECRET in await cited()
    name = next(n for n in stored if n.endswith("text.json"))
    pages = json.loads(stored[name])
    stored[name] = json.dumps([pages[0] + "\n\n" + "Text of a scan. " * 500, *pages[1:]]).encode()
    assert SECRET in await cited()


# ---------------------------------------------------------------------------
# The course of an answer
# ---------------------------------------------------------------------------

async def test_narration_and_unknown_marks_are_not_part_of_the_answer(chat_world, model):
    world = chat_world
    await offer()

    async def stream(messages, *_):
        rounds = sum("tool_results" in m for m in messages)
        if rounds < 2:
            yield "I will search"
            yield AssistantTurn("I will search", [call("search", query=marker("document", "as"))], "tool_use")
        else:
            yield "<think>maybe [S1]</think>Yes [S"
            yield "1], no [S99]. [^7]"
            yield AssistantTurn("x")

    model.stream = stream
    conversation = await open_conversation(world, "lead")
    found = await ask(world, "lead", conversation)
    assert "reset" in [kind for kind, _ in found]
    message = found[-1][1]["message"]
    assert message["text"] == "Yes[^1], no."
    assert [s["n"] for s in message["sources"]] == [1]


async def test_the_first_search_also_uses_the_words_of_the_person(chat_world, model):
    world = chat_world
    await offer()
    word = marker("document", "as")
    model.turns = [[call("search", query="other things")], [call("search", query="other things")]]
    message = (await ask(world, "lead", await open_conversation(world, "lead"), f"What about {word}?"))[-1][1]["message"]
    results = json.loads(model.requests[-1])
    first, second = (m["tool_results"][0]["content"] for m in results if "tool_results" in m)
    assert word in first and word not in second and message["steps"][0]["text"] == "other things"


async def test_an_answer_without_a_search_is_not_shown(chat_world, model):
    world = chat_world
    await offer()
    word = marker("document", "as")
    conversation = await open_conversation(world, "lead")
    model.turns = ["It costs 165.000", f"Right about {word} [S1]", "Invented again", "Fine [S1]"]
    found = await ask(world, "lead", conversation, f"What about {word}?")
    message = found[-1][1]["message"]
    assert "165" not in json.dumps(found) and message["text"] == f"Right about {word}[^1]"
    assert [s["kind"] for s in message["steps"]] == ["search"]
    message = (await ask(world, "lead", conversation, "And then?"))[-1][1]["message"]
    assert word in message["steps"][0]["text"] and message["sources"]  # searched with the question before


@pytest.mark.parametrize("text, told", [("Giá gói VIP1 ở tỉnh?", "tiếng Việt"), ("What does it cost?", "language of this question")])
async def test_the_model_is_told_the_language(chat_world, model, text, told):
    world = chat_world
    await offer()
    await ask(world, "lead", await open_conversation(world, "lead"), text)
    assert told in model.requests[0]


async def test_the_rounds_end_and_an_empty_answer_is_an_error(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    model.turns = [*([call("search", query=f"q{i}")] for i in range(answers.MAX_ROUNDS)), "", ""]
    message = (await ask(world, "lead", conversation))[-1][1]["message"]
    assert message["state"] == "failed" and len(model.requests) == answers.MAX_ROUNDS + 2


async def test_broken_calls_do_not_end_the_answer(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    broken = call("search")
    broken.error = "The arguments are not valid JSON."
    model.turns = [[broken, call("search"), call("nothing"), call("read", source="S77"), call("read_file", file="x"),
                    call("search", query="a", limit=10**9), call("search", query="b")], "Fine"]
    assert (await ask(world, "lead", conversation))[-1][1]["message"]["text"] == "Fine"


async def until(condition):
    for _ in range(200):
        if await condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("did not happen")


async def test_stop_keeps_the_text_and_frees_the_person(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    closed = []

    async def stream(messages, *_):
        if "tool_results" not in messages[-1]:
            yield AssistantTurn(None, [call("search", query="x")], "tool_use")
            return
        try:
            yield "Half"
            await asyncio.sleep(60)
        finally:
            closed.append(True)

    model.stream = stream
    conversation = await open_conversation(world, "lead")
    running = asyncio.create_task(ask(world, "lead", conversation))
    await until(lambda: asyncio.sleep(0, any(a.text for a in answers._running.values())))
    assert "still being written" in await ask(world, "lead", conversation, status=409)
    message_id = next(iter(answers._running))
    assert (await world.api("lead", "POST", f"/chat/messages/{message_id}/stop")).status_code == 204
    message = (await asyncio.wait_for(running, 5))[-1][1]["message"]
    assert message["state"] == "stopped" and message["text"] == "Half" and closed == [True]
    del model.stream
    await ask(world, "lead", conversation)


async def test_another_server_process_and_a_lost_browser_stop_the_model(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    monkeypatch.setattr(answers, "ALIVE_SECONDS", 0.05)

    async def stream(messages, *_):
        if "tool_results" not in messages[-1]:
            yield AssistantTurn(None, [call("search", query="x")], "tool_use")
            return
        yield "Half"
        await asyncio.sleep(60)

    model.stream = stream
    conversation = await open_conversation(world, "lead")
    running = asyncio.create_task(ask(world, "lead", conversation))
    await until(lambda: asyncio.sleep(0, any(a.text for a in answers._running.values())))
    async with async_session_factory() as db:
        await db.execute(update(ChatMessage).where(ChatMessage.state == "running").values(state="stopped"))
        await db.commit()
    assert (await asyncio.wait_for(running, 5))[-1][1]["message"]["state"] == "stopped"

    user = await world.employee("lead")
    async with async_session_factory() as db:
        question = await store.ask(db, user, uuid.UUID(conversation), "x", "local", True, set())
        await db.commit()
    answer = answers.Answer(question)
    answer.start()
    found = answer.events()
    while (await anext(found))[0] != "text":
        pass
    await found.aclose()
    await asyncio.wait_for(asyncio.shield(answer._task), 5)
    async with async_session_factory() as db:
        assert (await db.get(ChatMessage, question.message_id)).state == "stopped"


async def test_an_answer_of_a_stopped_server_counts_as_interrupted(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    await ask(world, "lead", conversation)
    async with async_session_factory() as db:
        await db.execute(update(ChatMessage).where(ChatMessage.role == "assistant").values(
            state="running", alive_at=datetime.now(timezone.utc) - timedelta(minutes=3)))
        await db.commit()
    message = (await read(world, "lead", conversation))["messages"][-1]
    assert message["state"] == "failed" and "restarted" in message["error"]
    await ask(world, "lead", conversation)


async def test_limits(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    monkeypatch.setattr(store, "MAX_QUESTIONS", 2)
    await ask(world, "lead", conversation)
    await ask(world, "lead", conversation)
    assert "many questions" in await ask(world, "lead", conversation, status=429)
    await ask(world, "lead", conversation, "x" * (store.MAX_QUESTION_CHARS + 1), status=422)
    monkeypatch.setattr(store, "MAX_RUNNING", 0)
    other = await open_conversation(world, "manager")
    assert "Many people" in await ask(world, "manager", other, status=503)


async def test_many_slow_answers_hold_no_database_connection(chat_world, model):
    world = chat_world
    await offer()
    async with async_session_factory() as db:
        people = [Employee(name=f"P{i}", email=f"p{i}@example.org", role="viewer", password_hash="x") for i in range(25)]
        db.add_all(people)
        await db.commit()
    release = asyncio.Event()

    async def stream(messages, *_):
        if "tool_results" not in messages[-1]:
            yield AssistantTurn(None, [call("search", query="x")], "tool_use")
            return
        yield "Slow"
        await release.wait()
        yield AssistantTurn("Slow")

    model.stream = stream
    from tests.access import world as world_module

    for person in people:
        world.id["person"][person.name] = person.id
        world_module.PEOPLE[person.name] = ("viewer", {})
    try:
        running = []
        for person in people:
            conversation = await open_conversation(world, person.name)
            running.append(asyncio.create_task(ask(world, person.name, conversation)))
        await until(lambda: asyncio.sleep(0, sum(bool(a.text) for a in answers._running.values()) == 25))
        from app.database import engine

        assert engine.pool.checkedout() <= 3
        assert (await asyncio.wait_for(world.api("lead", "GET", "/sources"), 5)).status_code == 200
        release.set()
        assert all(found[-1][1]["message"]["state"] == "done" for found in await asyncio.gather(*running))
    finally:
        for person in people:
            del world_module.PEOPLE[person.name]


async def test_ratings_and_counts_for_administrators(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    message = (await ask(world, "lead", conversation, "A very private question"))[-1][1]["message"]
    assert (await world.api("lead", "PUT", f"/chat/messages/{message['id']}/rating", json={"rating": 1})).status_code == 204
    usage = await world.api("admin", "GET", "/settings/chat-models/usage")
    assert usage.json() == {"models": [{"model_id": "local", "answers": 1, "good": 1, "bad": 0, "failed": 0}]}
    assert (await world.api("lead", "GET", "/chat/conversations")).json()["conversations"][0]["title"] == "A very private question"
    assert [m["model_id"] for m in (await world.api("lead", "GET", "/chat/models")).json()] == ["local", "public", "plain"]


async def test_a_file_that_is_removed_while_it_is_read_leaves_nothing(chat_world, model, stored, monkeypatch):
    world = chat_world
    conversation = await open_conversation(world, "lead")
    answer = await world.api(
        "lead", "POST", f"/chat/conversations/{conversation}/files", files={"file": ("a.docx", docx("x"))})
    file_id, read_and_store = answer.json()["id"], files._read_and_store

    async def removed_meanwhile(prefix, kind):
        assert (await world.api("lead", "DELETE", f"/chat/files/{file_id}")).status_code == 204
        stored[f"{prefix}original"] = docx("x")
        return await read_and_store(prefix, kind)

    monkeypatch.setattr(files, "_read_and_store", removed_meanwhile)
    await files.read_file(uuid.UUID(file_id))
    assert stored == {}


async def test_files_go_from_an_internal_to_a_public_model_only_after_an_agreement(chat_world, model):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")
    file_id = await attach(world, "lead", conversation)
    await ask(world, "lead", conversation, file_ids=[file_id])
    asked = len(model.requests)
    assert "leave the company" in await ask(world, "lead", conversation, model_id="public", status=409)
    assert len(model.requests) == asked
    await ask(world, "lead", conversation, model_id="public", public_ok=True)
    await ask(world, "lead", conversation, model_id="public")  # asked once


async def test_deleting_a_conversation_does_not_reset_the_limit(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    monkeypatch.setattr(store, "MAX_QUESTIONS", 2)
    for status in (200, 200, 429):
        conversation = await open_conversation(world, "viewer")
        await ask(world, "viewer", conversation, status=status)
        await world.api("viewer", "DELETE", f"/chat/conversations/{conversation}")


async def test_limits_for_files_and_unused_conversations(chat_world, model, monkeypatch):
    world = chat_world
    conversation = await open_conversation(world, "viewer")
    path, upload = f"/chat/conversations/{conversation}/files", {"file": ("a.docx", docx("x"))}
    with monkeypatch.context() as patch:
        patch.setattr(store, "MAX_STORED_BYTES", 10)
        assert "too many files" in (await world.api("viewer", "POST", path, files=upload)).json()["detail"]
    monkeypatch.setattr(store, "MAX_READING", 0)
    assert (await world.api("viewer", "POST", path, files=upload)).status_code == 429
    monkeypatch.setattr(store, "MAX_UNUSED", 1)
    assert (await world.api("viewer", "POST", "/chat/conversations")).status_code == 429


async def test_signs_that_the_database_refuses_do_not_lose_the_answer(chat_world, model):
    world = chat_world
    await offer()
    model.turns = [[call("search", query="a\x00b\ud800")], "Good\x00 answer\ud800"]
    message = (await ask(world, "lead", await open_conversation(world, "lead")))[-1][1]["message"]
    assert (message["state"], message["text"]) == ("done", "Good answer")


async def test_an_answer_that_cannot_be_stored_does_not_block_the_person(chat_world, model, monkeypatch):
    world = chat_world
    await offer()
    conversation = await open_conversation(world, "lead")

    async def broken(*_):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(answers.Answer, "_save", broken)
        await ask(world, "lead", conversation)
    assert (await read(world, "lead", conversation))["messages"][-1]["state"] == "failed"
    await ask(world, "lead", conversation)


async def test_the_cleanup_leaves_foreign_objects_alone(chat_world, stored):
    gone = f"{uuid.uuid4()}/{uuid.uuid4()}/original"
    stored |= {gone: b"", f"sources/{uuid.uuid4()}/contract.pdf": b"", "single": b"", f"{uuid.uuid4()}/{uuid.uuid4()}/other": b""}
    assert await files.remove_orphans() == 1 and gone not in stored and len(stored) == 3


def test_the_chat_needs_a_bucket_of_its_own():
    from app.config import Settings

    with pytest.raises(ValueError, match="another bucket"):
        Settings(minio_bucket="same", minio_chat_bucket="same")


async def test_errors_of_the_database_do_not_repeat_the_values(chat_world):
    async with async_session_factory() as db:
        with pytest.raises(Exception) as failed:
            await db.execute(update(Employee).values(role=SECRET * 100))
        assert SECRET not in str(failed.value)


# ---------------------------------------------------------------------------
# Answer styles
# ---------------------------------------------------------------------------

async def style(world, key, offered=True, status=200):
    answer = await world.api("admin", "PUT", f"/settings/chat-styles/skills/{world.id['skill'][key]}", json={"offered": offered})
    assert answer.status_code == status, answer.text
    return str(world.id["skill"][key])


async def preselect(world, status=200, **choice):
    answer = await world.api(
        "admin", "PUT", f"/settings/chat-styles/departments/{world.id['department']['B']}", json=choice)
    assert answer.status_code == status, answer.text


async def choices(world, person):
    return (await world.api(person, "GET", "/chat/choices")).json()


@pytest.fixture
def rules(monkeypatch):
    texts = {"text": "---\nname: x\ndescription: HEADER\n---\nList every step."}

    async def read_text(path, name="SKILL.md"):
        return (skill_content.SkillText(texts["text"], False, []), ["SKILL.md"]) if texts["text"] is not None else (None, [])

    monkeypatch.setattr(skill_content, "read_text", read_text)
    return texts


async def test_the_text_of_a_style_goes_with_every_question(chat_world, model, rules):
    world = chat_world
    await offer()
    chosen = await style(world, "a")
    conversation = await open_conversation(world, "lead")
    await ask(world, "lead", conversation, style_id=chosen)
    await ask(world, "lead", conversation)
    assert "List every step." in model.systems[0] and "HEADER" not in model.systems[0]
    with_style = [s for s in model.systems if "List every step." in s]
    assert with_style and "List every step." not in model.systems[-1]
    first, second = [m for m in (await read(world, "lead", conversation))["messages"] if m["role"] == "assistant"]
    assert first["style_id"] == chosen and first["style_name"].startswith("Skill")
    assert (second["style_id"], second["style_name"]) == (None, None)


async def test_a_style_is_offered_only_to_people_who_may_see_its_skill(chat_world, model, rules):
    world = chat_world
    await offer()
    ids = {k: await style(world, k) for k in ("a", "b", "global")}
    await preselect(world, style_id=ids["b"], model_id="public")
    for person in PEOPLE:
        found = await choices(world, person)
        assert {s["id"] for s in found["styles"]} == {ids[k] for k in SEES[person]["skill"] & ids.keys()}, person
        assert found["style_id"] == (ids["b"] if "b" in SEES[person]["skill"] else None), person
        assert found["model_id"] == "public"
    conversation = await open_conversation(world, "viewer")
    assert "no longer offered" in await ask(world, "viewer", conversation, style_id=ids["b"], status=409)
    not_offered = str(world.id["skill"]["ab"])
    assert "no longer offered" in await ask(world, "viewer", conversation, style_id=not_offered, status=409)
    assert model.requests == []


async def test_a_style_that_is_withdrawn_is_preselected_nowhere(chat_world, rules):
    world = chat_world
    await offer()
    chosen = await style(world, "b")
    await preselect(world, style_id=chosen)
    await style(world, "b", offered=False)
    assert await choices(world, "manager") == {"styles": [], "style_id": None, "model_id": None}
    state = (await world.api("admin", "GET", "/settings/chat-styles")).json()
    assert all(d["style_id"] is None for d in state["departments"])
    await preselect(world, style_id=chosen, status=409)
    await preselect(world, model_id="unknown", status=409)


async def test_an_answer_outlives_the_skill_of_its_style(chat_world, model, rules):
    world = chat_world
    await offer()
    chosen = await style(world, "a")
    conversation = await open_conversation(world, "lead")
    model.turns = [[call("search", query="anything")], "Kept."]
    await ask(world, "lead", conversation, style_id=chosen)
    async with async_session_factory() as db:
        await db.execute(delete(Skill).where(Skill.id == uuid.UUID(chosen)))
        await db.commit()
    answer = (await read(world, "lead", conversation))["messages"][-1]
    assert answer["text"] == "Kept." and answer["style_id"] is None and answer["style_name"]


@pytest.mark.parametrize("text, reason", [
    ("x" * 16_001, "too long"), ("---\nname: x\n---\n", "no text"), (None, "no text"),
], ids=["long", "header-only", "missing"])
async def test_a_style_is_used_whole_or_not_at_all(chat_world, model, rules, text, reason):
    world = chat_world
    await offer()
    chosen = await style(world, "a")
    rules["text"] = text  # a new version after it was offered
    conversation = await open_conversation(world, "lead")
    await ask(world, "lead", conversation, style_id=chosen)
    answer = (await read(world, "lead", conversation))["messages"][-1]
    assert answer["state"] == "failed" and reason in answer["error"] and model.requests == []
    await style(world, "a", status=422)


async def test_a_model_with_little_room_refuses_a_long_style(chat_world, model, rules):
    world = chat_world
    await offer(context=16_000)
    rules["text"] = "x" * 15_000
    chosen = await style(world, "a")
    conversation = await open_conversation(world, "lead")
    await ask(world, "lead", conversation, style_id=chosen)
    answer = (await read(world, "lead", conversation))["messages"][-1]
    assert answer["state"] == "failed" and "too little text" in answer["error"] and model.requests == []
