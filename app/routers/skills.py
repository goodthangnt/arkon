import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.database.models import Department, Employee, KnowledgeType, Skill
from app.services.access import Access, access_of, skill_place
from app.services.auth_service import get_current_user, require_manager
from app.services.skill_service import Place, SkillService

router = APIRouter()


def _assert_not_system(skill: Skill) -> None:
    if skill.is_system:
        raise HTTPException(403, "System skills are read-only and cannot be modified or deleted")


async def _find_skill(
    db: AsyncSession, user: Employee, slug: str, change: bool = False, version: Optional[int] = None,
) -> Skill:
    """404 when the skill is not visible, 403 when `change` is asked for and not allowed."""
    skill = await SkillService.get_skill(db, slug, version_number=version, access=access_of(user))
    if change:
        if not access_of(user).covers_skill("upload", *skill_place(skill)):
            raise HTTPException(403, "You do not have the right to change this skill")
        _assert_not_system(skill)
    return skill


async def require_skill_place(
    db: AsyncSession, user: Employee, department_ids, type_id: Optional[uuid.UUID],
) -> Place:
    """The user may put a skill there: departments and a type, or for an admin also neither of them."""
    departments = set(department_ids)
    if not access_of(user).covers_skill("upload", departments, type_id):
        raise HTTPException(
            403, "You may only put skills in departments and knowledge types where you have the right to upload",
        )
    if bool(departments) != (type_id is not None):
        raise HTTPException(
            400, "Choose departments and a knowledge type, or neither of them for a skill that everybody may use",
        )
    # Only admins get here with an unknown reference
    known = set((await db.execute(select(Department.id).where(Department.id.in_(departments)))).scalars())
    if known != departments or (type_id and not await db.get(KnowledgeType, type_id)):
        raise HTTPException(400, "The selected knowledge type or department no longer exists")
    return departments, type_id


def _to_response(skill: Skill, access: Access) -> "SkillResponse":
    departments = [d for d in skill.departments if access.is_admin or d.department_id in access.departments("view")]
    ids = [d.department_id for d in departments]
    resp = SkillResponse.model_validate(skill)
    resp.department_ids = ids
    resp.department_names = [d.department.name for d in departments]
    resp.scope_id = skill.scope_id if access.is_admin or skill.scope_id in ids else None
    resp.knowledge_type_name = skill.knowledge_type.name if skill.knowledge_type else None
    resp.can_edit = not skill.is_system and access.covers_skill("upload", *skill_place(skill))
    return resp


# --- Pydantic Models ---

class SkillResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    department_ids: List[uuid.UUID] = []
    department_names: List[str] = []
    knowledge_type_id: Optional[uuid.UUID] = None
    knowledge_type_name: Optional[str] = None
    current_version: int
    version_hash: Optional[str]
    status: str
    scope_type: str = "global"
    scope_id: Optional[uuid.UUID] = None
    is_system: bool = False
    can_edit: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SkillVersionResponse(BaseModel):
    version_number: int
    version_hash: Optional[str]
    storage_path: Optional[str]
    changelog: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class SkillListResponse(BaseModel):
    items: List[SkillResponse]
    total: int


class SkillUpdateRequest(BaseModel):
    """What is left out stays as it is."""
    name: Optional[str] = None
    knowledge_type_id: Optional[uuid.UUID] = None
    department_ids: Optional[List[uuid.UUID]] = None
    scope_type: Optional[str] = None
    scope_id: Optional[uuid.UUID] = None
    increment_version: bool = False




# --- Skill Routes ---

