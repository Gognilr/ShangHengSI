"""保存本次审查的法规版本、核验结果与本地补查证据；不回填历史轮次。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("findings", sa.Column("law_verification", JSONB(none_as_null=True), nullable=True))


def downgrade():
    op.drop_column("findings", "law_verification")
