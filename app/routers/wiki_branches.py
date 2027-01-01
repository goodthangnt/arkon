"""
Wiki Branch router — named contribution branches, batch reviews, and atomic merges.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.database.models import (
    Employee,
    WikiBranch,
    WikiPage,
    WikiPageDraft,
)
from app.routers.wiki_drafts import DraftResponse, _draft_response, _restored
from app.services import wiki_service
from app.services.access import access_of, branch_clause, covers_draft_change
from app.services.audit_service import log_audit
from app.services.auth_service import get_current_user, require_manager
from app.services.wiki_links import restore_draft_links

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class BranchCreate(BaseModel):
    name: str
    description: Optional[str] = None
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None

    @field_validator("name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("The branch name must not be empty")
        if len(v) > 100:
            raise ValueError("The branch name must not be longer than 100 characters")
        return v

    @field_validator("scope_type")
    @classmethod
    def scope_known(cls, v: str) -> str:
        if v not in ("global", "department"):
            raise ValueError("scope_type must be global or department")
        return v


class BranchResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: Optional[str] = None
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    author_id: uuid.UUID
    author_name: Optional[str] = None
    status: str
    has_conflict: bool = False
    reviewer_id: Optional[uuid.UUID] = None
    reviewer_name: Optional[str] = None
    reviewed_at: Optional[str] = None
    reviewer_note: Optional[str] = None
    created_at: str
    updated_at: str
    draft_count: int = 0


class BranchDetailResponse(BranchResponse):
    drafts: list[DraftResponse] = []


class MergeBranchRequest(BaseModel):
    reviewer_note: Optional[str] = None


class ResolveConflictRequest(BaseModel):
    resolved_content_md: str


# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------

async def _load_branch(
    db: AsyncSession, user: Employee, branch_id: uuid.UUID, change: bool = False,
) -> tuple[WikiBranch, list[WikiPageDraft]]:
    """A visible branch with its drafts, or 404. `change` needs the right to upload for every draft."""
    access = access_of(user)
    branch = (await db.execute(
        select(WikiBranch).where(WikiBranch.id == branch_id, branch_clause(access))
    )).scalar_one_or_none()
    if branch is None:
        raise HTTPException(404, "Branch not found")
    drafts = list((await db.execute(
        select(WikiPageDraft)
        .options(selectinload(WikiPageDraft.page))
        .where(WikiPageDraft.branch_id == branch_id)
        .order_by(WikiPageDraft.created_at.desc())
    )).scalars())
    if change and not all(covers_draft_change(access, d) for d in drafts):
        raise HTTPException(403, "You do not have the right to change every page in this branch")
    return branch, drafts


async def _to_branch_response(db: AsyncSession, branch: WikiBranch) -> BranchResponse:
    # Resolve author/reviewer names
    author = await db.get(Employee, branch.author_id)
    reviewer = await db.get(Employee, branch.reviewer_id) if branch.reviewer_id else None

    # Count drafts
    stmt = select(func.count(WikiPageDraft.id)).where(WikiPageDraft.branch_id == branch.id)
    count = (await db.execute(stmt)).scalar_one()

    return BranchResponse(
        id=branch.id,
        name=branch.name,
        description=branch.description,
        scope_type=branch.scope_type,
        scope_id=branch.scope_id,
        author_id=branch.author_id,
        author_name=author.name if author else None,
        status=branch.status,
        has_conflict=branch.has_conflict,
        reviewer_id=branch.reviewer_id,
        reviewer_name=reviewer.name if reviewer else None,
        reviewed_at=branch.reviewed_at.isoformat() if branch.reviewed_at else None,
        reviewer_note=branch.reviewer_note,
        created_at=branch.created_at.isoformat(),
        updated_at=branch.updated_at.isoformat(),
        draft_count=count,
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/wiki/branches", response_model=BranchResponse, status_code=201)
async def create_branch(
    body: BranchCreate,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Create a new named contribution branch."""
    access = access_of(user)
    if not access.is_admin and (
        body.scope_type != "department" or body.scope_id not in access.departments("upload")
    ):
        raise HTTPException(403, "You may not contribute in this scope")

    branch = WikiBranch(
        name=body.name.strip(),
        description=body.description.strip() if body.description else None,
        scope_type=body.scope_type,
        scope_id=body.scope_id,
        author_id=user.id,
        status="draft",
        has_conflict=False,
    )
    db.add(branch)
    await db.commit()
    await db.refresh(branch)

    await log_audit(db, user, "create_branch", "wiki_branch", str(branch.id))
    return await _to_branch_response(db, branch)


