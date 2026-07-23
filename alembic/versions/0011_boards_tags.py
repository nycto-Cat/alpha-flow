"""Add boards / board_members / tags / stock_tags.

Revision ID: 0011_boards_tags
Revises: 0010_factor_mining
Create Date: 2026-07-23
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_boards_tags"
down_revision: Union[str, None] = "0010_factor_mining"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "boards",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),  # concept|region|style
        sa.Column("source", sa.String(64), nullable=False, server_default=""),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint("name", "type", name="uq_boards_name_type"),
    )
    op.create_index("ix_boards_type", "boards", ["type"])
    op.create_index("ix_boards_source", "boards", ["source"])

    op.create_table(
        "board_members",
        sa.Column("board_id", sa.String(64), sa.ForeignKey("boards.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
    )
    op.create_index("ix_board_members_symbol", "board_members", ["symbol"])

    op.create_table(
        "tags",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("color", sa.String(32), nullable=False, server_default="#5B8DEF"),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="user"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )

    op.create_table(
        "stock_tags",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("tag_id", sa.String(64), sa.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="user"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_stock_tags_tag_id", "stock_tags", ["tag_id"])


def downgrade() -> None:
    op.drop_index("ix_stock_tags_tag_id", table_name="stock_tags")
    op.drop_table("stock_tags")
    op.drop_table("tags")
    op.drop_index("ix_board_members_symbol", table_name="board_members")
    op.drop_table("board_members")
    op.drop_index("ix_boards_source", table_name="boards")
    op.drop_index("ix_boards_type", table_name="boards")
    op.drop_table("boards")
