"""支持多台 OA 服务器、同公司新旧多流程与旧流程历史截止日。"""
import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("invoice_oa_connections", sa.Column("name", sa.String(length=128), nullable=True))
    op.add_column("invoice_oa_templates", sa.Column("flow_name", sa.String(length=128), nullable=True))
    op.add_column("invoice_sync_state", sa.Column("history_end", sa.Date(), nullable=True))
    op.create_check_constraint(
        "history_range_valid",
        "invoice_sync_state",
        "history_end IS NULL OR history_start IS NULL OR history_end >= history_start",
    )


def downgrade():
    op.drop_constraint("history_range_valid", "invoice_sync_state", type_="check")
    op.drop_column("invoice_sync_state", "history_end")
    op.drop_column("invoice_oa_templates", "flow_name")
    op.drop_column("invoice_oa_connections", "name")
