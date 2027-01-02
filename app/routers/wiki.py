"""
Wiki REST router — access to LLM-compiled wiki pages.

Who may see or change a page is decided in app/services/access.py. Everybody
except admins gets index and briefing built from the visible pages, and links to
other pages masked (app/services/wiki_links.py).
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.database import get_db
from app.database.models import (
    Department,
    Employee,
    Source,
    WikiPage,
    WikiPageRevision,
)
from app.services import wiki_service
from app.services.access import (
    RESERVED_SLUGS,
    Access,
    access_of,
    document_clause,
    page_clause,
    require_new_page,
    require_page,
)
from app.services.audit_service import log_audit
from app.services.auth_service import get_current_user, require_admin, require_manager
from app.services.wiki_links import (
    LinkMask,
    UnknownLinkError,
    render_visible,
    restore_links,
)

router = APIRouter()


class WikiPageSummary(BaseModel):
    slug: str
    title: str
    page_type: str
    status: str = "seed"
    summary: str
    knowledge_type_slugs: list[str]
    source_ids: list[uuid.UUID]
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    scope_name: Optional[str] = None
    version: int
    can_edit: bool = False
    updated_at: str


class WikiScope(BaseModel):
    scope_type: str
    scope_id: Optional[uuid.UUID] = None
    name: str


class WikiPageDetail(WikiPageSummary):
    content_md: str
    backlinks: list[str]
    outlinks: list[str]
    orphaned: bool = False


class WikiDirectEditRequest(BaseModel):
    content_md: str
    change_note: Optional[str] = None

    @field_validator("content_md")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("content_md must not be empty")
        return v


class WikiDirectCreateRequest(BaseModel):
    slug: str
    title: str
    page_type: str = "concept"
    knowledge_type_slugs: list[str] = []
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    content_md: str
    summary: str = ""

    @field_validator("content_md")
    @classmethod
    def content_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("content_md must not be empty")
        if len(v) > 50_000:
            raise ValueError("content_md exceeds 50,000 character limit")
        return v

    @field_validator("slug")
    @classmethod
    def slug_format(cls, v: str) -> str:
        wiki_service.check_new_slug(v.strip())
        return v.strip()

    @field_validator("page_type")
    @classmethod
    def page_type_known(cls, v: str) -> str:
        if v not in wiki_service.PAGE_TYPES:
            raise ValueError(f"page_type must be one of {sorted(wiki_service.PAGE_TYPES)}")
        return v

    @field_validator("scope_type")
    @classmethod
    def scope_known(cls, v: str) -> str:
        if v not in ("global", "department"):
            raise ValueError("scope_type must be global or department")
        return v


class WikiRevisionSummary(BaseModel):
    id: uuid.UUID
    version: int
    change_type: str
    changed_by_name: Optional[str] = None
    change_note: Optional[str] = None
    created_at: str


async def _summaries(
    db: AsyncSession, access: Access, rows: list[tuple[WikiPage, Optional[str]]],
) -> list[WikiPageSummary]:
    """Pages as this reader may see them. `rows` are pages with the name of their department."""
    mask = await LinkMask.load(db, access, [p.summary for p, _ in rows])
    sources = {sid for p, _ in rows for sid in p.source_ids or []}
    if sources and not access.is_admin:
        sources = set((await db.execute(
            select(Source.id).where(Source.id.in_(sources), document_clause(access, "view"))
        )).scalars())
    return [
        WikiPageSummary(
            slug=p.slug,
            title=p.title,
            page_type=p.page_type,
            status=p.status or "seed",
            summary=mask.show(p.id, p.scope_id, p.summary),
            # Slugs with "_" are internal marks, not knowledge types
            knowledge_type_slugs=[t for t in p.knowledge_type_slugs or [] if not t.startswith("_")],
            source_ids=[sid for sid in p.source_ids or [] if sid in sources],
            scope_type=p.scope_type or "global",
            scope_id=p.scope_id,
            scope_name=name,
            version=p.version or 1,
            can_edit=access.covers_page("upload", p.scope_type, p.scope_id, p.knowledge_type_slugs),
            updated_at=p.updated_at.isoformat() if p.updated_at else "",
        )
        for p, name in rows
    ]


async def _detail(db: AsyncSession, user: Employee, page: WikiPage) -> WikiPageDetail:
    access = access_of(user)
    name = None
    if page.scope_type == "department":
        name = (await db.execute(select(Department.name).where(Department.id == page.scope_id))).scalar()
    [summary] = await _summaries(db, access, [(page, name)])
    mask = await LinkMask.load(db, access, [page.content_md])
    return WikiPageDetail(
        **summary.model_dump(),
        content_md=mask.show(page.id, page.scope_id, page.content_md),
        backlinks=await wiki_service.get_backlinks(db, access, page),
        outlinks=await wiki_service.get_outlinks(db, access, page),
        orphaned=page.orphaned or False,
    )


def _in_scope(scope_type: Optional[str], scope_id: Optional[uuid.UUID]):
    """Condition for the pages of one scope. Without a type: the global scope."""
    if (scope_type or "global") == "global":
        return and_(WikiPage.scope_type == "global", WikiPage.scope_id.is_(None))
    return and_(WikiPage.scope_type == scope_type, WikiPage.scope_id == scope_id)


def _pages_with_scope_name(*columns):
    """Select with the department name of each page as `scope_name`."""
    return (
        select(*columns, case((WikiPage.scope_type == "department", Department.name), else_=None).label("scope_name"))
        .select_from(WikiPage)
        .outerjoin(Department, and_(WikiPage.scope_id == Department.id, WikiPage.scope_type == "department"))
    )


def _refuse_reserved(slug: str) -> None:
    if slug in RESERVED_SLUGS:
        raise HTTPException(400, "Reserved pages cannot be changed")


@router.get("/wiki/pages", response_model=list[WikiPageSummary])
async def list_wiki_pages(
    page_type: Optional[str] = Query(None),
    knowledge_type_slug: Optional[str] = Query(None),
    scope_type: Optional[str] = Query(None, description="Filter to a specific scope: global or department"),
    scope_id: Optional[uuid.UUID] = Query(None, description="UUID of the scope (required for department)"),
    limit: Optional[int] = Query(None, ge=1, le=500, description="Without it: all pages"),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List the wiki pages that the user may see, all of them unless `limit` is given.

    Optional `scope_type` + `scope_id` narrow the result to one scope. Each page
    has a `scope_name`, because the same slug can exist in several departments.
    """
    access = access_of(user)
    stmt = (
        _pages_with_scope_name(WikiPage)
        .options(defer(WikiPage.content_md, raiseload=True))
        .where(page_clause(access, "view"))
        .order_by(WikiPage.updated_at.desc(), WikiPage.id)
        .limit(limit)
        .offset(offset)
    )
    if scope_type:
        stmt = stmt.where(_in_scope(scope_type, scope_id))
    if page_type:
        stmt = stmt.where(WikiPage.page_type == page_type)
    if knowledge_type_slug:
        stmt = stmt.where(WikiPage.knowledge_type_slugs.any(knowledge_type_slug))  # type: ignore[arg-type]

    rows = (await db.execute(stmt)).all()
    return await _summaries(db, access, [(r.WikiPage, r.scope_name) for r in rows])


