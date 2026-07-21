"""Research verification schema (M7).

Revision ID: 0005_research
Revises: 0004_scheduler
Create Date: 2026-07-22
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_research"
down_revision: Union[str, None] = "0004_scheduler"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "selection_cases",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("stance", sa.String(32), nullable=False, server_default="关注"),
        sa.Column("thesis", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "evidence_card_ids",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "factor_ids", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"
        ),
        sa.Column("backtest_id", sa.String(64), nullable=True),
        sa.Column("risks", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("data_asof", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="strategy_manager"),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column("review_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
    op.create_index("ix_selection_cases_symbol", "selection_cases", ["symbol"])
    op.create_index("ix_selection_cases_backtest_id", "selection_cases", ["backtest_id"])
    op.create_index("ix_selection_cases_session_id", "selection_cases", ["session_id"])
    op.create_index(
        "ix_selection_cases_created_at", "selection_cases", [sa.text("created_at DESC")]
    )

    op.create_table(
        "factors",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("category", sa.String(64), nullable=False, server_default="momentum"),
        sa.Column("formula", sa.Text(), nullable=True),
        sa.Column("universe", sa.String(128), nullable=False, server_default="CSI300"),
        sa.Column("frequency", sa.String(32), nullable=False, server_default="daily"),
        sa.Column("status", sa.String(32), nullable=False, server_default="unevaluated"),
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "factor_evaluations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "factor_id",
            sa.String(64),
            sa.ForeignKey("factors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("start_date", sa.String(16), nullable=False),
        sa.Column("end_date", sa.String(16), nullable=False),
        sa.Column("ic", sa.Float(), nullable=False, server_default="0"),
        sa.Column("icir", sa.Float(), nullable=False, server_default="0"),
        sa.Column("ic_win_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "layer_annual",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("long_short_sharpe", sa.Float(), nullable=False, server_default="0"),
        sa.Column("turnover", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "ic_series",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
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
    op.create_index("ix_factor_evaluations_factor_id", "factor_evaluations", ["factor_id"])
    op.create_index(
        "ix_factor_evaluations_created_at", "factor_evaluations", [sa.text("created_at DESC")]
    )

    op.create_table(
        "backtests",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("start_date", sa.String(16), nullable=False),
        sa.Column("end_date", sa.String(16), nullable=False),
        sa.Column("universe", sa.String(128), nullable=False, server_default=""),
        sa.Column(
            "factor_ids", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"
        ),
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
    op.create_index("ix_backtests_created_at", "backtests", [sa.text("created_at DESC")])

    op.create_table(
        "backtest_results",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "backtest_id",
            sa.String(64),
            sa.ForeignKey("backtests.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("annual_return", sa.Float(), nullable=False, server_default="0"),
        sa.Column("sharpe", sa.Float(), nullable=False, server_default="0"),
        sa.Column("max_drawdown", sa.Float(), nullable=False, server_default="0"),
        sa.Column("win_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("profit_loss_ratio", sa.Float(), nullable=False, server_default="0"),
        sa.Column("turnover", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "monthly_returns",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "backtest_equity",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "backtest_id",
            sa.String(64),
            sa.ForeignKey("backtests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.String(16), nullable=False),
        sa.Column("equity", sa.Float(), nullable=False),
        sa.Column("drawdown", sa.Float(), nullable=False, server_default="0"),
    )
    op.create_index("ix_backtest_equity_backtest_id", "backtest_equity", ["backtest_id"])

    op.create_table(
        "backtest_trades",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "backtest_id",
            sa.String(64),
            sa.ForeignKey("backtests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(16), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False, server_default="0"),
        sa.Column("price", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index("ix_backtest_trades_backtest_id", "backtest_trades", ["backtest_id"])


def downgrade() -> None:
    op.drop_index("ix_backtest_trades_backtest_id", table_name="backtest_trades")
    op.drop_table("backtest_trades")
    op.drop_index("ix_backtest_equity_backtest_id", table_name="backtest_equity")
    op.drop_table("backtest_equity")
    op.drop_table("backtest_results")
    op.drop_index("ix_backtests_created_at", table_name="backtests")
    op.drop_table("backtests")
    op.drop_index("ix_factor_evaluations_created_at", table_name="factor_evaluations")
    op.drop_index("ix_factor_evaluations_factor_id", table_name="factor_evaluations")
    op.drop_table("factor_evaluations")
    op.drop_table("factors")
    op.drop_index("ix_selection_cases_created_at", table_name="selection_cases")
    op.drop_index("ix_selection_cases_session_id", table_name="selection_cases")
    op.drop_index("ix_selection_cases_backtest_id", table_name="selection_cases")
    op.drop_index("ix_selection_cases_symbol", table_name="selection_cases")
    op.drop_table("selection_cases")