@router.post("/skills/upload")
async def upload_skills(
    files: List[UploadFile] = File(...),
    department_ids: Optional[List[uuid.UUID]] = Form(None),
    knowledge_type_id: Optional[uuid.UUID] = Form(None),
    scope_id: Optional[uuid.UUID] = Form(None),
    force: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Upload one or more ZIP packages containing AI skills."""
    place = await require_skill_place(
        db, user, {*(department_ids or []), *([scope_id] if scope_id else [])}, knowledge_type_id,
    )

    if user.role != "admin":
        # Create contributions instead of direct skills
        results = []
        for file in files:
            contribution = await SkillService.create_contribution_from_zip(
                db, file, user, place=place,
            )
            results.append({
                "name": file.filename,
                "status": "contribution_pending",
                "contribution_id": str(contribution.id),
                "message": "Submitted contribution for review"
            })
        return {"results": results, "message": "Skills submitted for review."}
    results = await SkillService.upload_skills(db, files, place, force, user.id)
    logger.info(f"[Router] Skills uploaded successfully: {results}")
    return {"results": results}


@router.post("/skills/{slug}/reupload")
async def reupload_skill(
    slug: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Re-upload content for a specific skill to create a new version."""
    skill = await _find_skill(db, user, slug, change=True)

    if user.role != "admin":
        # Create contribution instead of direct update
        contribution = await SkillService.create_contribution_from_zip(
            db, file, user, skill_id=skill.id, base_version=skill.current_version
        )
        return {
            "status": "contribution_pending", 
            "contribution_id": str(contribution.id),
            "message": "Update submitted for review."
        }

    result = await SkillService.reupload_skill(db, slug, file, user.id)
    return result


@router.post("/skills/inspect-zip")
async def inspect_skill_zip(
    file: UploadFile = File(...),
    _user: Employee = Depends(require_manager),
):
    """Peek into a ZIP package to extract metadata without saving anything to the database."""
    result = await SkillService.inspect_zip(file)
    return result


@router.get("/skills", response_model=SkillListResponse)
async def list_skills(
    q: Optional[str] = Query(None),
    department_id: Optional[uuid.UUID] = Query(None),
    scope_type: Optional[str] = Query(None),
    scope_id: Optional[uuid.UUID] = Query(None),
    knowledge_type_id: Optional[uuid.UUID] = Query(None),
    ids: Optional[List[uuid.UUID]] = Query(None),
    cursor: Optional[str] = Query(None),
    limit: int = Query(20),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List and filter skills available in the system."""
    access = access_of(user)
    skills, total = await SkillService.list_skills(
        db, access, q, department_id, scope_type, scope_id, ids, cursor, limit, knowledge_type_id,
    )
    return {"items": [_to_response(s, access) for s in skills], "total": total}



# --- Skill File Exploration ---

TEXT_EXTENSIONS = {
    ".py", ".md", ".txt", ".json", ".yaml", ".yml", ".sh", ".js", ".ts", ".tsx", 
    ".html", ".css", ".sql", ".env", ".cfg", ".ini", ".xml", ".csv", ".bat", ".ps1"
}

def is_text_file(filename: str) -> bool:
    import os
    _, ext = os.path.splitext(filename.lower())
    return ext in TEXT_EXTENSIONS

@router.get("/skills/{skill_id}/files")
async def list_skill_files(
    skill_id: uuid.UUID,
    version: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List all files within a skill's storage prefix in MinIO."""
    from app.database.models import SkillVersion
    from app.services.storage_service import storage_service
    
    skill = await _find_skill(db, user, str(skill_id))
    
    logger.info(f"Listing files for skill {skill_id} (slug: {skill.slug}), version: {version}")

    # Determine prefix
    if version:
        stmt = select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.version_number == version)
        v_res = await db.execute(stmt)
        v_obj = v_res.scalars().first()
        if not v_obj:
            raise HTTPException(status_code=404, detail=f"Version {version} not found")
        prefix = v_obj.storage_path
    else:
        prefix = skill.storage_path

    if not prefix:
        logger.warning(f"No storage_path found for skill {skill_id} version {version}")
        return []

    # List objects in MinIO
    from app.config import settings
    logger.info(f"Listing MinIO objects with bucket={settings.minio_bucket} prefix={prefix}")
    # Ensure prefix ends with / for clean relative path replacement
    prefix_for_list = prefix if prefix.endswith("/") else f"{prefix}/"
    logger.info(f"[Debug] Listing files: skill_id={skill_id}, version={version}, prefix_for_list={prefix_for_list}")
    objects = storage_service.client.list_objects(settings.minio_bucket, prefix=prefix_for_list, recursive=True)
    
    files = []
    for obj in objects:
        # Extract relative path from full object name
        rel_path = (obj.object_name or "").replace(prefix_for_list, "", 1)
        if not rel_path:
            continue
        
        files.append({
            "path": rel_path,
            "size": obj.size,
            "last_modified": obj.last_modified.isoformat() if obj.last_modified else None,
            "is_text": is_text_file(rel_path)
        })
        
    return sorted(files, key=lambda x: x["path"])


@router.get("/skills/{skill_id}/files/content")
async def get_skill_file_content(
    skill_id: uuid.UUID,
    path: str,
    version: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Fetch text content for a specific file within a skill."""
    from app.database.models import SkillVersion
    from app.services.storage_service import storage_service
    
    skill = await _find_skill(db, user, str(skill_id))
    
    # Determine prefix
    if version:
        stmt = select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.version_number == version)
        v_res = await db.execute(stmt)
        v_obj = v_res.scalars().first()
        if not v_obj:
            raise HTTPException(status_code=404, detail=f"Version {version} not found")
        prefix = v_obj.storage_path
    else:
        prefix = skill.storage_path

    if not prefix:
        raise HTTPException(status_code=404, detail="Skill storage path not found")

    if not is_text_file(path):
        raise HTTPException(status_code=400, detail="Only text-based files can be viewed.")

    # Ensure exactly one slash between prefix and path
    p = prefix.rstrip("/")
    f = path.lstrip("/")
    full_path = f"{p}/{f}"
    
    logger.info(f"[Debug] Fetching content: skill_id={skill_id}, version={version}, prefix={prefix}, path={path}, full_path={full_path}")
    
    try:
        # Helper to clean path parts
        def join_paths(*parts):
            res = ""
            for p in parts:
                if not p: 
                    continue
                p = p.strip("/")
                if not p: 
                    continue
                res = f"{res}/{p}" if res else p
            return res

        # Potential base prefixes to try
        base_prefix = prefix.rstrip("/")
        alt_prefix = base_prefix
        if not base_prefix.endswith("/content"):
            alt_prefix = f"{base_prefix}/content"
        
        # Potential paths to try
        paths_to_try = [path]
        if "/" in path:
            paths_to_try.append("/".join(path.split("/")[1:]))
        
        # Unique combinations of (prefix, path)
        combinations = []
        for pfx in [base_prefix, alt_prefix]:
            for pth in paths_to_try:
                full = join_paths(pfx, pth)
                if full not in [c[0] for c in combinations]:
                    combinations.append((full, pth))

        logger.info(f"[Debug] Attempting to find skill file. Combinations: {[c[0] for c in combinations]}")

        for full_p, pth in combinations:
            try:
                content_bytes = storage_service.download_file(full_p)
                logger.info(f"[Debug] Found file at: {full_p}")
                return {"content": content_bytes.decode("utf-8", errors="ignore")}
            except Exception:
                continue

        # If all fail, list objects to find it (Fuzzy match)
        logger.info(f"[Debug] All standard paths failed, listing objects to find match for: {path}")
        from app.config import settings
        # Use client directly as StorageService doesn't have list_objects
        objects = storage_service.client.list_objects(settings.minio_bucket, prefix=prefix, recursive=True)
        target_suffix = path.split("/")[-1]
        for obj in objects:
            if obj.object_name.endswith(path) or (obj.object_name.endswith(target_suffix) and path in obj.object_name):
                logger.info(f"[Debug] Found fuzzy match: {obj.object_name}")
                content_bytes = storage_service.download_file(obj.object_name)
                return {"content": content_bytes.decode("utf-8", errors="ignore")}

        raise HTTPException(status_code=404, detail=f"File {path} not found in skill storage.")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[Debug] Failed to read skill file {path}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to read file content: {str(e)}")


# --- Individual Skill Routes (MUST BE LAST) ---

@router.get("/skills/{slug}", response_model=SkillResponse)
async def get_skill(
    slug: str,
    version: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """Get detailed information for a single skill."""
    skill = await _find_skill(db, user, slug, version=version)
    return _to_response(skill, access_of(user))


@router.get("/skills/{slug}/versions", response_model=List[SkillVersionResponse])
async def list_skill_versions(
    slug: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """List all versions for a specific skill."""
    return await SkillService.list_versions(db, await _find_skill(db, user, slug))


@router.post("/skills/{slug}/set-latest")
async def set_latest_version(
    slug: str,
    version: int = Query(..., alias="version"),
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Set a specific version as the latest/current version."""
    await _find_skill(db, user, slug, change=True)

    skill = await SkillService.set_latest_version(db, slug, version)
    return {"message": f"Version {version} set as latest", "current_version": skill.current_version}


@router.delete("/skills/{slug}")
async def delete_skill(
    slug: str,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Delete a single skill by its identifier."""
    await _find_skill(db, user, slug, change=True)

    await SkillService.delete_skill(db, slug)
    return {"message": "Skill marked for deletion"}


@router.patch("/skills/{slug}", response_model=SkillResponse)
async def update_skill(
    slug: str,
    req: SkillUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(require_manager),
):
    """Update a skill's metadata or documentation content."""
    skill = await _find_skill(db, user, slug, change=True)

    place, given = None, req.model_fields_set
    if {"department_ids", "knowledge_type_id", "scope_type", "scope_id"} & given:
        departments, type_id, _ = skill_place(skill)
        if {"department_ids", "scope_type", "scope_id"} & given:
            departments = {*(req.department_ids or []), *([req.scope_id] if req.scope_id else [])}
        if "knowledge_type_id" in given:
            type_id = req.knowledge_type_id
        elif not departments and req.scope_type == "global":
            type_id = None
        place = await require_skill_place(db, user, departments, type_id)

    updated_skill = await SkillService.update_skill(db, slug, req.name, place)
    
    return _to_response(updated_skill, access_of(user))
