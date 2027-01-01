"""
Auth Service — JWT-based authentication for Admin Portal and Employee Portal.

Handles:
  - Password hashing (bcrypt)
  - JWT token generation and verification
  - Login / logout (stateless JWT)
  - Role gates; what a person may see is decided in app/services/access.py
"""

import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import get_db
from app.database.models import Employee, EmployeeDepartment
from app.services.access import ADMIN, CONTRIBUTOR, MANAGER

# JWT config
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 24

security = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------

def _bcrypt_input(password: str) -> bytes:
    """bcrypt uses 72 bytes; newer releases raise on longer input instead of cutting it."""
    return password.encode("utf-8")[:72]


def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its hash."""
    return bcrypt.checkpw(_bcrypt_input(password), password_hash.encode("utf-8"))


# ---------------------------------------------------------------------------
# JWT tokens
# ---------------------------------------------------------------------------

def create_access_token(employee_id: str, role: str, name: str) -> str:
    """Create a signed JWT token."""
    payload = {
        "sub": employee_id,
        "role": role,
        "name": name,
        "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate a JWT token. Returns payload or None."""
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


# ---------------------------------------------------------------------------
# Login / authenticate
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _unknown_user_hash() -> str:
    return hash_password("no such account")


async def authenticate_employee(
    db: AsyncSession, email: str, password: str
) -> Optional[Employee]:
    """
    Verify email + password. Returns Employee or None.
    """
    stmt = (
        select(Employee)
        .where(Employee.email == email, Employee.is_active.is_(True))
        .options(
            selectinload(Employee.employee_departments).selectinload(
                EmployeeDepartment.department
            ),
        )
    )
    result = await db.execute(stmt)
    employee = result.scalar_one_or_none()

    if not employee or not employee.password_hash:
        # Spend the same time as a real check, so timing does not reveal accounts
        verify_password(password, _unknown_user_hash())
        return None
    if not verify_password(password, employee.password_hash):
        return None
    return employee


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------

async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> Employee:
    """
    FastAPI dependency — extracts and validates JWT from Authorization header.
    Returns the authenticated Employee.
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    result = await db.execute(
        select(Employee)
        .options(
            selectinload(Employee.employee_departments).selectinload(
                EmployeeDepartment.department
            ),
        )
        .where(Employee.id == uuid.UUID(payload["sub"]))
    )
    employee = result.scalar_one_or_none()
    if not employee or not employee.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account not found or deactivated",
        )

    return employee


async def require_admin(
    current_user: Employee = Depends(get_current_user),
) -> Employee:
    """
    FastAPI dependency — requires admin role.
    Use on admin-only endpoints.
    """
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return current_user


async def require_submitter(
    current_user: Employee = Depends(get_current_user),
) -> Employee:
    """Requires a role that may bring in documents. The place and the document are checked separately."""
    if current_user.role not in (CONTRIBUTOR, MANAGER, ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role can only view",
        )
    return current_user


async def require_manager(
    current_user: Employee = Depends(get_current_user),
) -> Employee:
    """Requires a role that may change something. The object is checked separately."""
    if current_user.role == CONTRIBUTOR:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role can only view and submit documents",
        )
    if current_user.role not in (MANAGER, ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role can only view",
        )
    return current_user
