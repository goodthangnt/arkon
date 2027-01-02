"""Passages of wiki pages and documents for search.

Only new tables and one computed column on each owner. The former embedding tables stay,
because the compiler uses them and search can be switched back.

Revision ID: 039_search_passages
Revises: 038_contributor_skill_rights
"""

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "039_search_passages"
down_revision = "038_contributor_skill_rights"
branch_labels = None
depends_on = None

HASHES = {
    "wiki_pages": "md5(title || chr(10) || summary || chr(10) || content_md)",
    "sources": "md5(coalesce(title, '') || chr(10) || coalesce(full_text, ''))",
}


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    for table, expression in HASHES.items():
        op.add_column(table, sa.Column(
            "search_hash", sa.String(32), sa.Computed(expression, persisted=True),
            comment="Passages for search count only while they carry the same value",
        ))
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "search_passages",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("page_id", uuid, sa.ForeignKey("wiki_pages.id", ondelete="CASCADE")),
        sa.Column("source_id", uuid, sa.ForeignKey("sources.id", ondelete="CASCADE")),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("label", sa.Text, nullable=False, comment="Headings above the passage"),
        sa.Column("start_char", sa.Integer, nullable=False),
        sa.Column("end_char", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False, comment="As stored, so links must be masked for a reader"),
        sa.Column("words", postgresql.ARRAY(sa.Text), nullable=False, comment="See search_words.py"),
        sa.Column("text_hash", sa.String(32), nullable=False, comment="Title, label and text"),
        sa.Column("owner_hash", sa.String(32), nullable=False,
                  comment="search_hash of the page or document when this was written"),
        sa.CheckConstraint("num_nonnulls(page_id, source_id) = 1", name="ck_search_passages_one_owner"),
    )
    op.create_index("ix_search_passages_page_id", "search_passages", ["page_id"])
    op.create_index("ix_search_passages_source_id", "search_passages", ["source_id"])
    op.create_index("ix_search_passages_words", "search_passages", ["words"], postgresql_using="gin")
    op.create_table(
        "passage_vectors",
        sa.Column("passage_id", uuid, sa.ForeignKey("search_passages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("model_spec_id", sa.String(128), primary_key=True),
        sa.Column("embedding", HALFVEC(), nullable=False),
    )
    # A search reads every vector. Inside the row they take half the time
    op.execute("ALTER TABLE passage_vectors ALTER COLUMN embedding SET STORAGE MAIN")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.drop_table("passage_vectors")
    op.drop_table("search_passages")
    for table in HASHES:
        op.drop_column(table, "search_hash")
    op.execute("DELETE FROM app_config WHERE key = 'search_engine'")
