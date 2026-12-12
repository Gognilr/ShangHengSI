"""本人票面摘要和目录回执，旧来源不猜测归属。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("invoice_sources", sa.Column("folder_receipts", JSONB(), nullable=True))
    op.add_column("invoice_sources", sa.Column("local_facts_enc", sa.LargeBinary(), nullable=True))
    op.create_index("ix_invoice_sources_folder_receipts", "invoice_sources", ["folder_receipts"],
                    postgresql_using="gin")


def downgrade():
    op.drop_index("ix_invoice_sources_folder_receipts", table_name="invoice_sources")
    op.drop_column("invoice_sources", "local_facts_enc")
    op.drop_column("invoice_sources", "folder_receipts")
