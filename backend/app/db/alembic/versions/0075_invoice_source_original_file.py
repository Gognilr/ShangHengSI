"""为本地发票收录记录增加加密原件存储键与扩展名，支持本人及审计在线预览。"""
import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("invoice_sources", sa.Column("storage_key", sa.String(64), nullable=True))
    op.add_column("invoice_sources", sa.Column("file_ext", sa.String(16), nullable=True))


def downgrade():
    op.drop_column("invoice_sources", "file_ext")
    op.drop_column("invoice_sources", "storage_key")
