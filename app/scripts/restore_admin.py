"""
Makes an existing account an active admin. For the operator of the server, when
no admin can sign in any more.

Usage: python -m app.scripts.restore_admin person@example.org
"""

import asyncio
import sys

from sqlalchemy import select

from app.database import async_session_factory, engine
from app.database.models import Employee
from app.services.audit_service import log_audit


async def restore_admin(email: str) -> bool:
    async with async_session_factory() as session:
        employee = (await session.execute(
            select(Employee).where(Employee.email == email).with_for_update()
        )).scalar_one_or_none()
        if employee is None:
            return False
        employee.role = "admin"
        employee.is_active = True
        await log_audit(
            session, employee, "update", "employee", str(employee.id), reason="made admin on the server",
        )
        await session.commit()
        return True


async def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    found = await restore_admin(sys.argv[1])
    await engine.dispose()
    if not found:
        raise SystemExit("There is no account with this email address")
    print("The account is an active admin now")


if __name__ == "__main__":
    asyncio.run(main())
