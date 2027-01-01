"""Rights per pair of department and knowledge type, and one role per employee.

Creates `access_grants` and replaces the two role columns by one. Until now a
person's departments gave access; from now on they are information only. At the
start everybody gets the types that are in use in their own departments.

Going back keeps grants and roles in two `*_retained` tables. A later upgrade
gives each person the narrower of that state and the current one.

`plan_access` decides all of this. The preview script calls the same function.

Revision ID: 037_access_grants
Revises: 036_verbatim_sources
"""

from typing import NamedTuple

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "037_access_grants"
down_revision = "036_verbatim_sources"
branch_labels = None
depends_on = None

UNTYPED = "_untyped"
RANK = {"viewer": 0, "knowledge_manager": 1, "admin": 2}

# The types a department uses: those of its documents and of its normal wiki pages
GRANTS_SELECT = """
WITH in_use AS (
    SELECT sd.department_id, s.knowledge_type_id
    FROM source_departments sd JOIN sources s ON s.id = sd.source_id
    WHERE s.knowledge_type_id IS NOT NULL
    UNION
    SELECT wp.scope_id, kt.id
    FROM wiki_pages wp
    JOIN knowledge_types kt ON kt.slug = ANY (wp.knowledge_type_slugs)
    JOIN departments d ON d.id = wp.scope_id
    WHERE wp.scope_type = 'department' AND left(wp.slug, 1) <> '_'
)
SELECT ed.employee_id, u.department_id, u.knowledge_type_id
FROM employee_departments ed JOIN in_use u ON u.department_id = ed.department_id
"""


class Plan(NamedTuple):
    role: str
    grants: dict  # {(department id, type id): can_upload}
    departments: set  # membership, information only


def _role(role: str, global_role: str) -> str:
    if role == "admin":
        return "admin"
    return "knowledge_manager" if global_role in ("knowledge_manager", "admin") else "viewer"


