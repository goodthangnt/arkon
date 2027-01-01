"""Text of one knowledge type never gets into a page of another one, and never becomes visible by accident."""

import uuid

import pytest
from sqlalchemy import select

from app.ai.mrp.pipeline import MAX_SLUG, _choose_slugs, _slug_choices
from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import (
    AccessGrant,
    AuditLog,
    Source,
    SourceDepartment,
    WikiPage,
    WikiPageDraft,
)
from app.services import wiki_service
from tests.access.compile_help import add_document, commit, pages_like, result
from tests.access.world import marker, revisions

pytestmark = pytest.mark.asyncio(loop_scope="session")

S, T = marker("type", "s").lower(), marker("type", "t").lower()


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    async def get_llm(_self):
        return None  # a merge then keeps both texts

    monkeypatch.setattr(ProviderRegistry, "get_llm", get_llm)


async def without_drafts():
    """A draft can hold text of the old type, so it keeps that type on its page."""
    async with async_session_factory() as db:
        for draft in (await db.execute(select(WikiPageDraft))).scalars():
            await db.delete(draft)
        await db.commit()


async def test_another_type_gets_its_own_page(world):
    slug, department = world.slug("as"), world.id["department"]["A"]
    before = await world.page("as")
    source = await add_document(world, "A", "t")
    texts = [
        result(slug, "Secret of the other type"),
        result("concept/second", f"See [[{slug}|the first]] and [[{slug}]] and [[concept/other]]"),
    ]
    await commit(source, *texts)
    after = await world.page("as")
    assert (after.content_md, after.knowledge_type_slugs, after.source_ids) == (
        before.content_md, [S], before.source_ids)
    pages = await pages_like("concept/")
    new = pages[f"{slug}--{T}", department]
    assert new.knowledge_type_slugs == [T] and new.source_ids == [source]
    assert pages["concept/second", department].content_md == (
        f"See [[{slug}--{T}|the first]] and [[{slug}--{T}]] and [[concept/other]]")

    # The reader of the first type keeps the page and learns nothing about the new one
    answer = await world.api("viewer", "GET", f"/wiki/pages/{slug}")
    assert answer.status_code == 200 and "Secret" not in answer.text
    assert (await world.api("viewer", "GET", f"/wiki/pages/{slug}--{T}")).status_code == 404

    # Compiled again, the same page is updated
    count = len(pages)
    await commit(source, result(slug, "Newer secret"), texts[1])
    pages = await pages_like("concept/")
    assert len(pages) == count and pages[f"{slug}--{T}", department].content_md == "Newer secret"


async def test_the_name_is_chosen_for_each_department(world):
    slug = world.slug("as")
    source = await add_document(world, "AB", "t")
    await commit(source, result(slug, "Text"), result("concept/second", f"[[{slug}]]"))
    pages = await pages_like("concept/")
    a, b = world.id["department"]["A"], world.id["department"]["B"]
    assert (f"{slug}--{T}", a) in pages and (f"{slug}--{T}", b) not in pages
    assert pages[slug, b].knowledge_type_slugs == [T]
    assert pages["concept/second", a].content_md == f"[[{slug}--{T}]]"
    assert pages["concept/second", b].content_md == f"[[{slug}]]"


async def test_the_same_type_shares_the_page(world):
    source = await add_document(world, "A", "s")
    before = (await world.page("as")).content_md
    await commit(source, result(world.slug("as"), "More text " * 20))
    page = await world.page("as")
    assert before.strip() in page.content_md and "More text" in page.content_md
    assert page.knowledge_type_slugs == [S] and source in page.source_ids


@pytest.mark.parametrize("target", ["mix", "as", "untyped"])
async def test_a_document_without_type_never_gets_into_a_typed_page(world, target):
    source = await add_document(world, "A", None)
    before = (await world.page(target)).content_md
    await commit(source, result(world.slug(target), "Text without a type " * 20))
    pages = await pages_like(world.slug(target))
    with_text = [p for p in pages.values() if "without a type" in p.content_md]
    assert [p.knowledge_type_slugs for p in with_text] == [["_untyped"]]
    if target != "untyped":
        assert (await world.page(target)).content_md == before
        assert with_text[0].slug == f"{world.slug(target)}--untyped"


