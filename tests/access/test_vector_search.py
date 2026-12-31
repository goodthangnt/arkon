"""The best visible hit is found although hundreds of hidden ones are closer to the question."""

import math

import pytest
from sqlalchemy import text

from app.database import async_session_factory
from app.database.models import (
    Source,
    SourceChunkEmbedding1536,
    SourceDepartment,
    WikiPage,
    WikiPageEmbedding1536,
)
from app.services import wiki_service
from app.services.access import access_of, document_clause, page_clause
from tests.access.world import SPEC, VECTOR, marker

pytestmark = pytest.mark.asyncio(loop_scope="session")

HIDDEN = 600


def turned(angle: float, axis: int) -> list[float]:
    vector = [0.0] * 1536
    vector[0], vector[1 + axis % 1500] = math.cos(angle), math.sin(angle)
    return vector


async def test_a_narrow_right_still_finds_its_page_and_document(world):
    place = {"scope_type": "department", "scope_id": world.id["department"]["B"]}
    async with async_session_factory() as db:
        await db.execute(text("DELETE FROM wiki_page_embeddings_1536"))
        await db.execute(text("DELETE FROM source_chunk_embeddings_1536"))
        pages = [
            WikiPage(slug=f"concept/n{i}", title="x", knowledge_type_slugs=[marker("type", "t").lower()], **place)
            for i in range(HIDDEN)
        ]
        sources = [
            Source(title="x", status="ready", preserve_verbatim=True, knowledge_type_id=world.id["type"]["t"])
            for _ in range(HIDDEN)
        ]
        db.add_all([*pages, *sources])
        await db.flush()

        def chunk(source_id, vector):
            return SourceChunkEmbedding1536(
                source_id=source_id, chunk_index=0, model_spec_id=SPEC.id, start_char=0, end_char=1, text="x",
                content_hash="x", embedding=vector,
            )
        for i, (page, source) in enumerate(zip(pages, sources)):
            db.add(SourceDepartment(source_id=source.id, department_id=place["scope_id"]))
            db.add(WikiPageEmbedding1536(
                page_id=page.id, model_spec_id=SPEC.id, content_hash="x", embedding=turned(0.1 + i / 10_000, i)))
            db.add(chunk(source.id, turned(0.1 + i / 10_000, i)))
        db.add(WikiPageEmbedding1536(
            page_id=world.id["page"]["as"], model_spec_id=SPEC.id, content_hash="x", embedding=turned(0.9, 1499)))
        db.add(chunk(world.id["document"]["as"], turned(0.9, 1499)))
        await db.commit()

    access = access_of(await world.employee("viewer"))
    async with async_session_factory() as db:
        # With so few rows the planner would not use the index, which does not reach every row
        await db.execute(text("ANALYZE wiki_page_embeddings_1536"))
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        pages = await wiki_service.search_pages_semantic(db, VECTOR, page_clause(access, "view"), top_k=5)
        chunks = await wiki_service.search_source_chunks_semantic(db, VECTOR, document_clause(access, "view"), top_k=5)
        assert [p.id for p, _ in pages] == [world.id["page"]["as"]]
        assert [s.id for s, *_ in chunks] == [world.id["document"]["as"]]
    found = await world.tool("viewer", "search_wiki", query="x", top_k=5)
    assert world.slug("as") in found and marker("document", "as") in found
