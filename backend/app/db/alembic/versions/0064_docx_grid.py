"""V373-D-01：保存 DOCX 逻辑网格与显式重解析的材料来源。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("task_files", sa.Column("docx_grid", JSONB(), nullable=True))
    op.add_column("tasks", sa.Column("reparse_origin", JSONB(), nullable=True))


def downgrade():
    op.drop_column("tasks", "reparse_origin")
    op.drop_column("task_files", "docx_grid")
