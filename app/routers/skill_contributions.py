import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
)
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.database import get_db
from app.database.models import (
    Employee,
    SkillContribution,
    SkillContributionStatus,
    SkillVersion,
)
from app.routers.skills import _find_skill, require_skill_place
from app.services import contribution_service
from app.services.access import access_of, contribution_place, covers_contribution
from app.services.auth_service import get_current_user, require_manager
from app.services.contribution_service import (
    InvalidTransition,
    skill_contribution_adapter,
)
from app.services.skill_content import is_text_file
from app.services.skill_service import SkillService

router = APIRouter()

# A contribution's files can only be edited while it is a personal draft or
# has been sent back for revisions. PENDING means it's in front of a reviewer
# — silently demoting back to draft (the previous behaviour) hid changes from
# the reviewer mid-review, so callers must explicitly withdraw or get
# request-changes first. APPROVED/REJECTED/WITHDRAWN are terminal.
EDITABLE_STATUSES = (
    SkillContributionStatus.DRAFT.value,
    SkillContributionStatus.NEEDS_REVISION.value,
)


async def _load(
    db: AsyncSession, user: Employee, contribution_id: uuid.UUID, *, edit: bool = False, review: bool = False,
) -> SkillContribution:
    """404 when the contribution is not visible, 403 when it may not be edited or reviewed.

    Editing is for the author and admins. Both editing and reviewing need the
    right to upload in every department of the skill, for its knowledge type.
    """
    access = access_of(user)
    contribution = (await db.execute(
        select(SkillContribution)
        .options(selectinload(SkillContribution.skill), joinedload(SkillContribution.contributor))
        .where(SkillContribution.id == contribution_id)
    )).scalar_one_or_none()
    if contribution is None or not covers_contribution(access, contribution, contribution.skill):
        raise HTTPException(404, "Contribution not found")
    if edit and not access.is_admin and contribution.contributor_id != user.id:
        raise HTTPException(403, "Only the author can change this contribution")
    if (edit or review) and not access.covers_skill(
        "upload", *contribution_place(contribution, contribution.skill),
    ):
        raise HTTPException(403, "You do not have the right to change this skill")
    return contribution


def _to_response(contribution: SkillContribution, user: Employee) -> "SkillContributionResponse":
    access = access_of(user)
    resp = SkillContributionResponse.model_validate(contribution)
    resp.contributor_name = contribution.contributor.name if contribution.contributor else "Unknown"
    if not access.is_admin:
        resp.scope_ids = [d for d in resp.scope_ids or [] if d in access.departments("view")]
    return resp


def _assert_editable(contribution: SkillContribution) -> None:
    if contribution.status not in EDITABLE_STATUSES:
        raise HTTPException(
            400,
            f"Cannot edit contribution while status='{contribution.status}'. "
            "Withdraw it (or ask a reviewer to request changes) before editing.",
        )

class SkillContributionCreate(BaseModel):
    skill_id: Optional[uuid.UUID] = None
    base_version: Optional[int] = None
    title: str
    scope_type: str = "global"
    scope_ids: Optional[List[uuid.UUID]] = None
    knowledge_type_id: Optional[uuid.UUID] = None

class SkillContributionResponse(BaseModel):
    id: uuid.UUID
    skill_id: Optional[uuid.UUID]
    contributor_id: uuid.UUID
    base_version: Optional[int]
    status: str
    title: str
    storage_path: Optional[str]
    scope_type: str
    scope_ids: Optional[List[uuid.UUID]]
    proposed_knowledge_type_id: Optional[uuid.UUID] = None
    contributor_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    
    model_config = {"from_attributes": True}

class PutFileRequest(BaseModel):
    path: str
    content: str

class SkillContributionApprove(BaseModel):
    final_scope_type: Optional[str] = None
    final_scope_ids: Optional[List[uuid.UUID]] = None
    final_knowledge_type_id: Optional[uuid.UUID] = None

# --- Routes ---

