"""Skills that people can choose as the style of answers in the chat, and what the
chat preselects for each department.

Revision ID: 041_chat_answer_styles
Revises: 040_chat
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "041_chat_answer_styles"
down_revision = "040_chat"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.add_column("skills", sa.Column(
        "answer_style", sa.Boolean, nullable=False, server_default="false",
        comment="Offered in the chat, where its text then goes with every question"))
    op.add_column("departments", sa.Column(
        "chat_style_id", UUID, sa.ForeignKey("skills.id", ondelete="SET NULL", name="fk_departments_chat_style"),
        comment="Preselected in the chat for the people of the department"))
    op.add_column("departments", sa.Column(
        "chat_model_id", sa.String(300), comment="The same for the AI model. Empty for the general default"))
    op.add_column("chat_messages", sa.Column(
        "style_id", UUID, sa.ForeignKey("skills.id", ondelete="SET NULL", name="fk_chat_messages_style")))
    op.add_column("chat_messages", sa.Column("style_name", sa.String(200)))
    op.create_index("ix_chat_messages_style", "chat_messages", ["style_id"],
                    postgresql_where=sa.text("style_id IS NOT NULL"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.drop_index("ix_chat_messages_style", "chat_messages")
    op.drop_column("chat_messages", "style_name")
    op.drop_column("chat_messages", "style_id")
    op.drop_column("departments", "chat_model_id")
    op.drop_column("departments", "chat_style_id")
    op.drop_column("skills", "answer_style")
