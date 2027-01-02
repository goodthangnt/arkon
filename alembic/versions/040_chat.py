"""Conversations of the chat, with attached files.

Revision ID: 040_chat
Revises: 039_search_passages
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "040_chat"
down_revision = "039_search_passages"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB
NOW = sa.text("now()")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.create_table(
        "chat_conversations",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("employee_id", UUID, sa.ForeignKey("employees.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False, server_default="", comment="The first question"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.create_index("ix_chat_conversations_employee", "chat_conversations", ["employee_id", "updated_at"])
    op.create_table(
        "chat_messages",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("conversation_id", UUID, sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("text", sa.Text, nullable=False, server_default=""),
        sa.Column("state", sa.String(12), nullable=False, server_default="done"),
        sa.Column("error", sa.Text),
        sa.Column("model_id", sa.String(300)),
        sa.Column("model_name", sa.String(300)),
        sa.Column("in_house", sa.Boolean),
        sa.Column("used", JSONB, nullable=False, server_default="[]",
                  comment="Everything that the tools returned, cited or not. Decides who may still see the answer"),
        sa.Column("sources", JSONB, nullable=False, server_default="[]"),
        sa.Column("steps", JSONB, nullable=False, server_default="[]"),
        sa.Column("notices", JSONB, nullable=False, server_default="[]"),
        sa.Column("rating", sa.SmallInteger),
        sa.Column("alive_at", sa.DateTime(timezone=True), comment="Sign of life of a running answer"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("conversation_id", "position", name="uq_chat_messages_position"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        sa.CheckConstraint("state IN ('running', 'done', 'stopped', 'failed')", name="ck_chat_messages_state"),
        sa.CheckConstraint("rating IN (-1, 1)", name="ck_chat_messages_rating"),
    )
    op.create_index("ix_chat_messages_running", "chat_messages", ["alive_at"],
                    postgresql_where=sa.text("state = 'running'"))
    op.create_table(
        "chat_files",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("conversation_id", UUID, sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", UUID, sa.ForeignKey("chat_messages.id", ondelete="CASCADE"),
                  comment="Empty until the question is sent"),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("stored_bytes", sa.Integer, nullable=False, server_default="0",
                  comment="With the pictures of scanned pages"),
        sa.Column("state", sa.String(10), nullable=False, server_default="reading"),
        sa.Column("error", sa.Text),
        sa.Column("pages", sa.Integer, nullable=False, server_default="0"),
        sa.Column("unread_pages", JSONB, nullable=False, server_default="[]",
                  comment="Images and scans, until a model that reads images read them"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.CheckConstraint("state IN ('reading', 'ready', 'failed')", name="ck_chat_files_state"),
    )
    op.create_index("ix_chat_files_conversation", "chat_files", ["conversation_id"])
    op.create_table(
        "chat_questions",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("employee_id", UUID, sa.ForeignKey("employees.id", ondelete="CASCADE"), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_chat_questions_employee", "chat_questions", ["employee_id", "asked_at"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.drop_table("chat_questions")
    op.drop_table("chat_files")
    op.drop_table("chat_messages")
    op.drop_table("chat_conversations")
