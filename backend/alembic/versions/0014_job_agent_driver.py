"""job agent driver

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-04 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.alter_column(
            "claude_session_id",
            new_column_name="agent_session_id",
            existing_type=sa.String(length=128),
            type_=sa.String(length=1024),
            existing_nullable=True,
        )
        batch_op.add_column(
            sa.Column("driver", sa.String(length=16), server_default="claude", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_column("driver")
        batch_op.alter_column(
            "agent_session_id",
            new_column_name="claude_session_id",
            existing_type=sa.String(length=1024),
            type_=sa.String(length=128),
            existing_nullable=True,
        )
