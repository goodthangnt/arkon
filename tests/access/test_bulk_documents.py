"""What bulk actions on documents and the full wiki list rely on."""

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_factory
from app.database.models import Source, WikiPage
from app.services import wiki_service
from app.services.storage_service import storage_service
from tests.access.compile_help import add_document
from tests.access.world import SEES, marker

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def set_source(id_, **values):
    async with async_session_factory() as db:
        source = await db.get(Source, id_)
        for name, value in values.items():
            setattr(source, name, value)
        await db.commit()


async def indexes():
    async with async_session_factory() as db:
        return dict((await db.execute(
            select(WikiPage.scope_id, WikiPage.content_md).where(WikiPage.slug == wiki_service.INDEX_SLUG)
        )).tuples().all())


@pytest.mark.parametrize("person", ["admin", "manager", "lead", "contributor", "viewer"])
async def test_all_of_a_filter_are_the_editable_ones_of_the_list(world, person):
    await set_source(world.id["document"]["as"], status="error")
    filters = [{"status": "error"}, {"status": "awaiting_review"}, {"search": "ZQDOC"}, {"search": "nothing like it"}]
    filters += [{"department_id": str(id_)} for id_ in world.id["department"].values()]
    filters += [{"knowledge_type_id": str(id_)} for id_ in world.id["type"].values()]
    for params in filters:
        listed = (await world.api(person, "GET", "/sources", params={**params, "page_size": 500})).json()["items"]
        answer = await world.api(person, "GET", "/sources/selectable", params=params)
        assert answer.status_code == 200
        assert answer.json()["items"] == [
            {"id": i["id"], "title": i["title"], "status": i["status"]} for i in listed if i["can_edit"]
        ], params


async def test_a_failed_deletion_reports_it_and_keeps_the_files(world, monkeypatch):
    removed = []
    monkeypatch.setattr(storage_service, "delete_prefix", removed.append)
    id_ = world.id["document"]["as"]

    async def fail(_self):
        raise RuntimeError("the database went away")

    with monkeypatch.context() as broken:
        broken.setattr(AsyncSession, "commit", fail)
        with pytest.raises(RuntimeError):
            await world.api("admin", "DELETE", f"/sources/{id_}")
    assert not removed and await world.get(Source, id_)

    assert (await world.api("admin", "DELETE", f"/sources/{id_}")).status_code == 200
    assert removed == [f"sources/{id_}/"]


async def test_files_are_removed_only_after_the_document_is_gone(world, monkeypatch):
    id_, loop, seen = world.id["document"]["as"], asyncio.get_running_loop(), []

    def storage_is_down(_prefix):
        seen.append(asyncio.run_coroutine_threadsafe(world.get(Source, id_), loop).result(10))
        raise OSError("storage is down")

    monkeypatch.setattr(storage_service, "delete_prefix", storage_is_down)
    assert (await world.api("admin", "DELETE", f"/sources/{id_}")).status_code == 200
    assert seen == [None]


async def test_a_document_without_pages_leaves_the_index_alone(world, monkeypatch):
    id_ = await add_document(world, "A", "s")
    monkeypatch.setattr(wiki_service, "regenerate_index", lambda *_, **__: pytest.fail("nothing changed"))
    assert (await world.api("admin", "DELETE", f"/sources/{id_}")).status_code == 200


async def test_deletions_at_once_leave_a_correct_index(world):
    department, ids = world.id["department"]["A"], []
    for n in range(6):
        ids.append(await add_document(world, "A", "s"))
        async with async_session_factory() as db:
            db.add(WikiPage(
                slug=f"concept/bulk-{n}", title=f"Bulk {n}", content_md="Text", summary="", scope_type="department",
                scope_id=department, knowledge_type_slugs=[marker("type", "s").lower()], source_ids=[ids[n]],
            ))
            await db.commit()
    async with async_session_factory() as db:
        await wiki_service.regenerate_index(db, "department", department)
        await db.commit()
    assert "bulk-5" in (await indexes())[department]
    answers = await asyncio.wait_for(asyncio.gather(*(
        world.api("admin", "DELETE", f"/sources/{id_}") for id_ in [*ids, ids[0]]
    )), 30)
    assert sorted(a.status_code for a in answers) == [200] * 6 + [404]
    assert "bulk-" not in (await indexes())[department]


async def test_a_document_that_somebody_changed_is_not_deleted(world):
    id_ = world.id["document"]["as"]
    changes = [("awaiting_review", "ready"), ("rejected", "awaiting_review"), ("error", "pending")]
    for seen, now in changes:
        await set_source(id_, status=now)
        answer = await world.api("admin", "DELETE", f"/sources/{id_}", params={"seen_status": seen})
        assert answer.status_code == 409 and await world.get(Source, id_), (seen, now)
    # The compiler finished meanwhile: still the document that the person chose
    await set_source(id_, status="ready")
    answer = await world.api("admin", "DELETE", f"/sources/{id_}", params={"seen_status": "processing"})
    assert answer.status_code == 200


async def test_retry_of_failed_documents_only(world):
    id_ = world.id["document"]["as"]
    for status in ("plan_ready", "pending", "processing", "ready"):
        await set_source(id_, status=status)
        answer = await world.api("manager", "POST", f"/sources/{id_}/retry", params={"failed_only": True})
        assert answer.status_code == 409 and not world.jobs, status
    await set_source(id_, status="error", minio_key="key")
    answers = await asyncio.gather(*(
        world.api("manager", "POST", f"/sources/{id_}/retry", params={"failed_only": True}) for _ in range(3)
    ))
    assert sorted(a.status_code for a in answers) == [200, 409, 409] and len(world.jobs) == 1
    await set_source(id_, status="plan_ready")
    assert (await world.api("manager", "POST", f"/sources/{id_}/retry")).status_code == 200


async def test_every_visible_page_comes_once(world):
    now = datetime.now(timezone.utc)
    async with async_session_factory() as db:
        db.add_all(WikiPage(
            id=uuid.uuid4(), slug=f"concept/many-{n}", title=f"Many {n}", content_md="Text", summary="",
            scope_type="department", scope_id=world.id["department"]["A"], source_ids=[], updated_at=now,
            knowledge_type_slugs=[marker("type", "s").lower()],
        ) for n in range(600))
        await db.commit()
        total = (await db.execute(
            select(func.count()).select_from(WikiPage).where(WikiPage.slug.not_in(wiki_service.RESERVED_SLUGS))
        )).scalar()

    def key(page):
        return page["slug"], page["scope_id"]

    everything = [key(p) for p in (await world.api("admin", "GET", "/wiki/pages")).json()]
    assert len(everything) == len(set(everything)) == total
    parts = [key(p) for offset in (0, 500) for p in (
        await world.api("admin", "GET", "/wiki/pages", params={"limit": 500, "offset": offset})).json()]
    assert parts == everything
    manager = (await world.api("manager", "GET", "/wiki/pages")).json()
    assert len(manager) == 600 + len(SEES["manager"]["page"])
    assert not (await world.api("viewer", "GET", "/wiki/pages", params={"limit": 501})).is_success
