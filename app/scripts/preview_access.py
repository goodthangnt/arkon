"""
Shows what migration 037_access_grants would do. It changes nothing.

Usage: python -m app.scripts.preview_access

Needs a database that still has the schema before that migration. Prints every
account with its role and rights before and after, and a fingerprint of the
result. `ops/release.sh` compares the fingerprint with the approved one.
"""

import asyncio
import hashlib
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.database import engine

REVISION = "037_access_grants"

# The migration adds the types of a page's documents to the page
COUNTS = """
WITH pair AS (SELECT unnest(cast(:d AS uuid[])) AS d, unnest(cast(:t AS uuid[])) AS t)
SELECT
  (SELECT count(*) FROM sources s WHERE EXISTS (
     SELECT 1 FROM source_departments sd JOIN pair ON pair.d = sd.department_id
     WHERE sd.source_id = s.id AND pair.t = s.knowledge_type_id)),
  (SELECT count(*) FROM wiki_pages wp
   WHERE left(wp.slug, 1) <> '_' AND wp.scope_type = 'department'
     AND cardinality(wp.knowledge_type_slugs) + cardinality(wp.source_ids) > 0
     AND wp.knowledge_type_slugs || ARRAY(
       SELECT coalesce(kt.slug, '_untyped')::varchar FROM sources s LEFT JOIN knowledge_types kt ON kt.id = s.knowledge_type_id
       WHERE s.id = ANY (wp.source_ids)) <@ ARRAY(
       SELECT kt.slug FROM pair JOIN knowledge_types kt ON kt.id = pair.t WHERE pair.d = wp.scope_id))
"""

BEFORE = """
SELECT
  (SELECT count(*) FROM sources s WHERE :everything
     OR NOT EXISTS (SELECT 1 FROM source_departments sd WHERE sd.source_id = s.id)
     OR EXISTS (SELECT 1 FROM source_departments sd WHERE sd.source_id = s.id AND sd.department_id = ANY (:d))),
  (SELECT count(*) FROM wiki_pages wp WHERE left(wp.slug, 1) <> '_'
     AND (:everything OR wp.scope_type = 'global' OR wp.scope_id = ANY (:d)))
"""

LOST = {
    "viewer": ["documents without department"],
    "contributor": ["documents without department", "uploading documents and proposing changes"],
    "knowledge_manager": [
        "other departments", "documents without department",
        "accounts, departments, knowledge types and other people's keys",
    ],
}


def fingerprint(plan: dict) -> str:
    """The same for the same roles and rights, whatever their order."""
    lines = sorted(
        f"{employee} {person.role} " + " ".join(sorted(f"{d}/{t}/{up}" for (d, t), up in person.grants.items()))
        for employee, person in plan.items()
    )
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def load_plan(connection) -> dict:
    root = Path(__file__).resolve().parents[2]
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    return ScriptDirectory.from_config(config).get_revision(REVISION).module.plan_access(connection)


def preview(connection) -> str:
    connection.execute(text("SET TRANSACTION READ ONLY"))
    version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    if version != "036_verbatim_sources":
        raise SystemExit(f"The preview needs schema 036_verbatim_sources, found {version}")
    plan = load_plan(connection)
    names = dict(connection.execute(text("SELECT id, name FROM departments")).tuples().all())
    types = dict(connection.execute(text("SELECT id, name FROM knowledge_types")).tuples().all())
    people = connection.execute(text(
        "SELECT id, name, email, role, global_role, is_active, mcp_token_hash IS NOT NULL AS has_key,"
        " array(SELECT department_id FROM employee_departments WHERE employee_id = e.id) AS departments"
        " FROM employees e ORDER BY name"
    )).all()

    for p in people:
        new = plan[p.id]
        old_everything = p.role == "admin" or p.global_role in ("knowledge_manager", "admin")
        before = connection.execute(text(BEFORE), {"everything": old_everything, "d": p.departments}).one()
        print(f"\n{p.name} <{p.email}>" + ("" if p.is_active else "  [inactive]") + ("  [has a key]" if p.has_key else ""))
        print(f"  role:  {p.role}/{p.global_role} -> {new.role}")
        if new.role == "admin":
            print("  rights: everything")
            continue
        pairs = list(new.grants)
        after = connection.execute(text(COUNTS), {"d": [d for d, _ in pairs], "t": [t for _, t in pairs]}).one()
        for (d, t), can_upload in sorted(new.grants.items(), key=lambda i: (names[i[0][0]], types[i[0][1]])):
            level = "view and upload" if can_upload and new.role == "knowledge_manager" else "view"
            print(f"  {names[d]} / {types[t]}: {level}")
        if not pairs:
            print("  NO RIGHTS: the departments of this account use no knowledge type")
        print(f"  documents visible: {before[0]} -> {after[0]}, wiki pages: {before[1]} -> {after[1]}")
        role = "knowledge_manager" if p.global_role == "admin" else p.global_role
        print("  loses: " + "; ".join(LOST.get(role, [])))
    return fingerprint(plan)


async def main() -> None:
    async with engine.connect() as connection:
        result = await connection.run_sync(preview)
    await engine.dispose()
    print(f"\nfingerprint: {result}")


if __name__ == "__main__":
    asyncio.run(main())
