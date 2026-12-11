"""Create the investigation tables: attempts, steps, ledger, findings, rejections.

`docs/proposals/investigator-agent.md` §11. Every child row is deleted with its
attempt, and an attempt with its user.

Revision ID: 0002_create_investigations
Revises: 0001_create_users
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_create_investigations"
down_revision: str | None = "0001_create_users"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "investigation_rejections",
    "investigation_findings",
    "investigation_ledger",
    "investigation_steps",
    "investigation_attempts",
)


def _attempt_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["attempt_id"], ["investigation_attempts.id"], name=f"{table}_attempt_id_fkey", ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "investigation_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.Column("failure_detail", sa.Text(), nullable=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("turns", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("tool_calls", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("forced_submit", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("grammar_cold", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.BigInteger(), nullable=True),
        sa.Column("finished_at", sa.BigInteger(), nullable=True),
        sa.Column("forced_reason", sa.Text(), nullable=True),
        sa.Column("limitations", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="investigation_attempts_user_id_fkey", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')", name="ck_investigation_attempts_status"
        ),
    )
    op.create_index("ix_investigation_attempts_user_created", "investigation_attempts", ["user_id", "created_at"])
    op.create_index("ix_investigation_attempts_created", "investigation_attempts", ["created_at"])
    op.create_index(
        "ix_investigation_attempts_trace", "investigation_attempts", ["project_id", "trace_id", "created_at"]
    )

    op.create_table(
        "investigation_steps",
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("step_no", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=True),
        sa.Column("args_json", postgresql.JSONB(), nullable=True),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("result_chars", sa.Integer(), nullable=True),
        sa.Column("is_error", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("attempt_id", "step_no"),
        _attempt_fk("investigation_steps"),
    )

    op.create_table(
        "investigation_ledger",
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("step_no", sa.Integer(), nullable=False),
        sa.Column("call_id", sa.Text(), nullable=False),
        sa.Column("span_id", sa.Text(), nullable=True),
        sa.Column("chunk_id", sa.Uuid(), nullable=True),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("offset_start", sa.Integer(), nullable=False),
        sa.Column("offset_end", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=True),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("event_index", sa.Integer(), nullable=True),
        _attempt_fk("investigation_ledger"),
    )
    op.create_index("ix_investigation_ledger_attempt", "investigation_ledger", ["attempt_id"])

    op.create_table(
        "investigation_findings",
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("claim_type", sa.Text(), nullable=False),
        sa.Column("priority", sa.Text(), nullable=False),
        sa.Column("suspicious_span_id", sa.Text(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("reference_evidence", postgresql.JSONB(), nullable=False),
        sa.Column("relations", postgresql.JSONB(), nullable=False),
        sa.Column("limitations", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("attempt_id", "idx"),
        _attempt_fk("investigation_findings"),
    )

    op.create_table(
        "investigation_rejections",
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_idx", sa.Integer(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("attempt_id", "candidate_idx", "code"),
        _attempt_fk("investigation_rejections"),
    )


def downgrade() -> None:
    for table in TABLES:  # children first
        op.drop_table(table)
