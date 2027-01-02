"""
Wiki Service — CRUD, semantic search, and wikilink graph for WikiPage.

The wiki is the LLM-compiled knowledge layer. It replaces chunk-based RAG.
Each page is markdown that may contain `[[slug]]` wikilinks; after every
upsert, refresh_links() re-parses the content and rewrites the wiki_links
edge table so 1-2 hop graph queries (backlinks, neighborhood) stay fast in
PostgreSQL — no separate graph DB needed.

Every page belongs to a scope, a department or global. Functions that answer a
reader take an Access or a condition made from it (app/services/access.py);
functions of the compiler take scope and knowledge type.
"""

import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from loguru import logger
from sqlalchemy import ARRAY, Text, and_, cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.database.models import (
    KnowledgeType,
    Source,
    SourceCompilationPlan,
    SourceDepartment,
    WikiLink,
    WikiPage,
    WikiPageDraft,
    WikiPageRevision,
)
from app.services.access import (
    RESERVED_SLUGS,
    UNTYPED,
    Access,
    page_clause,
    types_within,
)

# Reserved page slugs — these are regular WikiPage rows but treated specially.
INDEX_SLUG = "_index"
LOG_SLUG = "_log"
HOT_SLUG = "_hot"

# Recognized page types — used for filtering and prompt hints to the compiler.
PAGE_TYPES = {"entity", "concept", "source", "topic", "index", "log", "hot"}

# `[[slug]]` or `[[slug|display text]]` — captures the slug only.
WIKILINK_RE = re.compile(r"\[\[([^\]\|]+)(?:\|(?:(?!\]\]|\[\[)[\s\S])*)?]]")


# ---------------------------------------------------------------------------
# Scope filter helper
# ---------------------------------------------------------------------------

def _scope_filter(scope_type: str = "global", scope_id: Optional[uuid.UUID] = None):
    """Return SQLAlchemy WHERE clauses for exact scope filtering."""
    if scope_id:
        return and_(WikiPage.scope_type == scope_type, WikiPage.scope_id == scope_id)
    return and_(WikiPage.scope_type == scope_type, WikiPage.scope_id.is_(None))


def fitting(scope_type: str, scope_id: Optional[uuid.UUID], type_slug: Optional[str]):
    """Condition: pages of a scope that a document of this type may be compared and merged with."""
    return and_(_scope_filter(scope_type, scope_id), types_within([type_slug or UNTYPED]))


def fits(type_slugs: list[str], type_slug: Optional[str]) -> bool:
    """Equal to the type part of `fitting`, for a loaded page."""
    return bool(type_slugs) and set(type_slugs) <= {type_slug or UNTYPED}


async def lock_pages(session: AsyncSession, keys: list[tuple[str, str, Optional[uuid.UUID]]]) -> None:
    """Lock pages (slug, scope type, scope id), and the index of their scopes, until the
    transaction ends.

    Everything that merges, retypes or detaches pages takes these locks in the same
    order, so that two of them can never wait for each other. The lock on the index
    lets only one of them work in a scope at a time.
    """
    names = {f"{slug}:{st}:{sid}" for slug, st, sid in keys} | {f"_index:{st}:{sid}" for _, st, sid in keys}
    ids = (await session.execute(
        select(func.hashtext(func.unnest(cast(sorted(names), ARRAY(Text)))))
    )).scalars().all()
    for lock_id in sorted(set(ids)):
        await session.execute(select(func.pg_advisory_xact_lock(lock_id)))


class PageChangedError(ValueError):
    def __init__(self):
        super().__init__("The page changed in the meantime. Reload it and try again.")


