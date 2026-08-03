"""SQLAlchemy models: sessions (M2) + memory/knowledge (M4)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from server.storage.db import Base


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="新会话")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    messages: Mapped[list[ChatMessage]] = relationship(
        "ChatMessage",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessage.seq",
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    event_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    session: Mapped[ChatSession] = relationship("ChatSession", back_populates="messages")


class WorkingWatchlist(Base):
    __tablename__ = "working_watchlist"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkingPosition(Base):
    __tablename__ = "working_positions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    cost: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkingEntity(Base):
    __tablename__ = "working_entities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="Concept")
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("name", "label", name="uq_working_entity_name_label"),)


class EpisodicMemory(Base):
    __tablename__ = "episodic_memories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    symbols: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    viewpoints: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    todos: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    milvus_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AnalysisCard(Base):
    __tablename__ = "analysis_cards"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    view: Mapped[str] = mapped_column(String(64), nullable=False, default="关注")
    evidence: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="strategy_manager")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    review_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    milvus_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class KnowledgeItem(Base):
    __tablename__ = "knowledge_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    source: Mapped[str] = mapped_column(String(512), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    data_asof: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    symbols: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    search_tsv: Mapped[Any | None] = mapped_column(TSVECTOR, nullable=True)

    chunks: Mapped[list[KnowledgeChunk]] = relationship(
        "KnowledgeChunk", back_populates="item", cascade="all, delete-orphan"
    )


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    milvus_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    item: Mapped[KnowledgeItem] = relationship("KnowledgeItem", back_populates="chunks")


class IngestJob(Base):
    __tablename__ = "ingest_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class RoleGrowth(Base):
    __tablename__ = "role_growth"

    role_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cards_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cards_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hit_rate: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    report: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ScheduledJob(Base):
    """App-level job registry (metadata). APScheduler SQLAlchemyJobStore holds triggers."""

    __tablename__ = "scheduled_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    cron: Mapped[str] = mapped_column(String(128), nullable=False)
    role_id: Mapped[str] = mapped_column(String(64), nullable=False, default="strategy_manager")
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    handler: Mapped[str] = mapped_column(String(128), nullable=False, default="custom")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    push_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="job_session")
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class JobRunLog(Base):
    __tablename__ = "job_run_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ProactiveMessage(Base):
    __tablename__ = "proactive_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    role_id: Mapped[str] = mapped_column(String(64), nullable=False, default="strategy_manager")
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    block_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class DataSourceStatus(Base):
    __tablename__ = "data_source_status"

    source: Mapped[str] = mapped_column(String(128), primary_key=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="quote")
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_data_asof: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    threshold_min: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="fresh")
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StockSnapshot(Base):
    """Full A-share board snapshot (ak.stock_zh_a_spot_em)."""

    __tablename__ = "stock_snapshots"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    latest: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    turnover: Mapped[float | None] = mapped_column(Float, nullable=True)
    turnover_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    pe: Mapped[float | None] = mapped_column(Float, nullable=True)
    pb: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    circ_market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    industry: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    snapshot_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(128), nullable=False, default="akshare.spot_em")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StockOrgMap(Base):
    """巨潮资讯 secCode → orgId 缓存，避免重复 topSearch。"""

    __tablename__ = "stock_org_map"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    market: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="cninfo.topSearch")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StockDaily(Base):
    """EOD board archive — one row per symbol per trade date (收盘快照归档)."""

    __tablename__ = "stock_daily"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    close: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    turnover: Mapped[float | None] = mapped_column(Float, nullable=True)
    turnover_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    pe: Mapped[float | None] = mapped_column(Float, nullable=True)
    pb: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    circ_market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    industry: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(128), nullable=False, default="akshare.spot_em.close")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StockDailyFillState(Base):
    """Per-(symbol, window) fill verdict — skip suspended/delisted/pre-list forever-ish."""

    __tablename__ = "stock_daily_fill_state"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    window: Mapped[str] = mapped_column(String(64), primary_key=True)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="no_data")
    reason: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recheck_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class SelectionCase(Base):
    __tablename__ = "selection_cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    stance: Mapped[str] = mapped_column(String(32), nullable=False, default="关注")
    thesis: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_card_ids: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    factor_ids: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    backtest_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    risks: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    data_asof: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="strategy_manager")
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    review_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Factor(Base):
    __tablename__ = "factors"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="momentum")
    formula: Mapped[str | None] = mapped_column(Text, nullable=True)
    universe: Mapped[str] = mapped_column(String(128), nullable=False, default="CSI300")
    frequency: Mapped[str] = mapped_column(String(32), nullable=False, default="daily")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unevaluated")
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="manual", index=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FactorMiningLog(Base):
    __tablename__ = "factor_mining_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    expression: Mapped[str] = mapped_column(Text, nullable=False)
    expression_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    family: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # accepted|rejected|duplicate|invalid
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    factor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    job_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FactorEvaluation(Base):
    __tablename__ = "factor_evaluations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    factor_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("factors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_date: Mapped[str] = mapped_column(String(16), nullable=False)
    end_date: Mapped[str] = mapped_column(String(16), nullable=False)
    # Nullable: failed runs store ic/icir=NULL with meta.status='failed'
    ic: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    icir: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    ic_win_rate: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    layer_annual: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    long_short_sharpe: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    turnover: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ic_series: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FactorWeight(Base):
    """Append-only factor weight snapshots (learned from evals + prediction review)."""

    __tablename__ = "factor_weights"

    factor_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("factors.id", ondelete="CASCADE"), primary_key=True
    )
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    base_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    outcome_multiplier: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    final_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    n_evals: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_cards: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hit_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class FactorCrossSectionValue(Base):
    """Precomputed factor values per trade_date × universe × symbol (PIT-safe replay cache)."""

    __tablename__ = "factor_cross_section_values"
    __table_args__ = (
        PrimaryKeyConstraint("factor_id", "trade_date", "universe", "symbol"),
        Index("ix_fcsv_trade_date_universe", "trade_date", "universe"),
        Index("ix_fcsv_factor_trade_date", "factor_id", "trade_date"),
    )

    factor_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("factors.id", ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    universe: Mapped[str] = mapped_column(String(32), nullable=False, default="csi300")
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FactorVectorCache(Base):
    """Cached factor value vectors for mining dedup (last N dates flattened)."""

    __tablename__ = "factor_vector_cache"

    factor_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("factors.id", ondelete="CASCADE"), primary_key=True
    )
    vector_date: Mapped[str] = mapped_column(String(16), nullable=False)
    vec_json: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Backtest(Base):
    __tablename__ = "backtests"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    start_date: Mapped[str] = mapped_column(String(16), nullable=False)
    end_date: Mapped[str] = mapped_column(String(16), nullable=False)
    universe: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    factor_ids: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BacktestResult(Base):
    __tablename__ = "backtest_results"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backtest_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("backtests.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    annual_return: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sharpe: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_drawdown: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    win_rate: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    profit_loss_ratio: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    turnover: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    monthly_returns: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class BacktestEquity(Base):
    __tablename__ = "backtest_equity"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backtest_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("backtests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[str] = mapped_column(String(16), nullable=False)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    drawdown: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class BacktestTrade(Base):
    __tablename__ = "backtest_trades"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backtest_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("backtests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    price: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


Index("ix_knowledge_items_ingested_at", KnowledgeItem.ingested_at.desc())
Index("ix_analysis_cards_created_at", AnalysisCard.created_at.desc())
Index("ix_episodic_created_at", EpisodicMemory.created_at.desc())
Index("ix_proactive_messages_created_at", ProactiveMessage.created_at.desc())
Index("ix_job_run_logs_created_at", JobRunLog.created_at.desc())
Index("ix_selection_cases_created_at", SelectionCase.created_at.desc())
Index("ix_factor_evaluations_created_at", FactorEvaluation.created_at.desc())
Index("ix_factor_weights_factor_computed", FactorWeight.factor_id, FactorWeight.computed_at.desc())
Index("ix_backtests_created_at", Backtest.created_at.desc())
Index("ix_stock_snapshots_snapshot_time", StockSnapshot.snapshot_time.desc())
Index("ix_stock_daily_trade_date", StockDaily.trade_date.desc())
Index("ix_stock_daily_change_pct", StockDaily.change_pct)
Index("ix_stock_daily_industry", StockDaily.industry)


class Board(Base):
    """Thematic / region / style board (板块)."""

    __tablename__ = "boards"
    __table_args__ = (UniqueConstraint("name", "type", name="uq_boards_name_type"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # concept|region|style
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class BoardMember(Base):
    __tablename__ = "board_members"

    board_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("boards.id", ondelete="CASCADE"), primary_key=True
    )
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True, index=True)


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    color: Mapped[str] = mapped_column(String(32), nullable=False, default="#5B8DEF")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StockTag(Base):
    __tablename__ = "stock_tags"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    tag_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="user")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AppSetting(Base):
    """Key-value app settings (e.g. research factor-eval window). Hot-read; no .env."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    group: Mapped[str] = mapped_column(String(64), nullable=False, default="general", index=True)
    label: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CapitalFlow(Base):
    """Daily capital-flow pool row: stock / industry / board / market / external."""

    __tablename__ = "capital_flows"
    __table_args__ = (
        UniqueConstraint("scope", "scope_key", "trade_date", name="uq_capital_flows_scope_key_date"),
        Index("ix_capital_flows_scope_trade_date", "scope", "trade_date"),
        Index("ix_capital_flows_scope_key_trade_date", "scope_key", "trade_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # stock|industry|board|market|external
    scope_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    net_inflow: Mapped[float] = mapped_column(Float, nullable=False)
    main_net_inflow: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_net_inflow: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_inflow: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_outflow: Mapped[float | None] = mapped_column(Float, nullable=True)
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    method: Mapped[str] = mapped_column(String(16), nullable=False)  # real_ths|real_em|estimate
    source: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BusinessSegment(Base):
    """Revenue breakdown by product/industry/region (free data sources)."""

    __tablename__ = "business_segments"
    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "report_period",
            "segment_type",
            "segment_name",
            "source",
            name="uq_business_segments_key",
        ),
        Index("ix_business_segments_symbol_period", "symbol", "report_period"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    report_period: Mapped[date] = mapped_column(Date, nullable=False)
    segment_type: Mapped[str] = mapped_column(String(16), nullable=False)
    segment_name: Mapped[str] = mapped_column(String(256), nullable=False)
    revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    revenue_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CompanySupplyChain(Base):
    """Supplier/customer facts with mandatory evidence_text (anti-hallucination)."""

    __tablename__ = "company_supply_chain"
    __table_args__ = (
        Index("ix_company_supply_chain_symbol_status", "symbol", "status"),
        Index("ix_company_supply_chain_counterparty", "counterparty"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)  # supply|consume
    counterparty: Mapped[str] = mapped_column(String(64), nullable=False)
    counterparty_symbol: Mapped[str | None] = mapped_column(String(16), nullable=True)
    relation_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    share_of_counterparty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    share_of_revenue: Mapped[str | None] = mapped_column(String(32), nullable=True)
    business_desc: Mapped[str | None] = mapped_column(Text, nullable=True)
    period: Mapped[str | None] = mapped_column(String(16), nullable=True)
    quality: Mapped[str] = mapped_column(String(16), nullable=False, default="research_est")
    evidence_text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.6)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StockMinuteBar(Base):
    """Intraday OHLC bars: period in {'5','30','60'}; volume in 手, amount in 元."""

    __tablename__ = "stock_minute_bars"
    __table_args__ = (
        UniqueConstraint("symbol", "period", "ts", name="uq_stock_minute_bars_sym_period_ts"),
        Index("ix_stock_minute_bars_sym_period_ts", "symbol", "period", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(4), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)  # 手
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)  # 元
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="")


class MinuteBarsBackfillProgress(Base):
    """Checkpoint rows for scripts/backfill_minute_bars.py (resume-safe)."""

    __tablename__ = "minute_bars_backfill_progress"

    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    period: Mapped[str] = mapped_column(String(4), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PredictionReplayRun(Base):
    """One walk-forward T+1 prediction replay (params + summary metrics)."""

    __tablename__ = "prediction_replay_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    start_date: Mapped[str] = mapped_column(String(16), nullable=False)
    end_date: Mapped[str] = mapped_column(String(16), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ab_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ab_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="done")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PredictionReplayDaily(Base):
    """Per-day metrics for a prediction replay run."""

    __tablename__ = "prediction_replay_daily"
    __table_args__ = (
        UniqueConstraint("run_id", "trade_date", name="uq_prediction_replay_daily_run_date"),
        Index("ix_prediction_replay_daily_run_date", "run_id", "trade_date"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("prediction_replay_runs.id", ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[str] = mapped_column(String(16), nullable=False)
    ic: Mapped[float | None] = mapped_column(Float, nullable=True)
    top20_ret: Mapped[float | None] = mapped_column(Float, nullable=True)
    bench_ret: Mapped[float | None] = mapped_column(Float, nullable=True)
    hit: Mapped[float | None] = mapped_column(Float, nullable=True)  # Top20 正向命中率
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class TradeAccount(Base):
    """Paper / live trading account (cash ledger)."""

    __tablename__ = "trade_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="paper")
    cash: Mapped[float] = mapped_column(Float, nullable=False, default=10000.0)
    initial_cash: Mapped[float] = mapped_column(Float, nullable=False, default=10000.0)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradePosition(Base):
    """Paper/live position scoped by account (separate from memory WorkingPosition)."""

    __tablename__ = "trade_positions"
    __table_args__ = (UniqueConstraint("account_id", "symbol", name="uq_trade_positions_account_symbol"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("trade_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    cost: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradeRecord(Base):
    """Filled paper/live trade."""

    __tablename__ = "trade_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("trade_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)  # buy|sell
    price: Mapped[float] = mapped_column(Float, nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tax: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    trade_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    card_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


Index("ix_trade_records_account_date", TradeRecord.account_id, TradeRecord.trade_date)


class TradePriceCorrection(Base):
    """Append-only audit trail for manual trade price corrections."""

    __tablename__ = "trade_price_corrections"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trade_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("trade_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_id: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    old_price: Mapped[float] = mapped_column(Float, nullable=False)
    new_price: Mapped[float] = mapped_column(Float, nullable=False)
    cash_diff: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StateCorrection(Base):
    """Append-only audit trail for paper state corrections (position cost / cash)."""

    __tablename__ = "state_corrections"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # position_cost | cash
    symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    old_value: Mapped[float] = mapped_column(Float, nullable=False)
    new_value: Mapped[float] = mapped_column(Float, nullable=False)
    diff: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TradeAccountDaily(Base):
    """EOD paper account equity snapshot."""

    __tablename__ = "trade_account_daily"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    cash: Mapped[float] = mapped_column(Float, nullable=False)
    market_value: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_assets: Mapped[float] = mapped_column(Float, nullable=False)
    daily_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cumulative_return: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    hs300_close: Mapped[float | None] = mapped_column(Float, nullable=True)
    hs300_return: Mapped[float | None] = mapped_column(Float, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class SignalReplayRun(Base):
    """Signal-layer candidate-pool mechanical replay run."""

    __tablename__ = "signal_replay_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class SignalReplayDaily(Base):
    """Per-day equity / trades for a signal replay run."""

    __tablename__ = "signal_replay_daily"
    __table_args__ = (
        PrimaryKeyConstraint("run_id", "trade_date", name="pk_signal_replay_daily"),
        Index("ix_signal_replay_daily_run_date", "run_id", "trade_date"),
    )

    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("signal_replay_runs.id", ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    cash: Mapped[float] = mapped_column(Float, nullable=False)
    positions: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    trades: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    skipped_buys: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    skipped_unaffordable: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    unfilled_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    raw_pool_n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pool: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)


class SignalReplayDecision(Base):
    """LLM decision audit for one replay trading day."""

    __tablename__ = "signal_replay_decisions"
    __table_args__ = (
        Index("ix_signal_replay_decisions_run_date", "run_id", "trade_date"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("signal_replay_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    input_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_raw: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentPrediction(Base):
    """Daily agent/composite predictions with PIT snapshot fields."""

    __tablename__ = "agent_predictions"
    __table_args__ = (
        UniqueConstraint(
            "predict_date",
            "symbol",
            "horizon",
            "source",
            name="uq_agent_predictions_pred_sym_hz_src",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    predict_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    direction: Mapped[str] = mapped_column(String(16), nullable=False, default="long")
    regime: Mapped[str | None] = mapped_column(String(8), nullable=True)
    horizon: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="composite")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_at_predict: Mapped[float | None] = mapped_column(Float, nullable=True)
    support_5d: Mapped[float | None] = mapped_column(Float, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_factors: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    ret_t1: Mapped[float | None] = mapped_column(Float, nullable=True)
    ret_t5: Mapped[float | None] = mapped_column(Float, nullable=True)
    hit_t1: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    hit_t5: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutoTradeLog(Base):
    """Daily auto-trade decision + execution audit trail."""

    __tablename__ = "auto_trade_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    decision: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    executed: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    blocked: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    holds: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PublishRun(Base):
    """Daily AI stock commentary pipeline run (WeChat publish)."""

    __tablename__ = "publish_runs"
    __table_args__ = (Index("ix_publish_runs_pub_date", "pub_date", unique=True),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    pub_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    publish_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    article_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    article_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    draft_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    publish_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    stages: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PaperResetArchive(Base):
    """Archived paper-trading generation snapshot before account reset."""

    __tablename__ = "paper_reset_archives"
    __table_args__ = (Index("ix_paper_reset_archives_account_generation", "account_id", "generation"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    initial_cash: Mapped[float] = mapped_column(Float, nullable=False)
    final_cash: Mapped[float] = mapped_column(Float, nullable=False)
    final_total_assets: Mapped[float | None] = mapped_column(Float, nullable=True)
    trades_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReplayAgentDecision(Base):
    """LLM agent selection audit for prediction replay (one row per trading day)."""

    __tablename__ = "replay_agent_decisions"
    __table_args__ = (Index("ix_replay_agent_decisions_run_date", "run_id", "trade_date"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("prediction_replay_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    trade_date: Mapped[str] = mapped_column(String(16), nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_response: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parsed: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    context_coverage: Mapped[float | None] = mapped_column(Float, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