async def test_a_page_with_two_types_stays_as_it_is(world):
    for type_ in "st":
        before = await world.page("mix")
        await commit(await add_document(world, "A", type_), result(world.slug("mix"), "Text"))
        after = await world.page("mix")
        assert (after.content_md, after.version) == (before.content_md, before.version)


async def test_the_next_free_name(world):
    slug, scope = "x", ("department", uuid.uuid4())

    def page(*types):
        return WikiPage(knowledge_type_slugs=list(types))

    taken = {("x", *scope): page("s"), ("x--t", *scope): page("s", "t")}
    assert _choose_slugs({slug: None}, scope, taken, "t") == {"x": "x--t-2"}
    # An own page is preferred to a free name before it
    taken["x--t-3", *scope] = page("t")
    assert _choose_slugs({slug: None}, scope, taken, "t") == {"x": "x--t-3"}
    # Two pages of one document never get the same name
    assert _choose_slugs({"x": None, "x--t": None}, scope, {("x", *scope): page("s")}, "t") == {
        "x": "x--t", "x--t": "x--t--t"}
    for name in _slug_choices("y" * 400, "a-long-type")[1:]:
        assert len(name) <= MAX_SLUG and "--a-long-type" in name


async def test_the_compiler_compares_only_with_pages_of_the_same_type(world):
    keys = {id_: key for key, id_ in world.id["page"].items()}
    a, b = world.id["department"]["A"], world.id["department"]["B"]
    async with async_session_factory() as db:
        for place, type_slug, expected in (
            (("department", a), S, {"as"}), (("department", a), T, {"at"}), (("department", b), T, {"bt"}),
            (("department", a), None, {"untyped"}), (("global", None), S, {"global"}), (("global", None), T, set()),
        ):
            condition = wiki_service.fitting(*place, type_slug)
            hits = await wiki_service.search_pages_semantic(db, [1.0] + [0.0] * 1535, condition, top_k=50)
            assert {keys[p.id] for p, _ in hits} == expected
            assert all(wiki_service.fits(p.knowledge_type_slugs, type_slug) for p, _ in hits)
        # A document of a department is not compared with global pages, which only admins may read
        assert await wiki_service.global_pages_for(db, world.id["document"]["as"]) is None
        assert await wiki_service.global_pages_for(db, world.id["document"]["nodept"]) is not None


async def change_type(world, key, type_):
    answer = await world.api("admin", "PATCH", f"/sources/{world.id['document'][key]}", json={
        "knowledge_type_id": str(world.id["type"][type_]),
    })
    assert answer.status_code == 200, answer.text


async def test_a_new_type_of_the_only_document_changes_the_page(world):
    await without_drafts()
    await change_type(world, "as", "t")
    assert (await world.page("as")).knowledge_type_slugs == [T]
    assert (await world.api("viewer", "GET", f"/wiki/pages/{world.slug('as')}")).status_code == 404


async def test_a_page_with_text_of_others_keeps_the_old_type_as_well(world):
    await without_drafts()
    second = await add_document(world, "A", "s")
    await commit(second, result(world.slug("as"), "More text " * 20))
    await change_type(world, "as", "t")
    assert sorted((await world.page("as")).knowledge_type_slugs) == [S, T]
    # When the second document follows, nothing of the old type is left
    world.id["document"]["second"] = second
    await change_type(world, "second", "t")
    assert (await world.page("as")).knowledge_type_slugs == [T]


async def test_a_page_edited_by_a_person_keeps_the_old_type_as_well(world):
    answer = await world.api("manager", "PUT", f"/wiki/pages/{world.slug('as')}", json={"content_md": "By hand"})
    assert answer.status_code == 200
    await change_type(world, "as", "t")
    assert sorted((await world.page("as")).knowledge_type_slugs) == [S, T]


