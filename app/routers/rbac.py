"""
Accounts, departments and rights. Only admins may use this, apart from the
department list and everybody's own MCP key.
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete as sql_delete
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.database.models import (
    AccessGrant,
    Department,
    Employee,
    EmployeeDepartment,
    KnowledgeType,
    Skill,
    SkillBlock,
    SkillContribution,
    SkillDepartment,
    SourceDepartment,
    WikiBranch,
    WikiPage,
)
from app.services.access import ADMIN, RESERVED_SLUGS, ROLES, VIEWER, access_of
from app.services.audit_service import log_audit
from app.services.auth_service import (
    get_current_user,
    hash_password,
    require_admin,
)
from app.services.chat import files as chat_files
from app.services.mcp_auth_service import MCPAuthService

router = APIRouter()


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------

class DepartmentCreate(BaseModel):
    name: str
    description: Optional[str] = None


class DepartmentOut(BaseModel):
    id: str
    name: str
    description: Optional[str]
    # How many people belong to it and how many may see something in it. Admins only.
    employee_count: Optional[int] = None
    access_count: Optional[int] = None

    class Config:
        from_attributes = True


class GrantIn(BaseModel):
    department_id: uuid.UUID
    knowledge_type_id: uuid.UUID
    can_upload: bool = False


class EmployeeCreate(BaseModel):
    name: str
    email: str
    password: Optional[str] = None  # Optional on update
    role: str = VIEWER
    # Where the person works. Information only, it gives no access. None = unchanged.
    department_ids: Optional[list[uuid.UUID]] = None
    # What the person may see and change. None = unchanged.
    grants: Optional[list[GrantIn]] = None
    # Skills that this account may not use although its rights cover them. None = unchanged.
    blocked_skill_ids: Optional[list[uuid.UUID]] = None


class EmployeeOut(BaseModel):
    id: str
    name: str
    email: str
    role: str
    grants: list[dict] = []
    blocked_skill_ids: list[str] = []
    department_ids: list[str] = []
    department_names: list[str] = []
    is_active: bool
    has_token: bool
    last_connected: Optional[str] = None

    class Config:
        from_attributes = True


class TokenResponse(BaseModel):
    token: str
    employee_name: str
    instructions: str


# ---------------------------------------------------------------------------
# Department CRUD
# ---------------------------------------------------------------------------

@router.get("/departments")
async def list_departments(
    db: AsyncSession = Depends(get_db),
    user: Employee = Depends(get_current_user),
):
    """All departments with numbers for admins; for others only those they may see something in."""
    stmt = select(Department).order_by(Department.name)
    if user.role != ADMIN:
        visible = access_of(user).departments("view")
        departments = (await db.execute(stmt.where(Department.id.in_(visible)))).scalars().all()
        return [DepartmentOut(id=str(d.id), name=d.name, description=d.description) for d in departments]

    members = select(func.count()).where(EmployeeDepartment.department_id == Department.id)
    people = select(func.count(AccessGrant.employee_id.distinct())).where(
        AccessGrant.department_id == Department.id
    )
    rows = await db.execute(stmt.add_columns(
        members.correlate(Department).scalar_subquery(), people.correlate(Department).scalar_subquery(),
    ))
    return [
        DepartmentOut(
            id=str(d.id), name=d.name, description=d.description,
            employee_count=member_count, access_count=access_count,
        )
        for d, member_count, access_count in rows
    ]


@router.post("/departments", status_code=201)
async def create_department(
    body: DepartmentCreate,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Create a new department."""
    dept = Department(name=body.name, description=body.description)
    db.add(dept)
    await log_audit(db, _user, "create", "department", str(dept.id), reason=dept.name)
    await db.flush()
    return {"id": str(dept.id), "name": dept.name}


