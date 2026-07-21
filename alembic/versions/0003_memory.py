"""Memory / knowledge schema (M4).

Revision ID: 0003_memory
Revises: 0002_sessions
Create Date: 2026-07-21
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_memory"
down_revision: Union[str, None] = "0002_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "working_watchlist",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.UniqueConstraint("symbol"),
    )
    op.create_index("ix_working_watchlist_symbol", "working_watchlist", ["symbol"])

    op.create_table(
        "working_positions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False, server_default="0"),
        sa.Column("cost", sa.Float(), nullable=False, server_default="0"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index("ix_working_positions_symbol", "working_positions", ["symbol"])

    op.create_table(
        "working_entities",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("label", sa.String(64), nullable=False, server_default="Concept"),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.UniqueConstraint("name", "label", name="uq_working_entity_name_label"),
    )
    op.create_index("ix_working_entities_session_id", "working_entities", ["session_id"])

    op.create_table(
        "episodic_memories",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("symbols", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("viewpoints", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("todos", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("milvus_id", sa.String(64), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index("ix_episodic_memories_session_id", "episodic_memories", ["session_id"])
    op.create_index("ix_episodic_created_at", "episodic_memories", [sa.text("created_at DESC")])

    op.create_table(
        "analysis_cards",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("view", sa.String(64), nullable=False, server_default="关注"),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="strategy_manager"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("milvus_id", sa.String(64), nullable=True),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index("ix_analysis_cards_symbol", "analysis_cards", ["symbol"])
    op.create_index("ix_analysis_cards_session_id", "analysis_cards", ["session_id"])
    op.create_index("ix_analysis_cards_created_at", "analysis_cards", [sa.text("created_at DESC")])

    op.create_table(
        "knowledge_items",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("source", sa.String(512), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(512), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("data_asof", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column("symbols", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("search_tsv", postgresql.TSVECTOR(), nullable=True),
        sa.UniqueConstraint("content_hash"),
    )
    op.create_index("ix_knowledge_items_content_hash", "knowledge_items", ["content_hash"])
    op.create_index("ix_knowledge_items_source_type", "knowledge_items", ["source_type"])
    op.create_index("ix_knowledge_items_ingested_at", "knowledge_items", [sa.text("ingested_at DESC")])
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_items_search_tsv "
        "ON knowledge_items USING GIN (search_tsv)"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION alphaflow_knowledge_tsv_update() RETURNS trigger AS $$
        BEGIN
          NEW.search_tsv :=
            to_tsvector('simple', coalesce(NEW.title, '') || ' ' || coalesce(NEW.body, ''));
          RETURN NEW;
        END
        $$ LANGUAGE plpgsql
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_knowledge_items_tsv ON knowledge_items")
    op.execute(
        """
        CREATE TRIGGER trg_knowledge_items_tsv
        BEFORE INSERT OR UPDATE OF title, body ON knowledge_items
        FOR EACH ROW EXECUTE PROCEDURE alphaflow_knowledge_tsv_update()
        """
    )

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "item_id",
            sa.String(64),
            sa.ForeignKey("knowledge_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("milvus_id", sa.String(64), nullable=True),
    )
    op.create_index("ix_knowledge_chunks_item_id", "knowledge_chunks", ["item_id"])

    op.create_table(
        "ingest_jobs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index("ix_ingest_jobs_source_type", "ingest_jobs", ["source_type"])
    op.create_index("ix_ingest_jobs_status", "ingest_jobs", ["status"])

    op.create_table(
        "role_growth",
        sa.Column("role_id", sa.String(64), primary_key=True),
        sa.Column("cards_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cards_hit", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("report", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("role_growth")
    op.drop_index("ix_ingest_jobs_status", table_name="ingest_jobs")
    op.drop_index("ix_ingest_jobs_source_type", table_name="ingest_jobs")
    op.drop_table("ingest_jobs")
    op.drop_index("ix_knowledge_chunks_item_id", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
    op.execute("DROP TRIGGER IF EXISTS trg_knowledge_items_tsv ON knowledge_items")
    op.execute("DROP FUNCTION IF EXISTS alphaflow_knowledge_tsv_update()")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_items_search_tsv")
    op.drop_index("ix_knowledge_items_ingested_at", table_name="knowledge_items")
    op.drop_index("ix_knowledge_items_source_type", table_name="knowledge_items")
    op.drop_index("ix_knowledge_items_content_hash", table_name="knowledge_items")
    op.drop_table("knowledge_items")
    op.drop_index("ix_analysis_cards_created_at", table_name="analysis_cards")
    op.drop_index("ix_analysis_cards_session_id", table_name="analysis_cards")
    op.drop_index("ix_analysis_cards_symbol", table_name="analysis_cards")
    op.drop_table("analysis_cards")
    op.drop_index("ix_episodic_created_at", table_name="episodic_memories")
    op.drop_index("ix_episodic_memories_session_id", table_name="episodic_memories")
    op.drop_table("episodic_memories")
    op.drop_index("ix_working_entities_session_id", table_name="working_entities")
    op.drop_table("working_entities")
    op.drop_index("ix_working_positions_symbol", table_name="working_positions")
    op.drop_table("working_positions")
    op.drop_index("ix_working_watchlist_symbol", table_name="working_watchlist")
    op.drop_table("working_watchlist")