@router.get("/wiki/branches", response_model=list[BranchResponse])
async def list_branches(
    status: Optional[str] = Query(None),
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    mine: Optional[bool] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List contribution branches with filters."""
    filters = [branch_clause(access_of(user))]

    if status:
        filters.append(WikiBranch.status == status)
    if scope_type:
        filters.append(WikiBranch.scope_type == scope_type)
    if scope_id:
        filters.append(WikiBranch.scope_id == scope_id)
    if mine:
        filters.append(WikiBranch.author_id == user.id)

    stmt = select(WikiBranch).where(*filters).order_by(WikiBranch.updated_at.desc())
    branches = (await db.execute(stmt)).scalars().all()

    # Map responses
    res = []
    for b in branches:
        res.append(await _to_branch_response(db, b))
    return res


@router.get("/wiki/branches/{branch_id}", response_model=BranchDetailResponse)
async def get_branch(
    branch_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Retrieve detailed branch information with associated page drafts."""
    branch, drafts = await _load_branch(db, user, branch_id)
    base = await _to_branch_response(db, branch)
    draft_responses = []
    for d in drafts:
        draft_responses.append(await _draft_response(db, user, d))

    return BranchDetailResponse(**base.model_dump(), drafts=draft_responses)


@router.post("/wiki/branches/{branch_id}/submit", response_model=BranchResponse)
async def submit_branch(
    branch_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Submit branch for merge review (draft -> pending_merge)."""
    branch, drafts = await _load_branch(db, user, branch_id, change=True)

    if branch.author_id != user.id and user.role != "admin":
        raise HTTPException(403, "Only the author of the branch can submit it")

    if branch.status != "draft":
        raise HTTPException(400, "Only a branch that is still a draft can be submitted")

    if not drafts:
        raise HTTPException(400, "Your branch is empty. Add a page draft before you submit it.")

    # Enqueue AI review for all drafts & trigger notifications
    from app.services.contribution_service import notify_submitted, wiki_draft_adapter
    for d in drafts:
        if d.status != "pending":
            d.status = "pending"
        # Trigger AI check & notify reviewers
        await notify_submitted(db, wiki_draft_adapter, d, user)

    branch.status = "pending_merge"
    await db.commit()
    await db.refresh(branch)

    await log_audit(db, user, "submit_branch", "wiki_branch", str(branch.id))
    return await _to_branch_response(db, branch)


@router.post("/wiki/branches/{branch_id}/close", response_model=BranchResponse)
async def close_branch(
    branch_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Close/withdraw a branch and withdraw all its drafts."""
    branch, drafts = await _load_branch(db, user, branch_id, change=True)

    if branch.author_id != user.id and user.role != "admin":
        raise HTTPException(403, "You may not close this branch")

    if branch.status in ("merged", "closed"):
        raise HTTPException(400, "The branch is already closed or merged")

    # Withdraw all drafts
    from app.services.contribution_service import wiki_draft_adapter, withdraw
    for d in drafts:
        if d.status in ("pending", "needs_revision"):
            await withdraw(db, wiki_draft_adapter, d, user)

    branch.status = "closed"
    await db.commit()
    await db.refresh(branch)

    await log_audit(db, user, "close_branch", "wiki_branch", str(branch.id))
    return await _to_branch_response(db, branch)


@router.post("/wiki/branches/{branch_id}/merge", response_model=BranchResponse)
async def merge_branch(
    branch_id: uuid.UUID,
    body: MergeBranchRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Atomically merge the branch (approve all drafts sequentially in a transaction)."""
    branch, drafts = await _load_branch(db, user, branch_id, change=True)

    if user.role != "admin" and any(d.author_id == user.id for d in drafts):
        raise HTTPException(403, "You cannot approve your own draft. Ask another editor to review it.")

    if branch.status != "pending_merge":
        raise HTTPException(400, "Only a branch that was submitted for merge can be merged")

    # What was rejected or withdrawn stays out
    drafts = [d for d in drafts if d.status == "pending"]
    if not drafts:
        raise HTTPException(400, "This branch has no draft that waits for approval")
    await wiki_service.lock_pages_of_drafts(db, drafts)

    # Step 1: Pre-merge concurrency check (Detect mid-air collisions before executing writing)
    for d in drafts:
        if d.draft_kind == "edit" and d.page_id:
            page = await db.get(WikiPage, d.page_id)
            if page:
                await db.refresh(page, ["version"])
            if page and d.base_version is not None and d.base_version < page.version:
                branch.has_conflict = True
                await db.commit()
                raise HTTPException(
                    409,
                    f"Conflict on the page '{page.title}' ({page.slug}). "
                    f"It was updated (v{page.version}) after the author started editing (v{d.base_version}). "
                    "The author must bring the branch up to date before it can be merged."
                )

    # Step 2: Atomic approval of all drafts
    try:
        async with db.begin_nested():
            for d in drafts:
                # Batch approve
                await wiki_service.approve_draft(
                    db,
                    d,
                    reviewer_id=user.id,
                    reviewer_note=body.reviewer_note,
                )
                # Fire approved notifications
                from app.services.contribution_service import (
                    notify_approved,
                    wiki_draft_adapter,
                )
                await notify_approved(db, wiki_draft_adapter, d, user)

            branch.status = "merged"
            branch.reviewer_id = user.id
            branch.reviewed_at = datetime.now(timezone.utc)
            branch.reviewer_note = body.reviewer_note
            branch.has_conflict = False

        await db.commit()
    except Exception as e:
        await db.rollback()
        raise HTTPException(400, f"The branch could not be merged: {str(e)}")

    await db.refresh(branch)
    await log_audit(db, user, "merge_branch", "wiki_branch", str(branch.id))
    return await _to_branch_response(db, branch)


@router.post("/wiki/branches/{branch_id}/rebase/{draft_id}", response_model=DraftResponse)
async def rebase_draft(
    branch_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: ResolveConflictRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Resolve a conflict on a draft by applying resolved content and bumping base_version to current."""
    branch, drafts = await _load_branch(db, user, branch_id, change=True)

    if branch.author_id != user.id and user.role != "admin":
        raise HTTPException(403, "Only the author of the branch can resolve conflicts")

    draft = next((d for d in drafts if d.id == draft_id), None)
    if draft is None:
        raise HTTPException(404, "Draft not found in this branch")

    if not draft.page_id:
        raise HTTPException(400, "A draft for a new page has no conflict to resolve")

    page = await db.get(WikiPage, draft.page_id)
    if not page:
        raise HTTPException(404, "The original wiki page was not found")

    # Apply conflict resolution
    draft.content_md = _restored(restore_draft_links, draft, body.resolved_content_md)
    draft.base_version = page.version  # Align to latest live version!
    draft.status = "pending"

    # Enqueue new AI review round
    from app.services.contribution_service import _enqueue_ai_review
    await _enqueue_ai_review(db, draft)

    # Re-calculate branch conflict state
    still_conflict = False
    for d in drafts:
        if d.draft_kind == "edit" and d.page_id:
            p = await db.get(WikiPage, d.page_id)
            if p and d.base_version is not None and d.base_version < p.version:
                still_conflict = True
                break

    branch.has_conflict = still_conflict
    await db.commit()
    await db.refresh(draft)

    await log_audit(db, user, "rebase_draft", "wiki_page_draft", str(draft.id))
    return await _draft_response(db, user, draft)
