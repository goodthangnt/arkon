"""Two pieces of work on the same page at the same time: the second waits, and nothing is lost."""

import asyncio

import pytest
from sqlalchemy import select

from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import Source, WikiPage
from app.services import wiki_service
from tests.access.compile_help import add_document, commit, pages_like, result
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")

S, T = marker("type", "s").lower(), marker("type", "t").lower()
NEW = "Text of the second document. " * 10


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    async def get_llm(_self):
        return None

    monkeypatch.setattr(ProviderRegistry, "get_llm", get_llm)


async def retype(db, world):
    source = await db.get(Source, world.id["document"]["as"])
    source.knowledge_type_id = world.id["type"]["t"]
    await db.flush()
    await wiki_service.retype_source_pages(db, source.id, S, T)


async def detach(db, world):
    await wiki_service.detach_source_from_wiki(db, world.id["document"]["as"], S)


def check(work, pages, second):
    """The new text is there, for readers of type s and nobody else."""
    [page] = [p for p in pages.values() if "second document" in p.content_md]
    assert second in page.source_ids and S in page.knowledge_type_slugs
    if work is retype:
        # Text of the first document is protected by its new type everywhere
        assert all(T in p.knowledge_type_slugs for p in pages.values() if "Text of zq" in p.content_md)


@pytest.mark.parametrize("work", [retype, detach])
async def test_the_compiler_waits_for_a_change(world, work):
    second = await add_document(world, "A", "s")
    async with async_session_factory() as db:
        await work(db, world)
        task = asyncio.create_task(commit(second, result(world.slug("as"), NEW)))
        await asyncio.sleep(0.5)
        assert not task.done()
        await db.commit()
    await asyncio.wait_for(task, 20)
    check(work, await pages_like(world.slug("as")), second)


@pytest.mark.parametrize("work", [retype, detach])
async def test_a_change_waits_for_the_compiler(world, work):
    second = await add_document(world, "A", "s")

    async def change():
        async with async_session_factory() as db:
            await work(db, world)
            await db.commit()

    async with async_session_factory() as db:
        # What the compiler does in its last transaction
        page = await db.get(WikiPage, world.id["page"]["as"])
        await wiki_service.lock_pages(db, [(page.slug, page.scope_type, page.scope_id)])
        await wiki_service.apply_update(db, page, f"{page.content_md}\n{NEW}", "", page.title, S, second)
        task = asyncio.create_task(change())
        await asyncio.sleep(0.5)
        assert not task.done()
        await db.commit()
    await asyncio.wait_for(task, 20)
    pages = await pages_like(world.slug("as"))
    check(work, pages, second)
    [page] = pages.values()
    if work is retype:
        assert sorted(page.knowledge_type_slugs) == [S, T]
    else:
        assert page.source_ids == [second]


async def test_many_at_once_do_not_block_each_other(world):
    documents = [await add_document(world, "AB", t) for t in "ststst"]

    async def change():
        async with async_session_factory() as db:
            await retype(db, world)
            await db.commit()

    await asyncio.wait_for(asyncio.gather(change(), *(
        commit(d, result(world.slug("as"), f"Fact {i} of type {'st'[i % 2]}. " * 10), result("concept/z", f"Z{i} " * 40))
        for i, d in enumerate(documents)
    )), 40)
    async with async_session_factory() as db:
        pages = (await db.execute(select(WikiPage))).scalars().all()
    for i, document in enumerate(documents):
        with_fact = [p for p in pages if f"Fact {i} of" in p.content_md]
        assert len(with_fact) == 2  # one for each department
        for page in with_fact:
            assert document in page.source_ids and "st"[i % 2] in {k for k in "st" if marker("type", k).lower() in page.knowledge_type_slugs}
            others = [t for t in "st" if f"of type {t}" in page.content_md]
            assert others == ["st"[i % 2]]
