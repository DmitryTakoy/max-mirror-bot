"""sync project settings: backfill limit + feature toggles + wizard step

Revision ID: 0004
Revises: 0003
Create Date: 2026-06-19

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "sync_projects", sa.Column("setup_step", sa.String(length=32), nullable=True)
    )
    op.add_column(
        "sync_projects",
        sa.Column(
            "backfill_limit", sa.Integer(), nullable=False, server_default="10"
        ),
    )
    op.add_column(
        "sync_projects",
        sa.Column(
            "mirror_posts",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "sync_projects",
        sa.Column(
            "comments_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "sync_projects",
        sa.Column(
            "polls_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    op.drop_column("sync_projects", "polls_enabled")
    op.drop_column("sync_projects", "comments_enabled")
    op.drop_column("sync_projects", "mirror_posts")
    op.drop_column("sync_projects", "backfill_limit")
    op.drop_column("sync_projects", "setup_step")
