"""The rights that people get at the upgrade, on the way back, and when it is repeated."""

import asyncio
import os
import re
import subprocess
import sys
import uuid
from types import SimpleNamespace

import asyncpg
import pytest

from app.scripts.preview_access import fingerprint as hashed

pytestmark = pytest.mark.asyncio(loop_scope="session")

OLD, NEW = "036_verbatim_sources", "037_access_grants"
URL = os.environ.get("MIGRATION_DATABASE_URL", "")


def _run(args, ok):
    """The migration always uses the address in the settings, so it runs in its own process."""
    done = subprocess.run(
        [sys.executable, "-m", *args], env={**os.environ, "DATABASE_URL": URL}, capture_output=True, text=True,
    )
    assert (done.returncode == 0) is ok, done.stdout[-2000:] + done.stderr[-4000:]
    return done.stdout + done.stderr


async def alembic(*args, ok=True):
    return await asyncio.to_thread(_run, ("alembic", *args), ok)


async def approved_fingerprint():
    out = await asyncio.to_thread(_run, ("app.scripts.preview_access",), True)
    return re.search(r"fingerprint: (\w{64})", out)[1]


async def stored_fingerprint(db):
    plan = {
        r["id"]: SimpleNamespace(role=r["role"], grants={}) for r in await db.fetch("SELECT id, role FROM employees")
    }
    for r in await db.fetch("SELECT * FROM access_grants"):
        plan[r["employee_id"]].grants[r["department_id"], r["knowledge_type_id"]] = r["can_upload"]
    return hashed(plan)


async def access(db):
    """{name: (role, {(department, type): can_upload}, {department})}"""
    people = {r["name"]: (r["role"], {}, set()) for r in await db.fetch("SELECT name, role FROM employees")}
    for r in await db.fetch(
        "SELECT e.name, d.name AS d, k.slug, g.can_upload FROM access_grants g JOIN employees e ON e.id = g.employee_id"
        " JOIN departments d ON d.id = g.department_id JOIN knowledge_types k ON k.id = g.knowledge_type_id"
    ):
        people[r["name"]][1][r["d"], r["slug"]] = r["can_upload"]
    for r in await db.fetch(
        "SELECT e.name, d.name AS d FROM employee_departments ed JOIN employees e ON e.id = ed.employee_id"
        " JOIN departments d ON d.id = ed.department_id"
    ):
        people[r["name"]][2].add(r["d"])
    return people


async def test_upgrade_and_way_back():
    assert URL and URL != os.environ["DATABASE_URL"]
    await alembic("upgrade", OLD)
    db = await asyncpg.connect(URL.replace("+asyncpg", ""))
    try:
        await _scenario(db)
    finally:
        await db.close()