# Declared before the page itself, whose path would match this one as well
@router.get("/wiki/pages/{slug:path}/revisions", response_model=list[WikiRevisionSummary])
async def list_wiki_page_revisions(
    slug: str,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List revision history for a wiki page (most recent first)."""
    page = await require_page(db, user, slug, "view", scope_type, scope_id)
    rows = (await db.execute(
        select(WikiPageRevision, Employee.name.label("changed_by_name"))
        .outerjoin(Employee, WikiPageRevision.changed_by_id == Employee.id)
        .where(WikiPageRevision.page_id == page.id)
        .order_by(WikiPageRevision.version.desc())
        .limit(limit)
    )).all()
    # Notes and names belong to the discussion between authors and reviewers
    full = access_of(user).covers_page("upload", page.scope_type, page.scope_id, page.knowledge_type_slugs)
    return [
        WikiRevisionSummary(
            id=r.WikiPageRevision.id,
            version=r.WikiPageRevision.version,
            change_type=r.WikiPageRevision.change_type,
            changed_by_name=r.changed_by_name if full else None,
            change_note=r.WikiPageRevision.change_note if full else None,
            created_at=r.WikiPageRevision.created_at.isoformat(),
        )
        for r in rows
    ]


@router.get("/wiki/pages/{slug:path}", response_model=WikiPageDetail)
async def get_wiki_page(
    slug: str,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    return await _detail(db, user, await require_page(db, user, slug, "view", scope_type, scope_id))


@router.get("/wiki/index")
async def get_wiki_index(
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """The catalog of the visible pages in a scope (default: global)."""
    return {"content_md": await render_visible(
        db, access_of(user), wiki_service.render_index, scope_type, scope_id,
    )}


@router.get("/wiki/my-scopes", response_model=list[WikiScope])
async def list_my_wiki_scopes(
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Scopes for the scope switcher: the user's departments, and for admins all and "Global"."""
    access = access_of(user)
    stmt = select(Department.id, Department.name).order_by(Department.name)
    scopes: list[WikiScope] = []
    if access.is_admin:
        scopes.append(WikiScope(scope_type="global", scope_id=None, name="Global"))
    else:
        stmt = stmt.where(Department.id.in_(access.departments("view")))
    for d in (await db.execute(stmt)).all():
        scopes.append(WikiScope(scope_type="department", scope_id=d.id, name=d.name))
    return scopes


@router.get("/wiki/log")
async def get_wiki_log(
    db: AsyncSession = Depends(get_db),
    _admin: Employee = Depends(require_admin),
):
    """The activity log. Its lines are free text that cannot be filtered, so it is for admins."""
    page = await wiki_service.get_page_by_slug(db, wiki_service.LOG_SLUG)
    return {"content_md": page.content_md if page else ""}


@router.post("/wiki/pages", response_model=WikiPageDetail, status_code=201)
async def direct_create_wiki_page(
    body: WikiDirectCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Create a page without a review step."""
    await require_new_page(db, user, body.scope_type, body.scope_id, body.knowledge_type_slugs, body.slug)
    try:
        restore_links(user.id, f"{body.content_md}\n{body.summary}")  # a new page has no stored links
    except UnknownLinkError as e:
        raise HTTPException(400, str(e))
    page = await wiki_service.apply_create(
        db,
        slug=body.slug, title=body.title, page_type=body.page_type,
        content_md=body.content_md, summary=body.summary,
        knowledge_type_slugs=list(body.knowledge_type_slugs), source_ids=[],
        scope_type=body.scope_type, scope_id=body.scope_id,
        change_type="editor_create", changed_by_id=user.id,
    )
    await log_audit(db, user, "create", "wiki_page", str(page.id), reason=f"direct create: {page.slug}")
    await wiki_service.regenerate_index(db, scope_type=page.scope_type or "global", scope_id=page.scope_id)
    await wiki_service.append_log(
        db,
        f"Created page: {page.title} ({page.slug}) by {user.name or user.email}",
        scope_type=page.scope_type or "global", scope_id=page.scope_id,
    )
    await db.commit()
    await db.refresh(page)
    return await _detail(db, user, page)


class WikiPageStatusUpdate(BaseModel):
    status: str


@router.patch("/wiki/pages/{slug:path}/status")
async def update_wiki_page_status(
    slug: str,
    body: WikiPageStatusUpdate,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Update the lifecycle status of a wiki page (seed/developing/mature/evergreen)."""
    valid_statuses = {"seed", "developing", "mature", "evergreen"}
    if body.status not in valid_statuses:
        raise HTTPException(400, f"Invalid status. Must be one of: {valid_statuses}")

    _refuse_reserved(slug)
    page = await require_page(db, user, slug, "upload", scope_type, scope_id)
    page.status = body.status
    await db.commit()
    await db.refresh(page)
    return {"slug": page.slug, "status": page.status}


@router.put("/wiki/pages/{slug:path}", response_model=WikiPageDetail)
async def direct_edit_wiki_page(
    slug: str,
    body: WikiDirectEditRequest,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Edit a page without a review step. Creates a revision.

    `scope_type` and `scope_id` select the page when the same slug exists in
    several scopes.
    """
    _refuse_reserved(slug)
    page = await require_page(db, user, slug, "upload", scope_type, scope_id)
    try:
        content = restore_links(page.id, body.content_md, page.content_md)
    except UnknownLinkError as e:
        raise HTTPException(400, str(e))
    try:
        await wiki_service.direct_edit_page(db, page, user.id, content, body.change_note)
    except wiki_service.PageChangedError as e:
        raise HTTPException(409, str(e))
    await log_audit(db, user, "update", "wiki_page", str(page.id), reason=f"direct edit: {slug}")
    edited_scope_type = page.scope_type or "global"
    edited_scope_id = page.scope_id
    await wiki_service.regenerate_index(db, scope_type=edited_scope_type, scope_id=edited_scope_id)
    await wiki_service.append_log(
        db,
        f"Edited page: {page.title} ({slug}) → v{page.version} by {user.name or user.email}",
        scope_type=edited_scope_type,
        scope_id=edited_scope_id,
    )
    await db.commit()
    await db.refresh(page)

    return await _detail(db, user, page)


@router.post("/wiki/pages/{slug:path}/revisions/{version}/rollback", response_model=WikiPageDetail)
async def rollback_wiki_page(
    slug: str,
    version: int,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_admin),
):
    """Rollback a wiki page to a specific version. Admin only."""
    page = await require_page(db, user, slug, "upload", scope_type, scope_id)

    try:
        await wiki_service.rollback_to_revision(db, page, version, user.id)
    except wiki_service.PageChangedError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))

    await log_audit(db, user, "update", "wiki_page", str(page.id), reason=f"rollback to v{version}: {slug}")
    await db.commit()
    await db.refresh(page)

    return await _detail(db, user, page)


@router.get("/wiki/orphaned", response_model=list[WikiPageSummary])
async def list_orphaned_wiki_pages(
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_admin),
):
    """List wiki pages that have no source document (orphaned). Admin only."""
    pages = (await db.execute(
        select(WikiPage).where(WikiPage.orphaned == True).order_by(WikiPage.updated_at.desc())  # noqa: E712
    )).scalars().all()
    return await _summaries(db, access_of(user), [(p, None) for p in pages])


@router.delete("/wiki/pages/{slug:path}")
async def delete_wiki_page(
    slug: str,
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Delete a wiki page. The text of pages that link to it stays unchanged."""
    _refuse_reserved(slug)
    page = await require_page(db, user, slug, "upload", scope_type, scope_id)

    deleted_title = page.title
    deleted_scope_type = page.scope_type or "global"
    deleted_scope_id = page.scope_id
    await log_audit(db, user, "delete", "wiki", slug, reason=deleted_title)
    await wiki_service.delete_page(db, page)
    await wiki_service.regenerate_index(db, scope_type=deleted_scope_type, scope_id=deleted_scope_id)
    await wiki_service.append_log(db, f"Deleted page: {deleted_title} ({slug})")
    await db.commit()
    return {"ok": True, "deleted_slug": slug}


@router.get("/wiki/graph")
async def get_wiki_graph(
    slug: Optional[str] = Query(None, description="Center the graph on this slug; omit for full graph"),
    depth: int = Query(1, ge=1, le=3),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Return the visible pages and the links between them."""
    access = access_of(user)
    if slug:
        page = await require_page(db, user, slug)
        return await wiki_service.get_neighborhood(db, access, page, depth=depth)

    visible = page_clause(access, "view")
    total = (await db.execute(select(func.count()).select_from(WikiPage).where(visible))).scalar() or 0
    pages = (await db.execute(
        _pages_with_scope_name(
            WikiPage.slug, WikiPage.title, WikiPage.page_type, WikiPage.status,
            WikiPage.scope_type, WikiPage.scope_id,
        )
        .where(visible)
        .order_by(WikiPage.slug, WikiPage.id)
        .offset(offset)
        .limit(limit)
    )).all()

    # All links come with the first batch
    links = []
    if offset == 0:
        edges = wiki_service.visible_edges(access)
        links = (await db.execute(select(edges.c.from_slug, edges.c.to_slug))).all()

    return {
        "nodes": [
            {
                "slug": r.slug,
                "title": r.title,
                "page_type": r.page_type,
                "status": r.status,
                "scope_type": r.scope_type or "global",
                "scope_id": str(r.scope_id) if r.scope_id else None,
                "scope_name": r.scope_name,
            }
            for r in pages
        ],
        "edges": [{"from": r.from_slug, "to": r.to_slug} for r in links],
        "total": total,
        "offset": offset,
        "has_more": offset + limit < total,
    }


@router.get("/wiki/lint")
async def get_wiki_lint(
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: Employee = Depends(require_admin),
):
    """Diagnose dead links, orphan pages, and contradiction nodes in a scope."""
    return await wiki_service.lint_wiki(db, scope_type=scope_type or "global", scope_id=scope_id)


@router.get("/wiki/hot")
async def get_wiki_hot(
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """A briefing about the visible pages in a scope (default: global)."""
    return {"content_md": await render_visible(
        db, access_of(user), wiki_service.render_hot, scope_type, scope_id,
    )}


@router.post("/wiki/hot/rebuild")
async def rebuild_wiki_hot(
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: Employee = Depends(require_admin),
):
    """Rebuild the stored `_hot` page of a scope."""
    page = await wiki_service.regenerate_hot_cache(db, scope_type=scope_type or "global", scope_id=scope_id)
    await db.commit()
    return {"ok": True, "content_md": page.content_md}
