"""Role contributor, skills by knowledge type, and skills switched off per account.

Changes no stored right. A skill that has a department gets no type here, because
nobody can guess it: only admins see it until one of them chooses the type.

Going back: contributors become viewers. Documents that nobody approved become
failed ones without a knowledge type, which only admins see; the note names the type.
Types of skills and switched off skills are dropped, so a skill opens to everybody
with a right in its department.

Revision ID: 038_contributor_skill_rights
Revises: 037_access_grants
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "038_contributor_skill_rights"
down_revision = "037_access_grants"
branch_labels = None
depends_on = None


def _roles(*roles: str) -> None:
    op.drop_constraint("ck_employees_role", "employees")
    op.create_check_constraint("ck_employees_role", "employees", f"role IN {roles}")
    op.alter_column("employees", "role", comment=f"{', '.join(roles[:-1])} or {roles[-1]}",
                    existing_type=sa.String(20), existing_nullable=False, existing_server_default="viewer")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    _roles("viewer", "contributor", "knowledge_manager", "admin")

    op.add_column("skills", sa.Column("knowledge_type_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "skills_knowledge_type_id_fkey", "skills", "knowledge_types", ["knowledge_type_id"], ["id"], ondelete="RESTRICT",
    )
    op.add_column("skill_contributions", sa.Column(
        "proposed_knowledge_type_id", postgresql.UUID(as_uuid=True), nullable=True, comment="Knowledge type for NEW skills",
    ))
    op.create_foreign_key(
        "skill_contributions_proposed_knowledge_type_id_fkey", "skill_contributions", "knowledge_types",
        ["proposed_knowledge_type_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_table(
        "skill_blocks",
        *(
            sa.Column(
                column, postgresql.UUID(as_uuid=True),
                sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), primary_key=True,
            )
            for column, table in (("employee_id", "employees"), ("skill_id", "skills"))
        ),
    )
    op.create_index("ix_skill_blocks_skill_id", "skill_blocks", ["skill_id"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.drop_table("skill_blocks")
    op.drop_column("skill_contributions", "proposed_knowledge_type_id")
    op.drop_column("skills", "knowledge_type_id")
    op.execute("""
        UPDATE sources SET status = 'error', progress = 0, progress_message = NULL, knowledge_type_id = NULL,
            error_message = 'Nobody approved this document: ' || coalesce(error_message, 'it was waiting for approval')
                || coalesce(' (type: ' || (SELECT name FROM knowledge_types t WHERE t.id = sources.knowledge_type_id) || ')', '')
        WHERE status IN ('awaiting_review', 'rejected')
    """)
    op.execute("UPDATE employees SET role = 'viewer' WHERE role = 'contributor'")
    _roles("viewer", "knowledge_manager", "admin")
