"""ORM entities per data-model.md. Timestamps: UTC ISO strings. Money: micro-USD ints."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# states: unverified | active | cooling | unhealthy | disabled
#         | quota_exhausted | token_expired | unsupported

FK_ACC = "accounts.id"


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso_now() -> str:
    return utcnow().isoformat()


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="api_key")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="unverified")
    secret_refs: Mapped[str] = mapped_column(String, nullable=False, default="{}")
    base_url_override: Mapped[str | None] = mapped_column(String(512), nullable=True)
    tos_ack: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disabled_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    updated_at: Mapped[str] = mapped_column(
        String(40), nullable=False, default=iso_now, onupdate=iso_now
    )


class PoolEntry(Base):
    __tablename__ = "pools"
    __table_args__ = (UniqueConstraint("group_name", "position", name="uq_pool_group_position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey(FK_ACC, ondelete="CASCADE"), nullable=False
    )
    preferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="strict")


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_ts", "ts"), Index("ix_usage_request", "request_id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey(FK_ACC, ondelete="CASCADE"), nullable=False
    )
    pool: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_model: Mapped[str] = mapped_column(String(128), nullable=False)
    served_model: Mapped[str] = mapped_column(String(128), nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_micros: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    failover_chain: Mapped[str] = mapped_column(String, nullable=False, default="[]")
    client_label: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")


class AccountQuota(Base):
    __tablename__ = "account_quotas"
    __table_args__ = (UniqueConstraint("account_id", "kind", name="uq_quota_account_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey(FK_ACC, ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    limit_value: Mapped[int] = mapped_column(Integer, nullable=False)
    on_breach: Mapped[str] = mapped_column(String(16), nullable=False, default="demote")


class Cooldown(Base):
    __tablename__ = "cooldowns"

    account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey(FK_ACC, ondelete="CASCADE"), primary_key=True
    )
    duration_s: Mapped[int] = mapped_column(Integer, nullable=False)
    started_mono: Mapped[float] = mapped_column(nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    header_source: Mapped[str] = mapped_column(String(128), nullable=False, default="default")


class CatalogEntry(Base):
    __tablename__ = "catalog"

    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    model_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    price_in_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_out_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_read_price_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_write_price_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_output: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[str] = mapped_column(String, nullable=False, default="[]")  # JSON list
    description: Mapped[str] = mapped_column(String, nullable=False, default="")
    first_seen: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    last_seen: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="known")


class CatalogSync(Base):
    __tablename__ = "catalog_sync"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    ran_at: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str] = mapped_column(String(512), nullable=False, default="")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    detail: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class Memory(Base):
    """One durable fact. ADD-only: duplicates refresh last_used_at instead of rewriting (mem0 v3)."""

    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="agent")  # agent | project | global
    subject: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    content: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="tool")  # tool | auto | manual
    keywords: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    last_used_at: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON float array when embeddings are on


class MemoryLink(Base):
    """Entity boost for retrieval: a capitalized name or identifier mentioned by a memory."""

    __tablename__ = "memory_links"
    __table_args__ = (UniqueConstraint("memory_id", "entity", name="uq_memory_entity"),)

    memory_id: Mapped[int] = mapped_column(Integer, ForeignKey("memories.id", ondelete="CASCADE"), primary_key=True)
    entity: Mapped[str] = mapped_column(String(128), primary_key=True)


class AuditEntry(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[str] = mapped_column(String(40), nullable=False, default=iso_now)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str] = mapped_column(String(512), nullable=False, default="")


class ModelGroup(Base):
    """One logical model served by several accounts, each under its own provider name (FR-3)."""

    __tablename__ = "model_groups"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)


class ModelGroupEntry(Base):
    __tablename__ = "model_group_entries"
    __table_args__ = (UniqueConstraint("group_name", "position", name="uq_group_position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_name: Mapped[str] = mapped_column(
        String(128), ForeignKey("model_groups.name", ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey(FK_ACC, ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)  # what this account calls it


class ModelGroupAlias(Base):
    __tablename__ = "model_group_aliases"

    alias: Mapped[str] = mapped_column(String(128), primary_key=True)
    group_name: Mapped[str] = mapped_column(
        String(128), ForeignKey("model_groups.name", ondelete="CASCADE"), nullable=False
    )

