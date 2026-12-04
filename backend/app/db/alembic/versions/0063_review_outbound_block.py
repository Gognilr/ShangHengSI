"""V373-A-01：保留任务最近一次审核出口拦截。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("outbound_block", JSONB(), nullable=True))
    op.add_column("review_runs", sa.Column("outbound_fingerprint", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("review_runs", "outbound_fingerprint")
    op.drop_column("tasks", "outbound_block")
