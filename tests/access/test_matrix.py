"""
Every person tries every change on every object, in the web API and with an MCP key.

The expected answer comes from the table in `world.py`: 404 for a hidden object,
403 for one that may only be seen, and success for the rest. Refused objects must
be exactly as before.
"""

import json

import pytest
from sqlalchemy import select

from app.database import async_session_factory
from app.database.models import (
    Skill,
    SkillContribution,
    SkillDepartment,
    Source,
    SourceDepartment,
    WikiPage,
    WikiPageDraft,
)
from tests.access.world import (
    CHANGES,
    EVERYTHING,
    PEOPLE,
    SEES,
    SUBMITS,
    TARGETS,
    marker,
    revisions,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

MODELS = {
    "document": Source, "page": WikiPage, "draft": WikiPageDraft, "submission": Source, "skill": Skill, "contribution": SkillContribution,
}
# (kind, method, path, body, status when allowed)
ACTIONS = [
    ("document", "PATCH", "/sources/{}", {"title": "Changed"}, 200),
    ("document", "DELETE", "/sources/{}", None, 200),
    ("document", "POST", "/sources/{}/retry", None, 400),  # nothing failed
    ("document", "POST", "/sources/{}/approve-extraction", None, 400),  # nothing waits
    ("document", "POST", "/sources/{}/plan/approve", {}, 200),
    ("document", "POST", "/sources/{}/plan/reject", {"note": "No"}, 200),
    ("document", "POST", "/sources/{}/plan/regenerate", {"note": "Again"}, 200),
    ("page", "PUT", "/wiki/pages/{}", {"content_md": "Changed"}, 200),
    ("page", "PATCH", "/wiki/pages/{}/status", {"status": "mature"}, 200),
    ("page", "DELETE", "/wiki/pages/{}", None, 200),
    ("page", "POST", "/wiki/pages/{}/drafts", {"content_md": "Changed"}, 201),
    ("draft", "POST", "/wiki/drafts/{}/approve", {"allow_conflict": True}, 200),
    ("draft", "POST", "/wiki/drafts/{}/reject", {"reviewer_note": "No"}, 200),
    ("draft", "POST", "/wiki/drafts/{}/request-changes", {"reviewer_note": "More"}, 200),
    ("submission", "PATCH", "/sources/{}", {"title": "Changed"}, 200),
    ("submission", "DELETE", "/sources/{}", None, 200),
    ("skill", "PATCH", "/skills/{}", {"name": "Changed"}, 200),
    ("skill", "POST", "/skills/{}/set-latest?version=1", None, 200),
    ("skill", "DELETE", "/skills/{}", None, 200),
    ("contribution", "POST", "/skill-contributions/{}/approve", None, 200),
    ("contribution", "POST", "/skill-contributions/{}/reject", None, 200),
    ("contribution", "POST", "/skill-contributions/{}/request-changes", {"reviewer_note": "More"}, 200),
]


def name_of(world, kind, key):
    if kind == "page":
        return world.slug(key)
    return marker("skill", key).lower() if kind == "skill" else world.id[kind][key]


async def stored(model, id_) -> dict:
    async with async_session_factory() as db:
        row = (await db.execute(select(model.__table__).where(model.id == id_))).mappings().first()
    return dict(row) if row else {}


@pytest.mark.parametrize("person", PEOPLE)
@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: f"{a[1]} {a[2]}")
async def test_web_api(world, person, action):
    kind, method, path, body, success = action
    allowed = CHANGES[person][kind]
    before = {k: await stored(MODELS[kind], world.id[kind][k]) for k in EVERYTHING[kind] - allowed}
    # Refused first, so that nothing refused is only missing because of an earlier change
    for key in sorted(EVERYTHING[kind], key=lambda k: (k in allowed, k)):
        url = path.format(name_of(world, kind, key))
        # The same name may be changed only once
        data = {**body, "name": f"Changed {key}"} if body and "name" in body else body
        answer = await world.api(person, method, url, json=data)
        # A contributor has these two only for documents that wait for approval
        own = (method, path) in (("PATCH", "/sources/{}"), ("DELETE", "/sources/{}"))
        expected = (
            400 if key == "newnotype" and key in allowed and path.endswith("/approve")  # needs a type first
            else success if key in allowed
            else 403 if PEOPLE[person][0] == "viewer" or key in SEES[person][kind]
            or PEOPLE[person][0] == "contributor" and not own
            else 404
        )
        assert answer.status_code == expected, (person, url, answer.text)
    for key, row in before.items():
        assert await stored(MODELS[kind], world.id[kind][key]) == row, key


