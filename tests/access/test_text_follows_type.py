"""Text keeps the protection of its knowledge type and department when documents, drafts and pages change."""

import asyncio

import pytest
from sqlalchemy import select

from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import (
    Skill,
    SkillContribution,
    Source,
    SourceCompilationPlan,
    WikiBranch,
    WikiPage,
    WikiPageDraft,
)
from app.services import wiki_service
from tests.access.compile_help import add_document, commit, result
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")

S, T = marker("type", "s").lower(), marker("type", "t").lower()


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    async def get_llm(_self):
        return None

    monkeypatch.setattr(ProviderRegistry, "get_llm", get_llm)


async def change(world, document, **body):
    answer = await world.api("admin", "PATCH", f"/sources/{document}", json=body)
    assert answer.status_code == 200, answer.text


async def to_type_t(world):
    await change(world, world.id["document"]["as"], knowledge_type_id=str(world.id["type"]["t"]))


async def types(world, key="as"):
    return sorted((await world.page(key)).knowledge_type_slugs)


@pytest.mark.parametrize("how", ["move", "delete"])
async def test_text_of_a_document_that_left_keeps_its_type(world, how):
    second = await add_document(world, "A", "s")
    await commit(second, result(world.slug("as"), "Left behind. " * 20))
    if how == "move":
        await change(world, second, department_ids=[str(world.id["department"]["B"])], accept_shared_pages=True)
    else:
        assert (await world.api("admin", "DELETE", f"/sources/{second}")).status_code == 200
    await to_type_t(world)
    assert "Left behind" in (await world.page("as")).content_md
    assert await types(world) == [S, T]


async def test_text_of_a_draft_keeps_its_type(world):
    async with async_session_factory() as db:
        for draft in (await db.execute(select(WikiPageDraft))).scalars():
            await db.delete(draft)
        await db.commit()
    answer = await world.api("manager", "POST", f"/wiki/pages/{world.slug('as')}/drafts", json={"content_md": "By hand"})
    assert answer.status_code == 201, answer.text
    await to_type_t(world)
    assert await types(world) == [S, T]


@pytest.mark.parametrize("how", ["edit", "propose", "approve"])
async def test_a_change_that_overlaps_a_new_type_is_refused(world, how):
    """The right was checked for the old type, and the text would reach readers of the new one."""
    async with async_session_factory() as db:
        for draft in (await db.execute(select(WikiPageDraft).where(
            WikiPageDraft.id != world.id["draft"]["as"],
        ))).scalars():
            await db.delete(draft)
        if how != "approve":
            await db.delete(await db.get(WikiPageDraft, world.id["draft"]["as"]))
        await db.commit()
    path, method, body = {
        "edit": (f"/wiki/pages/{world.slug('as')}", "PUT", {"content_md": "Secret text"}),
        "propose": (f"/wiki/pages/{world.slug('as')}/drafts", "POST", {"content_md": "Secret text"}),
        "approve": (f"/wiki/drafts/{world.id['draft']['as']}/approve", "POST", {}),
    }[how]
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        await wiki_service.lock_pages(db, [(page.slug, page.scope_type, page.scope_id)])
        page.knowledge_type_slugs = [T]
        await db.flush()
        task = asyncio.create_task(world.api("manager", method, path, json=body))
        await asyncio.sleep(0.5)
        assert not task.done()
        await db.commit()
    answer = await asyncio.wait_for(task, 20)
    assert answer.status_code in (400, 409) and "changed in the meantime" in answer.text, answer.text
    page = await world.page("as")
    assert page.version == 1 and "Secret" not in page.content_md


