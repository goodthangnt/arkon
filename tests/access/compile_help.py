"""Runs the last step of the compiler, which writes the finished pages, without an AI."""

from sqlalchemy import select

from app.ai.mrp.pipeline import run_commit_phase
from app.ai.mrp.writer import PageWriteResult
from app.database import async_session_factory
from app.database.models import Source, SourceDepartment, WikiPage
from app.services import wiki_service


class Tracker:
    async def update(self, *_):
        pass


def result(slug, content, title="New title") -> PageWriteResult:
    return PageWriteResult(
        slug=slug, title=title, page_type="concept", action="CREATE", content_md=content, summary="Summary",
    )


async def add_document(world, departments, type_):
    async with async_session_factory() as db:
        source = Source(
            title="New document", status="processing", knowledge_type_id=world.id["type"][type_] if type_ else None,
        )
        db.add(source)
        await db.flush()
        for d in departments:
            db.add(SourceDepartment(source_id=source.id, department_id=world.id["department"][d]))
        await db.commit()
        return source.id


async def commit(source_id, *results):
    async with async_session_factory() as db:
        source = await db.get(Source, source_id)
        type_slug = await wiki_service.type_slug_of(db, source_id)
        return await run_commit_phase(db, source, list(results), None, None, None, type_slug, Tracker())


async def pages_like(slug) -> dict:
    async with async_session_factory() as db:
        rows = (await db.execute(select(WikiPage).where(WikiPage.slug.like(f"{slug}%")))).scalars()
        return {(p.slug, p.scope_id): p for p in rows}
