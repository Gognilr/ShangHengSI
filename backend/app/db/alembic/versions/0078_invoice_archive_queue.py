"""预归档增量扫描与持久待办。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "invoice_archive_items",
        sa.Column("template_id", sa.Uuid(), sa.ForeignKey("invoice_oa_templates.id"), primary_key=True),
        sa.Column("affair_id", sa.Text(), primary_key=True),
        sa.Column("flow_id", sa.Text()),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("priority", sa.Integer(), nullable=False),
    )
    op.create_index("ix_invoice_archive_due", "invoice_archive_items", ["template_id", "due_at"])
    op.add_column("invoice_sync_state", sa.Column("archive_scan", JSONB()))
    for name in ("last_backfill_at", "next_drain_at"):
        op.add_column("invoice_sync_state", sa.Column(name, sa.DateTime(timezone=True)))
    # 0077 的轮转页按 10 条计，不能拿来继续 100 条分页。
    op.execute("UPDATE invoice_sync_state SET archive_page = NULL WHERE archive_page IS NOT NULL")


def downgrade():
    for name in ("archive_scan", "last_backfill_at", "next_drain_at"):
        op.drop_column("invoice_sync_state", name)
    op.drop_table("invoice_archive_items")
