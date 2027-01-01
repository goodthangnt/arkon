"""
Wiki Draft router — propose, review, approve, and reject wiki page drafts.

A draft takes department and knowledge types from its page. Proposing and
reviewing both need the right to upload there; nobody except admins approves
an own draft. See app/services/access.py.
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.database.models import (
    Department,
    Employee,
    KnowledgeType,
    WikiBranch,
    WikiDraftRound,
    WikiPage,
    WikiPageDraft,
)
from app.services import contribution_service, wiki_service
from app.services.access import (
    RESERVED_SLUGS,
    Access,
    access_of,
    covers_draft_change,
    draft_clause,
    draft_target,
    find_draft,
    page_clause,
    require_new_page,
    require_page,
    reviewable_clause,
    reviewers_of,
)
from app.services.ai_review.runner import RESULT_VERSION
from app.services.audit_service import log_audit
from app.services.auth_service import get_current_user, require_manager
from app.services.contribution_service import (
    InvalidTransition,
    wiki_draft_adapter,
)
from app.services.wiki_links import (
    LinkMask,
    UnknownLinkError,
    restore_draft_links,
    restore_links,
    show_draft,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class ProposeDraftRequest(BaseModel):
    content_md: str
    note: Optional[str] = None
    base_version: Optional[int] = None
    scope_type: Optional[str] = None
    scope_id: Optional[uuid.UUID] = None
    branch_id: Optional[uuid.UUID] = None

    @field_validator("content_md")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("content_md must not be empty")
        if len(v) > 50_000:
            raise ValueError("content_md exceeds 50,000 character limit")
        return v


class ProposeCreateRequest(BaseModel):
    slug: str
    title: str
    page_type: str = "concept"
    knowledge_type_slugs: list[str] = []
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    content_md: str
    summary: str = ""
    note: Optional[str] = None
    branch_id: Optional[uuid.UUID] = None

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


class BulkApproveRequest(BaseModel):
    draft_ids: list[uuid.UUID]
    allow_conflict: bool = False
    reviewer_note: Optional[str] = None  # applied to every draft


class BulkApproveItemResult(BaseModel):
    draft_id: uuid.UUID
    status: str  # "approved" | "skipped" | "error"
    message: Optional[str] = None
    page_version: Optional[int] = None


class BulkApproveResponse(BaseModel):
    results: list[BulkApproveItemResult]
    approved: int
    skipped: int
    errored: int


class ApproveDraftRequest(BaseModel):
    reviewer_note: Optional[str] = None
    edited_content_md: Optional[str] = None
    allow_conflict: bool = False
    # When approving a draft_kind='create' draft, the reviewer can override
    # the contributor's suggested metadata before materialising the page.
    final_slug: Optional[str] = None
    final_title: Optional[str] = None
    final_page_type: Optional[str] = None
    final_knowledge_type_slugs: Optional[list[str]] = None


class RejectDraftRequest(BaseModel):
    reviewer_note: str

    @field_validator("reviewer_note")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reviewer_note is required when rejecting")
        return v


class RequestChangesRequest(BaseModel):
    reviewer_note: str

    @field_validator("reviewer_note")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("reviewer_note is required when requesting changes")
        return v


class ResubmitDraftRequest(BaseModel):
    content_md: str
    note: Optional[str] = None

    @field_validator("content_md")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("content_md must not be empty")
        if len(v) > 50_000:
            raise ValueError("content_md exceeds 50,000 character limit")
        return v


class DraftRoundResponse(BaseModel):
    id: uuid.UUID
    round_no: int
    content_md: str
    author_note: Optional[str]
    reviewer_return_note: Optional[str]
    ai_check_results: Optional[dict] = None
    submitted_at: str


class AuthorStats(BaseModel):
    """Lightweight author reputation surfaced alongside each draft."""
    approved: int = 0
    rejected: int = 0
    needs_revision: int = 0
    total_reviewed: int = 0
    accuracy: float = 0.0  # approved / (approved + rejected); 0..1


class SuggestedReviewer(BaseModel):
    """Reviewer the system would route this draft to based on past activity."""
    id: uuid.UUID
    name: Optional[str] = None
    email: Optional[str] = None
    score: int  # number of past approvals on overlapping pages


class DraftResponse(BaseModel):
    id: uuid.UUID
    page_id: Optional[uuid.UUID] = None
    page_slug: str
    page_title: str
    page_scope_type: str = "global"
    page_scope_id: Optional[uuid.UUID] = None
    page_scope_name: Optional[str] = None
    page_version: int
    base_version: Optional[int] = None
    has_conflict: bool = False
    draft_kind: str = "edit"
    suggested_metadata: Optional[dict] = None
    author_id: Optional[uuid.UUID]
    author_name: Optional[str]
    author_stats: Optional[AuthorStats] = None
    suggested_reviewers: list[SuggestedReviewer] = []
    content_md: str
    note: Optional[str]
    status: str
    revision_round: int = 0
    last_returned_note: Optional[str] = None
    ai_check_status: str = "pending"
    ai_check_results: Optional[dict] = None
    ai_checked_at: Optional[str] = None
    source: str
    can_review: bool = False
    reviewed_by_name: Optional[str] = None
    reviewed_at: Optional[str] = None
    reviewer_note: Optional[str] = None
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _load_draft(db: AsyncSession, user: Employee, draft_id: str, change: bool = False) -> WikiPageDraft:
    """404 when the draft is not visible, 403 when `change` is asked for and not allowed."""
    try:
        did = uuid.UUID(draft_id)
    except ValueError:
        raise HTTPException(400, "Invalid draft ID format")
    access = access_of(user)
    draft = await find_draft(db, access, did)
    if draft is None:
        raise HTTPException(404, "Draft not found")
    if change and not covers_draft_change(access, draft):
        raise HTTPException(403, "You do not have the right to change this page")
    return draft


async def _own_branch(
    db: AsyncSession, user: Employee, branch_id: Optional[uuid.UUID],
    scope_type: str, scope_id: Optional[uuid.UUID],
) -> Optional[uuid.UUID]:
    """Id of the branch for a new draft: the user's own, still open, and in the same scope."""
    if branch_id is None:
        return None
    branch = await db.get(WikiBranch, branch_id)
    if (
        branch is None or branch.author_id != user.id or branch.status != "draft"
        or (branch.scope_type, branch.scope_id) != (scope_type, scope_id)
    ):
        raise HTTPException(400, "Choose one of your own open branches in the same department")
    return branch.id


