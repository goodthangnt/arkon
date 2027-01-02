"""
Search and reading with the rights of one person, for the chat, the checks and MCP.

Every query contains the rights itself. Nothing is found first and filtered afterwards,
so neither the number of hits nor their order tells anything about hidden texts.
"""

import uuid
from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Literal, Optional

from loguru import logger
from sqlalchemy import (
    Text,
    and_,
    bindparam,
    cast,
    func,
    literal,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.providers.base import EmbeddingProvider
from app.database.models import PassageVector, SearchPassage, Source, WikiPage
from app.services.access import Access, document_clause, find_page, page_clause
from app.services.passages import PASSAGES, SEARCH_ENGINE_KEY
from app.services.search_words import question_words
from app.services.wiki_links import LinkMask

CANDIDATES = 40
PER_OWNER = 3
# Usual constant of reciprocal rank fusion: places near the top differ little
RANK_OFFSET = 60


@dataclass(frozen=True)
class Hit:
    kind: Literal["page", "source"]
    owner_id: uuid.UUID
    title: str
    slug: Optional[str]          # of a wiki page
    label: str                   # headings above the passage
    text: str                    # links that the reader may not follow are masked
    start_char: int
    page_number: int             # of a document
    similarity: Optional[float]  # None when it has no vector yet or the search model failed


@dataclass(frozen=True)
class SearchResult:
    hits: list[Hit]
    words_only: bool  # the search model could not be used


async def uses_passages(session: AsyncSession) -> bool:
    from app.services.config_service import ConfigService

    return await ConfigService(session).get(SEARCH_ENGINE_KEY) == PASSAGES


def _visible(access: Access):
    """Ids of the passages that this person may see and that fit the current text."""
    return union_all(
        select(SearchPassage.id).join(WikiPage, and_(
            WikiPage.id == SearchPassage.page_id, WikiPage.search_hash == SearchPassage.owner_hash,
        )).where(page_clause(access, "view")),
        select(SearchPassage.id).join(Source, and_(
            Source.id == SearchPassage.source_id, Source.search_hash == SearchPassage.owner_hash,
        )).where(Source.status == "ready", document_clause(access, "view")),
    ).cte("visible").prefix_with("MATERIALIZED")


async def _by_words(session: AsyncSession, access: Access, question: str, limit: int) -> list[uuid.UUID]:
    """Rare words weigh more. They are counted only among visible passages."""
    words = question_words(question)
    if not words:
        return []
    visible = _visible(access)
    asked = func.unnest(cast(bindparam("words", words), ARRAY(Text))).table_valued("word").render_derived()
    # Postgres cannot estimate how many passages are visible. Left to itself it compares
    # every passage with every word, which takes seconds. OFFSET 0 and MATERIALIZED make
    # it look up each word in the index first and apply the rights to the result.
    one_word = select(SearchPassage.id).where(
        SearchPassage.words.contains(array([asked.c.word]))).offset(0).correlate(asked).lateral()
    with_word = select(one_word.c.id, asked.c.word).select_from(asked.join(one_word, true())).cte(
        "with_word").prefix_with("MATERIALIZED")
    found = select(with_word).join(visible, visible.c.id == with_word.c.id).cte(
        "found").prefix_with("MATERIALIZED")
    total = select(func.count()).select_from(visible).scalar_subquery()
    n = func.count()
    weight = select(
        found.c.word, func.ln(1 + (total - n + 0.5) / (n + 0.5)).label("weight"),
    ).group_by(found.c.word).cte("weight")
    score = func.sum(weight.c.weight)
    return list((await session.execute(
        select(found.c.id).join(weight, weight.c.word == found.c.word)
        .group_by(found.c.id).order_by(score.desc(), found.c.id).limit(limit)
    )).scalars().all())


async def _by_meaning(
    session: AsyncSession, access: Access, vector: list[float], spec_id: str, limit: int
) -> dict[uuid.UUID, float]:
    visible = _visible(access)
    # Compares every visible passage. An index would be searched before the rights
    # apply, and a reader with few rights could miss a good passage
    distance = PassageVector.embedding.cosine_distance(vector)
    rows = await session.execute(
        select(PassageVector.passage_id, 1 - distance)
        .join(visible, visible.c.id == PassageVector.passage_id)
        .where(PassageVector.model_spec_id == spec_id)
        .order_by(distance, PassageVector.passage_id).limit(limit)
    )
    return {passage_id: float(similarity) for passage_id, similarity in rows}


def merge(*rankings: list) -> list:
    """Reciprocal rank fusion: what several searches place high comes first."""
    scores: dict = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1 / (RANK_OFFSET + rank + 1)
    return sorted(scores, key=lambda item: -scores[item])


async def search(
    session: AsyncSession, access: Access, question: str, limit: int = 10,
    provider: Optional[EmbeddingProvider] = None, by_meaning: bool = True,
) -> SearchResult:
    """The best passages, at most three of one page or document.

    `provider` replaces the active search model, for example for confidential text that
    only an in-house model may read; with `by_meaning=False` no model is asked at all.
    """
    from app.ai.connection_check import describe_failure
    from app.ai.registry import ProviderRegistry

    question = question.strip()
    if not question:
        return SearchResult([], False)
    vector: Optional[list[float]] = None
    spec_id = None
    if by_meaning:
        try:
            provider = provider or await ProviderRegistry(session).get_embedding(task="search_query")
            spec_id = provider.config.extra.get("spec_id")
            await session.commit()  # no database connection is held while the model works
            vector = await provider.embed(question)
        except Exception as exc:
            # The message of the service could repeat the question
            logger.warning(f"search: words only, because the search model failed: {describe_failure(exc, detail_allowed=False)}")

    candidates = max(CANDIDATES, limit * 2)
    words = await _by_words(session, access, question, candidates)
    meaning = await _by_meaning(session, access, vector, spec_id, candidates) if vector and spec_id else {}
    hits = await _load_hits(session, access, merge(list(meaning), words), limit, meaning)
    return SearchResult(hits, by_meaning and vector is None)


async def _load_hits(
    session: AsyncSession, access: Access, ranked: list[uuid.UUID], limit: int, similarity: dict[uuid.UUID, float]
) -> list[Hit]:
    rows = (await session.execute(
        select(SearchPassage, WikiPage.slug, WikiPage.title, WikiPage.scope_id,
               func.coalesce(Source.title, Source.file_name, Source.url, literal("")), Source.page_offsets)
        .outerjoin(WikiPage, WikiPage.id == SearchPassage.page_id)
        .outerjoin(Source, Source.id == SearchPassage.source_id)
        .where(SearchPassage.id.in_(ranked))
    )).all()
    found = {row[0].id: row for row in rows}
    hits: list[tuple[Hit, Optional[uuid.UUID]]] = []
    taken: dict[uuid.UUID, int] = {}
    for passage_id in ranked:
        if passage_id not in found:  # deleted since the search
            continue
        passage, slug, page_title, scope_id, source_title, offsets = found[passage_id]
        owner_id = passage.page_id or passage.source_id
        if taken.get(owner_id, 0) >= PER_OWNER:
            continue
        taken[owner_id] = taken.get(owner_id, 0) + 1
        hits.append((Hit(
            kind="page" if passage.page_id else "source", owner_id=owner_id,
            title=page_title if passage.page_id else source_title, slug=slug, label=passage.label,
            text=passage.text, start_char=passage.start_char,
            page_number=max(1, bisect_right(offsets or [0], passage.start_char)),
            similarity=similarity.get(passage_id),
        ), scope_id))
        if len(hits) == limit:
            break
    mask = await LinkMask.load(session, access, [hit.text for hit, _ in hits if hit.kind == "page"])
    return [
        replace(hit, text=mask.show(hit.owner_id, scope_id, hit.text)) if hit.kind == "page" else hit
        for hit, scope_id in hits
    ]


async def read_page(session: AsyncSession, access: Access, slug: str) -> Optional[tuple[WikiPage, str]]:
    """A wiki page and its text for this reader. Hidden and missing pages are the same: None."""
    page = await find_page(session, access, slug)
    if page is None:
        return None
    mask = await LinkMask.load(session, access, [page.content_md])
    return page, mask.show(page.id, page.scope_id, page.content_md)
