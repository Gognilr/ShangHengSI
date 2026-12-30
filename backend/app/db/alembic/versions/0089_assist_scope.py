"""远程协助二期，旧记录不推断授权，也不回填截止时间。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("assist_presences", sa.Column("capabilities", JSONB(none_as_null=True)))
    for name in ("requested_scope", "granted_scope"):
        op.add_column("assist_sessions", sa.Column(name, JSONB(none_as_null=True)))
    op.add_column("assist_sessions", sa.Column("last_activity_at", sa.DateTime(timezone=True)))


def downgrade():
    for name in ("last_activity_at", "granted_scope", "requested_scope"):
        op.drop_column("assist_sessions", name)
    op.drop_column("assist_presences", "capabilities")