@router.put("/departments/{dept_id}")
async def update_department(
    dept_id: str,
    body: DepartmentCreate,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    dept = await db.get(Department, uuid.UUID(dept_id))
    if not dept:
        raise HTTPException(404, "Department not found")
    dept.name = body.name
    dept.description = body.description
    await log_audit(db, _user, "update", "department", str(dept.id), reason=dept.name)
    await db.flush()
    return {"id": str(dept.id), "name": dept.name}


@router.delete("/departments/{dept_id}")
async def delete_department(
    dept_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    dept = await db.get(Department, uuid.UUID(dept_id))
    if not dept:
        raise HTTPException(404, "Department not found")
    in_scope = (WikiPage.scope_type == "department") & (WikiPage.scope_id == dept.id)
    in_use = (await db.execute(select(or_(
        exists().where(SourceDepartment.department_id == dept.id),
        exists().where(in_scope, WikiPage.slug.not_in(RESERVED_SLUGS)),
        exists().where(SkillDepartment.department_id == dept.id),
        exists().where(WikiBranch.scope_type == "department", WikiBranch.scope_id == dept.id),
        exists().where(SkillContribution.scope_ids.contains([str(dept.id)])),
    )))).scalar()
    if in_use:
        raise HTTPException(
            409, "This department still has documents, wiki pages or skills. Move or delete them first.",
        )
    await db.execute(sql_delete(WikiPage).where(in_scope))  # its index and log
    await log_audit(db, _user, "delete", "department", str(dept.id), reason=dept.name)
    await db.delete(dept)
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Employee CRUD
# ---------------------------------------------------------------------------

@router.get("/employees")
async def list_employees(
    department_id: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """List employees, optionally by search or by a department in which they have rights."""
    base = select(Employee).options(
        selectinload(Employee.employee_departments).selectinload(
            EmployeeDepartment.department
        ),
    )
    count_base = select(func.count(Employee.id))

    if department_id:
        dept_uuid = uuid.UUID(department_id)
        dept_filter = Employee.id.in_(
            select(AccessGrant.employee_id).where(AccessGrant.department_id == dept_uuid)
        )
        base = base.where(dept_filter)
        count_base = count_base.where(dept_filter)
    if search:
        like = f"%{search}%"
        base = base.where(Employee.name.ilike(like) | Employee.email.ilike(like))
        count_base = count_base.where(Employee.name.ilike(like) | Employee.email.ilike(like))

    # Total count
    total = (await db.execute(count_base)).scalar() or 0

    # Paginated query
    offset = (max(page, 1) - 1) * page_size
    stmt = base.order_by(Employee.name).offset(offset).limit(page_size)
    result = await db.execute(stmt)
    employees = result.scalars().all()

    return {
        "items": [
            EmployeeOut(
                id=str(e.id),
                name=e.name,
                email=e.email,
                role=e.role,
                grants=grants_out(e),
                blocked_skill_ids=[str(b.skill_id) for b in e.skill_blocks],
                department_ids=[str(ed.department_id) for ed in e.employee_departments],
                department_names=[
                    ed.department.name for ed in e.employee_departments if ed.department
                ],
                is_active=e.is_active,
                has_token=bool(e.mcp_token_hash),
                last_connected=e.last_connected.isoformat() if e.last_connected else None,
            )
            for e in employees
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, -(-total // page_size)),  # ceil division
    }


def grants_out(employee: Employee) -> list[dict]:
    """The stored rights of one employee with names, in reading order. What `can_upload` allows depends on the role."""
    return [
        {
            "department_id": str(g.department_id),
            "department_name": g.department.name,
            "knowledge_type_id": str(g.knowledge_type_id),
            "knowledge_type_slug": g.knowledge_type.slug,
            "knowledge_type_name": g.knowledge_type.name,
            "can_upload": g.can_upload,
        }
        for g in sorted(employee.grants, key=lambda g: (g.department.name, g.knowledge_type.name))
    ]


async def _lock_employee(db: AsyncSession, emp_id: str) -> tuple[Employee, bool]:
    """Lock an account, and say whether another active admin exists.

    All active admins are locked with it, always in the same order: two requests
    can then neither remove the last two admins at once nor wait for each other.
    """
    target = uuid.UUID(emp_id)
    people = (await db.execute(
        select(Employee)
        .where(or_(Employee.id == target, (Employee.role == ADMIN) & Employee.is_active.is_(True)))
        .order_by(Employee.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().all()
    employee = next((e for e in people if e.id == target), None)
    if employee is None:
        raise HTTPException(404, "Employee not found")
    return employee, any(e.id != target and e.role == ADMIN and e.is_active for e in people)


def _keep_one_admin(employee: Employee, another_admin: bool, stays_admin: bool) -> None:
    if employee.role == ADMIN and employee.is_active and not stays_admin and not another_admin:
        raise HTTPException(409, "This is the last active admin. Make another account an admin first.")


async def _save_departments(db: AsyncSession, emp: Employee, department_ids: list[uuid.UUID]) -> None:
    wanted = set(department_ids)
    known = set((await db.execute(select(Department.id).where(Department.id.in_(wanted)))).scalars())
    if known != wanted:
        raise HTTPException(400, "One or more departments not found")
    current = set((await db.execute(
        select(EmployeeDepartment.department_id).where(EmployeeDepartment.employee_id == emp.id)
    )).scalars())
    await db.execute(sql_delete(EmployeeDepartment).where(
        EmployeeDepartment.employee_id == emp.id, EmployeeDepartment.department_id.in_(current - wanted),
    ))
    db.add_all(EmployeeDepartment(employee_id=emp.id, department_id=d) for d in wanted - current)


async def _save_grants(db: AsyncSession, actor: Employee, emp: Employee, grants: list[GrantIn]) -> None:
    """Write only what differs, with one audit entry for each changed pair."""
    wanted = {(g.department_id, g.knowledge_type_id): g.can_upload for g in grants}
    if len(wanted) != len(grants):
        raise HTTPException(400, "The same department and knowledge type was given twice")
    departments = dict((await db.execute(select(Department.id, Department.name))).tuples().all())
    types = dict((await db.execute(select(KnowledgeType.id, KnowledgeType.name))).tuples().all())
    if any(d not in departments or t not in types for d, t in wanted):
        raise HTTPException(400, "One or more departments or knowledge types not found")

    current = {
        (g.department_id, g.knowledge_type_id): g
        for g in (await db.execute(select(AccessGrant).where(AccessGrant.employee_id == emp.id))).scalars()
    }
    for pair in sorted(wanted.keys() | current.keys(), key=lambda p: (departments[p[0]], types[p[1]])):
        department, knowledge_type = departments[pair[0]], types[pair[1]]
        old = current.get(pair)
        if pair not in wanted:
            await db.delete(old)
            await log_audit(db, actor, "update", "access_grant", str(emp.id),
                            reason=f"Access removed: {department} / {knowledge_type}")
            continue
        can_upload = wanted[pair]
        if old is not None and old.can_upload == can_upload:
            continue
        if old is None:
            db.add(AccessGrant(
                employee_id=emp.id, department_id=pair[0], knowledge_type_id=pair[1], can_upload=can_upload,
            ))
        else:
            old.can_upload = can_upload
        if can_upload:
            await log_audit(db, actor, "update", "access_grant", str(emp.id),
                            reason=f"View and upload allowed: {department} / {knowledge_type}")
        else:
            await log_audit(db, actor, "update", "access_grant", str(emp.id),
                            reason=f"View allowed: {department} / {knowledge_type}")


async def _save_skill_blocks(db: AsyncSession, actor: Employee, emp: Employee, skill_ids: list[uuid.UUID]) -> None:
    """Write only what differs, with one audit entry for each changed skill."""
    wanted = set(skill_ids)
    if wanted and emp.role == ADMIN:
        raise HTTPException(400, "Skills cannot be switched off for an administrator")
    current = {
        b.skill_id: b for b in (await db.execute(select(SkillBlock).where(SkillBlock.employee_id == emp.id))).scalars()
    }
    names = dict((await db.execute(
        select(Skill.id, Skill.name).where(Skill.id.in_(wanted | current.keys()))
    )).tuples().all())
    if not wanted <= names.keys():
        raise HTTPException(400, "One or more skills not found")
    for skill_id in sorted(wanted ^ current.keys(), key=names.__getitem__):
        if skill_id in wanted:
            db.add(SkillBlock(employee_id=emp.id, skill_id=skill_id))
            await log_audit(db, actor, "update", "access_grant", str(emp.id),
                            reason=f"Skill switched off: {names[skill_id]}")
        else:
            await db.delete(current[skill_id])
            await log_audit(db, actor, "update", "access_grant", str(emp.id),
                            reason=f"Skill switched on: {names[skill_id]}")


@router.post("/employees", status_code=201)
async def create_employee(
    body: EmployeeCreate,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Create an account with its role and rights."""
    if not body.password:
        raise HTTPException(400, "Password is required")
    if len(body.password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    if body.role not in ROLES:
        raise HTTPException(400, "Role must be one of: viewer, contributor, knowledge_manager, admin")

    emp = Employee(
        name=body.name, email=body.email, password_hash=hash_password(body.password), role=body.role,
    )
    db.add(emp)
    await db.flush()  # need emp.id before adding join rows
    await _save_departments(db, emp, body.department_ids or [])
    await log_audit(db, _user, "create", "employee", str(emp.id), reason=emp.email)
    await _save_grants(db, _user, emp, body.grants or [])
    await _save_skill_blocks(db, _user, emp, body.blocked_skill_ids or [])
    await db.flush()
    return {"id": str(emp.id), "name": emp.name, "email": emp.email}


@router.put("/employees/{emp_id}")
async def update_employee(
    emp_id: str,
    body: EmployeeCreate,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Save account, role and rights together."""
    if body.role not in ROLES:
        raise HTTPException(400, "Role must be one of: viewer, contributor, knowledge_manager, admin")
    emp, another_admin = await _lock_employee(db, emp_id)
    _keep_one_admin(emp, another_admin, stays_admin=body.role == ADMIN)
    emp.name = body.name
    emp.email = body.email
    emp.role = body.role
    if body.password:
        emp.password_hash = hash_password(body.password)
    if body.department_ids is not None:
        await _save_departments(db, emp, body.department_ids)
    await log_audit(db, _user, "update", "employee", str(emp.id), reason=emp.email)
    if body.grants is not None:
        await _save_grants(db, _user, emp, body.grants)
    # An administrator has every skill. Like the grants, an earlier choice waits for the next role
    if body.blocked_skill_ids is not None and (emp.role != ADMIN or body.blocked_skill_ids):
        await _save_skill_blocks(db, _user, emp, body.blocked_skill_ids)
    await db.flush()
    return {"id": str(emp.id), "name": emp.name}


@router.delete("/employees/{emp_id}")
async def delete_employee(
    emp_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    emp = await db.get(Employee, uuid.UUID(emp_id))
    if not emp:
        raise HTTPException(404, "Employee not found")
    if emp.role == ADMIN:
        raise HTTPException(400, "Cannot delete an admin account")
    await log_audit(db, _user, "delete", "employee", str(emp.id), reason=emp.email)
    attached = await chat_files.conversations_of(db, emp.id)
    await db.delete(emp)
    await db.commit()
    await chat_files.remove_objects(attached)
    return {"deleted": True}


class DepartmentMembership(BaseModel):
    department_id: str


@router.post("/employees/{emp_id}/departments", status_code=201)
async def add_employee_department(
    emp_id: str,
    body: DepartmentMembership,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Add an employee to a department. Information only, it gives no access."""
    emp = await db.get(Employee, uuid.UUID(emp_id))
    if not emp:
        raise HTTPException(404, "Employee not found")
    dept = await db.get(Department, uuid.UUID(body.department_id))
    if not dept:
        raise HTTPException(404, "Department not found")

    existing = (await db.execute(
        select(EmployeeDepartment).where(
            EmployeeDepartment.employee_id == emp.id,
            EmployeeDepartment.department_id == dept.id,
        )
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "Employee already belongs to this department")

    db.add(EmployeeDepartment(employee_id=emp.id, department_id=dept.id))
    await log_audit(
        db, _user, "update", "employee", str(emp.id),
        reason=f"added to dept={dept.name}",
    )
    await db.flush()
    return {"id": str(emp.id), "department_id": str(dept.id)}


@router.delete("/employees/{emp_id}/departments/{dept_id}")
async def remove_employee_department(
    emp_id: str,
    dept_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Remove an employee from a department. The rights stay as they are."""
    ed = (await db.execute(
        select(EmployeeDepartment).where(
            EmployeeDepartment.employee_id == uuid.UUID(emp_id),
            EmployeeDepartment.department_id == uuid.UUID(dept_id),
        )
    )).scalar_one_or_none()
    if not ed:
        raise HTTPException(404, "Membership not found")
    await db.delete(ed)
    await log_audit(
        db, _user, "update", "employee", str(emp_id),
        reason=f"removed from dept={dept_id}",
    )
    await db.flush()
    return {"removed": True}


@router.patch("/employees/{emp_id}/toggle")
async def toggle_employee(
    emp_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Activate or deactivate an employee."""
    emp, another_admin = await _lock_employee(db, emp_id)
    _keep_one_admin(emp, another_admin, stays_admin=not emp.is_active)
    emp.is_active = not emp.is_active
    await log_audit(db, _user, "update", "employee", str(emp.id), reason=f"toggle active={emp.is_active}")
    await db.flush()
    return {"id": str(emp.id), "is_active": emp.is_active}


# ---------------------------------------------------------------------------
# MCP Token Management
# ---------------------------------------------------------------------------

@router.post("/employees/{emp_id}/token", response_model=TokenResponse)
async def generate_mcp_token(
    emp_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Generate (or regenerate) an MCP token for an employee."""
    emp = await db.get(Employee, uuid.UUID(emp_id))
    if not emp:
        raise HTTPException(404, "Employee not found")

    auth_svc = MCPAuthService(db)
    token = await auth_svc.generate_token(emp.id)

    return TokenResponse(
        token=token,
        employee_name=emp.name,
        instructions=(
            f"Add this to Claude Desktop config:\n"
            f'{{"mcpServers": {{"arkon": {{"url": "https://your-server/mcp", '
            f'"headers": {{"Authorization": "Bearer {token}"}}}}}}}}'
        ),
    )


@router.delete("/employees/{emp_id}/token")
async def revoke_mcp_token(
    emp_id: str,
    db: AsyncSession = Depends(get_db),
    _user: Employee = Depends(require_admin),
):
    """Revoke an employee's MCP token."""
    auth_svc = MCPAuthService(db)
    revoked = await auth_svc.revoke_token(uuid.UUID(emp_id))
    if not revoked:
        raise HTTPException(404, "Employee not found or has no token")
    return {"revoked": True}


# ---------------------------------------------------------------------------
# Self-Service: Employee gets their own MCP token
# ---------------------------------------------------------------------------

@router.post("/my/mcp-token", response_model=TokenResponse)
async def get_my_mcp_token(
    db: AsyncSession = Depends(get_db),
    current_user: Employee = Depends(get_current_user),
):
    """
    Rotate the current employee's own MCP token.

    Tokens are now stored hashed, so we can never read back the plaintext.
    Every POST here issues a NEW token and invalidates any previous one —
    callers must reconfigure their Claude Desktop after every call.
    """
    auth_svc = MCPAuthService(db)
    token = await auth_svc.generate_token(current_user.id)

    return TokenResponse(
        token=token,
        employee_name=current_user.name,
        instructions=(
            f"Add this to Claude Desktop config:\n"
            f'{{"mcpServers": {{"arkon": {{"url": "https://your-server/mcp", '
            f'"headers": {{"Authorization": "Bearer {token}"}}}}}}}}'
        ),
    )


@router.delete("/my/mcp-token")
async def revoke_my_mcp_token(
    db: AsyncSession = Depends(get_db),
    current_user: Employee = Depends(get_current_user),
):
    """Revoke the current employee's own MCP token."""
    auth_svc = MCPAuthService(db)
    await auth_svc.revoke_token(current_user.id)
    return {"revoked": True}


@router.get("/my/mcp-token/status")
async def get_my_mcp_token_status(
    current_user: Employee = Depends(get_current_user),
):
    """Check if the current employee has an active MCP token (without revealing it)."""
    return {"has_token": bool(current_user.mcp_token_hash)}