# (tool, arguments, start of the answer when allowed)
PAGE_TOOLS = [
    ("edit_wiki_page", {"content_md": "Changed"}, "Page "),
    ("propose_wiki_edit", {"content_md": "Changed"}, "Draft submitted"),
]
DRAFT_TOOLS = [
    ("approve_draft", {"allow_conflict": True}, "approved"),
    ("reject_draft", {"reviewer_note": "No"}, "rejected"),
    ("request_changes_on_draft", {"reviewer_note": "More"}, "returned to author"),
]


@pytest.mark.parametrize("person", PEOPLE)
@pytest.mark.parametrize("tool", [*PAGE_TOOLS, *DRAFT_TOOLS], ids=lambda t: t[0])
async def test_mcp(world, person, tool):
    name, arguments, success = tool
    kind = "page" if tool in PAGE_TOOLS else "draft"
    allowed = CHANGES[person][kind]
    before = {k: await stored(MODELS[kind], world.id[kind][k]) for k in EVERYTHING[kind] - allowed}
    for key in sorted(EVERYTHING[kind], key=lambda k: (k in allowed, k)):
        target = {"slug": world.slug(key)} if kind == "page" else {"draft_id": str(world.id["draft"][key])}
        answer = await world.tool(person, name, **target, **arguments)
        if key in allowed and key.startswith("new"):
            assert answer == "Error: parent wiki page not found."  # approved in the portal only
        elif key in allowed:
            assert success in answer, (person, key, answer)
        elif key in SEES[person][kind]:
            assert answer == "Error: you do not have the right to change this page."
        else:
            assert answer.startswith(("Page '", "Draft `")) and "not found" in answer, (person, key, answer)
    for key, row in before.items():
        assert await stored(MODELS[kind], world.id[kind][key]) == row, key


PLACES = [("A", "s"), ("A", "t"), ("B", "s"), ("B", "t"), ("AB", "s"), ("", "s"), ("A", None)]


def may_put(person, departments, type_):
    if person == "admin":
        return True
    return bool(departments and type_) and {d + type_ for d in departments} <= TARGETS[person]


@pytest.mark.parametrize("person", PEOPLE)
async def test_new_documents(world, person):
    async with async_session_factory() as db:
        count = len((await db.execute(select(Source.id))).all())
    for departments, type_ in PLACES:
        ids = [str(world.id["department"][d]) for d in departments]
        type_id = str(world.id["type"][type_]) if type_ else None
        waits = bool(departments and type_) and {d + type_ for d in departments} <= SUBMITS.get(person, set())
        ok = waits or may_put(person, departments, type_)
        form = {k: v for k, v in {"department_ids": ",".join(ids), "knowledge_type_id": type_id}.items() if v}
        by_file = await world.api(person, "POST", "/sources/upload", data=form, files={"file": ("new.txt", b"text")})
        by_url = await world.api(person, "POST", "/sources/url", json={
            "url": "https://example.org/", "knowledge_type_id": type_id, "department_ids": ids,
        })
        for answer in (by_file, by_url):
            assert answer.status_code == (200 if ok else 403), (person, departments, type_, answer.text)
            if ok:
                count += 1
                assert answer.json()["can_edit"]
                assert answer.json()["status"] == ("awaiting_review" if waits else "pending")
                assert set(answer.json()["department_ids"]) == set(ids)
    async with async_session_factory() as db:
        assert len((await db.execute(select(Source.id))).all()) == count


