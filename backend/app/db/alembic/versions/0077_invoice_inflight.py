"""按模板记录预归档轮询位置和已识别的在途流程。"""
import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("invoice_oa_orders", sa.Column("attachment_pending", sa.Boolean(), nullable=False,
                                               server_default=sa.false()))
    op.add_column("invoice_oa_orders", sa.Column("affair_id", sa.Text()))
    op.add_column("invoice_oa_orders", sa.Column("flow_state", sa.SmallInteger()))
    op.create_index("ix_invoice_oa_orders_affair", "invoice_oa_orders", ["template_id", "affair_id"])
    for name in ("last_archive_at", "last_tracking_at"):
        op.add_column("invoice_sync_state", sa.Column(name, sa.DateTime(timezone=True)))
    op.add_column("invoice_sync_state", sa.Column("archive_page", sa.Integer()))
    op.add_column("invoice_sync_state", sa.Column("tracking_cursor", sa.Text()))


def downgrade():
    op.drop_column("invoice_oa_orders", "attachment_pending")
    for name in ("tracking_cursor", "archive_page", "last_tracking_at", "last_archive_at"):
        op.drop_column("invoice_sync_state", name)
    op.drop_index("ix_invoice_oa_orders_affair", table_name="invoice_oa_orders")
    op.drop_column("invoice_oa_orders", "flow_state")
    op.drop_column("invoice_oa_orders", "affair_id")