def _restored(restore, *args) -> str:
    """A text with the original links back, or 400 when it contains an unknown marker."""
    try:
        return restore(*args)
    except UnknownLinkError as e:
        raise HTTPException(400, str(e))


def _checks(access: Access, results: Optional[dict]) -> Optional[dict]:
    """Older results may name pages that the reader has no right for."""
    return results if access.is_admin or (results or {}).get("version") == RESULT_VERSION else None


def _expire_after_failed_approve(
    db: AsyncSession, draft: WikiPageDraft, page: Optional[WikiPage],
) -> None:
    """Expire ORM attributes touched by a partial approve so a savepoint
    rollback doesn't leave stale (e.g. bumped version) values on the
    identity-mapped objects. Safe to call with `page=None`."""
    try:
        db.expire(draft)
        if page is not None:
            db.expire(page)
    except Exception:
        # If the object is no longer in the session, nothing to expire.
        pass


async def _suggested_reviewers(
    db: AsyncSession,
    access: Access,
    draft: WikiPageDraft,
    limit: int = 3,
) -> list[SuggestedReviewer]:
    """Rank candidate reviewers by past activity on overlapping pages.

    Signal: count `wiki_page_revisions` rows (change_type in editor_edit /
    draft_approved / draft_approved_create) where the page either:
    - shares at least one knowledge_type_slug with this draft's page, OR
    - belongs to the same scope (project/department/global).

    Only people who may review this draft are considered. Excludes the
    draft's own author. Top `limit` returned with their approval count.
    """
    from app.database.models import WikiPageRevision

    scope_type, scope_id, kt_slugs = draft_target(draft, draft.page)
    allowed = await reviewers_of(db, scope_type, scope_id, kt_slugs)

    # Build the OR-filter that defines "similar pages".
    clauses = []
    if kt_slugs:
        clauses.append(WikiPage.knowledge_type_slugs.overlap(kt_slugs))  # type: ignore[arg-type]
    clauses.append(
        and_(WikiPage.scope_type == scope_type, WikiPage.scope_id == scope_id)
        if scope_id is not None
        else and_(WikiPage.scope_type == scope_type, WikiPage.scope_id.is_(None))
    )
    similar_pages_stmt = select(WikiPage.id).where(or_(*clauses), page_clause(access, "view"))

    # Rank by approval count across those pages.
    rows = (await db.execute(
        select(
            WikiPageRevision.changed_by_id,
            func.count(WikiPageRevision.id).label("cnt"),
        )
        .where(
            WikiPageRevision.changed_by_id.in_(allowed),
            WikiPageRevision.change_type.in_(
                ["editor_edit", "draft_approved", "draft_approved_create", "rollback"]
            ),
            WikiPageRevision.page_id.in_(similar_pages_stmt),
        )
        .group_by(WikiPageRevision.changed_by_id)
        .order_by(func.count(WikiPageRevision.id).desc())
        .limit(limit + 2)  # +2 so we can drop author + self if needed
    )).all()

    out: list[SuggestedReviewer] = []
    for row in rows:
        reviewer_id, count = row[0], int(row[1])
        if draft.author_id is not None and reviewer_id == draft.author_id:
            continue  # author can't review own draft
        emp = await db.get(Employee, reviewer_id)
        if not emp:
            continue
        out.append(SuggestedReviewer(
            id=emp.id, name=emp.name, email=emp.email, score=count,
        ))
        if len(out) >= limit:
            break
    return out


