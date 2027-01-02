"""
Keeps the passages for search up to date.

A passage is written in the same transaction as the text it comes from, whoever changes
that text: a listener watches every flush. So a new text is found by its words at once, and
a removed one is not found any more. Vectors need the search model and follow within
minutes. As a second line of defence a passage counts only while its `owner_hash` equals
the `search_hash` that the database computes for its page or document.
"""

import asyncio
import hashlib
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from loguru import logger
from sqlalchemy import (
    Connection,
    delete,
    event,
    func,
    insert,
    inspect,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.ai.providers.base import EmbeddingProvider
from app.database.models import (
    EmbeddingJob,
    PassageVector,
    SearchPassage,
    Source,
    WikiPage,
)
from app.services.passage_split import Passage, split_text, without_links
from app.services.search_words import search_words
from app.services.wiki_service import RESERVED_SLUGS

SEARCH_ENGINE_KEY = "search_engine"
PASSAGES = "passages"

# The search model shares its graphics card with others and has run out of memory before
VECTORS_PER_REQUEST = 8
VECTORS_PER_ROUND = 64

WATCHED = {WikiPage: ("title", "summary", "content_md"), Source: ("title", "full_text")}


# ---------------------------------------------------------------------------
# Texts and words
# ---------------------------------------------------------------------------

def search_text(title: str, label: str, text: str) -> str:
    """What the words and the vector of a passage are made of."""
    return f"{title}\n{label}\n{without_links(text)}"


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _load(conn: Connection, model: type, owner_id: uuid.UUID):
    """(title, head, text, search_hash) of a page or document, or None."""
    if model is WikiPage:
        query = select(WikiPage.title, WikiPage.summary, WikiPage.content_md, WikiPage.search_hash).where(
            WikiPage.id == owner_id, WikiPage.slug.not_in(RESERVED_SLUGS))
    else:
        query = select(func.coalesce(Source.title, Source.file_name, ""), literal(""),
                       func.coalesce(Source.full_text, ""), Source.search_hash).where(Source.id == owner_id)
    return conn.execute(query).one_or_none()


def refresh_owner(conn: Connection, model: type, owner_id: uuid.UUID) -> None:
    """Write the passages of one page or document again. Unchanged ones keep their vector."""
    owner = SearchPassage.page_id if model is WikiPage else SearchPassage.source_id
    row = _load(conn, model, owner_id)
    if row is None:
        return
    title, head, text, owner_hash = row

    unused: dict[str, list[uuid.UUID]] = defaultdict(list)
    for passage_id, text_hash in conn.execute(
        select(SearchPassage.id, SearchPassage.text_hash).where(owner == owner_id)
    ):
        unused[text_hash].append(passage_id)

    new = []
    for position, passage in enumerate([Passage(0, 0, "", head), *split_text(text)]):
        text_hash = _md5(f"{title}\n{passage.label}\n{passage.text}")
        place = {"position": position, "start_char": passage.start, "end_char": passage.end, "owner_hash": owner_hash}
        if unused[text_hash]:
            conn.execute(update(SearchPassage).where(SearchPassage.id == unused[text_hash].pop()).values(**place))
        else:
            new.append({
                "id": uuid.uuid4(), owner.key: owner_id, **place, "label": passage.label, "text": passage.text,
                "words": search_words(search_text(title, passage.label, passage.text)), "text_hash": text_hash,
            })
    if gone := [i for ids in unused.values() for i in ids]:
        conn.execute(delete(SearchPassage).where(SearchPassage.id.in_(gone)))
    if new:
        conn.execute(insert(SearchPassage), new)


@event.listens_for(Session, "after_flush")
def _follow_changes(session: Session, _context) -> None:
    for item in {*session.new, *session.dirty}:
        fields = WATCHED.get(type(item))
        if fields and any(inspect(item).attrs[f].history.has_changes() for f in fields):
            refresh_owner(session.connection(), type(item), item.id)


def _current(model: type):
    owner = SearchPassage.page_id if model is WikiPage else SearchPassage.source_id
    return select(SearchPassage.id).where(
        owner == model.id, SearchPassage.owner_hash == model.search_hash,
    ).correlate(model).exists()


def _without_passages(model: type):
    query = select(model.id).where(~_current(model))
    return query.where(WikiPage.slug.not_in(RESERVED_SLUGS)) if model is WikiPage else query


async def refresh_missing(session: AsyncSession, seconds: float) -> int:
    """Split what has no current passages: everything after the first start, later only
    texts that were changed past the listener."""
    until, done = time.monotonic() + seconds, 0
    for model in (WikiPage, Source):
        for owner_id in (await session.execute(_without_passages(model))).scalars().all():
            if time.monotonic() > until:
                return done
            # The lock keeps a writer of the same text waiting, and it writes its own passages
            if await session.scalar(select(model.id).where(model.id == owner_id).with_for_update()):
                await session.run_sync(lambda s, m=model, o=owner_id: refresh_owner(s.connection(), m, o))
            await session.commit()
            done += 1
    return done


# ---------------------------------------------------------------------------
# Vectors
# ---------------------------------------------------------------------------

def _without_vector(spec_id: str):
    return ~select(PassageVector.passage_id).where(
        PassageVector.passage_id == SearchPassage.id, PassageVector.model_spec_id == spec_id,
    ).correlate(SearchPassage).exists()


async def count_without_vector(session: AsyncSession, spec_id: str) -> int:
    return await session.scalar(select(func.count()).select_from(SearchPassage).where(_without_vector(spec_id))) or 0


async def _store(session: AsyncSession, spec_id: str, vectors: dict[uuid.UUID, list[float]]) -> None:
    # A passage can disappear while its vector is computed
    there = (await session.execute(
        select(SearchPassage.id).where(SearchPassage.id.in_(vectors)).with_for_update(key_share=True)
    )).scalars().all()
    if there:
        await session.execute(pg_insert(PassageVector).on_conflict_do_nothing(), [
            {"passage_id": i, "model_spec_id": spec_id, "embedding": list(vectors[i])} for i in there
        ])
    await session.commit()


async def fill_vectors(
    session: AsyncSession, spec_id: str, provider: EmbeddingProvider, seconds: float,
    keep_going: Optional[Callable[[int], Awaitable[bool]]] = None,
) -> int:
    """Compute missing vectors for one model, in small requests, and store each round, so
    that an interrupted run goes on where it stopped. Returns how many were stored."""
    until, done = time.monotonic() + seconds, 0
    last = uuid.UUID(int=0)
    while time.monotonic() < until:
        rows = (await session.execute(
            select(SearchPassage.id, func.coalesce(WikiPage.title, Source.title, Source.file_name, ""),
                   SearchPassage.label, SearchPassage.text)
            .outerjoin(WikiPage, WikiPage.id == SearchPassage.page_id)
            .outerjoin(Source, Source.id == SearchPassage.source_id)
            .where(_without_vector(spec_id), SearchPassage.id > last)
            .order_by(SearchPassage.id).limit(VECTORS_PER_ROUND)
        )).all()
        await session.commit()  # no open transaction while waiting for the model
        if not rows:
            break
        last = rows[-1][0]
        for i in range(0, len(rows), VECTORS_PER_REQUEST):
            batch = rows[i:i + VECTORS_PER_REQUEST]
            vectors = await provider.embed_batch([search_text(*row[1:]) for row in batch])
            await _store(session, spec_id, {row[0]: v for row, v in zip(batch, vectors, strict=True)})
            done += len(batch)
        if keep_going and not await keep_going(done):
            break
        await asyncio.sleep(0)
    return done


async def remove_old_vectors(session: AsyncSession, active_spec_id: Optional[str]) -> int:
    """Delete vectors of models that are neither active nor the target of a running job.
    This also clears up after a job that was cancelled or failed."""
    keep = (await session.execute(
        select(EmbeddingJob.model_spec_id).where(EmbeddingJob.status.in_(("pending", "running")))
    )).scalars().all()
    result = await session.execute(
        delete(PassageVector).where(PassageVector.model_spec_id.not_in({*keep, active_spec_id or ""}))
    )
    await session.commit()
    return result.rowcount or 0  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Coverage and the switch between the former and the new search
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Coverage:
    texts: int            # pages and documents
    texts_missing: int
    passages: int
    vectors_missing: int

    @property
    def complete(self) -> bool:
        return self.passages > 0 and not self.texts_missing and not self.vectors_missing


async def coverage(session: AsyncSession, spec_id: Optional[str]) -> Coverage:
    missing = 0
    for model in (WikiPage, Source):
        missing += await session.scalar(select(func.count()).select_from(_without_passages(model).subquery())) or 0
    pages = await session.scalar(
        select(func.count()).select_from(WikiPage).where(WikiPage.slug.not_in(RESERVED_SLUGS))) or 0
    sources = await session.scalar(select(func.count()).select_from(Source)) or 0
    passages = await session.scalar(select(func.count()).select_from(SearchPassage)) or 0
    return Coverage(
        pages + sources, missing, passages,
        await count_without_vector(session, spec_id) if spec_id else passages,
    )


async def update_passages(session: AsyncSession, seconds: float = 50) -> None:
    """One run of the background job."""
    from app.ai.connection_check import safe_error
    from app.ai.registry import ProviderRegistry

    started = time.monotonic()
    if written := await refresh_missing(session, seconds):
        logger.info(f"passages: split {written} texts")
    registry = ProviderRegistry(session)
    spec_id = await registry.get_active_embedding_spec_id()
    await remove_old_vectors(session, spec_id)
    if not spec_id or not await count_without_vector(session, spec_id):
        return
    provider = await registry.get_embedding(task="document", spec_id=spec_id)
    try:
        done = await fill_vectors(session, spec_id, provider, seconds - (time.monotonic() - started))
        logger.info(f"passages: stored {done} vectors")
    except Exception as exc:
        await session.rollback()
        logger.warning(f"passages: the search model failed, the next run tries again: {safe_error(exc)}")