@pytest.mark.parametrize("person", PEOPLE)
async def test_moving_documents(world, person):
    """A move needs the right for every old and every new department and type."""
    refused = 0
    for key in ("as", "abs", "bs"):
        for departments, type_ in PLACES[:5]:
            source_id = world.id["document"][key]
            old = await stored(Source, source_id)
            answer = await world.api(person, "PATCH", f"/sources/{source_id}", json={
                "department_ids": [str(world.id["department"][d]) for d in departments],
                "knowledge_type_id": str(world.id["type"][type_]), "accept_shared_pages": True,
            })
            if key in CHANGES[person]["document"] and may_put(person, departments, type_):
                assert answer.status_code == 200, (person, key, departments, type_, answer.text)
                async with async_session_factory() as db:
                    # Finished again, as the worker would leave it
                    (await db.get(Source, source_id)).status = "ready"
                    found = (await db.execute(
                        select(SourceDepartment.department_id).where(SourceDepartment.source_id == source_id)
                    )).scalars()
                    assert set(found) == {world.id["department"][d] for d in departments}
                    await db.commit()
            else:
                refused += 1
                assert answer.status_code in (403, 404), (person, key, departments, type_, answer.text)
                assert await stored(Source, source_id) == old
    assert (refused == 0) == (person == "admin")


@pytest.mark.parametrize("person", PEOPLE)
async def test_new_pages(world, person):
    for number, (department, types) in enumerate([
        ("A", "s"), ("A", "t"), ("A", "st"), ("B", "s"), ("A", ""), (None, "s"),
    ]):
        ok = person == "admin" or bool(department and types) and {department + t for t in types} <= TARGETS[person]
        body = {
            "title": "New", "content_md": "Text", **world.scope(department),
            "knowledge_type_slugs": [marker("type", t).lower() for t in types],
        }
        direct = await world.api(person, "POST", "/wiki/pages", json={**body, "slug": f"concept/a{number}"})
        draft = await world.api(person, "POST", "/wiki/drafts/create", json={**body, "slug": f"concept/b{number}"})
        for answer in (direct, draft):
            assert answer.status_code == (201 if ok else 403), (person, department, types, answer.text)
        direct = await world.tool(person, "create_wiki_page", slug=f"concept/c{number}", **body)
        draft = await world.tool(person, "propose_wiki_create", slug=f"concept/d{number}", **body)
        assert ok == direct.startswith("Page `") == draft.startswith("Create draft submitted"), (direct, draft)
        if not ok:
            assert direct == draft and "where you have the right to upload" in direct


async def test_a_taken_name_says_nothing_more(world):
    body = {"title": "New", "content_md": "Text", **world.scope("A"), "knowledge_type_slugs": [marker("type", "s").lower()]}
    answers = [
        (await world.api("manager", "POST", "/wiki/pages", json={**body, "slug": world.slug(key)}))
        for key in ("at", "as")
    ]
    assert [a.status_code for a in answers] == [409, 409]
    assert answers[0].text.replace("pageat", "pageas") == answers[1].text


async def test_a_reviewer_cannot_give_a_new_page_other_types(world):
    draft = world.id["draft"]["newas"]
    types = [marker("type", t).lower() for t in "st"]
    answer = await world.api("manager", "POST", f"/wiki/drafts/{draft}/approve", json={"final_knowledge_type_slugs": types})
    assert answer.status_code == 403
    answer = await world.api("lead", "POST", f"/wiki/drafts/{draft}/approve", json={"final_knowledge_type_slugs": types})
    assert answer.status_code == 200, answer.text