async def _scenario(db):
    dept = {n: uuid.uuid4() for n in ("Sales", "Legal", "Empty")}
    kt = {s: uuid.uuid4() for s in ("offer", "law", "unused")}
    for name, id_ in dept.items():
        await db.execute("INSERT INTO departments (id, name) VALUES ($1, $2)", id_, name)
    for slug, id_ in kt.items():
        await db.execute(
            "INSERT INTO knowledge_types (id, slug, name, sort_order) VALUES ($1, $2, $3, 0)", id_, slug, slug)

    async def person(name, role, global_role, departments, active=True, key=None):
        id_ = uuid.uuid4()
        await db.execute(
            "INSERT INTO employees (id, name, email, role, global_role, is_active, mcp_token_hash)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)", id_, name, f"{name}@example.org", role, global_role, active, key)
        for d in departments:
            await db.execute(
                "INSERT INTO employee_departments (employee_id, department_id) VALUES ($1, $2)", id_, dept[d])

    async def document(name, departments, type_slug):
        id_ = uuid.uuid4()
        await db.execute(
            "INSERT INTO sources (id, title, scope_type, status, progress, knowledge_type_id)"
            " VALUES ($1, $2, 'global', 'ready', 100, $3)", id_, name, kt.get(type_slug))
        for d in departments:
            await db.execute("INSERT INTO source_departments VALUES ($1, $2)", id_, dept[d])
        return id_

    async def page(slug, department, types, sources=()):
        await db.execute(
            "INSERT INTO wiki_pages (id, slug, title, status, content_md, summary, scope_type, scope_id,"
            " knowledge_type_slugs, source_ids, version, orphaned)"
            " VALUES ($1, $2, 'x', 'seed', '', '', 'department', $3, $4, $5, 1, false)",
            uuid.uuid4(), slug, dept[department], list(types), list(sources))

    await person("manager", "employee", "knowledge_manager", ["Sales"], key="h" * 64)
    # Without an admin nothing may change
    assert "No active admin" in await alembic("upgrade", NEW, ok=False)
    assert await db.fetchval("SELECT version_num FROM alembic_version") == OLD

    await person("admin", "admin", "admin", ["Empty"])
    await person("viewer", "employee", "viewer", ["Sales", "Legal"])
    await person("contributor", "employee", "contributor", ["Legal"], active=False)
    await person("half admin", "employee", "admin", ["Legal"])
    await person("no department", "employee", "viewer", [])
    await person("empty department", "employee", "viewer", ["Empty"])
    offer = await document("offer", ["Sales"], "offer")
    law = await document("law", ["Legal"], "law")
    untyped = await document("untyped", ["Legal"], None)
    await page("only-in-pages", "Sales", ["law"])
    await page("mixed", "Sales", ["offer"], [offer, law])
    await page("from-untyped", "Legal", ["law"], [law, untyped])
    await page("by-hand", "Legal", [])
    await page("_index", "Legal", [])

    approved = await approved_fingerprint()
    assert await db.fetchval("SELECT version_num FROM alembic_version") == OLD, "the preview must not migrate"
    await alembic("upgrade", NEW)

    sales, legal = {("Sales", "offer"), ("Sales", "law")}, {("Legal", "law")}
    assert await access(db) == {
        "admin": ("admin", {}, {"Empty"}),
        "manager": ("knowledge_manager", dict.fromkeys(sales, True), {"Sales"}),
        "viewer": ("viewer", dict.fromkeys(sales | legal, False), {"Sales", "Legal"}),
        "contributor": ("viewer", dict.fromkeys(legal, False), {"Legal"}),
        "half admin": ("knowledge_manager", dict.fromkeys(legal, True), {"Legal"}),
        "no department": ("viewer", {}, set()),
        "empty department": ("viewer", {}, {"Empty"}),
    }
    assert await db.fetchval("SELECT mcp_token_hash FROM employees WHERE name = 'manager'") == "h" * 64
    types = {r["slug"]: set(r["t"]) for r in await db.fetch("SELECT slug, knowledge_type_slugs AS t FROM wiki_pages WHERE scope_type = 'department'")}
    assert types == {
        "only-in-pages": {"law"}, "mixed": {"offer", "law"}, "from-untyped": {"law", "_untyped"},
        "by-hand": {"_untyped"}, "_index": set(),
    }
    assert await stored_fingerprint(db) == approved
    with pytest.raises(asyncpg.CheckViolationError):
        await db.execute("UPDATE employees SET role = 'contributor'")

    # Rights without membership, and membership without rights
    await db.execute(
        "INSERT INTO access_grants SELECT id, $1, $2, true FROM employees WHERE name = 'manager'",
        dept["Legal"], kt["law"])
    await db.execute("DELETE FROM access_grants WHERE department_id = $1 AND employee_id ="
                     " (SELECT id FROM employees WHERE name = 'viewer')", dept["Legal"])
    before = await access(db)

    await alembic("downgrade", OLD)
    old = {
        r["name"]: (r["role"], r["global_role"], set(r["d"])) for r in await db.fetch(
            "SELECT name, role, global_role, array(SELECT d.name FROM employee_departments ed JOIN departments d"
            " ON d.id = ed.department_id WHERE ed.employee_id = e.id) AS d FROM employees e")
    }
    assert old["admin"] == ("admin", "admin", {"Empty"})
    assert old["manager"] == ("employee", "knowledge_manager", {"Sales", "Legal"})
    assert old["viewer"] == ("employee", "viewer", {"Sales"}), "a department without a grant would open again"

    # Again without a change in between: exactly the same
    await alembic("upgrade", NEW)
    assert await access(db) == before
    await alembic("downgrade", OLD)

    # With changes in between: the narrower of both states
    await db.execute("UPDATE employees SET global_role = 'viewer' WHERE name = 'manager'")
    await db.execute("DELETE FROM employee_departments WHERE department_id = $1 AND employee_id ="
                     " (SELECT id FROM employees WHERE name = 'manager')", dept["Sales"])
    await db.execute("UPDATE employees SET global_role = 'knowledge_manager' WHERE name = 'viewer'")
    await db.execute("INSERT INTO employee_departments (employee_id, department_id)"
                     " SELECT id, $1 FROM employees WHERE name = 'viewer'", dept["Legal"])
    await db.execute("UPDATE employees SET role = 'admin' WHERE name = 'no department'")
    await person("newcomer", "employee", "knowledge_manager", ["Legal"])
    approved = await approved_fingerprint()
    await alembic("upgrade", NEW)
    after = await access(db)
    assert after["manager"] == ("viewer", {("Legal", "law"): True}, set())
    assert after["viewer"] == ("viewer", dict.fromkeys(sales, False), {"Sales", "Legal"})
    assert after["no department"][0] == "viewer"
    assert after["newcomer"] == ("knowledge_manager", {("Legal", "law"): True}, {"Legal"})
    assert await stored_fingerprint(db) == approved
    assert await db.fetchval("SELECT to_regclass('employee_access_retained')::text") is None