async def _author_stats(db: AsyncSession, access: Access, author_id: Optional[uuid.UUID]) -> Optional[AuthorStats]:
    """Count the drafts of this author that the reader may see, by final status.

    Returns None for anonymous / unknown authors. Cheap query — one
    aggregated SELECT against wiki_page_drafts indexed by author_id.
    """
    if not author_id:
        return None
    rows = (await db.execute(
        select(WikiPageDraft.status, func.count(WikiPageDraft.id))
        .where(WikiPageDraft.author_id == author_id, draft_clause(access))
        .group_by(WikiPageDraft.status)
    )).all()
    counts = {row[0]: int(row[1]) for row in rows}
    approved = counts.get("approved", 0)
    rejected = counts.get("rejected", 0)
    needs_revision = counts.get("needs_revision", 0)
    total = approved + rejected
    accuracy = (approved / total) if total > 0 else 0.0
    return AuthorStats(
        approved=approved,
        rejected=rejected,
        needs_revision=needs_revision,
        total_reviewed=total,
        accuracy=round(accuracy, 3),
    )


async def _draft_response(db: AsyncSession, user: Employee, draft: WikiPageDraft) -> DraftResponse:
    access = access_of(user)
    page = draft.page = await db.get(WikiPage, draft.page_id) if draft.page_id else None
    mask = await LinkMask.load(db, access, [draft.content_md])
    author = await db.get(Employee, draft.author_id) if draft.author_id else None
    reviewer = await db.get(Employee, draft.reviewed_by_id) if draft.reviewed_by_id else None
    current_version = page.version if page else 1
    has_conflict = bool(
        draft.status == "pending"
        and draft.base_version is not None
        and current_version is not None
        and draft.base_version < current_version
    )
    # Display slug/title come from the existing page for edit drafts, or
    # from the contributor's suggested metadata for create drafts. Scope is
    # also surfaced explicitly so the frontend can build correct deep links
    # even when the same slug exists in multiple scopes.
    suggested = draft.suggested_metadata or {}
    display_slug = (page.slug if page else suggested.get("slug")) or ""
    display_title = (page.title if page else suggested.get("title")) or ""
    page_scope_type, page_scope_id, _ = draft_target(draft, page)

    # Resolve a human label for the scope so the queue can render e.g. "IT"
    # next to a slug rather than the raw UUID.
    page_scope_name: Optional[str] = None
    if page_scope_id is not None:
        if page_scope_type == "department":
            d = await db.get(Department, page_scope_id)
            page_scope_name = d.name if d else None
    return DraftResponse(
        id=draft.id,
        page_id=draft.page_id,
        page_slug=display_slug,
        page_title=display_title,
        page_scope_type=page_scope_type,
        page_scope_id=page_scope_id,
        page_scope_name=page_scope_name,
        page_version=current_version or 1,
        base_version=draft.base_version,
        has_conflict=has_conflict,
        draft_kind=draft.draft_kind or "edit",
        suggested_metadata=suggested or None,
        author_id=draft.author_id,
        author_name=author.name if author else None,
        author_stats=await _author_stats(db, access, draft.author_id),
        suggested_reviewers=(
            await _suggested_reviewers(db, access, draft)
            if draft.status in ("pending", "needs_revision")
            else []
        ),
        content_md=show_draft(mask, draft, draft.content_md),
        note=draft.note,
        status=draft.status,
        revision_round=draft.revision_round or 0,
        last_returned_note=draft.last_returned_note,
        ai_check_status=draft.ai_check_status or "pending",
        ai_check_results=_checks(access, draft.ai_check_results),
        ai_checked_at=draft.ai_checked_at.isoformat() if draft.ai_checked_at else None,
        source=draft.source,
        can_review=covers_draft_change(access, draft) and (access.is_admin or draft.author_id != user.id),
        reviewed_by_name=reviewer.name if reviewer else None,
        reviewed_at=draft.reviewed_at.isoformat() if draft.reviewed_at else None,
        reviewer_note=draft.reviewer_note,
        created_at=draft.created_at.isoformat(),
        updated_at=draft.updated_at.isoformat(),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/wiki/pages/{slug:path}/drafts", response_model=DraftResponse, status_code=201)
async def propose_draft(
    slug: str,
    body: ProposeDraftRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Propose an edit to an existing wiki page. Creates a pending draft for editor review."""
    if slug in RESERVED_SLUGS:
        raise HTTPException(400, "Cannot propose drafts for reserved pages")
    page = await require_page(db, user, slug, "upload", body.scope_type, body.scope_id)
    branch_id = await _own_branch(db, user, body.branch_id, page.scope_type, page.scope_id)

    # If client passed base_version, sanity-check it matches a real prior
    # version (≤ current). If omitted, default to the page's current version
    # so future approvals can detect drift.
    base_version = body.base_version if body.base_version is not None else page.version
    if base_version is not None and page.version is not None and base_version > page.version:
        raise HTTPException(400, f"base_version {base_version} is ahead of current page v{page.version}")

    content = _restored(restore_links, page.id, body.content_md, page.content_md)
    try:
        draft = await wiki_service.create_draft(
            db,
            page_id=page.id,
            author_id=user.id,
            content_md=content,
            note=body.note,
            source="web_ui",
            base_version=base_version,
        )
    except wiki_service.PageChangedError as e:
        raise HTTPException(409, str(e))
    # The lazy `draft.page` relationship won't be populated for the freshly
    # created row inside this session — set it manually so the adapter can
    # resolve the page scope without an extra round trip.
    draft.page = page
    draft.branch_id = branch_id
    await log_audit(db, user, "create", "wiki_draft", str(draft.id), reason=f"draft for: {slug}")
    await contribution_service.notify_submitted(db, wiki_draft_adapter, draft, user)
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


@router.get("/wiki/drafts", response_model=list[DraftResponse])
async def list_all_drafts(
    status: Optional[str] = Query("pending", description="Filter by status: pending | approved | rejected | needs_revision | withdrawn"),
    mine: bool = Query(False, description="When true, list drafts authored by the current user instead of drafts to review"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List wiki drafts.

    Two modes:
    - default: drafts the current user can review.
    - `mine=true`: drafts the current user authored and may still see.
    """
    stmt = (
        select(WikiPageDraft)
        .options(selectinload(WikiPageDraft.page))
        .order_by(WikiPageDraft.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if status:
        stmt = stmt.where(WikiPageDraft.status == status)

    access = access_of(user)
    if mine:
        stmt = stmt.where(WikiPageDraft.author_id == user.id, draft_clause(access))
    else:
        # Exclude drafts that belong to unsubmitted branches
        stmt = stmt.outerjoin(WikiBranch, WikiBranch.id == WikiPageDraft.branch_id).where(
            or_(WikiPageDraft.branch_id.is_(None), WikiBranch.status == "pending_merge"),
            reviewable_clause(access),
        )

    drafts = (await db.execute(stmt)).scalars().all()
    return [await _draft_response(db, user, d) for d in drafts]


@router.get("/wiki/pages/{slug:path}/drafts", response_model=list[DraftResponse])
async def list_page_drafts(
    slug: str,
    status: Optional[str] = Query(None),
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List drafts for a specific wiki page.

    Reviewers see every draft on the page; authors always see their own
    drafts so they can withdraw / resubmit / inspect from the wiki UI.
    """
    page = await require_page(db, user, slug, "view", scope_type, scope_id)
    stmt = (
        select(WikiPageDraft)
        .where(WikiPageDraft.page_id == page.id, draft_clause(access_of(user)))
        .order_by(WikiPageDraft.created_at.desc())
    )
    if status:
        stmt = stmt.where(WikiPageDraft.status == status)

    drafts = (await db.execute(stmt)).scalars().all()
    return [await _draft_response(db, user, d) for d in drafts]


@router.get("/wiki/drafts/{draft_id}", response_model=DraftResponse)
async def get_draft(
    draft_id: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Get a single draft by ID. Author OR reviewer of the draft can read."""
    draft = await _load_draft(db, user, draft_id)
    return await _draft_response(db, user, draft)


async def _require_final_types(db: AsyncSession, user: Employee, draft: WikiPageDraft, slugs: list[str]) -> None:
    """The reviewer may give the new page these knowledge types."""
    scope_type, scope_id, _ = draft_target(draft, draft.page)
    if not access_of(user).covers_page("upload", scope_type, scope_id, slugs):
        raise HTTPException(403, "You do not have the right to use these knowledge types")
    known = set((await db.execute(select(KnowledgeType.slug).where(KnowledgeType.slug.in_(slugs)))).scalars())
    if known != set(slugs):
        raise HTTPException(400, "The selected knowledge type no longer exists")


@router.post("/wiki/drafts/{draft_id}/approve", response_model=DraftResponse)
async def approve_draft(
    draft_id: str,
    body: ApproveDraftRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Approve a pending draft. Optionally provide edited content before approving.

    For draft_kind='create' the page is materialised at this point using
    `draft.suggested_metadata` (with optional reviewer overrides in the
    request body).
    """
    draft = await _load_draft(db, user, draft_id, change=True)
    if draft.status != "pending":
        raise HTTPException(400, f"Draft is already {draft.status}")

    # Authors cannot approve their own drafts (admins exempt).
    if user.role != "admin" and draft.author_id == user.id:
        raise HTTPException(403, "You cannot approve your own draft. Ask another editor to review it.")

    metadata_overrides = None
    if draft.draft_kind == "create":
        if body.final_knowledge_type_slugs is not None:
            await _require_final_types(db, user, draft, body.final_knowledge_type_slugs)
        metadata_overrides = {
            "final_slug": body.final_slug,
            "final_title": body.final_title,
            "final_page_type": body.final_page_type,
            "final_knowledge_type_slugs": body.final_knowledge_type_slugs,
        }

    try:
        page = await wiki_service.approve_draft(
            db, draft, user.id,
            reviewer_note=body.reviewer_note,
            edited_content_md=(
                _restored(restore_draft_links, draft, body.edited_content_md) if body.edited_content_md else None
            ),
            allow_conflict=body.allow_conflict,
            metadata_overrides=metadata_overrides,
        )
    except wiki_service.DraftConflictError as e:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "draft_conflict",
                "message": str(e),
                "current_version": e.current_version,
                "base_version": e.base_version,
                "hint": "Re-submit with allow_conflict=true to overwrite, or supply edited_content_md.",
            },
        )
    except wiki_service.CreateDraftSlugConflict as e:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "slug_conflict",
                "message": str(e),
                "slug": e.slug,
                "scope_type": e.scope_type,
                "scope_id": str(e.scope_id) if e.scope_id else None,
                "hint": "Override final_slug, or have the contributor edit the existing page instead.",
            },
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    action_label = "created" if draft.draft_kind == "create" else "approved"
    await log_audit(
        db, user, "update", "wiki_draft", str(draft.id),
        reason=(
            f"created draft for: {page.slug}" if draft.draft_kind == "create"
            else f"approved draft for: {page.slug}"
        ),
    )
    # Keep _index and _log fresh after content lands.
    scope_type = page.scope_type or "global"
    scope_id = page.scope_id
    await wiki_service.regenerate_index(db, scope_type=scope_type, scope_id=scope_id)
    await wiki_service.append_log(
        db,
        f"{action_label.capitalize()} page: {page.title} ({page.slug}) → v{page.version} by {user.name or user.email}",
        scope_type=scope_type,
        scope_id=scope_id,
    )
    draft.page = page
    await contribution_service.notify_approved(
        db, wiki_draft_adapter, draft, user, version_label=f"v{page.version}",
    )
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


@router.post("/wiki/drafts/{draft_id}/reject", response_model=DraftResponse)
async def reject_draft(
    draft_id: str,
    body: RejectDraftRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Reject a pending draft. reviewer_note is required."""
    draft = await _load_draft(db, user, draft_id, change=True)
    if draft.status != "pending":
        raise HTTPException(400, f"Draft is already {draft.status}")

    slug_label = draft.page.slug if draft.page else (draft.suggested_metadata or {}).get("slug", "(new page)")

    await wiki_service.reject_draft(db, draft, user.id, body.reviewer_note)
    await log_audit(db, user, "update", "wiki_draft", str(draft.id), reason=f"rejected draft for: {slug_label}")
    await contribution_service.notify_rejected(
        db, wiki_draft_adapter, draft, user, reason=body.reviewer_note,
    )
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


# ---------------------------------------------------------------------------
# needs_revision flow — request changes, resubmit, withdraw, rounds history
# ---------------------------------------------------------------------------

@router.post("/wiki/drafts/{draft_id}/request-changes", response_model=DraftResponse)
async def request_changes_on_draft(
    draft_id: str,
    body: RequestChangesRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Send a pending draft back to the author for revisions.

    Required `reviewer_note` explains what to fix. Author may then PATCH
    `/wiki/drafts/{id}/content` with new content to flip the draft back to
    pending. The draft is not deleted — its `revision_round` increments on
    each resubmission.
    """
    draft = await _load_draft(db, user, draft_id, change=True)
    try:
        await contribution_service.request_changes(
            db, wiki_draft_adapter, draft, user, body.reviewer_note,
        )
    except InvalidTransition as e:
        raise HTTPException(400, str(e))
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


@router.patch("/wiki/drafts/{draft_id}/content", response_model=DraftResponse)
async def resubmit_draft(
    draft_id: str,
    body: ResubmitDraftRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Author resubmits a draft after a request_changes round.

    Bumps `revision_round`, snapshots the prior submission to
    `wiki_draft_rounds`, clears `last_returned_note`, and flips the status
    back to pending so reviewers can look at it again.
    """
    draft = await _load_draft(db, user, draft_id, change=True)

    try:
        await contribution_service.resubmit_wiki_draft(
            db, draft, user, _restored(restore_draft_links, draft, body.content_md.strip()), author_note=body.note,
        )
    except InvalidTransition as e:
        raise HTTPException(400, str(e))
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


@router.post("/wiki/drafts/{draft_id}/withdraw", response_model=DraftResponse)
async def withdraw_draft(
    draft_id: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Author withdraws a pending or needs_revision draft. Admin override allowed."""
    draft = await _load_draft(db, user, draft_id, change=True)

    try:
        await contribution_service.withdraw(db, wiki_draft_adapter, draft, user)
    except InvalidTransition as e:
        raise HTTPException(403, str(e))
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


@router.get("/wiki/drafts/{draft_id}/rounds", response_model=list[DraftRoundResponse])
async def list_draft_rounds(
    draft_id: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List prior submission rounds for a draft (review-trail audit).

    Visible to: author, reviewers of the page's scope, admin.
    """
    draft = await _load_draft(db, user, draft_id)
    access = access_of(user)

    rows = (await db.execute(
        select(WikiDraftRound)
        .where(WikiDraftRound.draft_id == draft.id)
        .order_by(WikiDraftRound.round_no.asc())
    )).scalars().all()
    mask = await LinkMask.load(db, access, [r.content_md for r in rows])
    return [
        DraftRoundResponse(
            id=r.id,
            round_no=r.round_no,
            content_md=show_draft(mask, draft, r.content_md),
            author_note=r.author_note,
            reviewer_return_note=r.reviewer_return_note,
            ai_check_results=_checks(access, r.ai_check_results),
            submitted_at=r.submitted_at.isoformat(),
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Create-kind drafts — propose a brand new page
# ---------------------------------------------------------------------------

@router.post("/wiki/drafts/create", response_model=DraftResponse, status_code=201)
async def propose_create_page(
    body: ProposeCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Propose a brand new wiki page.

    The page does NOT exist yet — it gets materialised when another person
    approves. The reviewer can override the author's suggested slug / title / page_type / knowledge_type_slugs
    before approve.
    """
    await require_new_page(db, user, body.scope_type, body.scope_id, body.knowledge_type_slugs, body.slug)
    _restored(restore_links, user.id, body.content_md)  # refuses markers: a new page has no stored links
    branch_id = await _own_branch(db, user, body.branch_id, body.scope_type, body.scope_id)

    suggested_metadata = {
        "slug": body.slug,
        "title": body.title,
        "page_type": body.page_type,
        "knowledge_type_slugs": body.knowledge_type_slugs,
        "scope_type": body.scope_type,
        "scope_id": str(body.scope_id) if body.scope_id else None,
    }

    draft = await wiki_service.create_draft(
        db,
        page_id=None,
        author_id=user.id,
        content_md=body.content_md,
        note=body.note,
        source="web_ui",
        base_version=None,
        draft_kind="create",
        suggested_metadata=suggested_metadata,
    )
    draft.branch_id = branch_id
    await log_audit(
        db, user, "create", "wiki_draft", str(draft.id),
        reason=f"propose new page: {body.slug}",
    )
    await contribution_service.notify_submitted(db, wiki_draft_adapter, draft, user)
    await db.commit()
    await db.refresh(draft)
    return await _draft_response(db, user, draft)


# ---------------------------------------------------------------------------
# Bulk approve — for the reviewer queue page
# ---------------------------------------------------------------------------

@router.post("/wiki/drafts/bulk-approve", response_model=BulkApproveResponse)
async def bulk_approve_drafts(
    body: BulkApproveRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Approve many pending drafts in one request.

    Each draft is processed independently:
    - skipped when the draft is no longer pending or the user lacks permission
    - errored on conflict / domain validation failures (note returned)
    - approved otherwise

    The whole operation is committed at the end so partial successes persist
    even if a single draft errors.
    """
    access = access_of(user)
    results: list[BulkApproveItemResult] = []
    approved_count = 0
    skipped_count = 0
    errored_count = 0

    # All pages at once and in one order, so that two reviewers never wait for each other
    drafts = {did: await find_draft(db, access, did) for did in body.draft_ids}
    await wiki_service.lock_pages_of_drafts(db, [d for d in drafts.values() if d])

    for did, draft in drafts.items():
        if not draft:
            results.append(BulkApproveItemResult(
                draft_id=did, status="error", message="Draft not found",
            ))
            errored_count += 1
            continue
        if draft.status != "pending":
            results.append(BulkApproveItemResult(
                draft_id=did, status="skipped",
                message=f"Draft is already {draft.status}",
            ))
            skipped_count += 1
            continue
        if not covers_draft_change(access, draft):
            results.append(BulkApproveItemResult(
                draft_id=did, status="skipped",
                message="Insufficient permission",
            ))
            skipped_count += 1
            continue
        if user.role != "admin" and draft.author_id == user.id:
            results.append(BulkApproveItemResult(
                draft_id=did, status="skipped",
                message="Cannot approve your own draft",
            ))
            skipped_count += 1
            continue

        # Each draft gets its own SAVEPOINT so a mid-approve failure (conflict,
        # IntegrityError, etc.) rolls back just this draft instead of poisoning
        # the outer session for every subsequent iteration in the loop.
        #
        # IMPORTANT: SAVEPOINT rollback only reverts the DB — in-memory ORM
        # attribute mutations (e.g. page.version += 1) stay on the identity-map
        # instance. On error we MUST expire the touched objects so a later
        # iteration that approves another draft on the same page re-reads the
        # real version from DB, not the polluted value from the failed attempt.
        page = None
        try:
            async with db.begin_nested():
                page = await wiki_service.approve_draft(
                    db, draft, user.id,
                    reviewer_note=body.reviewer_note,
                    allow_conflict=body.allow_conflict,
                )
                await log_audit(
                    db, user, "update", "wiki_draft", str(draft.id),
                    reason=f"bulk-approved: {page.slug}",
                )
                scope_type = page.scope_type or "global"
                scope_id = page.scope_id
                await wiki_service.regenerate_index(db, scope_type=scope_type, scope_id=scope_id)
                await wiki_service.append_log(
                    db,
                    f"Bulk-approved draft for: {page.title} ({page.slug}) -> v{page.version} by {user.name or user.email}",
                    scope_type=scope_type, scope_id=scope_id,
                )
                draft.page = page
                await contribution_service.notify_approved(
                    db, wiki_draft_adapter, draft, user,
                    version_label=f"v{page.version}",
                )
        except (wiki_service.DraftConflictError, wiki_service.CreateDraftSlugConflict) as e:
            _expire_after_failed_approve(db, draft, page)
            results.append(BulkApproveItemResult(
                draft_id=did, status="error", message=str(e),
            ))
            errored_count += 1
            continue
        except Exception as e:
            _expire_after_failed_approve(db, draft, page)
            results.append(BulkApproveItemResult(
                draft_id=did, status="error", message=str(e),
            ))
            errored_count += 1
            continue

        results.append(BulkApproveItemResult(
            draft_id=did, status="approved",
            page_version=page.version,
        ))
        approved_count += 1

    await db.commit()
    return BulkApproveResponse(
        results=results,
        approved=approved_count,
        skipped=skipped_count,
        errored=errored_count,
    )