@pytest.mark.parametrize("how", ["move", "retype"])
async def test_a_saved_plan_forgets_other_pages(world, how):
    document = world.id["document"]["as"]
    item = {"slug": "x", "title": "X", "related_kb_pages": ["concept/hidden"]}
    draft = {**item, "page_type": "concept", "summary": "", "content_md": "Own text"}
    async with async_session_factory() as db:
        plan = (await db.execute(select(SourceCompilationPlan).where(
            SourceCompilationPlan.source_id == document))).scalar_one()
        plan.plan_json = {
            "compilation_notes": "like concept/hidden",
            "pages": [{**item, "action": "UPDATE"}, {**item, "slug": "y", "action": "CREATE"}],
            "_page_drafts": [{**draft, "action": "UPDATE", "content_md": "Hidden text"}, {**draft, "slug": "y", "action": "CREATE"}],
        }
        await db.commit()
    if how == "move":
        await change(world, document, department_ids=[str(world.id["department"]["B"])], accept_shared_pages=True)
    else:
        await to_type_t(world)
    async with async_session_factory() as db:
        plan = (await db.execute(select(SourceCompilationPlan).where(
            SourceCompilationPlan.source_id == document))).scalar_one().plan_json
    assert "idden" not in str(plan)
    assert [p["action"] for p in plan["pages"]] == ["CREATE", "CREATE"]
    assert [d["slug"] for d in plan["_page_drafts"]] == ["y"]


async def test_the_compiler_stops_when_the_document_changed(world):
    second = await add_document(world, "A", "s")
    from app.ai.mrp.pipeline import run_commit_phase
    from tests.access.compile_help import Tracker
    async with async_session_factory() as db:
        source = await db.get(Source, second)
        async with async_session_factory() as other:
            (await other.get(Source, second)).knowledge_type_id = world.id["type"]["t"]
            await other.commit()
        with pytest.raises(ValueError, match="changed while the document"):
            await run_commit_phase(db, source, [result(world.slug("as"), "Late text")], None, None, None, S, Tracker())
    assert "Late text" not in (await world.page("as")).content_md


async def test_a_merge_leaves_rejected_drafts_out(world):
    branch, draft = world.id["branch"]["one"], world.id["draft"]["branchas"]
    async with async_session_factory() as db:
        (await db.get(WikiBranch, branch)).status = "pending_merge"
        (await db.get(WikiPageDraft, draft)).status = "rejected"
        await db.commit()
    answer = await world.api("manager", "POST", f"/wiki/branches/{branch}/merge", json={})
    assert answer.status_code == 400 and "no draft" in answer.text
    async with async_session_factory() as db:
        (await db.get(WikiPageDraft, draft)).status = "pending"
        await db.commit()
    assert (await world.api("manager", "POST", f"/wiki/branches/{branch}/merge", json={})).status_code == 200


@pytest.mark.parametrize("status", ["draft", "withdrawn", "needs_revision", "rejected"])
async def test_only_a_submitted_skill_change_can_be_approved(world, status):
    id_ = world.id["contribution"]["a"]
    async with async_session_factory() as db:
        (await db.get(SkillContribution, id_)).status = status
        await db.commit()
    assert (await world.api("manager", "POST", f"/skill-contributions/{id_}/approve")).status_code == 400


async def test_nobody_approves_an_own_skill_change(world):
    id_ = world.id["contribution"]["a"]
    async with async_session_factory() as db:
        (await db.get(SkillContribution, id_)).contributor_id = world.id["person"]["manager"]
        await db.commit()
    assert (await world.api("manager", "POST", f"/skill-contributions/{id_}/approve")).status_code == 403
    async with async_session_factory() as db:
        assert (await db.get(Skill, world.id["skill"]["a"])).current_version == 1


async def test_a_link_text_with_brackets_is_masked(world):
    hidden = world.slug("at")
    answer = await world.api("admin", "PUT", f"/wiki/pages/{world.slug('as')}", json={
        "content_md": f"See [[{hidden}|Prices [2027] of X]] now",
    })
    assert answer.status_code == 200
    text = (await world.api("manager", "GET", f"/wiki/pages/{world.slug('as')}")).json()["content_md"]
    assert hidden not in text and "2027" not in text
    assert (await world.api("manager", "PUT", f"/wiki/pages/{world.slug('as')}", json={"content_md": text})).is_success
    assert f"[[{hidden}|Prices [2027] of X]]" in (await world.page("as")).content_md