@router.get("/skill-contributions/check")
async def check_existing_draft(
    title: str = Query(...),
    skill_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Check if the user already has a draft for this skill/title."""
    stmt = select(SkillContribution).where(
        SkillContribution.contributor_id == user.id,
        SkillContribution.status == SkillContributionStatus.DRAFT.value
    )
    if skill_id:
        stmt = stmt.where(SkillContribution.skill_id == skill_id)
    else:
        stmt = stmt.where(SkillContribution.title == title)
        
    res = await db.execute(stmt.options(selectinload(SkillContribution.skill)))
    access = access_of(user)
    draft = next((d for d in res.scalars() if covers_contribution(access, d, d.skill)), None)
    # The page only asks whether there is one
    return {"id": draft.id, "title": draft.title, "status": draft.status} if draft else None

@router.post("/skill-contributions", response_model=SkillContributionResponse)
async def create_skill_contribution(
    req: SkillContributionCreate,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Start a new skill contribution (fork from a version or create new)."""
    if req.skill_id:
        # The contribution belongs to the place of the skill
        await _find_skill(db, user, str(req.skill_id), change=True)
        place = set(), None
    else:
        place = await require_skill_place(db, user, req.scope_ids or [], req.knowledge_type_id)

    contribution = await SkillService.create_contribution(
        db, req.skill_id, req.base_version, user.id, req.title, place,
    )
    return _to_response(await _load(db, user, contribution.id), user)

@router.get("/admin/skill-contributions", response_model=List[SkillContributionResponse])
async def list_pending_skill_contributions(
    skill_id: Optional[uuid.UUID] = Query(None),
    db: AsyncSession = Depends(get_db),
    admin: Employee = Depends(require_manager),
):
    """List skill contributions that the user may review."""
    stmt = select(SkillContribution).options(
        joinedload(SkillContribution.contributor), selectinload(SkillContribution.skill),
    )
    stmt = stmt.where(SkillContribution.status == SkillContributionStatus.PENDING.value)
    if skill_id:
        stmt = stmt.where(SkillContribution.skill_id == skill_id)
    stmt = stmt.order_by(SkillContribution.created_at.desc())
    res = await db.execute(stmt)
    contributions = res.scalars().unique().all()
    
    access = access_of(admin)
    return [
        _to_response(c, admin) for c in contributions
        if access.covers_skill("upload", *contribution_place(c, c.skill))
    ]

@router.get("/skill-contributions", response_model=List[SkillContributionResponse])
async def list_skill_contributions(
    status: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List only the current user's skill contributions."""
    stmt = select(SkillContribution).options(
        joinedload(SkillContribution.contributor), selectinload(SkillContribution.skill),
    )
    
    if status:
        stmt = stmt.where(SkillContribution.status == status)
    
    # Always filter by current user's ID (even for admins in this personal view)
    stmt = stmt.where(SkillContribution.contributor_id == user.id)
    
    stmt = stmt.order_by(SkillContribution.created_at.desc())
    res = await db.execute(stmt)
    contributions = res.scalars().unique().all()
    
    access = access_of(user)
    return [_to_response(c, user) for c in contributions if covers_contribution(access, c, c.skill)]

@router.get("/skill-contributions/{contribution_id}", response_model=SkillContributionResponse)
async def get_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Get details of a specific skill contribution."""
    return _to_response(await _load(db, user, contribution_id), user)

@router.delete("/skill-contributions/{contribution_id}")
async def delete_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Delete a skill contribution request and its storage."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, user, contribution_id, edit=True)
    
    if user.role != "admin" and contribution.status == SkillContributionStatus.APPROVED.value:
        raise HTTPException(400, "Cannot delete an approved contribution")

    if contribution.storage_path:
        storage_service.delete_prefix(contribution.storage_path)
    
    await db.delete(contribution)
    await db.commit()
    return {"status": "ok"}

@router.get("/skill-contributions/{contribution_id}/files")
async def list_skill_contribution_files(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List files in the temporary storage of a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, user, contribution_id)

    if contribution.status == SkillContributionStatus.APPROVED.value:
        raise HTTPException(400, f"Cannot access contribution files in status: {contribution.status}")
    
    prefix = contribution.storage_path
    if not prefix:
        return []

    from app.config import settings
    objects = storage_service.client.list_objects(settings.minio_bucket, prefix=prefix, recursive=True)
    
    files = []
    for obj in objects:
        rel_path = obj.object_name.replace(prefix, "", 1)
        if not rel_path: 
            continue
        files.append({
            "path": rel_path,
            "size": obj.size,
            "is_text": is_text_file(rel_path)
        })
    return sorted(files, key=lambda x: x["path"])

@router.get("/skill-contributions/{contribution_id}/files/content")
async def get_skill_contribution_file_content(
    contribution_id: uuid.UUID,
    path: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Read content of a file in a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, user, contribution_id)
        
    full_path = f"{contribution.storage_path}{path.lstrip('/')}"
    try:
        content_bytes = storage_service.download_file(full_path)
        return {"content": content_bytes.decode("utf-8", errors="ignore")}
    except Exception as e:
        raise HTTPException(500, f"Failed to read file: {str(e)}")

@router.post("/skill-contributions/{contribution_id}/rename")
async def rename_skill_contribution_file(
    contribution_id: uuid.UUID,
    old_path: str = Query(...),
    new_path: str = Query(...),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Rename a file or folder in a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, user, contribution_id, edit=True)

    _assert_editable(contribution)

    parts = old_path.strip("/").split("/")
    if len(parts) == 1:
        raise HTTPException(400, "Cannot rename the root folder.")

    if old_path.endswith("SKILL.md"):
        raise HTTPException(400, "Cannot rename SKILL.md.")

    full_old_path = f"{contribution.storage_path}{old_path.lstrip('/')}"
    full_new_path = f"{contribution.storage_path}{new_path.lstrip('/')}"

    storage_service.move_prefix(full_old_path, full_new_path)
    await db.commit()
    return {"status": "ok", "old_path": old_path, "new_path": new_path, "contribution_status": contribution.status}

@router.delete("/skill-contributions/{contribution_id}/files")
async def delete_skill_contribution_file(
    contribution_id: uuid.UUID,
    path: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Delete a file or folder (prefix) from a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, user, contribution_id, edit=True)

    _assert_editable(contribution)

    full_path = f"{contribution.storage_path}{path.lstrip('/')}"

    storage_service.delete_prefix(full_path)
    await db.commit()
    return {"status": "ok", "path": path, "contribution_status": contribution.status}

@router.post("/skill-contributions/{contribution_id}/upload")
async def upload_skill_contribution_file(
    contribution_id: uuid.UUID,
    file: UploadFile = File(...),
    path: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: Employee = Depends(require_manager),
):
    """Upload a binary file to a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, current_user, contribution_id, edit=True)

    _assert_editable(contribution)

    file_path = path if path else file.filename
    
    # 1. Determine the actual root folder by checking existing files in storage
    from app.config import settings
    objects = storage_service.client.list_objects(settings.minio_bucket, prefix=contribution.storage_path, recursive=True)
    existing_files = [obj.object_name.replace(contribution.storage_path, "", 1) for obj in objects]
    
    root_folder = ""
    if existing_files:
        # Take the first segment of the first file as the root
        root_folder = existing_files[0].split('/')[0]
    
    if not root_folder:
        # Fallback to skill slug if no files exist yet
        from sqlalchemy import select

        from app.database.models import Skill
        if contribution.skill_id:
            skill_stmt = select(Skill).where(Skill.id == contribution.skill_id)
            skill_res = await db.execute(skill_stmt)
            skill_obj = skill_res.scalars().first()
            if skill_obj:
                root_folder = skill_obj.slug
        
        if not root_folder:
            from app.utils.text import slugify
            root_folder = slugify(contribution.title.replace("Upload: ", ""))

    # 2. Ensure file_path starts with the detected root_folder
    if root_folder and not file_path.startswith(f"{root_folder}/"):
        file_path = f"{root_folder}/{file_path.lstrip('/')}"

    full_path = f"{contribution.storage_path}{file_path.lstrip('/')}"
    
    try:
        content = await file.read()
        storage_service.upload_file(full_path, content, content_type=file.content_type)
        await db.commit()
        return {"status": "ok", "path": file_path, "contribution_status": contribution.status}
    except Exception as e:
        logger.error(f"Failed to upload to MinIO: {str(e)}")
        raise HTTPException(500, f"MinIO upload failed: {str(e)}")

@router.put("/skill-contributions/{contribution_id}/files")
async def put_skill_contribution_file(
    contribution_id: uuid.UUID,
    request: PutFileRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Employee = Depends(require_manager),
):
    """Create or update a text file in a skill contribution."""
    from app.services.storage_service import storage_service
    contribution = await _load(db, current_user, contribution_id, edit=True)

    _assert_editable(contribution)

    file_path = request.path
    content = request.content
    
    # 1. Determine the actual root folder by checking existing files in storage
    from app.config import settings
    objects = storage_service.client.list_objects(settings.minio_bucket, prefix=contribution.storage_path, recursive=True)
    existing_files = [obj.object_name.replace(contribution.storage_path, "", 1) for obj in objects]
    
    root_folder = ""
    if existing_files:
        # Take the first segment of the first file as the root
        root_folder = existing_files[0].split('/')[0]
    
    if not root_folder:
        # Fallback to skill slug if no files exist yet
        from sqlalchemy import select

        from app.database.models import Skill
        if contribution.skill_id:
            skill_stmt = select(Skill).where(Skill.id == contribution.skill_id)
            skill_res = await db.execute(skill_stmt)
            skill_obj = skill_res.scalars().first()
            if skill_obj:
                root_folder = skill_obj.slug
        
        if not root_folder:
            from app.utils.text import slugify
            root_folder = slugify(contribution.title.replace("Upload: ", ""))

    # 2. Ensure file_path starts with the detected root_folder
    if root_folder and not file_path.startswith(f"{root_folder}/"):
        file_path = f"{root_folder}/{file_path.lstrip('/')}"

    full_path = f"{contribution.storage_path}{file_path.lstrip('/')}"

    storage_service.upload_file(full_path, content.encode("utf-8"), content_type="text/plain")
    await db.commit()
    return {"status": "ok", "path": file_path, "contribution_status": contribution.status}

@router.post("/skill-contributions/{contribution_id}/submit")
async def submit_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Submit skill contribution for review."""
    contribution = await _load(db, user, contribution_id, edit=True)

    if contribution.status not in (
        SkillContributionStatus.DRAFT.value,
        SkillContributionStatus.NEEDS_REVISION.value,
    ):
        raise HTTPException(400, f"Cannot submit contribution in status: {contribution.status}")

    contribution = await SkillService.submit_contribution(db, contribution_id)
    await contribution_service.notify_submitted(
        db, skill_contribution_adapter, contribution, user,
    )
    await db.commit()
    return {"status": contribution.status}

@router.post("/skill-contributions/{contribution_id}/approve")
async def approve_skill_contribution(
    contribution_id: uuid.UUID,
    req: Optional[SkillContributionApprove] = None,
    db: AsyncSession = Depends(get_db),
    admin: Employee = Depends(require_manager),
):
    """
    Approve and merge skill contribution into the main skill.
    An existing skill keeps its departments and type unless the reviewer sets others.
    """
    contribution = await _load(db, admin, contribution_id, review=True)
    if contribution.status != SkillContributionStatus.PENDING.value:
        raise HTTPException(400, f"Cannot approve contribution in status: {contribution.status}")
    if admin.role != "admin" and contribution.contributor_id == admin.id:
        raise HTTPException(403, "You cannot approve your own contribution. Ask another person to review it.")

    final_place = None
    chosen = req and (req.final_scope_type or req.final_scope_ids is not None or req.final_knowledge_type_id)
    if chosen or contribution.skill is None:
        departments, type_id, _ = contribution_place(contribution, contribution.skill)
        if chosen and req.final_scope_type == "global":
            departments, type_id = set(), None
        elif chosen:
            departments = departments if req.final_scope_ids is None else set(req.final_scope_ids)
            type_id = req.final_knowledge_type_id or type_id
        final_place = await require_skill_place(db, admin, departments, type_id)

    skill = await SkillService.approve_contribution(
        db,
        contribution_id,
        admin.id,
        final_place=final_place,
    )
    # Refresh and notify the contributor of the good news.
    contribution = await db.get(SkillContribution, contribution_id)
    if contribution:
        await contribution_service.notify_approved(
            db, skill_contribution_adapter, contribution, admin,
            version_label=f"v{skill.current_version}",
        )
        await db.commit()
    return {
        "status": "approved",
        "skill_id": skill.id,
        "skill_slug": skill.slug,
        "version": skill.current_version
    }

@router.post("/skill-contributions/{contribution_id}/reject")
async def reject_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    admin: Employee = Depends(require_manager),
):
    """Reject a skill contribution request (moves back to draft)."""
    contribution = await _load(db, admin, contribution_id, review=True)
    if contribution.status in [SkillContributionStatus.APPROVED.value, SkillContributionStatus.REJECTED.value]:
        raise HTTPException(400, "Contribution already approved")
    contribution = await SkillService.reject_contribution(db, contribution_id)
    await contribution_service.notify_rejected(
        db, skill_contribution_adapter, contribution, admin,
    )
    await db.commit()
    return {"status": contribution.status}


# ---------------------------------------------------------------------------
# needs_revision flow — request changes, resubmit, withdraw
# ---------------------------------------------------------------------------

class RequestChangesSkillRequest(BaseModel):
    reviewer_note: str


@router.post("/skill-contributions/{contribution_id}/request-changes")
async def request_changes_on_skill_contribution(
    contribution_id: uuid.UUID,
    req: RequestChangesSkillRequest,
    db: AsyncSession = Depends(get_db),
    admin: Employee = Depends(require_manager),
):
    """Send a pending skill contribution back to its contributor for changes."""
    contribution = await _load(db, admin, contribution_id, review=True)
    try:
        await contribution_service.request_changes(
            db, skill_contribution_adapter, contribution, admin, req.reviewer_note,
        )
    except InvalidTransition as e:
        raise HTTPException(400, str(e))
    await db.commit()
    return {"status": contribution.status, "revision_round": contribution.revision_round}


@router.post("/skill-contributions/{contribution_id}/resubmit")
async def resubmit_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Contributor resubmits after changes. Flips status back to pending."""
    contribution = await _load(db, user, contribution_id, edit=True)
    try:
        await contribution_service.resubmit_skill_contribution(db, contribution, user)
    except InvalidTransition as e:
        raise HTTPException(400, str(e))
    await db.commit()
    return {"status": contribution.status, "revision_round": contribution.revision_round}


@router.post("/skill-contributions/{contribution_id}/withdraw")
async def withdraw_skill_contribution(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Contributor withdraws a pending or needs_revision contribution."""
    contribution = await _load(db, user, contribution_id, edit=True)
    try:
        await contribution_service.withdraw(
            db, skill_contribution_adapter, contribution, user,
        )
    except InvalidTransition as e:
        raise HTTPException(403, str(e))
    await db.commit()
    return {"status": contribution.status}

@router.get("/skill-contributions/{contribution_id}/diff-status")
async def get_skill_contribution_diff_status(
    contribution_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """
    Returns a map of {path: status} where status is 'A' (Added), 'D' (Deleted), or 'M' (Modified).
    """
    from app.services.storage_service import storage_service
    
    contribution = await _load(db, user, contribution_id)
        
    contrib_files = storage_service.list_objects(contribution.storage_path, recursive=True)
    contrib_map = {f.object_name.replace(contribution.storage_path, "", 1).lstrip("/"): f for f in contrib_files}
    
    base_files_map = {}
    if contribution.skill_id:
        # User requested to ALWAYS compare with latest version
        stmt = select(SkillVersion).where(SkillVersion.skill_id == contribution.skill_id).order_by(SkillVersion.version_number.desc())
        v_res = await db.execute(stmt)
        v_obj = v_res.scalars().first()
        
        if v_obj:
            base_prefix = v_obj.storage_path
            base_files = storage_service.list_objects(base_prefix, recursive=True)
            
            for f in base_files:
                rel = f.object_name.replace(base_prefix, "", 1).lstrip("/")
                # Handle 'content/' prefix if present in original storage
                if rel.startswith("content/"):
                    rel = rel.replace("content/", "", 1).lstrip("/")
                
                if rel:
                    base_files_map[rel] = f

    # Determine if there's a root folder shift (e.g. contrib has 'slug/' but base doesn't, or vice-versa)
    contrib_paths = list(contrib_map.keys())
    base_paths = list(base_files_map.keys())
    
    # Simple check for common root folder in contrib
    contrib_root = ""
    if contrib_paths:
        first = contrib_paths[0]
        if "/" in first:
            root = first.split("/")[0]
            if all(p.startswith(root + "/") or p == root for p in contrib_paths):
                contrib_root = root

    # Simple check for common root folder in base
    base_root = ""
    if base_paths:
        first = base_paths[0]
        if "/" in first:
            root = first.split("/")[0]
            if all(p.startswith(root + "/") or p == root for p in base_paths):
                base_root = root

    status_map = {}
    
    # If roots match (both have it or both don't), simple comparison
    # If roots differ, we should try to match paths by stripping/adding roots
    
    def get_norm(p, root):
        if root and (p.startswith(root + "/") or p == root):
            return p[len(root):].lstrip("/")
        return p

    # Map normalized paths back to actual paths for each side
    norm_to_contrib = {get_norm(p, contrib_root): p for p in contrib_paths}
    norm_to_base = {get_norm(p, base_root): p for p in base_paths}
    
    all_norms = set(norm_to_contrib.keys()) | set(norm_to_base.keys())
    
    for norm in all_norms:
        if not norm: 
            continue
        
        p_contrib = norm_to_contrib.get(norm)
        p_base = norm_to_base.get(norm)
        
        if p_contrib and not p_base:
            status_map[p_contrib] = "A"
        elif p_base and not p_contrib:
            # For deleted files, we prefer the path WITH the contrib root if it exists
            # so it shows up in the same folder in the UI
            target_path = f"{contrib_root}/{norm}" if contrib_root else norm
            status_map[target_path] = "D"
        else:
            # Both exist
            c_file = contrib_map[p_contrib]
            b_file = base_files_map[p_base]
            if c_file.size != b_file.size or c_file.etag != b_file.etag:
                status_map[p_contrib] = "M"
                
    return status_map
