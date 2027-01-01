"""
Auth router — login, logout, profile, change password.

Roles: viewer, knowledge_manager and admin. See app/services/access.py.
"""


from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.database.models import Employee
from app.routers.rbac import grants_out
from app.services.access import CONTRIBUTOR, MANAGER
from app.services.auth_service import (
    authenticate_employee,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ProfileResponse(BaseModel):
    id: str
    name: str
    email: str
    role: str
    grants: list[dict] = []
    # Where the person works. Information only, it gives no access.
    department_ids: list[str] = []
    department_names: list[str] = []
    is_active: bool
    has_mcp_token: bool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _user_dict(employee: Employee) -> dict:
    """The account with its effective rights: a manager uploads, a contributor submits for approval."""
    return {
        "id": str(employee.id),
        "name": employee.name,
        "email": employee.email,
        "role": employee.role,
        "grants": [
            {
                **g,
                "can_upload": g["can_upload"] and employee.role == MANAGER,
                "can_submit": g["can_upload"] and employee.role == CONTRIBUTOR,
            }
            for g in grants_out(employee)
        ],
        "department_ids": [str(ed.department_id) for ed in employee.employee_departments],
        "department_names": [
            ed.department.name for ed in employee.employee_departments if ed.department
        ],
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/auth/login", response_model=LoginResponse)
async def login(req: LoginRequest, db: AsyncSession = Depends(get_db)):
    """
    Authenticate with email + password. Returns JWT token.
    """
    employee = await authenticate_employee(db, req.email, req.password)
    if not employee:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_access_token(
        employee_id=str(employee.id),
        role=employee.role,
        name=employee.name,
    )

    return LoginResponse(access_token=token, user=_user_dict(employee))


@router.get("/auth/me", response_model=ProfileResponse)
async def get_profile(current_user: Employee = Depends(get_current_user)):
    """Get current user profile. Validates the JWT is still valid."""
    return ProfileResponse(
        **_user_dict(current_user),
        is_active=current_user.is_active,
        has_mcp_token=bool(current_user.mcp_token_hash),
    )


@router.post("/auth/change-password")
async def change_password(
    req: ChangePasswordRequest,
    current_user: Employee = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change the current user's password."""
    if not current_user.password_hash:
        raise HTTPException(400, "No password set. Contact admin.")

    if not verify_password(req.current_password, current_user.password_hash):
        raise HTTPException(401, "Current password is incorrect")

    if len(req.new_password) < 6:
        raise HTTPException(400, "New password must be at least 6 characters")

    current_user.password_hash = hash_password(req.new_password)
    await db.flush()
    return {"message": "Password changed successfully"}


@router.get("/auth/status")
async def auth_status():
    """Check if auth is required (public endpoint for frontend)."""
    return {"auth_required": True}
