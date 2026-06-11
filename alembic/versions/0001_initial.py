"""initial tables

Revision ID: 0001
Revises:
Create Date: 2026-06-11

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("max_user_id", sa.BigInteger(), nullable=False),
        sa.Column("first_name", sa.String(length=255), nullable=True),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_users_max_user_id", "users", ["max_user_id"], unique=True
    )

    op.create_table(
        "max_channel_connections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("max_user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("is_channel", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_max_channel_connections_max_user_id",
        "max_channel_connections",
        ["max_user_id"],
    )
    op.create_index(
        "ix_max_channel_connections_chat_id",
        "max_channel_connections",
        ["chat_id"],
        unique=True,
    )

    op.create_table(
        "sync_projects",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "max_connection_id",
            sa.Integer(),
            sa.ForeignKey("max_channel_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_channel", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )

    op.create_table(
        "post_mappings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "sync_project_id",
            sa.Integer(),
            sa.ForeignKey("sync_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=False),
        sa.Column("max_message_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_post_mappings_sync_project_id",
        "post_mappings",
        ["sync_project_id"],
    )


def downgrade() -> None:
    op.drop_table("post_mappings")
    op.drop_table("sync_projects")
    op.drop_table("max_channel_connections")
    op.drop_table("users")
