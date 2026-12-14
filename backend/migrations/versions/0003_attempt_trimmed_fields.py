"""Add investigation_attempts.trimmed_fields: the prose paths `schema.trim_prose` shortened.

Revision ID: 0003_attempt_trimmed_fields
Revises: 0002_create_investigations
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_attempt_trimmed_fields"
down_revision: str | None = "0002_create_investigations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "investigation_attempts",
        sa.Column(
            "trimmed_fields",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("investigation_attempts", "trimmed_fields")
