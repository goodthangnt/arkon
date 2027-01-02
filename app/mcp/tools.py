"""
Arkon MCP Tools — LLM Wiki + raw source drill-down for Claude.

The wiki layer is the primary surface: Claude searches and reads markdown
pages compiled from sources. Raw-source tools (PageIndex-style) act as a
fallback for precise citations or text the wiki has paraphrased away.

All tools verify the employee's MCP token and use the same rules as the web API
(app/services/access.py). An object that the user may not see gets the same
answer as one that does not exist.
"""

import uuid
from types import SimpleNamespace
from typing import Optional

from fastmcp import FastMCP
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.logging import current_identity, logged_tool
from app.mcp.permissions import (
    ANY_AUTHENTICATED,
    CAN_CHANGE_WIKI,
    kb_tool,
)
from app.mcp.search_content import render_page_contents

# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

async def _get_identity():
    """Resolve the bearer token to a ResolvedIdentity, or return an error string."""
    from fastmcp.server.dependencies import get_http_request

    from app.database import async_session_factory
    from app.services.mcp_auth_service import MCPAuthService

    try:
        request = get_http_request()
        auth_header = request.headers.get("authorization", "")
        token = auth_header.removeprefix("Bearer ").strip()
    except RuntimeError:
        return None, "No HTTP request context available."

    if not token:
        return None, (
            "Authentication required. Configure your MCP token in Claude Desktop:\n"
            '{"mcpServers": {"arkon": {"url": "...", '
            '"headers": {"Authorization": "Bearer <your-token>"}}}}'
        )

    async with async_session_factory() as session:
        auth_svc = MCPAuthService(session)
        identity = await auth_svc.verify_token(token)
        if identity is None:
            return None, "Invalid or inactive MCP token. Contact your administrator."
        # Only commit when verify_token actually bumped last_connected;
        # otherwise this is a pure read and an empty COMMIT round-trips Redis
        # latency for nothing on every MCP tool call.
        if auth_svc.bumped_last_connected:
            await session.commit()

    current_identity.set(identity)
    return identity, None


# ---------------------------------------------------------------------------
# Loading objects with the rights of the caller
# ---------------------------------------------------------------------------

async def _find_source(session: AsyncSession, identity, source_id: str, *options):
    """Return (source, None) or (None, message)."""
    from app.services.access import find_document

    try:
        sid = uuid.UUID(source_id)
    except ValueError:
        return None, f"Invalid source ID: {source_id}"
    source = await find_document(session, identity.access, sid, *options)
    return source, None if source else f"Source not found: {source_id}"


async def _find_draft_to_change(session: AsyncSession, identity, draft_id: str):
    """Return (draft, employee, None) or (None, None, message). The page of the draft is loaded."""
    from app.database.models import Employee
    from app.services.access import covers_draft_change, find_draft

    try:
        did = uuid.UUID(draft_id)
    except ValueError:
        return None, None, "Error: invalid draft ID format."
    draft = await find_draft(session, identity.access, did)
    if not draft:
        return None, None, f"Draft `{draft_id}` not found."
    if not covers_draft_change(identity.access, draft):
        return None, None, "Error: you do not have the right to change this page."
    return draft, await session.get(Employee, identity.employee_id), None


async def _find_page_to_change(
    session: AsyncSession, identity, slug: str, scope_type: Optional[str], scope_id: Optional[str],
):
    """Return (page, None) or (None, message)."""
    from sqlalchemy import select

    from app.database.models import WikiPage
    from app.services.access import RESERVED_SLUGS, page_clause

    if slug in RESERVED_SLUGS:
        return None, "Error: reserved pages cannot be changed."
    sid, error = _parse_scope(scope_type, scope_id)
    if error:
        return None, error
    stmt = select(WikiPage).where(WikiPage.slug == slug, page_clause(identity.access, "view"))
    if scope_type or sid:
        stmt = stmt.where(
            WikiPage.scope_type == (scope_type or "department"), WikiPage.scope_id.is_not_distinct_from(sid),
        )
    matches = (await session.execute(stmt.order_by(WikiPage.scope_id))).scalars().all()
    if not matches:
        return None, f"Page '{slug}' not found. Use read_wiki_index() to browse available pages."
    if len(matches) > 1:
        scopes = ", ".join(f"{m.scope_type}:{m.scope_id or 'global'}" for m in matches)
        return None, (
            f"Error: slug '{slug}' exists in multiple scopes ({scopes}). "
            "Re-call with scope_type and scope_id."
        )
    page = matches[0]
    if not identity.access.covers_page("upload", page.scope_type, page.scope_id, page.knowledge_type_slugs):
        return None, "Error: you do not have the right to change this page."
    return page, None


def _parse_scope(scope_type: Optional[str], scope_id: Optional[str]):
    """Return (scope id, None) or (None, message)."""
    if scope_type and scope_type not in ("global", "department"):
        return None, "Error: scope_type must be global or department."
    if not scope_id:
        return None, None
    try:
        return uuid.UUID(scope_id), None
    except ValueError:
        return None, "Error: scope_id must be a valid UUID."


async def _check_new_page(session, employee, slug, title, content_md, page_type, types, scope_type, scope_id):
    """Return (scope id, None) when the caller may create this page, or (None, message)."""
    from fastapi import HTTPException

    from app.services import wiki_service
    from app.services.access import require_new_page
    from app.services.wiki_links import UnknownLinkError, restore_links

    if not slug or not title or not content_md.strip():
        return None, "Error: slug, title, and content_md are required."
    if len(content_md) > 50_000:
        return None, "Error: content_md exceeds 50,000 character limit."
    if page_type not in wiki_service.PAGE_TYPES:
        return None, f"Error: page_type must be one of {sorted(wiki_service.PAGE_TYPES)}."
    sid, error = _parse_scope(scope_type, scope_id)
    if error:
        return None, error
    try:
        wiki_service.check_new_slug(slug)
        restore_links(employee.id, content_md)  # a new page has no stored links
        await require_new_page(session, employee, scope_type, sid, types, slug)
    except (ValueError, UnknownLinkError) as e:
        return None, f"Error: {e}"
    except HTTPException as e:
        return None, f"Error: {e.detail}"
    return sid, None


async def _visible_index(session: AsyncSession, access) -> str:
    """The catalog of all pages that the caller may see, one part per department."""
    from sqlalchemy import select

    from app.database.models import Department
    from app.services.wiki_links import render_visible
    from app.services.wiki_service import render_index

    departments = select(Department.id, Department.name).order_by(Department.name)
    if not access.is_admin:
        departments = departments.where(Department.id.in_(access.departments("view")))
    parts = [await render_visible(session, access, render_index, "global", None)] if access.is_admin else []
    for department_id, name in (await session.execute(departments)).all():
        text = await render_visible(session, access, render_index, "department", department_id)
        parts.append(f"# {name}\n\n{text}")
    return "\n".join(parts) or "_(no wiki pages yet)_"