async def test_contributors_and_skills_by_type():
    old, new = "037_access_grants", "038_contributor_skill_rights"
    await alembic("upgrade", old)
    db = await asyncpg.connect(URL.replace("+asyncpg", ""))
    try:
        person, department, kind, skill = (uuid.uuid4() for _ in range(4))
        await db.execute(
            "INSERT INTO employees (id, name, email, role, is_active) VALUES ($1, 'sender', 's@example.org', 'viewer', true)",
            person)
        await db.execute("INSERT INTO departments (id, name) VALUES ($1, 'Skills')", department)
        await db.execute("INSERT INTO knowledge_types (id, slug, name, sort_order) VALUES ($1, 'guide', 'guide', 0)", kind)
        await db.execute("INSERT INTO access_grants VALUES ($1, $2, $3, true)", person, department, kind)
        await db.execute(
            "INSERT INTO skills (id, name, slug, scope_type, current_version) VALUES ($1, 'x', 'x', 'department', 1)", skill)
        await db.execute("INSERT INTO skill_departments VALUES ($1, $2)", skill, department)
        before = await access(db)

        await alembic("upgrade", new)
        assert await access(db) == before
        assert await db.fetchval("SELECT knowledge_type_id FROM skills WHERE id = $1", skill) is None
        await db.execute("UPDATE employees SET role = 'contributor' WHERE id = $1", person)
        await db.execute("UPDATE skills SET knowledge_type_id = $2 WHERE id = $1", skill, kind)
        await db.execute("INSERT INTO skill_blocks VALUES ($1, $2)", person, skill)
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await db.execute("DELETE FROM knowledge_types WHERE id = $1", kind)
        for status, note in (("awaiting_review", None), ("rejected", "Old version"), ("ready", None)):
            await db.execute(
                "INSERT INTO sources (id, title, scope_type, status, progress, error_message, knowledge_type_id)"
                " VALUES ($1, $2, 'global', $2, 0, $3, $4)", uuid.uuid4(), status, note, kind)

        await alembic("downgrade", old)
        assert (await access(db))["sender"] == before["sender"]
        found = {r["title"]: (r["status"], r["error_message"], r["knowledge_type_id"]) for r in await db.fetch(
            "SELECT title, status, error_message, knowledge_type_id FROM sources WHERE title IN ('awaiting_review', 'rejected', 'ready')")}
        assert found == {
            "awaiting_review": ("error", "Nobody approved this document: it was waiting for approval (type: guide)", None),
            "rejected": ("error", "Nobody approved this document: Old version (type: guide)", None),
            "ready": ("ready", None, kind),
        }
        await alembic("upgrade", new)
        assert await db.fetchval("SELECT count(*) FROM skill_blocks") == 0
    finally:
        await db.close()
