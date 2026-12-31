"""
Unit tests for app/mcp/permissions.py.

Pure predicate tests over fabricated ResolvedIdentity values — no DB.
"""

import uuid

import pytest

from app.mcp.permissions import (
    ANY_AUTHENTICATED,
    CAN_CHANGE_WIKI,
    REQUIRES_ATTR,
    ToolRequirement,
    kb_tool,
    requirement_for,
)
from app.services.access import Access, Pair
from app.services.mcp_auth_service import ResolvedIdentity

PAIR = Pair(uuid.uuid4(), uuid.uuid4(), "sop")


def _identity(**rights) -> ResolvedIdentity:
    employee_id = uuid.uuid4()
    return ResolvedIdentity(
        employee_id=employee_id, employee_name="Test User", access=Access(employee_id, **rights),
    )


@pytest.mark.parametrize("rights,can_change", [
    ({"is_admin": True}, True),
    ({"view": frozenset({PAIR}), "upload": frozenset({PAIR})}, True),
    ({"view": frozenset({PAIR})}, False),
    ({}, False),
])
def test_requirements(rights, can_change):
    identity = _identity(**rights)
    assert ANY_AUTHENTICATED.allows(identity)
    assert CAN_CHANGE_WIKI.allows(identity) is can_change


# ---------------------------------------------------------------------------
# kb_tool / requirement_for plumbing
# ---------------------------------------------------------------------------

class _FakeMCP:
    """Stand-in for FastMCP so we can exercise kb_tool without spinning up a server."""
    def __init__(self):
        self.registered: list = []

    def tool(self, **kwargs):
        def deco(fn):
            self.registered.append(fn)
            return fn
        return deco


def test_kb_tool_attaches_requirement_attr():
    fake = _FakeMCP()
    custom = ToolRequirement(predicate=lambda i: True, label="x")

    @kb_tool(fake, requires=custom)
    async def my_tool(): ...

    assert getattr(my_tool, REQUIRES_ATTR) is custom
    assert fake.registered == [my_tool]


def test_kb_tool_default_requirement_is_any_authenticated():
    fake = _FakeMCP()

    @kb_tool(fake)
    async def my_tool(): ...

    assert getattr(my_tool, REQUIRES_ATTR) is ANY_AUTHENTICATED


def test_requirement_for_falls_back_to_any_authenticated():
    async def bare(): ...
    assert requirement_for(bare) is ANY_AUTHENTICATED