def _type_label(page) -> str:
    # Slugs with "_" are internal marks, not knowledge types
    slugs = [t for t in page.knowledge_type_slugs or [] if not t.startswith("_")]
    return f" [{', '.join(slugs)}]" if slugs else ""


def _render_search(query: str, ranked: list, mask) -> str:
    """The answer of `search_wiki` for [("wiki", similarity, page) or ("source", similarity, group)]."""
    from app.config import settings

    def _portal_link(source_id) -> str:
        base = (settings.portal_base_url or "").rstrip("/")
        return f"{base}/wiki/source/{source_id}" if base else f"/wiki/source/{source_id}"

    lines = [f"**KB search — {len(ranked)} result(s) for: \"{query}\"**\n"]
    for kind, sim, obj in ranked:
        # Without a similarity the words of the question were found
        similarity_pct = "khớp từ khóa" if sim is None else f"{sim:.0%}"
        if kind == "wiki":
            page = obj
            entry = (
                f"- 📘 `{page.slug}` ({page.page_type}){_type_label(page)} — {similarity_pct}\n"
                f"  **{page.title}**"
            )
            if page.summary:
                entry += f" — {mask.show(page.id, page.scope_id, page.summary)}"
            entry += "\n  _Read: `read_wiki_page(\"%s\")`_" % page.slug
        else:
            source = obj["source"]
            title = source.title or source.file_name or source.url or "Untitled"
            pages_sorted = sorted(obj["pages"])
            pages_label = ",".join(str(p) for p in pages_sorted[:5])
            entry = (
                f"- 📄 **{title}** (nguyên văn) — {similarity_pct} — trang {pages_label}\n"
                f"  “{obj['preview']}”\n"
                f"  _Đọc bản gốc: `get_source_pages(\"{source.id}\", \"{pages_sorted[0]}\")` · "
                f"Link: {_portal_link(source.id)}_"
            )
        lines.append(entry)

    matched_pages = [
        SimpleNamespace(slug=obj.slug, content_md=mask.show(obj.id, obj.scope_id, obj.content_md))
        for kind, _, obj in ranked if kind == "wiki"
    ]
    return "\n".join(lines) + render_page_contents(matched_pages)


async def _search_passages(session: AsyncSession, access, query: str, top_k: int) -> str:
    """`search_wiki` over the passages of pages and of all documents."""
    from sqlalchemy import select

    from app.database.models import WikiPage
    from app.services import knowledge_query
    from app.services.wiki_links import LinkMask

    result = await knowledge_query.search(session, access, query, limit=min(top_k * knowledge_query.PER_OWNER, 100))
    grouped: dict = {}
    for hit in result.hits:
        grouped.setdefault(hit.owner_id, []).append(hit)
    best = list(grouped.values())[:top_k]
    if not best:
        return f"No knowledge base matches found for: \"{query}\""
    page_ids = [hits[0].owner_id for hits in best if hits[0].kind == "page"]
    pages = {p.id: p for p in (await session.execute(select(WikiPage).where(WikiPage.id.in_(page_ids)))).scalars()}
    mask = await LinkMask.load(session, access, [t for p in pages.values() for t in (p.summary, p.content_md)])

    ranked: list = []
    for hits in best:
        first = hits[0]
        similarity = max((h.similarity for h in hits if h.similarity is not None), default=None)
        if first.kind == "page":
            if first.owner_id in pages:
                ranked.append(("wiki", similarity, pages[first.owner_id]))
            continue
        preview = " ".join(first.text.split())
        ranked.append(("source", similarity, {
            "source": SimpleNamespace(id=first.owner_id, title=first.title, file_name=None, url=None),
            "preview": preview[:200] + ("…" if len(preview) > 200 else ""),
            "pages": {h.page_number for h in hits},
        }))
    return _render_search(query, ranked, mask)


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------