def plan_access(connection) -> dict:
    """{employee id: Plan}, read from the old schema. Changes nothing."""
    def rows(sql):
        return connection.execute(sa.text(sql)).all()

    plan = {
        e.id: Plan(_role(e.role, e.global_role), {}, set())
        for e in rows("SELECT id, role, global_role FROM employees")
    }
    for employee_id, department_id in rows("SELECT employee_id, department_id FROM employee_departments"):
        plan[employee_id].departments.add(department_id)
    for employee_id, department_id, type_id in rows(GRANTS_SELECT):
        role = plan[employee_id].role
        if role != "admin":
            plan[employee_id].grants[department_id, type_id] = role == "knowledge_manager"

    if not connection.execute(sa.text("SELECT to_regclass('employee_access_retained')")).scalar():
        return plan

    kept: dict = {}
    for employee_id, department_id, type_id, can_upload in rows("SELECT * FROM access_grants_retained"):
        kept.setdefault(employee_id, {})[department_id, type_id] = can_upload
    for employee_id, role, departments in rows("SELECT * FROM employee_access_retained"):
        now, grants = plan[employee_id], kept.get(employee_id, {})
        lower = min(role, now.role, key=RANK.__getitem__)
        if role == "admin":
            # Had every right, so the current state is the narrower one
            plan[employee_id] = Plan(lower, now.grants, now.departments)
            continue
        # The downgrade set the memberships to the granted departments. What
        # differs from that now was changed by a person in the meantime.
        granted = {d for d, _ in grants}
        plan[employee_id] = Plan(
            lower,
            {pair: up for pair, up in grants.items() if pair[0] in now.departments},
            (set(departments) - (granted - now.departments)) | (now.departments - granted),
        )
    return plan


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    connection = op.get_bind()
    plan = plan_access(connection)
    active = set(connection.execute(sa.text("SELECT id FROM employees WHERE is_active")).scalars())
    if plan and not any(p.role == "admin" and e in active for e, p in plan.items()):
        raise RuntimeError(
            "No active admin account would remain. Make one account an admin first; nothing was changed."
        )

    op.execute("DROP TABLE IF EXISTS access_grants_retained, employee_access_retained")
    op.create_table(
        "access_grants",
        *(
            sa.Column(
                column, postgresql.UUID(as_uuid=True),
                sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), primary_key=True,
            )
            for column, table in (
                ("employee_id", "employees"),
                ("department_id", "departments"),
                ("knowledge_type_id", "knowledge_types"),
            )
        ),
        sa.Column("can_upload", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_index(
        "ix_access_grants_department_type", "access_grants", ["department_id", "knowledge_type_id"],
    )

    for employee_id, person in plan.items():
        connection.execute(
            sa.text("UPDATE employees SET role = :role WHERE id = :id"),
            {"role": person.role, "id": employee_id},
        )
        for (department_id, type_id), can_upload in person.grants.items():
            connection.execute(
                sa.text("INSERT INTO access_grants VALUES (:e, :d, :t, :u)"),
                {"e": employee_id, "d": department_id, "t": type_id, "u": can_upload},
            )
        _set_departments(connection, employee_id, person.departments)

    op.alter_column("employees", "role", nullable=False, server_default="viewer",
                    comment="viewer, knowledge_manager or admin", existing_type=sa.String(20))
    op.create_check_constraint(
        "ck_employees_role", "employees", "role IN ('viewer', 'knowledge_manager', 'admin')",
    )
    op.drop_column("employees", "global_role")

    # A page written more often than it has documents may keep text of one that is gone
    op.add_column("wiki_pages", sa.Column(
        "has_detached_text", sa.Boolean(), nullable=False, server_default="false",
        comment="May contain text of a document that is no longer in source_ids",
    ))
    op.execute("""
        UPDATE wiki_pages wp SET has_detached_text = true
        WHERE (SELECT count(*) FROM wiki_page_revisions r
               WHERE r.page_id = wp.id AND r.change_type = 'agent_compile') > cardinality(wp.source_ids)
    """)

    # A page is only as visible as all its types, so every type of its documents must be on it
    op.execute(f"""
        UPDATE wiki_pages wp SET knowledge_type_slugs = t.slugs
        FROM (
            SELECT p.id, coalesce(array_agg(DISTINCT x.slug) FILTER (WHERE x.slug IS NOT NULL), ARRAY['{UNTYPED}'])::varchar[] AS slugs
            FROM wiki_pages p
            LEFT JOIN LATERAL (
                SELECT unnest(p.knowledge_type_slugs)::text AS slug
                UNION
                SELECT coalesce(kt.slug, '{UNTYPED}')
                FROM sources s LEFT JOIN knowledge_types kt ON kt.id = s.knowledge_type_id
                WHERE s.id = ANY (p.source_ids)
            ) x ON true
            GROUP BY p.id
        ) t
        WHERE t.id = wp.id AND wp.slug NOT IN ('_index', '_log', '_hot')
          AND (cardinality(wp.knowledge_type_slugs) = 0 OR NOT t.slugs <@ wp.knowledge_type_slugs)
    """)


def _set_departments(connection, employee_id, departments) -> None:
    connection.execute(
        sa.text("DELETE FROM employee_departments WHERE employee_id = :e AND department_id <> ALL (:d)"),
        {"e": employee_id, "d": list(departments)},
    )
    connection.execute(
        sa.text(
            "INSERT INTO employee_departments (employee_id, department_id) "
            "SELECT :e, unnest(cast(:d AS uuid[])) ON CONFLICT DO NOTHING"
        ),
        {"e": employee_id, "d": list(departments)},
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    connection = op.get_bind()
    op.execute("""
        CREATE TABLE employee_access_retained AS
        SELECT e.id AS employee_id, e.role, array_remove(array_agg(ed.department_id), NULL) AS department_ids
        FROM employees e LEFT JOIN employee_departments ed ON ed.employee_id = e.id
        GROUP BY e.id, e.role
    """)
    op.create_primary_key("employee_access_retained_pkey", "employee_access_retained", ["employee_id"])
    op.create_foreign_key(
        "employee_access_retained_employee_id_fkey", "employee_access_retained", "employees",
        ["employee_id"], ["id"], ondelete="CASCADE",
    )

    op.add_column("employees", sa.Column(
        "global_role", sa.String(30), nullable=False, server_default="viewer",
        comment="viewer, contributor, knowledge_manager, or admin",
    ))
    op.drop_constraint("ck_employees_role", "employees")
    op.execute("UPDATE employees SET global_role = role, role = CASE role WHEN 'admin' THEN 'admin' ELSE 'employee' END")
    op.alter_column("employees", "role", server_default=None,
                    comment="admin or employee — system-level role", existing_type=sa.String(20))

    # Departments give access again, so they must be exactly the granted ones
    people = connection.execute(sa.text("""
        SELECT e.id, array_remove(array_agg(DISTINCT g.department_id), NULL)
        FROM employees e LEFT JOIN access_grants g ON g.employee_id = e.id
        WHERE e.role <> 'admin' GROUP BY e.id
    """)).all()
    for employee_id, departments in people:
        _set_departments(connection, employee_id, departments)

    op.drop_column("wiki_pages", "has_detached_text")
    op.drop_index("ix_access_grants_department_type", "access_grants")
    op.rename_table("access_grants", "access_grants_retained")
    op.execute("ALTER INDEX access_grants_pkey RENAME TO access_grants_retained_pkey")
    op.execute(f"""
        UPDATE wiki_pages SET knowledge_type_slugs = array_remove(knowledge_type_slugs, '{UNTYPED}')
        WHERE '{UNTYPED}' = ANY (knowledge_type_slugs)
    """)
