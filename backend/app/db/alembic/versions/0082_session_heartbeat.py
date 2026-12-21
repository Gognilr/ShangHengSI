"""sessions 表新增 last_heartbeat_at 列及索引（用于 2 分钟窗口在线状态判定）。"""
import sqlalchemy as sa
from alembic import op

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sessions", sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_sessions_user_id_last_heartbeat_at",
        "sessions",
        ["user_id", sa.text("last_heartbeat_at DESC")],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_sessions_user_id_last_heartbeat_at", table_name="sessions")
    op.drop_column("sessions", "last_heartbeat_at")