async def test_no_change_of_type_while_the_document_is_compiled(world):
    async with async_session_factory() as db:
        (await db.get(Source, world.id["document"]["as"])).status = "processing"
        await db.commit()
    answer = await world.api("admin", "PATCH", f"/sources/{world.id['document']['as']}", json={
        "knowledge_type_id": str(world.id["type"]["t"]),
    })
    assert answer.status_code == 409


async def test_deleting_a_document(world):
    """`as` has its own page. The page of `bs` was edited by a person, and `at` also has pages of other types."""
    assert (await world.api("admin", "PUT", f"/wiki/pages/{world.slug('bs')}", json={"content_md": "By hand"})).is_success
    linking = (await world.page("mix")).content_md
    for key in ("as", "bs", "at"):
        assert (await world.api("admin", "DELETE", f"/sources/{world.id['document'][key]}")).status_code == 200
    assert await world.page("as") is None and await world.page("at") is None
    for key in ("bs", "mix", "untyped", "global"):
        page = await world.page(key)
        assert page.orphaned and page.source_ids == [], key
    assert (await world.page("mix")).content_md == linking
    index = (await world.api("lead", "GET", "/wiki/index", params=world.scope("A"))).text
    assert world.slug("as") not in index and world.slug("mix") in index


async def test_deleting_a_page_leaves_other_texts_alone(world):
    before = await world.page("mix")
    assert (await world.api("lead", "DELETE", f"/wiki/pages/{world.slug('as')}")).status_code == 200
    after = await world.page("mix")
    assert (after.content_md, after.version) == (before.content_md, before.version)
    assert len(await revisions(after.id)) == 1
    detail = (await world.api("lead", "GET", f"/wiki/pages/{world.slug('mix')}")).json()
    assert world.slug("as") not in str(detail)


async def test_moving_a_document_that_shares_pages(world):
    second = await add_document(world, "A", "s")
    await commit(second, result(world.slug("as"), "Shared text " * 20))
    async with async_session_factory() as db:
        # `lead` may put documents of type s in both departments
        db.add(AccessGrant(
            employee_id=world.id["person"]["lead"], department_id=world.id["department"]["B"],
            knowledge_type_id=world.id["type"]["s"], can_upload=True,
        ))
        await db.commit()
    path, body = f"/sources/{second}", {"department_ids": [str(world.id["department"]["B"])]}
    answer = await world.api("lead", "PATCH", path, json=body)
    assert answer.status_code == 409
    assert answer.json()["detail"]["pages"] == [{"slug": world.slug("as"), "title": "New title"}]
    async with async_session_factory() as db:
        assert (await db.execute(select(SourceDepartment.department_id).where(
            SourceDepartment.source_id == second))).scalar_one() == world.id["department"]["A"]

    answer = await world.api("lead", "PATCH", path, json={**body, "accept_shared_pages": True})
    assert answer.status_code == 200, answer.text
    page = await world.page("as")
    assert "Shared text" in page.content_md and second not in page.source_ids
    async with async_session_factory() as db:
        reasons = (await db.execute(select(AuditLog.reason).where(AuditLog.resource_id == str(second)))).scalars().all()
    assert any(f"text stays in: {world.slug('as')}" in r for r in reasons)
    assert world.jobs[-1][1] == str(second)


async def test_a_hidden_shared_page_is_not_named(world):
    """The text of `as` is also in a page with a second type, which `manager` may not see."""
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["mix"])
        page.source_ids = [*page.source_ids, world.id["document"]["as"]]
        grant = await db.get(AccessGrant, (
            world.id["person"]["manager"], world.id["department"]["B"], world.id["type"]["s"]))
        grant.can_upload = True
        await db.commit()
    answer = await world.api("manager", "PATCH", f"/sources/{world.id['document']['as']}", json={
        "department_ids": [str(world.id["department"]["B"])], "accept_shared_pages": True,
    })
    assert answer.status_code == 403 and "administrator" in answer.text and "mix" not in answer.text
