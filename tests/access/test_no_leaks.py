"""
Everybody reads everything there is to read, and no answer names a hidden object.

Hidden words are searched as plain text in the whole answer. Every visible object
must be found the same way, so an empty answer does not pass.
"""

import json
import re
import uuid

import pytest

from tests.access.test_routes import GATES
from tests.access.world import (
    CHANGES,
    CONTRIBUTIONS,
    DRAFTS,
    EVERYTHING,
    OTHERS,
    PAGES,
    SEES,
    marker,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

MISSING = str(uuid.uuid4())
LIST = {"limit": 100}
# Path parameter: kind of object
PARAMETERS = {
    "source_id": "document", "draft_id": "draft", "branch_id": "branch", "skill_id": "skill",
    "contribution_id": "contribution",
}


def hidden_words(world, person) -> dict[str, str]:
    """{text that must not appear: what it belongs to}"""
    words = {"zqmissingzq": "a page that does not exist"}
    for kind, keys in EVERYTHING.items():
        for key in keys - SEES[person][kind]:
            words[marker(kind, key).lower()] = f"{kind} {key}"
            words[str(world.id[kind][key])] = f"id of {kind} {key}"
            if kind == "document":
                words[str(world.id["image"][key])] = f"image of document {key}"
    for key in EVERYTHING["page"] - CHANGES[person]["page"]:
        words[marker("note", key).lower()] = f"note of page {key}"
    return words


def assert_clean(world, person, where, text, asked=""):
    text = text.lower()
    for known in filter(None, asked.lower().split("|")):
        text = text.replace(known, "")
    found = [what for word, what in hidden_words(world, person).items() if word in text]
    assert not found, (person, where, found, text[:1500])


def own_departments(profile) -> str:
    data = profile.json()
    return json.dumps(data["department_ids"])[1:-1] + "|" + json.dumps(data["department_names"])[1:-1]


def found(kind, text) -> set[str]:
    return {key for key in EVERYTHING[kind] if marker(kind, key).lower() in text.lower()}


def questions(world, path):
    """[(url, kind, key)] for one GET route: every object, once by itself."""
    def urls(kind, name=lambda key: None):
        return [(name(key) or world.id[kind][key], key) for key in EVERYTHING[kind]]

    if "{" not in path:
        return [(path, None, None)]
    parameter = re.search(r"\{(\w+)", path)[1]
    if parameter != "slug":
        kind = PARAMETERS[parameter]
        objects = urls(kind)
        if kind == "document":
            objects = [(name, kind, key) for name, key in objects] + [
                (name, "submission", key) for name, key in urls("submission")]
            return [(re.sub(r"\{[^}]+\}", str(name), path), kind, key) for name, kind, key in objects]
    elif path.startswith("/wiki"):
        kind, objects = "page", urls("page", world.slug)
    else:
        kind, objects = "skill", urls("skill", lambda key: marker("skill", key).lower())
    return [(re.sub(r"\{[^}]+\}", str(name), path), kind, key) for name, key in objects]


# Extra answers without a word of the object itself
NO_WORDS = {
    "/sources/{source_id}/progress", "/skills/{skill_id}/files", "/skill-contributions/{contribution_id}/files",
    "/skill-contributions/{contribution_id}/diff-status", "/wiki/pages/{slug:path}/revisions",
}
PARAMS = {
    "/skill-contributions/check": {"title": "x"},
    "/skills/{skill_id}/files/content": {"path": "SKILL.md"},
    "/skill-contributions/{contribution_id}/files/content": {"path": "SKILL.md"},
}


@pytest.mark.parametrize("person", ["admin", *OTHERS])
async def test_every_get_route(world, person):
    for (method, path), role in GATES.items():
        if method != "GET" or role in ("admin", "nobody signed in"):
            continue
        if path.startswith("/chat/") and "{" in path:
            continue  # conversations have their own tests, see test_chat.py
        params = {**LIST, **PARAMS.get(path, {})}
        missing = None
        for url, kind, key in questions(world, path):
            answer = await world.api(person, "GET", url, params=params)
            if person != "admin":
                # Everybody may know the departments that they belong to
                assert_clean(world, person, url, answer.text, own_departments(answer) if url == "/auth/me" else "")
            assert answer.status_code < 500, (url, answer.text)
            if kind is None:
                continue
            if key in SEES[person][kind] and not (kind == "submission" and path.endswith("/plan")):
                needs_change = path.endswith("/plan") and key not in CHANGES[person][kind]
                assert answer.status_code == (403 if needs_change or role == "manager" and person in ("viewer", "contributor") else 200), (
                    person, url, answer.text)
                if answer.status_code == 200 and path not in NO_WORDS and not path.endswith("/drafts"):
                    assert key in found(kind, answer.text), (person, url, answer.text[:1500])
                continue
            # Hidden: exactly the answer for something that does not exist
            if missing is None:
                missing = await world.api(person, "GET", re.sub(r"\{[^}]+\}", MISSING, path), params=params)
            assert answer.status_code in (403, 404)
            assert (answer.status_code, answer.text) == (missing.status_code, missing.text), (person, url)


@pytest.mark.parametrize("person", ["admin", *OTHERS])
async def test_lists_and_counts_are_complete(world, person):
    sees = SEES[person]

    async def get(path, **params):
        answer = await world.api(person, "GET", path, params=params)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def words(kind, data):
        return found(kind, json.dumps(data))

    documents = await get("/sources", page_size=500)
    assert words("document", documents) == sees["document"]
    assert words("submission", documents) == sees["submission"]
    assert documents["total"] == len(documents["items"]) == len(sees["document"]) + len(sees["submission"])
    for item in documents["items"]:
        kind, key = next(
            (kind, k) for kind in ("document", "submission") for k, i in world.id[kind].items() if str(i) == item["id"])
        assert item["can_edit"] == (key in CHANGES[person][kind])

    selectable = (await world.api(person, "GET", "/sources/selectable")).json()["items"]
    ids = {str(world.id[kind][key]) for kind in ("document", "submission") for key in CHANGES[person][kind]}
    assert {item["id"] for item in selectable} == ids and len(selectable) == len(ids)

    pages = await get("/wiki/pages", limit=500)
    assert {key for key in EVERYTHING["page"] if world.slug(key) in {p["slug"] for p in pages}} == sees["page"]
    assert len(pages) == len(sees["page"])
    for page in pages:
        key = next(k for k in EVERYTHING["page"] if world.slug(k) == page["slug"])
        assert page["can_edit"] == (key in CHANGES[person]["page"])
        detail = await get(f"/wiki/pages/{page['slug']}")
        # Links lead to pages of the same department and to global ones
        near = {k for k in sees["page"] - {key} if PAGES[k][0] in (PAGES[key][0], None)}
        back = {k for k in sees["page"] - {key} if key == "global" or PAGES[k][0] == PAGES[key][0]}
        assert set(detail["outlinks"]) == {world.slug(k) for k in near}
        assert set(detail["backlinks"]) == {world.slug(k) for k in back}
        if person != "admin":
            assert detail["content_md"].count("[[restricted/") == 8 - len(near) - 1
        else:
            assert "restricted/" not in detail["content_md"]
        assert len(await get(f"/wiki/pages/{page['slug']}/revisions")) == 1

    graph = await get("/wiki/graph", limit=500)
    assert {n["slug"] for n in graph["nodes"]} == {world.slug(k) for k in sees["page"]}
    assert graph["total"] == len(sees["page"])

    index = ""
    for scope in await get("/wiki/my-scopes"):
        place = {k: v for k, v in scope.items() if v and k != "name"}
        text = json.dumps(await get("/wiki/index", **place)) + json.dumps(await get("/wiki/hot", **place))
        if person != "admin":
            assert_clean(world, person, "index", text)
        index += text
    assert words("page", index) == sees["page"]

    drafts = await get("/wiki/drafts", status="pending", limit=200)
    mine = await get("/wiki/drafts", mine=True, limit=200)
    assert words("draft", [drafts, mine]) == {
        # The drafts of a branch are reviewed with the branch
        k for k in sees["draft"] if DRAFTS[k][2] is None and k in CHANGES[person]["draft"] or DRAFTS[k][0] == person
    }
    assert words("branch", await get("/wiki/branches")) == sees["branch"]
    skills = await get("/skills", limit=100)
    assert words("skill", skills) == sees["skill"] and skills["total"] == len(sees["skill"])
    own = {k for k in sees["contribution"] if CONTRIBUTIONS[k][0] == person}
    assert words("contribution", await get("/skill-contributions")) == own

    notifications = await get("/notifications", limit=200)
    expected = len(sees["draft"]) + len(sees["contribution"]) + len(sees["submission"])
    assert len(notifications) == (await get("/notifications/unread-count"))["count"] == expected

    assert words("department", await get("/departments")) == sees["department"]
    types = await get("/knowledge-types")
    assert words("type", types) == sees["type"]
    # Documents that nobody approved are not counted
    assert sum(t["source_count"] for t in types) == len(sees["document"] - {"notype"})


@pytest.mark.parametrize("person", OTHERS)
async def test_filters_do_not_answer_questions_about_hidden_objects(world, person):
    sees = SEES[person]
    for kind, name in (("department", "department_id"), ("type", "knowledge_type_id")):
        for key in EVERYTHING[kind] - sees[kind]:
            answer = await world.api(person, "GET", "/sources", params={name: str(world.id[kind][key])})
            assert answer.json()["total"] == 0
    for key in EVERYTHING["document"] - sees["document"]:
        answer = await world.api(person, "GET", "/sources", params={"search": marker("document", key)})
        assert answer.json()["total"] == 0
    for key in EVERYTHING["department"] - sees["department"]:
        for path in ("/wiki/pages", "/wiki/index", "/wiki/hot", "/wiki/branches", "/skills"):
            hidden, missing = [
                (await world.api(person, "GET", path, params={"scope_type": "department", "scope_id": str(id_)})).text
                for id_ in (world.id["department"][key], uuid.uuid4())
            ]
            assert hidden == missing, path
    for key in EVERYTHING["page"] - sees["page"]:
        hidden, missing = [
            await world.api(person, "GET", "/wiki/graph", params={"slug": slug}) for slug in (world.slug(key), "missing")
        ]
        assert (hidden.status_code, hidden.text) == (missing.status_code, missing.text) == (404, missing.text)


@pytest.mark.parametrize("person", ["admin", *OTHERS])
async def test_images(world, person):
    ids = [str(i) for i in world.id["image"].values()] + [MISSING]
    answer = (await world.api(person, "POST", "/wiki/images/resolve", json={"ids": ids})).json()
    assert set(answer["resolved"]) == {str(world.id["image"][k]) for k in SEES[person]["document"]}
    assert answer["denied"] == []


@pytest.mark.parametrize("person", OTHERS)
async def test_reading_a_notification_says_nothing_about_a_hidden_one(world, person):
    shown = {n["id"] for n in (await world.api(person, "GET", "/notifications", params=LIST)).json()}
    for id_ in world.id["notification"][person]:
        answer = await world.api(person, "POST", f"/notifications/{id_}/read")
        assert_clean(world, person, "read", answer.text)
        assert answer.status_code == (200 if str(id_) in shown else 404)


READ_TOOLS = {
    "search_wiki", "read_wiki_index", "read_wiki_page", "list_wiki_pages", "get_source", "get_source_outline",
    "get_source_pages", "search_source_content", "list_sources", "list_knowledge_types", "get_knowledge_type_docs",
    "list_pending_drafts", "review_draft", "list_skills", "read_skill",
}
WRITE_TOOLS = {
    "propose_wiki_edit", "edit_wiki_page", "approve_draft", "reject_draft", "request_changes_on_draft",
    "resubmit_draft", "withdraw_draft", "propose_wiki_create", "create_wiki_page",
}


async def test_every_tool_is_covered_and_none_writes_documents(world):
    assert {t.name for t in await world.mcp.list_tools(run_middleware=False)} == READ_TOOLS | WRITE_TOOLS


@pytest.mark.parametrize("person", ["admin", *OTHERS])
async def test_every_read_tool(world, person):
    sees = SEES[person]

    async def ask(name, asked="", **arguments):
        text = await world.tool(person, name, **arguments)
        assert not found("submission", text), "AI never reads a document that nobody approved"
        if person != "admin":
            assert_clean(world, person, (name, arguments), text, asked)
        return text

    pages = {f"`{world.slug(k)}`": k for k in EVERYTHING["page"]}

    def listed(text):
        return {key for slug, key in pages.items() if f"- {slug}" in text or f"📘 {slug}" in text}

    result = await ask("search_wiki", query="anything", top_k=50)
    assert listed(result) == sees["page"] and found("document", result) == sees["document"]
    assert listed(await ask("list_wiki_pages")) == sees["page"]
    index = await ask("read_wiki_index")
    assert found("page", index) == sees["page"]
    [resource] = (await world.mcp.read_resource("arkon://wiki-index")).contents
    assert resource.content == index

    for key in EVERYTHING["page"]:
        text = await ask("read_wiki_page", asked=world.slug(key), slug=world.slug(key))
        if key in sees["page"]:
            assert f"Text of {marker('page', key)}" in text
        else:
            assert text == f"Wiki page not found: `{world.slug(key)}`"
    for slug in ("_index", "_log", "_hot"):
        text = await ask("read_wiki_page", slug=slug)
        assert person == "admin" or text == f"Wiki page not found: `{slug}`"

    for key, id_ in world.id["document"].items():
        for tool, more in (("get_source", {}), ("get_source_outline", {}), ("get_source_pages", {"pages": "1"})):
            text = await ask(tool, asked=str(id_), source_id=str(id_), **more)
            assert (key in found("document", text)) if key in sees["document"] else text == f"Source not found: {id_}"
    for id_ in world.id["submission"].values():
        for tool, more in (("get_source", {}), ("get_source_outline", {}), ("get_source_pages", {"pages": "1"})):
            assert await ask(tool, asked=str(id_), source_id=str(id_), **more) == f"Source not found: {id_}"
    for status in ("awaiting_review", "rejected"):
        await ask("list_sources", asked=status, status=status, limit=50)
    assert found("document", await ask("search_source_content", query="Common words", limit=50)) == sees["document"]
    assert found("document", await ask("list_sources", status="all", limit=50)) == sees["document"]

    assert found("type", await ask("list_knowledge_types")) == sees["type"]
    for key in EVERYTHING["type"]:
        slug = marker("type", key).lower()
        text = await ask("get_knowledge_type_docs", asked=slug, knowledge_type_slug=slug, limit=50)
        if key not in sees["type"]:
            assert text == f"Knowledge type '{slug}' not found."

    assert found("skill", await ask("list_skills")) == sees["skill"]
    for key in EVERYTHING["skill"]:
        slug = marker("skill", key).lower()
        text = await ask("read_skill", asked=slug, slug=slug)
        if key in sees["skill"]:
            assert f"File skills/{marker('skill', key)}/v1/SKILL.md" in text
        else:
            assert text == f"Skill `{slug}` not found. Use list_skills() to see the available ones."

    text = await ask("list_pending_drafts")
    edits = {k for k in CHANGES[person]["draft"] if not DRAFTS[k][1].startswith("+")}
    assert {k for k in EVERYTHING["draft"] if str(world.id["draft"][k]) in text} == edits
    for key, id_ in world.id["draft"].items():
        text = await ask("review_draft", asked=str(id_), draft_id=str(id_))
        if key in edits:
            assert f"Draft {marker('draft', key)}" in text
        elif key not in sees["draft"]:
            assert text == f"Draft `{id_}` not found."


async def test_a_change_of_rights_works_at_once_for_the_same_key(world):
    id_ = str(world.id["person"]["viewer"])
    slug = world.slug("bs")
    assert "not found" in await world.tool("viewer", "read_wiki_page", slug=slug)
    body = {"name": "Person viewer", "email": "viewer@example.org", "role": "viewer"}
    grant = {"department_id": str(world.id["department"]["B"]), "knowledge_type_id": str(world.id["type"]["s"])}
    assert (await world.api("admin", "PUT", f"/employees/{id_}", json={**body, "grants": [grant]})).status_code == 200
    assert "Text of" in await world.tool("viewer", "read_wiki_page", slug=slug)
    assert "not found" in await world.tool("viewer", "read_wiki_page", slug=world.slug("as"))
    assert (await world.api("viewer", "GET", f"/wiki/pages/{slug}")).status_code == 200
    assert (await world.api("admin", "PUT", f"/employees/{id_}", json={**body, "grants": []})).status_code == 200
    assert "not found" in await world.tool("viewer", "read_wiki_page", slug=slug)
    assert (await world.api("viewer", "GET", f"/wiki/pages/{slug}")).status_code == 404
