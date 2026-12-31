"""
MCP Auth Service — finds the user of an MCP key and manages the keys.

A key has exactly the rights of its user. They are read with every call, so a
change of the grants needs no new key.
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import Employee
from app.services.access import Access, access_of

# `last_connected` is bumped on every authenticated MCP request — debounce so a
# single user spamming tool calls doesn't generate a write per call.
LAST_CONNECTED_DEBOUNCE = timedelta(seconds=60)


def hash_token(token: str) -> str:
    """HMAC-SHA256(pepper, token), hex-encoded.

    Tokens are 256-bit URL-safe random strings, so a plain HMAC (no bcrypt) is
    sufficient — there is no practical brute-force surface. The pepper means a
    raw DB dump alone is not enough to forge tokens.
    """
    return hmac.new(
        settings.mcp_token_pepper.encode("utf-8"),
        token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


@dataclass
class ResolvedIdentity:
    """The authenticated employee context, passed to MCP tools."""
    employee_id: uuid.UUID
    employee_name: str
    access: Access


class MCPAuthService:
    """Handles MCP token auth."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def verify_token(self, token: str) -> Optional[ResolvedIdentity]:
        """
        Verify an MCP bearer token and return the resolved identity.
        Returns None if token is invalid/inactive.

        Sets `identity._last_connected_bumped` (transient flag on the returned
        identity, accessed via `bumped_last_connected` below) so callers know
        whether a commit is needed.
        """
        token_hash = hash_token(token)
        stmt = (
            select(Employee)
            .where(
                Employee.mcp_token_hash == token_hash,
                Employee.is_active.is_(True),
            )
        )
        result = await self.db.execute(stmt)
        employee = result.scalar_one_or_none()

        if not employee:
            return None

        # Debounce last_connected — at most one write per minute per employee.
        now = datetime.now(timezone.utc)
        prev = employee.last_connected
        self._bumped = False
        if prev is None or (now - prev) > LAST_CONNECTED_DEBOUNCE:
            employee.last_connected = now
            await self.db.flush()
            self._bumped = True

        return ResolvedIdentity(employee.id, employee.name, access_of(employee))

    @property
    def bumped_last_connected(self) -> bool:
        """True if the most recent verify_token actually wrote last_connected."""
        return getattr(self, "_bumped", False)

    # --- Token Management ---

    async def generate_token(self, employee_id: uuid.UUID) -> str:
        """Generate a new MCP token for an employee.

        Returns the plaintext token to the caller exactly once — only the hash
        is persisted. There is no read-back path; if the user loses it they
        must rotate again.
        """
        token = f"ark_{secrets.token_urlsafe(32)}"

        stmt = (
            update(Employee)
            .where(Employee.id == employee_id)
            .values(
                mcp_token=None,  # ensure legacy plaintext stays cleared
                mcp_token_hash=hash_token(token),
                mcp_token_prefix=token[:12],
                mcp_token_rotated_at=datetime.now(timezone.utc),
            )
        )
        await self.db.execute(stmt)
        await self.db.flush()

        logger.info(f"Generated MCP token for employee {employee_id}")
        return token

    async def revoke_token(self, employee_id: uuid.UUID) -> bool:
        """Revoke an employee's MCP token."""
        stmt = (
            update(Employee)
            .where(Employee.id == employee_id)
            .values(
                mcp_token=None,
                mcp_token_hash=None,
                mcp_token_prefix=None,
            )
        )
        result = await self.db.execute(stmt)
        await self.db.flush()
        return (result.rowcount or 0) > 0  # type: ignore[union-attr]
