"""ci retry requested_by

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-05 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("ci_job_retries", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("requested_by", sa.String(length=16), server_default="triage", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("ci_job_retries", schema=None) as batch_op:
        batch_op.drop_column("requested_by")