async def test_nobody_but_admins_approves_the_own_draft(world):
    for person, status in (("manager", 403), ("admin", 200)):
        answer = await world.api(person, "POST", f"/wiki/pages/{world.slug('as')}/drafts", json={"content_md": person})
        draft = answer.json()["id"]
        answer = await world.api(person, "POST", f"/wiki/drafts/{draft}/approve", json={"allow_conflict": True})
        assert answer.status_code == status, answer.text


async def test_an_author_without_the_right_can_do_nothing_with_a_draft(world):
    """`manager` wrote drafts for a page that may only be viewed now, and for one that is hidden now."""
    for key, status in (("bsown", 403), ("btown", 404)):
        path = f"/wiki/drafts/{world.id['draft'][key]}"
        assert (await world.api("manager", "POST", f"{path}/withdraw")).status_code == status
        assert (await world.api("manager", "PATCH", f"{path}/content", json={"content_md": "x"})).status_code == status
        for name, more in (("withdraw_draft", {}), ("resubmit_draft", {"content_md": "x"})):
            answer = await world.tool("manager", name, draft_id=str(world.id["draft"][key]), **more)
            assert "not found" in answer if status == 404 else "do not have the right" in answer


async def test_branches(world):
    ids = world.id["branch"]
    # One of the drafts is hidden from `manager`
    assert (await world.api("manager", "POST", f"/wiki/branches/{ids['mixed']}/merge", json={})).status_code == 404
    # Visible because `manager` wrote the draft, without the right to change the page
    assert (await world.api("manager", "POST", f"/wiki/branches/{ids['b']}/merge", json={})).status_code == 403
    assert (await world.api("viewer", "POST", f"/wiki/branches/{ids['one']}/merge", json={})).status_code == 403
    before = await stored(WikiPage, world.id["page"]["as"])
    assert (await world.api("lead", "POST", f"/wiki/branches/{ids['one']}/close")).status_code == 403
    assert await stored(WikiPage, world.id["page"]["as"]) == before

    # A draft can join only the own open branch of the same department
    for person, branch, status in (("manager", "empty", 201), ("manager", "one", 400), ("lead", "empty", 400)):
        answer = await world.api(person, "POST", f"/wiki/pages/{world.slug('as')}/drafts", json={
            "content_md": "More", "branch_id": str(ids[branch]),
        })
        assert answer.status_code == status, answer.text
    answer = await world.api("admin", "POST", "/wiki/branches", json={"name": "x", **world.scope("B")})
    answer = await world.api("admin", "POST", f"/wiki/pages/{world.slug('as')}/drafts", json={
        "content_md": "More", "branch_id": answer.json()["id"],
    })
    assert answer.status_code == 400
    for person, department, status in (("manager", "A", 201), ("manager", "B", 403), ("nobody", "A", 403)):
        answer = await world.api(person, "POST", "/wiki/branches", json={"name": "x", **world.scope(department)})
        assert answer.status_code == status


async def test_bulk_approval_checks_every_draft(world):
    ids = {k: str(world.id["draft"][k]) for k in ("as", "at", "bs", "bsown")}
    answer = await world.api("manager", "POST", "/wiki/drafts/bulk-approve", json={
        "draft_ids": list(ids.values()), "allow_conflict": True,
    })
    results = {r["draft_id"]: r for r in answer.json()["results"]}
    assert {k for k, i in ids.items() if results[i]["status"] == "approved"} == {"as"}
    assert "zqpageat" not in json.dumps(answer.json())
    assert len(await revisions(world.id["page"]["at"])) == 1


async def test_types_and_departments_in_use_stay(world):
    for path in (f"/departments/{world.id['department']['A']}", f"/knowledge-types/{world.id['type']['s']}"):
        assert (await world.api("admin", "DELETE", path)).status_code == 409
    skill = world.id["skill"]["a"]
    async with async_session_factory() as db:
        assert await db.get(SkillDepartment, (skill, world.id["department"]["A"]))
    answer = await world.api("admin", "PUT", f"/knowledge-types/{world.id['type']['s']}", json={
        "name": "Another name", "slug": "another-slug",
    })
    assert answer.status_code == 400