def register_tools(mcp: FastMCP):
    """Register all KB tools on the MCP server."""

    # =========================================================================
    # Wiki layer — synthesized markdown pages compiled from sources
    # =========================================================================

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("search_wiki", query_arg="query")
    async def search_wiki(query: str, top_k: int = 10) -> str:
        """
        Semantic search across the knowledge base — synthesized wiki pages AND
        verbatim source documents — in one ranked list.

        Use this FIRST when answering a question about the organization. Results
        are of two kinds:
          - 📘 Wiki pages: persistent, interlinked summaries compiled from many
            sources. Read the full page with `read_wiki_page(slug)`.
          - 📄 Source matches: passages from high-fidelity documents kept verbatim
            (decrees, gazettes, contracts) that are NOT rewritten. Read the exact
            original text with `get_source_pages(source_id, "<page>")` and cite the
            portal link shown so the user can open or download the original.

        The full text of the best matching wiki pages follows the list. Answer from
        that text and include every figure and condition that belongs to the
        question (for a service or sales policy: prices, fees, new-installation
        terms, prepayment offers, area and validity dates). The summaries in the
        list are not enough to answer from. When a page is marked as shortened,
        or another listed page fits better, call `read_wiki_page(slug)` before
        answering.

        Only knowledge that the user has a right to see is searched. When nothing
        fits, say that you found nothing in the knowledge available to the user.

        Args:
            query: Natural language search query. Keep the user's full question and
                write abbreviations out next to their short form.
            top_k: Maximum number of results to return (default: 10, max: 50).

        Returns:
            A ranked list of wiki pages and source matches with similarity scores,
            then the text of the best matching wiki pages.
        """
        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        top_k = min(max(1, top_k), 50)

        from app.ai.registry import ProviderRegistry
        from app.database import async_session_factory
        from app.services import knowledge_query, wiki_service
        from app.services.access import document_clause, page_clause
        from app.services.wiki_links import LinkMask

        async with async_session_factory() as session:
            if await knowledge_query.uses_passages(session):
                return await _search_passages(session, identity.access, query, top_k)
            registry = ProviderRegistry(session)
            embedding_provider = await registry.get_embedding(task="search_query")
            query_embedding = await embedding_provider.embed(query)

            hits = await wiki_service.search_pages_semantic(
                session, query_embedding, page_clause(identity.access, "view"), top_k=top_k,
            )
            # Verbatim source chunks — same semantic pool
            chunk_hits = await wiki_service.search_source_chunks_semantic(
                session, query_embedding, document_clause(identity.access, "view"), top_k=top_k,
            )
            mask = await LinkMask.load(
                session, identity.access, [t for page, _ in hits for t in (page.summary, page.content_md)],
            )

        # Collapse multiple chunk hits from the same source into one entry
        # (best similarity + the matching page numbers).
        grouped: dict = {}
        for source, chunk, sim in chunk_hits:
            g = grouped.get(source.id)
            if g is None or sim > g["sim"]:
                preview = (chunk.text or "").strip().replace("\n", " ")
                if len(preview) > 200:
                    preview = preview[:200] + "…"
                grouped[source.id] = {
                    "source": source, "sim": sim, "preview": preview, "pages": set(),
                }
            grouped[source.id]["pages"].add(chunk.page_number)

        # Unify into one ranked list by similarity.
        ranked: list = [("wiki", sim, page) for page, sim in hits]
        ranked += [("source", g["sim"], g) for g in grouped.values()]
        ranked.sort(key=lambda r: r[1], reverse=True)
        ranked = ranked[:top_k]

        if not ranked:
            return f"No knowledge base matches found for: \"{query}\""

        return _render_search(query, ranked, mask)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("read_wiki_index")
    async def read_wiki_index() -> str:
        """
        Read the wiki catalog.

        The index lists every wiki page that the user may see, grouped by
        department and type, with one-line summaries. Use this to discover the shape of the wiki before drilling
        into specific pages.
        """
        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        from app.database import async_session_factory

        async with async_session_factory() as session:
            return await _visible_index(session, identity.access)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("read_wiki_page", query_arg="slug")
    async def read_wiki_page(slug: str) -> str:
        """
        Read a specific wiki page by slug, plus its backlinks.

        Args:
            slug: The page slug, e.g. "entity/jane-doe", "concept/onboarding".
                  Use `search_wiki` or `list_wiki_pages` to find slugs.

        Returns:
            Markdown content of the page, plus an "Outlinks" section listing
            pages this one links out to, and a "Backlinks" section listing pages
            that link back to it. Both lists (and any inline `[[slug]]` wikilinks)
            can be followed with another `read_wiki_page` call to traverse the
            knowledge graph. `[[restricted/…]]` stands for a link that cannot be
            followed. Keep it unchanged when you edit the page.
        """
        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        from app.database import async_session_factory
        from app.services import wiki_service
        from app.services.access import RESERVED_SLUGS, find_page
        from app.services.wiki_links import LinkMask

        async with async_session_factory() as session:
            if slug in RESERVED_SLUGS and identity.access.is_admin:
                page = await wiki_service.get_page_by_slug(session, slug)
            else:
                page = await find_page(session, identity.access, slug)
            if not page:
                return f"Wiki page not found: `{slug}`"
            backlinks = await wiki_service.get_backlinks(session, identity.access, page)
            outlinks = await wiki_service.get_outlinks(session, identity.access, page)
            mask = await LinkMask.load(session, identity.access, [page.content_md])

        body = mask.show(page.id, page.scope_id, page.content_md)
        outlinks = sorted({s for s in outlinks if s != slug})
        if outlinks:
            body = body.rstrip() + "\n\n## Outlinks\n" + "\n".join(
                f"- `{s}`" for s in outlinks
            )
        if backlinks:
            body = body.rstrip() + "\n\n## Backlinks\n" + "\n".join(
                f"- `{s}`" for s in sorted(backlinks)
            )
        return body

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("list_wiki_pages")
    async def list_wiki_pages(
        page_type: Optional[str] = None,
        knowledge_type: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """
        Browse wiki pages with filters and text search. Reserved pages (`_index`, `_log`) are excluded.

        Args:
            page_type: Filter by type — "entity", "concept", "topic", "source".
            knowledge_type: Filter by KnowledgeType slug.
            query: Optional substring search query (case-insensitive) matched against title and slug.
            limit: Max pages to return (default: 50).
            offset: Number of pages to skip for pagination (default: 0).

        Returns:
            Slug, title, summary, type, and KnowledgeType slugs for each page.
        """
        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        from app.database import async_session_factory
        from app.services import wiki_service
        from app.services.wiki_links import LinkMask

        async with async_session_factory() as session:
            pages = await wiki_service.list_pages(
                session,
                identity.access,
                page_type=page_type,
                knowledge_type_slug=knowledge_type,
                query=query,
                limit=limit,
                offset=offset,
            )
            mask = await LinkMask.load(session, identity.access, [p.summary for p in pages])

        if not pages:
            return "No wiki pages match the filters."

        lines = [f"**Wiki pages — {len(pages)} result(s)**\n"]
        for p in pages:
            line = f"- `{p.slug}` ({p.page_type}){_type_label(p)} — **{p.title}**"
            if p.summary:
                line += f" — {mask.show(p.id, p.scope_id, p.summary)}"
            lines.append(line)
        return "\n".join(lines)

    # =========================================================================
    # Raw source drill-down (PageIndex-inspired)
    # =========================================================================

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("get_source", query_arg="source_id")
    async def get_source(source_id: str) -> str:
        """
        Metadata for a raw source document — title, knowledge type, page count,
        contributor, status. Use this before reading source pages.

        Args:
            source_id: The source UUID.
        """
        from sqlalchemy.orm import selectinload

        from app.database import async_session_factory
        from app.database.models import Source

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            source, error = await _find_source(
                session, identity, source_id,
                selectinload(Source.knowledge_type), selectinload(Source.contributor),
            )
        if error:
            return error

        page_count = len(source.page_offsets or [])
        kt_label = source.knowledge_type.name if source.knowledge_type else "Uncategorized"
        contributor_label = source.contributor.name if source.contributor else "(admin upload)"

        lines = [
            f"# {source.title or source.file_name or 'Untitled Source'}",
            f"- **ID:** `{source.id}`",
            f"- **Type:** {source.source_type or 'file'}",
            f"- **Knowledge type:** {kt_label}",
            f"- **Status:** {source.status}",
            f"- **Pages:** {page_count}" if page_count else "- **Pages:** (single block)",
            f"- **Contributed by:** {contributor_label}",
        ]
        if source.file_name:
            lines.append(f"- **File:** {source.file_name}")
        if source.url:
            lines.append(f"- **URL:** {source.url}")
        if source.created_at:
            lines.append(f"- **Added:** {source.created_at.strftime('%Y-%m-%d %H:%M')}")
        return "\n".join(lines)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("get_source_outline", query_arg="source_id")
    async def get_source_outline(source_id: str) -> str:
        """
        Heading-based outline (table of contents) of a raw source.

        Use this to navigate long documents by structure instead of guessing
        page numbers. Each entry shows title, level, page, and char range.
        Pass char_start/char_end downstream is not needed — use the page
        number with `get_source_pages` for the actual text.

        Args:
            source_id: The source UUID.
        """
        from app.database import async_session_factory

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            source, error = await _find_source(session, identity, source_id)
        if error:
            return error

        outline = source.outline_json or []
        if not outline:
            return "_(no outline — this document has no detectable headings)_"

        lines = ["# Outline\n"]
        def _walk(nodes: list[dict]):
            for n in nodes:
                indent = "  " * (max(0, n.get("level", 1) - 1))
                page = n.get("page")
                page_label = f" (page {page})" if page else ""
                lines.append(f"{indent}- {n.get('title', '')}{page_label}")
                if n.get("children"):
                    _walk(n["children"])
        _walk(outline)
        return "\n".join(lines)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("get_source_pages", query_arg="source_id")
    async def get_source_pages(source_id: str, pages: str) -> str:
        """
        Read raw text of specific pages from a source.

        Args:
            source_id: The source UUID.
            pages: Page range — examples: "5-7", "3,8", "12", "1-3,9".

        Returns:
            Concatenated page text with `--- page N ---` separators. Use this
            for precise citations when the wiki summary has paraphrased away
            details you need.
        """
        from app.database import async_session_factory
        from app.services.source_outline import parse_page_range, slice_pages_by_range

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        page_nums = parse_page_range(pages)
        if not page_nums:
            return f"Invalid page range: {pages!r}. Use formats like '5-7', '3,8', '12'."

        async with async_session_factory() as session:
            source, error = await _find_source(session, identity, source_id)
        if error:
            return error

        full_text = source.full_text or ""
        offsets = source.page_offsets or []
        if not full_text or not offsets:
            return "_(no extractable text or page offsets for this source)_"

        slices = slice_pages_by_range(full_text, offsets, page_nums)
        if not slices:
            return f"No content for pages: {page_nums}"

        parts = []
        for s in slices:
            parts.append(f"--- page {s['page']} ---\n{s['content']}")
        return "\n\n".join(parts)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("search_source_content", query_arg="query")
    async def search_source_content(
        query: str,
        limit: int = 10,
        offset: int = 0,
    ) -> str:
        """
        Search inside the full text of raw source documents.

        Use this tool when the wiki summarizes or paraphases too much and you
        need to search across all raw text documents to locate specific terms,
        clauses, product codes, or quotes.

        Args:
            query: Exact keyword or phrase to search for in document contents.
            limit: Max sources to return matches for (default: 10).
            offset: Number of sources to skip for pagination (default: 0).

        Returns:
            Matched source documents, their matching page numbers, and highlighted context snippets.
        """
        import re

        from sqlalchemy import select

        from app.database import async_session_factory
        from app.database.models import Source
        from app.services.access import document_clause

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        query = query.strip()
        if not query:
            return "Error: query parameter must not be empty."

        async with async_session_factory() as session:
            stmt = select(Source).where(
                Source.status == "ready",
                Source.full_text.ilike(f"%{query}%"),
                document_clause(identity.access, "view"),
            ).order_by(Source.created_at.desc()).offset(offset).limit(limit)
            sources = (await session.execute(stmt)).scalars().all()

        if not sources:
            return f"No document content matches found for: \"{query}\""

        try:
            pattern = re.compile(re.escape(query), re.IGNORECASE)
        except Exception:
            pattern = None

        lines = [f"**Content search results for: \"{query}\"**\n"]
        for s in sources:
            text = s.full_text or ""
            offsets = s.page_offsets or []
            title = s.title or s.file_name or s.url or "Untitled Source"

            matches_in_doc = []
            if pattern:
                for match in pattern.finditer(text):
                    start_char = match.start()
                    page_num = 1
                    if offsets:
                        for idx, off in enumerate(offsets):
                            if start_char < off:
                                page_num = idx
                                break
                            page_num = len(offsets)

                    start_window = max(0, start_char - 80)
                    end_window = min(len(text), match.end() + 80)
                    snippet = text[start_window:end_window].strip().replace("\n", " ")
                    if start_window > 0:
                        snippet = "..." + snippet
                    if end_window < len(text):
                        snippet = snippet + "..."

                    # Highlight the query using bold Markdown
                    highlighted_snippet = re.sub(
                        re.escape(query),
                        lambda m: f"**{m.group(0)}**",
                        snippet,
                        flags=re.IGNORECASE
                    )

                    matches_in_doc.append((page_num, highlighted_snippet))
                    if len(matches_in_doc) >= 3:
                        break

            lines.append(f"### {title} (ID: `{s.id}`)")
            if matches_in_doc:
                for p_num, snip in matches_in_doc:
                    lines.append(f"- **Page {p_num}**: {snip}")
            else:
                lines.append("- Keyword matches found in full text.")
            lines.append("")

        return "\n".join(lines)

    # =========================================================================
    # Source/Type browsing
    # =========================================================================

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("list_sources")
    async def list_sources(
        status: str = "ready",
        knowledge_type: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        """
        List raw source documents with optional filters and text search.

        Args:
            status: "ready", "processing", "error", or "all".
            knowledge_type: Filter by KnowledgeType slug.
            query: Optional text query (case-insensitive) to search in title, filename, or URL.
            limit: Max sources to return (default: 20).
            offset: Number of sources to skip for pagination (default: 0).
        """
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.database import async_session_factory
        from app.database.models import KnowledgeType, Source
        from app.services.access import document_clause

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            stmt = (
                select(Source)
                .options(selectinload(Source.knowledge_type))
                .order_by(Source.created_at.desc())
            )
            if status != "all":
                stmt = stmt.where(Source.status == status)
            if knowledge_type:
                stmt = stmt.where(Source.knowledge_type_id.in_(
                    select(KnowledgeType.id).where(KnowledgeType.slug == knowledge_type)
                ))
            if query:
                stmt = stmt.where(
                    Source.title.ilike(f"%{query}%") |
                    Source.file_name.ilike(f"%{query}%") |
                    Source.url.ilike(f"%{query}%")
                )
            stmt = stmt.where(document_clause(identity.access, "view")).offset(offset).limit(limit)
            sources = (await session.execute(stmt)).scalars().all()

        if not sources:
            msg = "No documents found"
            if knowledge_type:
                msg += f" of type '{knowledge_type}'"
            if query:
                msg += f" matching '{query}'"
            return msg + "."

        from collections import defaultdict
        by_type = defaultdict(list)
        for s in sources:
            kt_name = s.knowledge_type.name if s.knowledge_type else "Uncategorized"
            by_type[kt_name].append(s)

        lines = [f"**Knowledge Base — {len(sources)} document(s)**\n"]
        for kt_name, type_sources in by_type.items():
            lines.append(f"\n### {kt_name} ({len(type_sources)})")
            for s in type_sources:
                title = s.title or s.file_name or s.url or "Untitled"
                lines.append(f"- **{title}** (ID: `{s.id}`)")
        return "\n".join(lines)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("list_knowledge_types")
    async def list_knowledge_types() -> str:
        """
        List knowledge types (admin-defined classifications) accessible to the caller.
        """
        from sqlalchemy import and_, func, select

        from app.database import async_session_factory
        from app.database.models import KnowledgeType, Source
        from app.services.access import document_clause

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            stmt = (
                select(KnowledgeType, func.count(Source.id).label("doc_count"))
                .outerjoin(
                    Source,
                    and_(
                        Source.knowledge_type_id == KnowledgeType.id, Source.status == "ready",
                        document_clause(identity.access, "view"),
                    ),
                )
                .group_by(KnowledgeType.id)
                .order_by(KnowledgeType.sort_order, KnowledgeType.name)
            )
            if not identity.access.is_admin:
                stmt = stmt.where(KnowledgeType.id.in_({p.type_id for p in identity.access.view}))
            rows = (await session.execute(stmt)).all()

        if not rows:
            return "No knowledge types found."

        lines = ["**Knowledge Types**\n"]
        for kt, doc_count in rows:
            line = f"- **{kt.name}** (slug: `{kt.slug}`, {doc_count} doc(s))"
            if kt.description:
                line += f" — {kt.description}"
            lines.append(line)

        return "\n".join(lines)

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("get_knowledge_type_docs", query_arg="knowledge_type_slug")
    async def get_knowledge_type_docs(knowledge_type_slug: str, limit: int = 10) -> str:
        """
        List documents belonging to a specific knowledge type.

        Args:
            knowledge_type_slug: Type slug (use `list_knowledge_types` to find).
            limit: Max documents to return (default: 10).
        """
        from sqlalchemy import select

        from app.database import async_session_factory
        from app.database.models import KnowledgeType, Source
        from app.services.access import document_clause

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            kt = (await session.execute(
                select(KnowledgeType).where(KnowledgeType.slug == knowledge_type_slug)
            )).scalar_one_or_none()
            if not kt or not (
                identity.access.is_admin or kt.id in {p.type_id for p in identity.access.view}
            ):
                return f"Knowledge type '{knowledge_type_slug}' not found."

            stmt = (
                select(Source)
                .where(Source.knowledge_type_id == kt.id, Source.status == "ready")
                .order_by(Source.created_at.desc())
            )
            stmt = stmt.where(document_clause(identity.access, "view")).limit(limit)
            sources = (await session.execute(stmt)).scalars().all()

        if not sources:
            return f"No documents found for knowledge type: **{kt.name}**"

        lines = [f"**{kt.name}** — {len(sources)} document(s)\n"]
        for s in sources:
            title = s.title or s.file_name or s.url or "Untitled"
            lines.append(f"- **{title}** (ID: `{s.id}`)")
        return "\n".join(lines)

    # =========================================================================
    # Skills — instructions of the organization for a kind of task
    # =========================================================================

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("list_skills")
    async def list_skills() -> str:
        """
        List the skills that the user may use: written instructions of the
        organization on how to do a kind of task, such as advising a customer on
        prices, drafting a document, checking or comparing something.

        Call this at the start of such a task, and when the user names a skill. If
        a description fits the task, read the skill with `read_skill(slug)` and
        follow it. For a plain question about a fact, use `search_wiki` directly.

        Returns:
            Name, slug, version and description of each skill.
        """
        import asyncio

        from sqlalchemy import select

        from app.database import async_session_factory
        from app.database.models import Skill
        from app.services.access import usable_skill_clause
        from app.services.skill_content import description

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            skills = (await session.execute(
                select(Skill).where(usable_skill_clause(identity.access))
                # Those of a department first, they fit the work of the user better
                .order_by(Skill.knowledge_type_id.is_(None), Skill.name)
            )).scalars().all()
        if not skills:
            return "No skills available for this account."

        at_once = asyncio.Semaphore(8)

        async def line(skill):
            async with at_once:
                text = await description(skill.id, skill.current_version, skill.storage_path)
            return f"- **{skill.name}** (slug: `{skill.slug}`, v{skill.current_version})" + (f" — {text}" if text else "")

        return "\n".join([
            f"{len(skills)} skill(s) for this account. Read one with `read_skill(slug)`.", "",
            *await asyncio.gather(*(line(s) for s in skills)),
        ])

    @kb_tool(mcp, requires=ANY_AUTHENTICATED)
    @logged_tool("read_skill", query_arg="slug")
    async def read_skill(slug: str, path: str = "SKILL.md") -> str:
        """
        Read a skill, then follow its instructions for the current task.

        A skill says how to work, not what is true: take facts such as prices,
        dates and conditions from `search_wiki`, also when the skill names some.

        Args:
            slug: Slug of the skill from `list_skills`.
            path: Another file of the skill, exactly as named at the end of
                the answer. Without it, the main instructions.
        """
        from sqlalchemy import select

        from app.database import async_session_factory
        from app.database.models import Skill
        from app.services.access import usable_skill_clause
        from app.services.skill_content import is_text_file, read_text

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            skill = (await session.execute(
                select(Skill).where(Skill.slug == slug, usable_skill_clause(identity.access))
            )).scalar_one_or_none()
        if skill is None:
            return f"Skill `{slug}` not found. Use list_skills() to see the available ones."

        try:
            found, names = await read_text(skill.storage_path, path)
        except Exception as e:
            logger.warning(f"read_skill: storage failed for {skill.id}: {e}")
            return f"Error: skill `{slug}` could not be read. Try again later."
        readable = [f"`{n}`" for n in names if is_text_file(n)]
        if found is None:
            return f"Skill `{slug}` has no text file `{path}`. Its text files: {', '.join(readable) or 'none'}."

        others = [f"`{n}`" for n in found.other_files if is_text_file(n)]
        parts = [
            f"# Skill {skill.name} (v{skill.current_version}), file `{path}`",
            "Instructions for this kind of task. Take facts such as prices, dates and conditions from `search_wiki`.",
            "---", found.text,
        ]
        if found.shortened:
            parts.append("… (shortened, the file is longer than one answer)")
        if others:
            parts += ["---", f"Other files, read with `read_skill(slug, path)`: {', '.join(others)}"]
        return "\n\n".join(parts)

    # =========================================================================
    # Tier 2 — Contribute (member-level, requires review)
    # =========================================================================

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("propose_wiki_edit", query_arg="slug")
    async def propose_wiki_edit(
        slug: str,
        content_md: str,
        note: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        base_version: Optional[int] = None,
    ) -> str:
        """
        Propose an edit to an existing wiki page. Creates a pending draft for editor review.

        Use search_wiki() or read_wiki_index() to find the right slug first.
        Always confirm with the user before submitting.

        Args:
            slug: Target page slug (e.g. "concept/fire-safety").
            content_md: The full proposed content in Markdown (max 50,000 chars).
            note: Optional one-line explanation of what you changed and why.
            scope_type: Optional — "global" or "department". If the
                same slug exists in multiple scopes you MUST pass this to avoid
                ambiguity. Defaults to "global".
            scope_id: Required UUID when scope_type is "department".
            base_version: Version of the page this edit is based on. Captured
                automatically from read_wiki_page; passing the wrong value will
                cause the reviewer to see a conflict warning.
        """
        from app.database import async_session_factory
        from app.database.models import Employee
        from app.services import wiki_service
        from app.services.wiki_links import UnknownLinkError, restore_links

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        if not slug or not content_md.strip():
            return "Error: slug and content_md are required."
        if len(content_md) > 50_000:
            return "Error: content_md exceeds 50,000 character limit."

        async with async_session_factory() as session:
            page, error = await _find_page_to_change(session, identity, slug, scope_type, scope_id)
            if error:
                return error
            try:
                content = restore_links(page.id, content_md.strip(), page.content_md)
            except UnknownLinkError as e:
                return f"Error: {e}"
            employee = await session.get(Employee, identity.employee_id)

            effective_base = base_version if base_version is not None else page.version
            if (
                effective_base is not None
                and page.version is not None
                and effective_base > page.version
            ):
                return f"Error: base_version {effective_base} is ahead of current page v{page.version}."

            try:
                draft = await wiki_service.create_draft(
                    session,
                    page_id=page.id,
                    author_id=employee.id,
                    content_md=content,
                    note=note,
                    source="mcp_claude_desktop",
                    base_version=effective_base,
                )
            except wiki_service.PageChangedError as e:
                return f"Error: {e}"
            draft.page = page
            from app.services import contribution_service
            from app.services.contribution_service import wiki_draft_adapter
            await contribution_service.notify_submitted(
                session, wiki_draft_adapter, draft, employee,
            )
            await session.commit()

        return (
            f"Draft submitted for `{slug}` (Draft ID: `{draft.id}`, based on v{effective_base}).\n"
            f"An editor will review it. Note: {note or '(none)'}"
        )

    # =========================================================================
    # Tier 3 — Direct Edit (editor/admin only, no review)
    # =========================================================================

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("edit_wiki_page", query_arg="slug")
    async def edit_wiki_page(
        slug: str,
        content_md: str,
        change_note: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
    ) -> str:
        """
        Directly edit a wiki page. Needs the right to upload for the page.
        Creates a revision in history immediately — no review step.

        Use propose_wiki_edit() instead when another person should check the change.

        Args:
            slug: Target page slug.
            content_md: Full new content in Markdown.
            change_note: Optional one-line description of the change.
            scope_type: Optional — "global" or "department". If the
                same slug exists in multiple scopes you MUST pass this. Defaults
                to "global" when only one match exists.
            scope_id: Required UUID when scope_type is "department".
        """
        from app.database import async_session_factory
        from app.database.models import Employee
        from app.services import wiki_service
        from app.services.wiki_links import UnknownLinkError, restore_links

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        if not slug or not content_md.strip():
            return "Error: slug and content_md are required."

        async with async_session_factory() as session:
            page, error = await _find_page_to_change(session, identity, slug, scope_type, scope_id)
            if error:
                return error
            try:
                content = restore_links(page.id, content_md.strip(), page.content_md)
            except UnknownLinkError as e:
                return f"Error: {e}"
            employee = await session.get(Employee, identity.employee_id)

            try:
                await wiki_service.direct_edit_page(session, page, employee.id, content, change_note)
            except wiki_service.PageChangedError as e:
                return f"Error: {e}"
            edited_scope_type = page.scope_type or "global"
            edited_scope_id = page.scope_id
            await wiki_service.regenerate_index(
                session, scope_type=edited_scope_type, scope_id=edited_scope_id,
            )
            await wiki_service.append_log(
                session,
                f"Edited page: {page.title} ({slug}) → v{page.version} via MCP by {employee.name or employee.email}",
                scope_type=edited_scope_type,
                scope_id=edited_scope_id,
            )
            await session.commit()
            await session.refresh(page)

        return f"Page `{slug}` updated to v{page.version}."

    # =========================================================================
    # Tier 4 — Review (editor/admin only)
    # =========================================================================

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("list_pending_drafts")
    async def list_pending_drafts(
        workspace_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """
        List pending wiki drafts awaiting editor review. Permission filtering
        is enforced at the SQL level so pagination is correct.

        Args:
            workspace_id: Optional. Filter to one department UUID.
                          Omit to see all accessible pending drafts.
            limit: Max drafts to return (default: 50).
            offset: Number of drafts to skip for pagination (default: 0).
        """
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.database import async_session_factory
        from app.database.models import WikiPage, WikiPageDraft
        from app.services.access import reviewable_clause

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            stmt = (
                select(WikiPageDraft)
                .join(WikiPage, WikiPage.id == WikiPageDraft.page_id)
                .where(WikiPageDraft.status == "pending", reviewable_clause(identity.access))
                .options(
                    selectinload(WikiPageDraft.page),
                    selectinload(WikiPageDraft.author),
                )
                .order_by(WikiPageDraft.created_at.asc())
                .offset(offset)
                .limit(limit)
            )
            if workspace_id:
                scope, error = _parse_scope(None, workspace_id)
                if error:
                    return "Error: workspace_id must be a valid UUID."
                stmt = stmt.where(WikiPage.scope_id == scope)

            drafts = (await session.execute(stmt)).scalars().all()

            lines = []
            for draft in drafts:
                page = draft.page
                if not page:
                    continue
                author = draft.author
                lines.append(
                    f"- **{page.slug}** | Draft `{draft.id}` | "
                    f"by {author.name if author else 'unknown'} | "
                    f"{draft.created_at.strftime('%Y-%m-%d %H:%M')} | "
                    f"note: {draft.note or '(none)'}"
                )

        if not lines:
            return "No pending drafts found."
        return f"**{len(lines)} pending draft(s):**\n\n" + "\n".join(lines)

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("review_draft", query_arg="draft_id")
    async def review_draft(draft_id: str) -> str:
        """
        Get full content of a pending draft for review.
        Returns the draft content alongside the current page content for comparison.

        Args:
            draft_id: UUID of the draft (from list_pending_drafts).
        """
        from app.database import async_session_factory
        from app.database.models import Employee
        from app.services.wiki_links import LinkMask, show_draft

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            draft, _, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error
            page = draft.page
            if not page:
                return "Error: parent wiki page not found."
            mask = await LinkMask.load(session, identity.access, [draft.content_md, page.content_md])
            author = await session.get(Employee, draft.author_id) if draft.author_id else None

        return (
            f"## Draft `{draft_id}`\n"
            f"**Page:** `{page.slug}` — {page.title}\n"
            f"**Author:** {author.name if author else 'unknown'}\n"
            f"**Status:** {draft.status}\n"
            f"**Note:** {draft.note or '(none)'}\n\n"
            f"---\n\n"
            f"### Proposed content\n\n{show_draft(mask, draft, draft.content_md)}\n\n"
            f"---\n\n"
            f"### Current page content (v{page.version})\n\n{mask.show(page.id, page.scope_id, page.content_md) or '_(empty)_'}"
        )

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("approve_draft", query_arg="draft_id")
    async def approve_draft(
        draft_id: str,
        reviewer_note: Optional[str] = None,
        edited_content_md: Optional[str] = None,
        allow_conflict: bool = False,
    ) -> str:
        """
        Approve a pending wiki draft of another person. Needs the right to upload for the page.

        The draft content (or your edited version) is written directly to the wiki page.
        A revision is created in history.

        Args:
            draft_id: UUID of the draft to approve.
            reviewer_note: Optional note to the author explaining the decision.
            edited_content_md: Optional — provide this to approve with your own edits
                               instead of the author's original content.
            allow_conflict: Set true to overwrite when the page has advanced past
                            the draft's base_version. Defaults to false (returns
                            a conflict error so the reviewer can re-base instead).
        """
        from app.database import async_session_factory
        from app.services import wiki_service
        from app.services.wiki_links import restore_draft_links

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            draft, employee, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error
            if draft.status != "pending":
                return f"Error: draft is already {draft.status}."
            page = draft.page
            if not page:
                return "Error: parent wiki page not found."

            # Authors cannot approve their own drafts (admins exempt).
            if employee.role != "admin" and draft.author_id == employee.id:
                return "Error: you cannot approve your own draft. Ask another editor to review it."

            try:
                if edited_content_md:
                    edited_content_md = restore_draft_links(draft, edited_content_md)
                await wiki_service.approve_draft(
                    session, draft, employee.id,
                    reviewer_note=reviewer_note,
                    edited_content_md=edited_content_md,
                    allow_conflict=allow_conflict,
                )
            except wiki_service.DraftConflictError as e:
                return (
                    f"Conflict: {e}. Re-call with allow_conflict=true to overwrite "
                    "or supply edited_content_md after merging the latest changes."
                )
            except ValueError as e:
                return f"Error: {e}"
            approved_scope_type = page.scope_type or "global"
            approved_scope_id = page.scope_id
            await wiki_service.regenerate_index(
                session, scope_type=approved_scope_type, scope_id=approved_scope_id,
            )
            await wiki_service.append_log(
                session,
                f"Approved draft for: {page.title} ({page.slug}) → v{page.version} via MCP by {employee.name or employee.email}",
                scope_type=approved_scope_type,
                scope_id=approved_scope_id,
            )
            from app.services import contribution_service
            from app.services.contribution_service import wiki_draft_adapter
            await contribution_service.notify_approved(
                session, wiki_draft_adapter, draft, employee,
                version_label=f"v{page.version}",
            )
            await session.commit()

        return f"Draft `{draft_id}` approved. Page `{page.slug}` updated to v{page.version}."

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("reject_draft", query_arg="draft_id")
    async def reject_draft(draft_id: str, reviewer_note: str) -> str:
        """
        Reject a pending wiki draft. reviewer_note is required — the author needs
        to understand why their proposal was not accepted.

        Args:
            draft_id: UUID of the draft to reject.
            reviewer_note: Required explanation for the author.
        """
        from app.database import async_session_factory
        from app.services import wiki_service

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        if not reviewer_note or not reviewer_note.strip():
            return "Error: reviewer_note is required when rejecting a draft."

        async with async_session_factory() as session:
            draft, employee, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error
            if draft.status != "pending":
                return f"Error: draft is already {draft.status}."
            page = draft.page
            if not page:
                return "Error: parent wiki page not found."

            await wiki_service.reject_draft(session, draft, employee.id, reviewer_note.strip())
            from app.services import contribution_service
            from app.services.contribution_service import wiki_draft_adapter
            await contribution_service.notify_rejected(
                session, wiki_draft_adapter, draft, employee, reason=reviewer_note.strip(),
            )
            await session.commit()

        return f"Draft `{draft_id}` rejected. Note to author: {reviewer_note}"

    # =========================================================================
    # Tier 5 — needs_revision flow (request changes / resubmit / withdraw)
    # =========================================================================

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("request_changes_on_draft", query_arg="draft_id")
    async def request_changes_on_draft(draft_id: str, reviewer_note: str) -> str:
        """
        Send a pending wiki draft back to the author for revisions.

        Use this instead of reject() when the contribution is on the right
        track but needs edits. The author can then resubmit via
        resubmit_draft() — the draft is kept and its revision_round bumps.

        Args:
            draft_id: UUID of the pending draft.
            reviewer_note: Required — explain what needs to change.
        """
        from app.database import async_session_factory
        from app.services import contribution_service
        from app.services.contribution_service import (
            InvalidTransition,
            wiki_draft_adapter,
        )

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        if not reviewer_note or not reviewer_note.strip():
            return "Error: reviewer_note is required when requesting changes."

        async with async_session_factory() as session:
            draft, employee, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error
            page = draft.page
            if not page:
                return "Error: parent wiki page not found."

            try:
                await contribution_service.request_changes(
                    session, wiki_draft_adapter, draft, employee, reviewer_note.strip(),
                )
            except InvalidTransition as e:
                return f"Error: {e}"
            await session.commit()

        return (
            f"Draft `{draft_id}` returned to author with note: {reviewer_note}\n"
            f"The author can resubmit when ready."
        )

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("resubmit_draft", query_arg="draft_id")
    async def resubmit_draft(
        draft_id: str,
        content_md: str,
        note: Optional[str] = None,
    ) -> str:
        """
        Resubmit a draft that a reviewer sent back for changes (status:
        needs_revision). Author-only. Bumps revision_round and snapshots the
        prior submission to the rounds history.

        Args:
            draft_id: UUID of the draft to resubmit.
            content_md: New full content (max 50,000 chars).
            note: Optional one-line author note about this round.
        """
        from app.database import async_session_factory
        from app.services import contribution_service
        from app.services.contribution_service import InvalidTransition
        from app.services.wiki_links import UnknownLinkError, restore_draft_links

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        if not content_md or not content_md.strip():
            return "Error: content_md is required."
        if len(content_md) > 50_000:
            return "Error: content_md exceeds 50,000 character limit."

        async with async_session_factory() as session:
            draft, employee, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error

            try:
                await contribution_service.resubmit_wiki_draft(
                    session, draft, employee, restore_draft_links(draft, content_md.strip()), author_note=note,
                )
            except (InvalidTransition, UnknownLinkError) as e:
                return f"Error: {e}"
            await session.commit()

        return (
            f"Draft `{draft_id}` resubmitted (round {draft.revision_round}). "
            "Reviewers have been notified."
        )

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("withdraw_draft", query_arg="draft_id")
    async def withdraw_draft(draft_id: str) -> str:
        """
        Withdraw your own draft (pending or needs_revision). Removes it from
        the reviewer queue. Author-only — admins can also withdraw via API.

        Args:
            draft_id: UUID of the draft to withdraw.
        """
        from app.database import async_session_factory
        from app.services import contribution_service
        from app.services.contribution_service import (
            InvalidTransition,
            wiki_draft_adapter,
        )

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            draft, employee, error = await _find_draft_to_change(session, identity, draft_id)
            if error:
                return error

            try:
                await contribution_service.withdraw(
                    session, wiki_draft_adapter, draft, employee,
                )
            except InvalidTransition as e:
                return f"Error: {e}"
            await session.commit()

        return f"Draft `{draft_id}` withdrawn."

    # =========================================================================
    # Tier 6 — Create new pages (propose for contributors, direct for editors)
    # =========================================================================

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("propose_wiki_create", query_arg="slug")
    async def propose_wiki_create(
        slug: str,
        title: str,
        content_md: str,
        page_type: str = "concept",
        knowledge_type_slugs: Optional[list[str]] = None,
        scope_type: str = "global",
        scope_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> str:
        """
        Propose a brand new wiki page for review. Needs the right to upload in the
        department for every given knowledge type. The page is created when another
        person approves the draft.

        Use search_wiki() first to check whether a similar page already
        exists — proposing duplicates wastes reviewer time.

        Args:
            slug: Unique URL slug, no whitespace, not _index or _log.
            title: Display title.
            content_md: Full Markdown content (max 50,000 chars).
            page_type: One of entity | concept | source | topic.
            knowledge_type_slugs: Knowledge types of the page. Only people with a right for all of them can see it. At least one, except for admins.
            scope_type: "global" (admins only) | "department".
            scope_id: Required UUID when scope_type is department.
            note: One-line description of why this page should exist.
        """
        from app.database import async_session_factory
        from app.database.models import Employee
        from app.services import contribution_service, wiki_service
        from app.services.contribution_service import wiki_draft_adapter

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            employee = await session.get(Employee, identity.employee_id)
            slug = slug.strip()
            types = list(knowledge_type_slugs or [])
            sid, error = await _check_new_page(
                session, employee, slug, title, content_md, page_type, types, scope_type, scope_id,
            )
            if error:
                return error

            suggested_metadata = {
                "slug": slug, "title": title, "page_type": page_type,
                "knowledge_type_slugs": types,
                "scope_type": scope_type,
                "scope_id": str(sid) if sid else None,
            }
            draft = await wiki_service.create_draft(
                session,
                page_id=None,
                author_id=employee.id,
                content_md=content_md.strip(),
                note=note,
                source="mcp_claude_desktop",
                base_version=None,
                draft_kind="create",
                suggested_metadata=suggested_metadata,
            )
            await contribution_service.notify_submitted(
                session, wiki_draft_adapter, draft, employee,
            )
            await session.commit()

        return (
            f"Create draft submitted for new page `{slug}` "
            f"(Draft ID: `{draft.id}`).\nAn editor will review and approve. "
            f"Note: {note or '(none)'}"
        )

    @kb_tool(mcp, requires=CAN_CHANGE_WIKI)
    @logged_tool("create_wiki_page", query_arg="slug")
    async def create_wiki_page(
        slug: str,
        title: str,
        content_md: str,
        page_type: str = "concept",
        knowledge_type_slugs: Optional[list[str]] = None,
        scope_type: str = "global",
        scope_id: Optional[str] = None,
    ) -> str:
        """
        Directly create a new wiki page without a review step. Needs the right to
        upload in the department for every given knowledge type.

        Use propose_wiki_create() instead when another person should check the page.

        Args:
            slug: Unique URL slug.
            title: Display title.
            content_md: Full Markdown content.
            page_type: entity | concept | source | topic.
            knowledge_type_slugs: Knowledge types of the page, at least one except for admins.
            scope_type: "global" (admins only) | "department".
            scope_id: UUID when scope_type is department.
        """
        from app.database import async_session_factory
        from app.database.models import Employee
        from app.services import wiki_service

        identity, err = await _get_identity()
        if err:
            return err
        assert identity is not None

        async with async_session_factory() as session:
            employee = await session.get(Employee, identity.employee_id)
            slug = slug.strip()
            types = list(knowledge_type_slugs or [])
            sid, error = await _check_new_page(
                session, employee, slug, title, content_md, page_type, types, scope_type, scope_id,
            )
            if error:
                return error

            page = await wiki_service.apply_create(
                session,
                slug=slug, title=title, page_type=page_type,
                content_md=content_md.strip(), summary="",
                knowledge_type_slugs=types,
                source_ids=[],
                scope_type=scope_type, scope_id=sid,
                change_type="editor_create", changed_by_id=employee.id,
            )
            await wiki_service.regenerate_index(
                session, scope_type=scope_type, scope_id=sid,
            )
            await wiki_service.append_log(
                session,
                f"Created page: {title} ({slug}) via MCP by {employee.name or employee.email}",
                scope_type=scope_type, scope_id=sid,
            )
            await session.commit()

        return f"Page `{slug}` created at v{page.version}."
