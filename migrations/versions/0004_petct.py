"""ПЭТ/КТ: исследования, очаги, связь очагов между датами

Revision ID: 0004_petct
Revises: 0003_change_threshold
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_petct"
down_revision: str | Sequence[str] | None = "0003_change_threshold"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("document") as b:
        b.add_column(sa.Column("kind", sa.String(10), nullable=False, server_default="labs"))
    op.create_table(
        "focus",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
    )
    op.create_table(
        "study",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "document_id",
            sa.Integer,
            sa.ForeignKey("document.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("taken_on", sa.Date),
        sa.Column("primary", sa.Boolean, nullable=False),
        sa.Column("purpose", sa.String(120)),
        sa.Column("glucose", sa.Float),
        sa.Column("liver_suv", sa.Float),
        sa.Column("pool_suv", sa.Float),
        sa.Column("conclusion", sa.Text),
        sa.Column("response", sa.String(200)),
    )
    op.create_table(
        "lesion",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "study_id", sa.Integer, sa.ForeignKey("study.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("focus_id", sa.Integer, sa.ForeignKey("focus.id")),
        sa.Column("region", sa.String(60)),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("raw_size", sa.String(60)),
        sa.Column("dims", sa.JSON, nullable=False),
        sa.Column("raw_suv", sa.String(30)),
        sa.Column("suv", sa.Float),
        sa.Column("unverified", sa.Boolean, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("lesion")
    op.drop_table("study")
    op.drop_table("focus")
    with op.batch_alter_table("document") as b:
        b.drop_column("kind")
