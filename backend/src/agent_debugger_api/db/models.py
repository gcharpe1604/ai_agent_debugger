"""PostgreSQL control-plane tables. Schema changes go through an Alembic migration."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, validates

from agent_debugger_api.db.base import Base


def normalize_email(email: str) -> str:
    """The stored and looked-up form of an email: stripped and lowercased."""
    return email.strip().lower()


class User(Base):
    """One account = one project. `project_id` scopes every durable span the user's key writes.

    Only hashes are stored: `password_hash` (argon2) and `key_hash` (SHA-256 of
    the API key). `key_prefix` is the key's first 12 characters, for display.
    """

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        UniqueConstraint("project_id", name="uq_users_project_id"),
        UniqueConstraint("key_hash", name="uq_users_key_hash"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    key_prefix: Mapped[str] = mapped_column(Text)
    key_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @validates("email")
    def _normalize_email(self, _key: str, value: str) -> str:
        return normalize_email(value)


# Investigations (`docs/proposals/investigator-agent.md` §11). Plain tables: rows are
# written once by `investigator/attempt_store_pg.py` and never loaded as objects.
# Timestamps are Unix nanoseconds, like the attempt record and the span timestamps.
#
# Not in §11, added because the attempt cannot be read back without them:
#   investigation_attempts.forced_reason, investigation_attempts.limitations,
#   investigation_ledger.key, investigation_ledger.event_index.


def _attempt_fk() -> Column:
    return Column(
        "attempt_id",
        Uuid,
        ForeignKey("investigation_attempts.id", ondelete="CASCADE"),
        nullable=False,
    )


investigation_attempts = Table(
    "investigation_attempts",
    Base.metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("project_id", Uuid, nullable=False),
    Column("trace_id", Text, nullable=False),
    Column("status", Text, nullable=False),  # queued | running | completed | failed
    Column("outcome", Text),  # findings | no_issue_found | insufficient_evidence
    Column("failure_code", Text),
    Column("failure_detail", Text),
    Column("provider", Text, nullable=False),
    Column("model_id", Text, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("turns", Integer, nullable=False, server_default=text("0")),
    Column("tool_calls", Integer, nullable=False, server_default=text("0")),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("cache_read_tokens", Integer),
    Column("cache_write_tokens", Integer),
    Column("latency_ms", Integer),
    Column("forced_submit", Boolean, nullable=False, server_default=text("false")),
    Column("grammar_cold", Boolean),  # NULL: not measured (schema warm-up is not built yet)
    Column("created_at", BigInteger, nullable=False),
    Column("started_at", BigInteger),
    Column("finished_at", BigInteger),
    Column("forced_reason", Text),
    Column("limitations", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("trimmed_fields", JSONB, nullable=False, server_default=text("'[]'::jsonb")),  # 0003
    CheckConstraint(
        "status IN ('queued', 'running', 'completed', 'failed')", name="ck_investigation_attempts_status"
    ),
    # Daily caps count by created_at: one user's attempts, and everyone's.
    Index("ix_investigation_attempts_user_created", "user_id", "created_at"),
    Index("ix_investigation_attempts_created", "created_at"),
    Index("ix_investigation_attempts_trace", "project_id", "trace_id", "created_at"),
)

investigation_steps = Table(
    "investigation_steps",
    Base.metadata,
    _attempt_fk(),
    Column("step_no", Integer, nullable=False),  # from 1, in the order the loop recorded them
    Column("kind", Text, nullable=False),  # model_turn | tool_call
    Column("tool", Text),
    Column("args_json", JSONB),
    Column("stop_reason", Text),
    Column("result_chars", Integer),
    Column("is_error", Boolean, nullable=False),
    Column("latency_ms", Integer, nullable=False),
    PrimaryKeyConstraint("attempt_id", "step_no"),
)

# One row per text a tool result showed the model. May hold user payload text:
# never returned by the API.
investigation_ledger = Table(
    "investigation_ledger",
    Base.metadata,
    _attempt_fk(),
    Column("step_no", Integer, nullable=False),  # the tool call's row in investigation_steps
    Column("call_id", Text, nullable=False),
    Column("span_id", Text),
    Column("chunk_id", Uuid),  # reference documents (Phase 2); always NULL today
    Column("field", Text, nullable=False),
    Column("offset_start", Integer, nullable=False),
    Column("offset_end", Integer, nullable=False),
    Column("text", Text, nullable=False),  # normalized (NFC, LF line ends): what sha256 covers
    Column("sha256", Text, nullable=False),
    Column("content_hash", Text),
    Column("key", Text),  # the attribute key, when the text is one attribute's value
    Column("event_index", Integer),  # the event, when the text is from an event
    Index("ix_investigation_ledger_attempt", "attempt_id"),
)

investigation_findings = Table(
    "investigation_findings",
    Base.metadata,
    _attempt_fk(),
    Column("idx", Integer, nullable=False),  # the candidate's position in the model's output
    Column("category", Text, nullable=False),
    Column("claim_type", Text, nullable=False),
    Column("priority", Text, nullable=False),
    Column("suspicious_span_id", Text),
    Column("explanation", Text, nullable=False),
    Column("evidence", JSONB, nullable=False),  # evidence refs, each with its span_name
    Column("reference_evidence", JSONB, nullable=False),  # Phase 2; always [] today
    Column("relations", JSONB, nullable=False),
    Column("limitations", JSONB, nullable=False),
    PrimaryKeyConstraint("attempt_id", "idx"),
)

# The grounding report: one row per rejection or adjustment code of a candidate.
investigation_rejections = Table(
    "investigation_rejections",
    Base.metadata,
    _attempt_fk(),
    Column("candidate_idx", Integer, nullable=False),
    Column("code", Text, nullable=False),
    PrimaryKeyConstraint("attempt_id", "candidate_idx", "code"),
)