async def lock_for_change(session: AsyncSession, page: WikiPage) -> None:
    """Lock a page that the caller has checked the rights for, and read it again.

    If the page got another type or department since that check, the check is
    void: the new text could reach people without a right for it.
    """
    def place():
        return page.scope_type, page.scope_id, frozenset(page.knowledge_type_slugs or ())

    checked = place()
    await lock_pages(session, [(page.slug, page.scope_type, page.scope_id)])
    found = (await session.execute(
        select(WikiPage).where(WikiPage.id == page.id).execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if found is None or place() != checked:
        raise PageChangedError()


# ---------------------------------------------------------------------------
# Wikilink parsing & graph maintenance
# ---------------------------------------------------------------------------

def check_new_slug(slug: str) -> None:
    """Refuse a slug that a person chose for a new page and that has a special meaning."""
    # "restricted/" marks links that a reader may not see
    if not slug or slug in RESERVED_SLUGS or slug.startswith("restricted/") or any(c.isspace() for c in slug):
        raise ValueError(f"Invalid slug for new page: '{slug}'")


def extract_wikilinks(content_md: str) -> list[str]:
    """Return the list of slugs referenced by `[[slug]]` patterns, deduped."""
    if not content_md:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for match in WIKILINK_RE.finditer(content_md):
        slug = match.group(1).strip()
        if slug and slug not in seen:
            seen.add(slug)
            out.append(slug)
    return out


async def refresh_links(
    session: AsyncSession,
    from_page_id: uuid.UUID,
    from_slug: str,
    content_md: str,
) -> None:
    """
    Replace all outgoing edges from the page identified by `from_page_id` with
    wikilinks parsed from its current `content_md`. Self-links (matching the
    page's own slug) are dropped to keep the graph sane.
    """
    await session.execute(
        delete(WikiLink).where(WikiLink.from_page_id == from_page_id)
    )
    targets = [s for s in extract_wikilinks(content_md) if s != from_slug]
    if not targets:
        return
    await session.execute(
        pg_insert(WikiLink)
        .values([{"from_page_id": from_page_id, "to_slug": t} for t in targets])
        .on_conflict_do_nothing()
    )


def visible_edges(access: Access):
    """Links between two pages that the reader may both see, as a subquery.

    The target is the page with that slug in the scope of the origin, or a global one.
    """
    origin, target = aliased(WikiPage), aliased(WikiPage)
    return (
        select(
            origin.id.label("from_id"), origin.slug.label("from_slug"),
            target.id.label("to_id"), target.slug.label("to_slug"),
        )
        .select_from(WikiLink)
        .join(origin, origin.id == WikiLink.from_page_id)
        .join(target, and_(
            target.slug == WikiLink.to_slug,
            or_(
                and_(target.scope_type == origin.scope_type, target.scope_id.is_not_distinct_from(origin.scope_id)),
                target.scope_type == "global",
            ),
        ))
        .where(page_clause(access, "view", origin), page_clause(access, "view", target))
        .distinct()
        .subquery()
    )


async def get_backlinks(session: AsyncSession, access: Access, page: WikiPage) -> list[str]:
    """Slugs of visible pages that link to `page`."""
    edges = visible_edges(access)
    return sorted(set((await session.execute(
        select(edges.c.from_slug).where(edges.c.to_id == page.id)
    )).scalars()))


async def get_outlinks(session: AsyncSession, access: Access, page: WikiPage) -> list[str]:
    """Slugs of visible pages that `page` links to."""
    edges = visible_edges(access)
    return sorted(set((await session.execute(
        select(edges.c.to_slug).where(edges.c.from_id == page.id)
    )).scalars()))


async def get_neighborhood(session: AsyncSession, access: Access, page: WikiPage, depth: int = 1) -> dict:
    """Nodes (slug, title, page_type) and links within `depth` hops, in both directions.

    Hidden pages are left out before walking, so they never connect two visible ones.
    """
    edges = visible_edges(access)
    found, new = {page.id}, {page.id}
    for _ in range(max(1, min(depth, 3))):  # 3 hops keep the queries cheap
        rows = await session.execute(
            select(edges.c.from_id, edges.c.to_id).where(or_(edges.c.from_id.in_(new), edges.c.to_id.in_(new)))
        )
        new = {id_ for row in rows for id_ in row} - found
        if not new:
            break
        found |= new
    nodes = (await session.execute(
        select(WikiPage.slug, WikiPage.title, WikiPage.page_type).where(WikiPage.id.in_(found))
    )).all()
    links = (await session.execute(
        select(edges.c.from_slug, edges.c.to_slug).where(edges.c.from_id.in_(found), edges.c.to_id.in_(found))
    )).all()
    return {
        "nodes": [{"slug": n.slug, "title": n.title, "page_type": n.page_type} for n in nodes],
        "edges": [{"from": e.from_slug, "to": e.to_slug} for e in links],
    }


# ---------------------------------------------------------------------------
# Page CRUD
# ---------------------------------------------------------------------------

async def get_page_by_slug(
    session: AsyncSession,
    slug: str,
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
) -> Optional[WikiPage]:
    """Fetch a page by slug within one scope. No right is checked; readers use `access.find_page`."""
    return (await session.execute(
        select(WikiPage).where(WikiPage.slug == slug, _scope_filter(scope_type, scope_id))
    )).scalars().first()


async def type_slug_of(session: AsyncSession, source_id: uuid.UUID) -> Optional[str]:
    """The slug of the document's knowledge type as it is stored now."""
    return (await session.execute(
        select(KnowledgeType.slug).join(Source, Source.knowledge_type_id == KnowledgeType.id)
        .where(Source.id == source_id)
    )).scalar()


async def global_pages_for(session: AsyncSession, source_id: uuid.UUID):
    """Condition for the global pages that may be read while a document is compiled.

    None for a document with a department: global pages are for admins only, so
    their text must not get into pages of a department.
    """
    in_department = (await session.execute(
        select(SourceDepartment.source_id).where(SourceDepartment.source_id == source_id).limit(1)
    )).first()
    if in_department:
        return None
    return fitting("global", None, await type_slug_of(session, source_id))


async def get_page_where(session: AsyncSession, slug: str, condition) -> Optional[WikiPage]:
    """The page with this slug that meets `condition`; nothing without a condition."""
    if condition is None:
        return None
    return (await session.execute(select(WikiPage).where(WikiPage.slug == slug, condition))).scalars().first()


async def list_pages(
    session: AsyncSession,
    access: Access,
    page_type: Optional[str] = None,
    knowledge_type_slug: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[WikiPage]:
    """Pages the reader may see, newest first."""
    stmt = (
        select(WikiPage)
        .where(page_clause(access, "view"))
        .order_by(WikiPage.updated_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if page_type:
        stmt = stmt.where(WikiPage.page_type == page_type)
    if knowledge_type_slug:
        stmt = stmt.where(WikiPage.knowledge_type_slugs.any(knowledge_type_slug))  # type: ignore[arg-type]
    if query:
        fields = [WikiPage.title.ilike(f"%{query}%"), WikiPage.slug.ilike(f"%{query}%")]
        if access.is_admin:
            # The stored text contains links that others get masked. A hit on one
            # of those words would tell that a hidden page exists.
            fields.append(WikiPage.content_md.ilike(f"%{query}%"))
        stmt = stmt.where(or_(*fields))
    return list((await session.execute(stmt)).scalars().all())


def _exact_distance(embedding, query_embedding: list[float]):
    """Distance in a form that the vector index does not match, so that every row is compared.

    The index is searched first and the condition applied afterwards, and it does not
    reach every row. A reader with few rights could get no hit although a good one
    exists. Comparing only the rows that meet the condition is exact, and fast for
    some ten thousand rows. Far above that, measure again.
    """
    return embedding.cosine_distance(query_embedding) + 0


async def search_pages_semantic(
    session: AsyncSession,
    query_embedding: list[float],
    condition,
    top_k: int = 10,
    spec_id: Optional[str] = None,
) -> list[tuple[WikiPage, float]]:
    """
    Cosine-similarity search over the wiki pages that meet `condition`: `page_clause`
    for a reader, `fitting` for the compiler.

    Embeddings live in per-dimension tables (`wiki_page_embeddings_<dim>`).
    The active embedding model spec determines which table to query and which
    `model_spec_id` rows to filter to. Pass `spec_id` explicitly to override —
    only used by tests and internal tooling.

    Returns (page, similarity) pairs sorted by similarity descending. Returns
    an empty list if no active embedding model is configured.
    """
    from app.ai.embedding_catalog import get_spec
    from app.ai.registry import ProviderRegistry
    from app.database.models import get_embedding_model_for_dim

    if spec_id is None:
        registry = ProviderRegistry(session)
        spec_id = await registry.get_active_embedding_spec_id()
    if not spec_id:
        return []

    spec = get_spec(spec_id)
    Emb = get_embedding_model_for_dim(spec.dimension)
    result = await session.execute(
        select(
            WikiPage,
            (1 - Emb.embedding.cosine_distance(query_embedding)).label("similarity"),
        )
        .join(Emb, Emb.page_id == WikiPage.id)
        .where(Emb.model_spec_id == spec.id, WikiPage.slug.not_in(RESERVED_SLUGS), condition)
        .order_by(_exact_distance(Emb.embedding, query_embedding))
        .limit(top_k)
    )
    return [(row[0], float(row[1])) for row in result.all()]


async def search_source_chunks_semantic(
    session: AsyncSession,
    query_embedding: list[float],
    condition,
    top_k: int = 10,
    spec_id: Optional[str] = None,
):
    """
    Cosine-similarity search over verbatim source chunk embeddings of the documents
    that meet `condition`, normally `document_clause`.

    Mirrors `search_pages_semantic` but over `source_chunk_embeddings_<dim>`
    (raw, never-rewritten slices of preserve_verbatim sources). Lets high-fidelity
    docs (decrees, gazettes) be retrieved in the same semantic pool as wiki pages.

    Returns (Source, chunk_row, similarity) tuples sorted by similarity desc.
    Returns [] if no active embedding model is configured.
    """
    from app.ai.embedding_catalog import get_spec
    from app.ai.registry import ProviderRegistry
    from app.database.models import get_source_chunk_embedding_model_for_dim

    if spec_id is None:
        registry = ProviderRegistry(session)
        spec_id = await registry.get_active_embedding_spec_id()
    if not spec_id:
        return []

    spec = get_spec(spec_id)
    Emb = get_source_chunk_embedding_model_for_dim(spec.dimension)
    result = await session.execute(
        select(
            Source,
            Emb,
            (1 - Emb.embedding.cosine_distance(query_embedding)).label("similarity"),
        )
        .join(Source, Source.id == Emb.source_id)
        .where(
            Emb.model_spec_id == spec.id,
            Source.preserve_verbatim.is_(True),
            Source.status == "ready",
            condition,
        )
        .order_by(_exact_distance(Emb.embedding, query_embedding))
        .limit(top_k)
    )
    return [(row[0], row[1], float(row[2])) for row in result.all()]


# ---------------------------------------------------------------------------
# Compiler ops application
# ---------------------------------------------------------------------------

async def apply_create(
    session: AsyncSession,
    slug: str,
    title: str,
    page_type: str,
    content_md: str,
    summary: str,
    knowledge_type_slugs: list[str],
    source_ids: list[uuid.UUID],
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
    status: str = "seed",
    change_type: str = "agent_compile",
    changed_by_id: Optional[uuid.UUID] = None,
    draft_id: Optional[uuid.UUID] = None,
    change_note: Optional[str] = None,
) -> WikiPage:
    """Insert a new page in the given scope. Conflicts raise — caller should use update.

    `change_type` must tell what a person wrote: such a page is never deleted or
    shown to others because a document changes.
    """
    page = WikiPage(
        slug=slug,
        title=title,
        status=status,
        content_md=content_md,
        summary=summary,
        knowledge_type_slugs=list(knowledge_type_slugs or [UNTYPED]),
        source_ids=list(source_ids or []),
        scope_type=scope_type,
        scope_id=scope_id,
        version=1,
    )
    session.add(page)
    await session.flush()
    await refresh_links(session, page.id, slug, content_md)
    session.add(WikiPageRevision(
        page_id=page.id, version=page.version,
        content_md=content_md, change_type=change_type,
        changed_by_id=changed_by_id, draft_id=draft_id, change_note=change_note,
    ))
    return page


async def apply_update(
    session: AsyncSession,
    page: WikiPage,
    new_content_md: str,
    summary: str,
    title: str,
    type_slug: Optional[str],
    source_id: uuid.UUID,
    status: Optional[str] = None,
) -> WikiPage:
    """Write the text of a document into an existing page and raise its version.

    The page must have the type of the document. Otherwise its readers would lose
    it, or see text they have no right for.
    """
    if not fits(page.knowledge_type_slugs, type_slug):
        raise ValueError(f"The wiki page '{page.slug}' belongs to another knowledge type")
    page.content_md = new_content_md
    page.title = title
    page.summary = summary
    if status is not None:
        page.status = status
    if source_id not in (page.source_ids or []):
        page.source_ids = [*(page.source_ids or []), source_id]
    page.orphaned = False
    page.version = (page.version or 1) + 1
    await session.flush()
    await refresh_links(session, page.id, page.slug, new_content_md)
    session.add(WikiPageRevision(
        page_id=page.id, version=page.version,
        content_md=new_content_md, change_type="agent_compile",
    ))
    return page


# ---------------------------------------------------------------------------
# Reserved pages: _index and _log
# ---------------------------------------------------------------------------

async def render_index(session: AsyncSession, condition) -> str:
    """The catalog of all pages that meet `condition`, grouped by page type."""
    rows = (await session.execute(
        select(WikiPage.slug, WikiPage.title, WikiPage.page_type, WikiPage.summary)
        .where(WikiPage.slug.not_in(RESERVED_SLUGS), condition)
        .order_by(WikiPage.page_type, WikiPage.title)
    )).all()

    by_type: dict[str, list[tuple[str, str, str]]] = {}
    for r in rows:
        by_type.setdefault(r.page_type, []).append((r.slug, r.title, r.summary or ""))

    lines = ["# Wiki Index", ""]
    if not by_type:
        lines.append("_(empty — no pages yet)_")
    else:
        for ptype in sorted(by_type.keys()):
            lines.append(f"## {ptype.capitalize()}")
            lines.append("")
            for slug, title, summary in by_type[ptype]:
                summary_part = f" — {summary}" if summary else ""
                lines.append(f"- [[{slug}|{title}]]{summary_part}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def regenerate_index(
    session: AsyncSession,
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
) -> WikiPage:
    """Rebuild the stored `_index` page of a scope. It names every page, so only
    admins and the compiler may read it; others get `render_index`."""
    new_md = await render_index(session, _scope_filter(scope_type, scope_id))
    page = await get_page_by_slug(session, INDEX_SLUG, scope_type=scope_type, scope_id=scope_id)
    if page is None:
        page = WikiPage(
            slug=INDEX_SLUG,
            title="Wiki Index",
            content_md=new_md,
            summary="Catalog of all wiki pages",
            knowledge_type_slugs=[],
            source_ids=[],
            scope_type=scope_type,
            scope_id=scope_id,
        )
        session.add(page)
    else:
        page.content_md = new_md
        page.version = (page.version or 1) + 1
    await session.flush()
    return page


async def append_log(
    session: AsyncSession,
    entry: str,
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
) -> WikiPage:
    """
    Append a timestamped line to the `_log` page within the given scope.
    """
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    line = f"## [{ts}] {entry.strip()}"
    page = await get_page_by_slug(session, LOG_SLUG, scope_type=scope_type, scope_id=scope_id)
    if page is None:
        page = WikiPage(
            slug=LOG_SLUG,
            title="Wiki Log",
            content_md=f"# Wiki Log\n\n{line}\n",
            summary="Chronological activity log",
            knowledge_type_slugs=[],
            source_ids=[],
            scope_type=scope_type,
            scope_id=scope_id,
        )
        session.add(page)
    else:
        existing = page.content_md or "# Wiki Log\n"
        if "_(empty" in existing:
            existing = "# Wiki Log\n"
        page.content_md = existing.rstrip() + f"\n\n{line}\n"
        page.version = (page.version or 1) + 1
    await session.flush()
    return page


# ---------------------------------------------------------------------------
# Deleting pages, and pages whose documents change
# ---------------------------------------------------------------------------

async def delete_page(session: AsyncSession, page: WikiPage) -> None:
    """Delete a page and its own links. The text of pages that link to it stays as it
    is; their links are dead until a page with this slug exists again."""
    await session.delete(page)
    await session.flush()


async def _lock_pages_of(session: AsyncSession, source_id: uuid.UUID) -> list[WikiPage]:
    """The pages with text of a document, locked and read again after the lock."""
    pages = select(WikiPage).where(WikiPage.source_ids.any(source_id))  # type: ignore[arg-type]
    keys = [(p.slug, p.scope_type, p.scope_id) for p in (await session.execute(pages)).scalars()]
    if not keys:
        return []
    await lock_pages(session, keys)
    return list((await session.execute(pages.execution_options(populate_existing=True))).scalars())


async def _edited_by_people(session: AsyncSession, pages: list[WikiPage]) -> set[uuid.UUID]:
    """Ids of the pages that contain more than compiled text."""
    return set((await session.execute(
        select(WikiPageRevision.page_id).where(
            WikiPageRevision.page_id.in_([p.id for p in pages]),
            WikiPageRevision.change_type != "agent_compile",
        )
    )).scalars())


async def detach_source_from_wiki(
    session: AsyncSession, source_id: uuid.UUID, type_slug: Optional[str],
) -> set[tuple[str, Optional[uuid.UUID]]]:
    """
    Remove a document from every page. Returns the scopes (type, id) in which pages were
    deleted. Their index is locked until the transaction ends.

    A page without another document is deleted, unless a person worked on it or it
    has another knowledge type as well. Then it stays and is marked `orphaned`.
    """
    pages = await _lock_pages_of(session, source_id)
    edited = await _edited_by_people(session, pages)
    deleted = []
    for page in pages:
        page.source_ids = [sid for sid in page.source_ids if sid != source_id]
        page.has_detached_text = True
        if page.source_ids:
            continue
        if page.id in edited or not fits(page.knowledge_type_slugs, type_slug):
            page.orphaned = True
        else:
            await session.delete(page)
            deleted.append((page.scope_type, page.scope_id))
    await session.flush()
    if deleted:
        logger.info(f"detach_source_from_wiki({source_id}): deleted {len(deleted)} single-source pages")
    return set(deleted)


async def pages_that_keep_text(
    session: AsyncSession,
    source_id: uuid.UUID,
    type_slug: Optional[str],
    department_ids: set[uuid.UUID],
) -> list[WikiPage]:
    """Pages of these departments that `detach_source_from_wiki` would not delete. The
    text of the document stays readable there."""
    pages = list((await session.execute(
        select(WikiPage)
        .where(
            WikiPage.source_ids.any(source_id),  # type: ignore[arg-type]
            WikiPage.scope_type == "department",
            WikiPage.scope_id.in_(department_ids),
        )
        .order_by(WikiPage.title)
    )).scalars())
    edited = await _edited_by_people(session, pages)
    return [
        p for p in pages
        if len(p.source_ids) > 1 or p.id in edited or not fits(p.knowledge_type_slugs, type_slug)
    ]


async def retype_source_pages(
    session: AsyncSession, source_id: uuid.UUID, old_slug: Optional[str], new_slug: Optional[str],
) -> None:
    """
    Give the pages of a document its new knowledge type. The document must be saved already.

    The old type goes only when the page is made of nothing but documents that now
    have the new one. Text of a person, also in a draft, or of another document
    stays protected by it.
    """
    old, new = old_slug or UNTYPED, new_slug or UNTYPED
    pages = await _lock_pages_of(session, source_id)
    edited = await _edited_by_people(session, pages)
    edited |= set((await session.execute(
        select(WikiPageDraft.page_id).where(WikiPageDraft.page_id.in_([p.id for p in pages]))
    )).scalars())
    ids = {sid for p in pages for sid in p.source_ids}
    types = {
        id_: slug or UNTYPED for id_, slug in await session.execute(
            select(Source.id, KnowledgeType.slug)
            .outerjoin(KnowledgeType, KnowledgeType.id == Source.knowledge_type_id)
            .where(Source.id.in_(ids))
        )
    }
    for page in pages:
        slugs = [*page.knowledge_type_slugs, *([] if new in page.knowledge_type_slugs else [new])]
        only_new = all(types.get(sid) == new for sid in page.source_ids)
        if only_new and page.id not in edited and not page.has_detached_text:
            slugs = [s for s in slugs if s != old or s == new]
        page.knowledge_type_slugs = slugs
    await session.flush()


async def forget_other_pages(session: AsyncSession, source_id: uuid.UUID) -> None:
    """Remove from the saved plan of a document what came from other wiki pages.

    A page that was to be updated may be stored with text that the document's new
    readers have no right for. It is written again from the document alone.
    """
    plan = (await session.execute(
        select(SourceCompilationPlan).where(SourceCompilationPlan.source_id == source_id)
    )).scalar_one_or_none()
    if plan is None:
        return

    def updates(item: dict) -> bool:
        return (item.get("action") or "").upper() == "UPDATE"

    old = plan.plan_json or {}
    new = {k: v for k, v in old.items() if k != "compilation_notes"}
    new["pages"] = [{**p, "action": "CREATE", "related_kb_pages": []} for p in old.get("pages") or []]
    if "_page_drafts" in old:
        new["_page_drafts"] = [
            {**d, "related_kb_pages": []} for d in old["_page_drafts"] or [] if not updates(d)
        ]
    plan.plan_json = new
    await session.flush()


# ---------------------------------------------------------------------------
# Draft workflow
# ---------------------------------------------------------------------------

class DraftConflictError(Exception):
    """Raised when a draft's base_version is older than the current page version."""
    def __init__(self, current_version: int, base_version: int):
        self.current_version = current_version
        self.base_version = base_version
        super().__init__(
            f"Draft is based on v{base_version} but the page has advanced to "
            f"v{current_version}. Re-base the draft against the latest content."
        )


async def create_draft(
    session: AsyncSession,
    page_id: Optional[uuid.UUID],
    author_id: uuid.UUID,
    content_md: str,
    note: Optional[str] = None,
    source: str = "web_ui",
    source_metadata: Optional[dict] = None,
    base_version: Optional[int] = None,
    draft_kind: str = "edit",
    suggested_metadata: Optional[dict] = None,
) -> WikiPageDraft:
    """Create a pending draft for editor review.

    For draft_kind='edit', page_id is required. For 'create', page_id stays
    None and suggested_metadata holds the contributor's proposed slug/title/
    page_type/knowledge_type_slugs/scope. The reviewer can override the
    metadata at approve time before the page is materialised.
    """
    if page_id is not None:
        page = await session.get(WikiPage, page_id)
        if page is None:
            raise PageChangedError()
        await lock_for_change(session, page)
    draft = WikiPageDraft(
        page_id=page_id,
        author_id=author_id,
        content_md=content_md,
        note=note,
        status="pending",
        source=source,
        source_metadata=source_metadata,
        base_version=base_version,
        draft_kind=draft_kind,
        suggested_metadata=suggested_metadata,
    )
    session.add(draft)
    await session.flush()
    return draft


class CreateDraftSlugConflict(Exception):
    """Raised when approving a create-draft whose slug already exists in scope."""
    def __init__(self, slug: str, scope_type: str, scope_id: Optional[uuid.UUID]):
        self.slug = slug
        self.scope_type = scope_type
        self.scope_id = scope_id
        scope_label = scope_type if scope_id is None else f"{scope_type}:{scope_id}"
        super().__init__(
            f"Slug '{slug}' already exists in {scope_label}. "
            "Override final_slug, or have the contributor edit the existing page instead."
        )


async def lock_pages_of_drafts(session: AsyncSession, drafts: list[WikiPageDraft]) -> None:
    """Lock the pages of several drafts before the first one is approved. `draft.page` is loaded."""
    keys = [(d.page.slug, d.page.scope_type, d.page.scope_id) for d in drafts if d.page]
    if keys:
        await lock_pages(session, keys)


async def _require_pending(session: AsyncSession, draft: WikiPageDraft) -> None:
    """Somebody else may have decided about the draft while this change waited for a lock."""
    status = (await session.execute(
        select(WikiPageDraft.status).where(WikiPageDraft.id == draft.id)
    )).scalar_one_or_none()
    if status != "pending":
        raise ValueError(f"Draft is already {status}")


async def approve_draft(
    session: AsyncSession,
    draft: WikiPageDraft,
    reviewer_id: uuid.UUID,
    reviewer_note: Optional[str] = None,
    edited_content_md: Optional[str] = None,
    allow_conflict: bool = False,
    metadata_overrides: Optional[dict] = None,
) -> WikiPage:
    """
    Approve a pending draft. Writes the final content to wiki_pages.content_md,
    creates a revision, and marks the draft approved.
    If edited_content_md is provided, that is used instead of the original draft content.

    For draft_kind='create' the page is materialised from
    `draft.suggested_metadata` (or the reviewer-supplied `metadata_overrides`)
    using `apply_create`. The reviewer may override slug / title / page_type /
    knowledge_type_slugs before commit.

    Raises DraftConflictError when an edit draft was authored against an older
    page version than the current one, unless `allow_conflict=True` or
    `edited_content_md` is supplied. Raises CreateDraftSlugConflict when a
    create draft's chosen slug already exists in the target scope.
    """
    final_content = edited_content_md.strip() if edited_content_md else draft.content_md

    # One change of a page at a time. Otherwise two reviewers could both raise the
    # version N to N+1, and the page could get another type after the reviewer's
    # right for it was checked.
    if draft.draft_kind != "create":
        page = await session.get(WikiPage, draft.page_id) if draft.page_id else None
        if page is None:
            raise ValueError(f"Wiki page {draft.page_id} not found")
        await lock_for_change(session, page)

    if draft.draft_kind == "create":
        meta = dict(draft.suggested_metadata or {})
        overrides = metadata_overrides or {}
        slug = (overrides.get("final_slug") or meta.get("slug") or "").strip()
        title = (overrides.get("final_title") or meta.get("title") or "").strip()
        page_type = overrides.get("final_page_type") or meta.get("page_type") or "concept"
        kt_slugs = (
            overrides.get("final_knowledge_type_slugs")
            if overrides.get("final_knowledge_type_slugs") is not None
            else meta.get("knowledge_type_slugs") or []
        )
        scope_type = meta.get("scope_type") or "global"
        scope_id_raw = meta.get("scope_id")
        try:
            scope_id = uuid.UUID(scope_id_raw) if isinstance(scope_id_raw, str) else scope_id_raw
        except (ValueError, TypeError):
            scope_id = None
        if scope_id is not None and not isinstance(scope_id, uuid.UUID):
            # Hand-crafted metadata with a non-string non-UUID (e.g. int)
            # shouldn't propagate downstream. Treat as missing scope.
            scope_id = None

        check_new_slug(slug)
        if not title:
            raise ValueError("Title is required to materialise a new page")

        await lock_pages(session, [(slug, scope_type, scope_id)])
        await _require_pending(session, draft)
        existing = await get_page_by_slug(session, slug, scope_type=scope_type, scope_id=scope_id)
        if existing is not None:
            raise CreateDraftSlugConflict(slug, scope_type, scope_id)

        page = await apply_create(
            session,
            slug=slug, title=title, page_type=page_type,
            content_md=final_content, summary="",
            knowledge_type_slugs=list(kt_slugs), source_ids=[],
            scope_type=scope_type, scope_id=scope_id,
            change_type="draft_approved_create", changed_by_id=reviewer_id,
            draft_id=draft.id, change_note=reviewer_note,
        )
        # Backfill draft.page_id so subsequent UI reads can join cleanly.
        draft.page_id = page.id
    else:
        await _require_pending(session, draft)
        if (
            not allow_conflict
            and edited_content_md is None
            and draft.base_version is not None
            and page.version is not None
            and draft.base_version < page.version
        ):
            raise DraftConflictError(page.version, draft.base_version)

        page.content_md = final_content
        page.version = (page.version or 1) + 1
        await session.flush()
        await refresh_links(session, page.id, page.slug, final_content)

        session.add(WikiPageRevision(
            page_id=page.id,
            version=page.version,
            content_md=final_content,
            change_type="draft_approved",
            draft_id=draft.id,
            changed_by_id=reviewer_id,
            change_note=reviewer_note,
        ))

    draft.status = "approved"
    draft.reviewed_by_id = reviewer_id
    draft.reviewed_at = datetime.now(timezone.utc)
    draft.reviewer_note = reviewer_note
    await session.flush()
    return page


async def reject_draft(
    session: AsyncSession,
    draft: WikiPageDraft,
    reviewer_id: uuid.UUID,
    reviewer_note: str,
) -> WikiPageDraft:
    """Reject a pending draft with a required reason."""
    draft.status = "rejected"
    draft.reviewed_by_id = reviewer_id
    draft.reviewed_at = datetime.now(timezone.utc)
    draft.reviewer_note = reviewer_note
    await session.flush()
    return draft


async def direct_edit_page(
    session: AsyncSession,
    page: WikiPage,
    editor_id: uuid.UUID,
    content_md: str,
    change_note: Optional[str] = None,
) -> WikiPage:
    """
    Sync write by an editor/admin — no review step.
    Creates a revision immediately.
    """
    await lock_for_change(session, page)
    page.content_md = content_md
    page.version = (page.version or 1) + 1
    await session.flush()
    await refresh_links(session, page.id, page.slug, content_md)

    session.add(WikiPageRevision(
        page_id=page.id,
        version=page.version,
        content_md=content_md,
        change_type="editor_edit",
        changed_by_id=editor_id,
        change_note=change_note,
    ))
    await session.flush()
    return page


async def rollback_to_revision(
    session: AsyncSession,
    page: WikiPage,
    target_version: int,
    actor_id: uuid.UUID,
) -> WikiPage:
    """
    Restore a page to a previous revision snapshot.
    Creates a new revision recording the rollback.
    """
    await lock_for_change(session, page)
    revision = (await session.execute(
        select(WikiPageRevision).where(
            WikiPageRevision.page_id == page.id,
            WikiPageRevision.version == target_version,
        )
    )).scalar_one_or_none()
    if revision is None:
        raise ValueError(f"Revision v{target_version} not found for page {page.slug}")

    page.content_md = revision.content_md
    page.version = (page.version or 1) + 1
    await session.flush()
    await refresh_links(session, page.id, page.slug, revision.content_md)

    session.add(WikiPageRevision(
        page_id=page.id,
        version=page.version,
        content_md=revision.content_md,
        change_type="rollback",
        changed_by_id=actor_id,
        change_note=f"rollback to v{target_version}",
    ))
    await session.flush()
    return page


async def render_hot(session: AsyncSession, condition) -> str:
    """
    A briefing about the pages that meet `condition`: the 10 most recently updated,
    'seed' pages that need more knowledge, and unresolved contradictions.
    """
    # 1. Fetch recent pages
    recent_stmt = (
        select(WikiPage.slug, WikiPage.title, WikiPage.status, WikiPage.updated_at)
        .where(
            WikiPage.slug.not_in(RESERVED_SLUGS),
            condition,
        )
        .order_by(WikiPage.updated_at.desc())
        .limit(10)
    )
    recent_rows = (await session.execute(recent_stmt)).all()
    
    # 2. Fetch seed pages
    seed_stmt = (
        select(WikiPage.slug, WikiPage.title)
        .where(
            WikiPage.slug.not_in(RESERVED_SLUGS),
            WikiPage.status == "seed",
            condition,
        )
        .order_by(WikiPage.title)
        .limit(20)
    )
    seed_rows = (await session.execute(seed_stmt)).all()

    # 3. Fetch contradiction pages
    contradiction_stmt = (
        select(WikiPage.slug, WikiPage.title, WikiPage.content_md)
        .where(
            WikiPage.slug.not_in(RESERVED_SLUGS),
            WikiPage.content_md.contains("[!contradiction]"),
            condition,
        )
        .order_by(WikiPage.title)
    )
    contradiction_rows = (await session.execute(contradiction_stmt)).all()

    # 4. Format context natively (Zero LLM cost fallback)
    recent_prose = "\n".join(f"- [[{r.slug}|{r.title}]] (Trạng thái: {r.status}, Cập nhật: {r.updated_at.strftime('%Y-%m-%d %H:%M') if r.updated_at else 'N/A'})" for r in recent_rows) if recent_rows else "- Không có cập nhật gần đây."
    seed_prose = "\n".join(f"- [[{r.slug}|{r.title}]]" for r in seed_rows) if seed_rows else "- Không có trang sơ khởi nào."
    
    contradiction_items = []
    for r in contradiction_rows:
        match = re.search(r">\s*\[!contradiction]\s*(.*?)(?=\n[^>]|\n\n|$)", r.content_md, re.DOTALL | re.IGNORECASE)
        callout_desc = match.group(1).replace(">", "").strip() if match else "Có mâu thuẫn tri thức được phát hiện."
        contradiction_items.append(f"- [[{r.slug}|{r.title}]]: {callout_desc}")
    contradiction_prose = "\n".join(contradiction_items) if contradiction_items else "- Không phát hiện mâu thuẫn tri thức nào."

    return f"""# ⚡ Arkon Briefing Tri Thức Nóng

*(Bản tin trạng thái tri thức tự động của hệ thống)*

## ⚠️ Mâu thuẫn tri thức đang tồn tại
{contradiction_prose}

## 🔄 Tri thức cập nhật gần đây
{recent_prose}

## 🌱 Tri thức sơ khởi (Seed Pages)
{seed_prose}
"""


async def regenerate_hot_cache(
    session: AsyncSession,
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
) -> WikiPage:
    """Rebuild the stored `_hot` page of a scope. Like the index it is for admins only."""
    new_md = await render_hot(session, _scope_filter(scope_type, scope_id))
    page = await get_page_by_slug(session, HOT_SLUG, scope_type=scope_type, scope_id=scope_id)
    if page is None:
        page = WikiPage(
            slug=HOT_SLUG,
            title="Briefing Tri Thức Nóng",
            status="evergreen",
            content_md=new_md,
            summary="Bản tin tóm tắt tự động về tri thức và các mâu thuẫn cần giải quyết",
            knowledge_type_slugs=[],
            source_ids=[],
            scope_type=scope_type,
            scope_id=scope_id,
        )
        session.add(page)
    else:
        page.content_md = new_md
        page.status = "evergreen"
        page.version = (page.version or 1) + 1
    await session.flush()
    return page


async def lint_wiki(
    session: AsyncSession,
    scope_type: str = "global",
    scope_id: Optional[uuid.UUID] = None,
) -> dict:
    """
    Diagnose structural health issues in the wiki:
      - Dead links: wikilinks pointing to non-existent pages in this scope.
      - Orphan pages: pages with zero incoming backlinks.
      - Contradiction nodes: pages containing '[!contradiction]' callouts.
    """
    # 1. Fetch all pages in the current scope
    pages_stmt = select(WikiPage.slug, WikiPage.title, WikiPage.id, WikiPage.status).where(
        _scope_filter(scope_type, scope_id)
    )
    pages_rows = (await session.execute(pages_stmt)).all()
    all_slugs = {r.slug for r in pages_rows}
    slug_to_title = {r.slug: r.title for r in pages_rows}

    # 2. Fetch all links in this scope
    page_ids = [r.id for r in pages_rows]
    links_stmt = select(WikiLink.from_page_id, WikiLink.to_slug)
    if page_ids:
        links_stmt = links_stmt.where(WikiLink.from_page_id.in_(page_ids))
    links_rows = (await session.execute(links_stmt)).all()

    # 3. Find dead links
    dead_links = []
    id_to_slug = {r.id: r.slug for r in pages_rows}
    backlink_counts: dict[str, int] = {slug: 0 for slug in all_slugs}

    for from_page_id, to_slug in links_rows:
        from_slug = id_to_slug.get(from_page_id)
        if not from_slug:
            continue
        
        is_exist = (to_slug in all_slugs)
        
        if not is_exist:
            # Check global scope as fallback
            if scope_type != "global":
                global_exists = (await session.execute(
                    select(WikiPage.id).where(WikiPage.slug == to_slug, WikiPage.scope_type == "global", WikiPage.scope_id.is_(None))
                )).scalar_one_or_none()
                if global_exists:
                    is_exist = True

        if is_exist:
            if to_slug in backlink_counts:
                backlink_counts[to_slug] += 1
        else:
            if to_slug not in (INDEX_SLUG, LOG_SLUG, HOT_SLUG):
                dead_links.append({
                    "from_slug": from_slug,
                    "from_title": slug_to_title.get(from_slug, from_slug),
                    "to_slug": to_slug
                })

    # 4. Find orphan pages (0 incoming backlinks, excluding reserved pages)
    orphans = []
    for r in pages_rows:
        if r.slug in (INDEX_SLUG, LOG_SLUG, HOT_SLUG):
            continue
        if backlink_counts.get(r.slug, 0) == 0:
            orphans.append({
                "slug": r.slug,
                "title": r.title,
                "status": r.status
            })

    # 5. Find pages carrying contradictions
    contradictions_stmt = select(WikiPage.slug, WikiPage.title).where(
        WikiPage.content_md.contains("[!contradiction]"),
        _scope_filter(scope_type, scope_id)
    )
    contradictions_rows = (await session.execute(contradictions_stmt)).all()
    contradiction_nodes = [
        {"slug": r.slug, "title": r.title}
        for r in contradictions_rows
    ]

    return {
        "dead_links": dead_links,
        "orphans": orphans,
        "contradictions": contradiction_nodes
    }
