"""V39-A-01：新增桌面持久设备会话表与一次性绑定/恢复票据表。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import INET

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("device_name", sa.String(length=120), nullable=False),
        sa.Column("client_version", sa.String(length=40), nullable=True),
        sa.Column("ip", INET(), nullable=True),
        sa.Column("user_agent", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_device_sessions_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_device_sessions"),
        sa.UniqueConstraint("token_hash", name="uq_device_sessions_token_hash"),
    )
    op.create_index("ix_device_sessions_user_id", "device_sessions", ["user_id"], unique=False)

    op.add_column("sessions", sa.Column("device_session_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_sessions_device_session_id_device_sessions",
        "sessions",
        "device_sessions",
        ["device_session_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_sessions_device_session_id", "sessions", ["device_session_id"], unique=False)

    op.create_table(
        "device_tickets",
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=10), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("device_session_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("purpose IN ('bind', 'resume')", name="ck_device_tickets_purpose_valid"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_device_tickets_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], name="fk_device_tickets_session_id_sessions", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["device_session_id"],
            ["device_sessions.id"],
            name="fk_device_tickets_device_session_id_device_sessions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("token_hash", name="pk_device_tickets"),
    )
    op.create_index("ix_device_tickets_user_id", "device_tickets", ["user_id"], unique=False)
    op.create_index("ix_device_tickets_session_id", "device_tickets", ["session_id"], unique=False)
    op.create_index("ix_device_tickets_device_session_id", "device_tickets", ["device_session_id"], unique=False)


def downgrade():
    op.drop_index("ix_device_tickets_device_session_id", table_name="device_tickets")
    op.drop_index("ix_device_tickets_session_id", table_name="device_tickets")
    op.drop_index("ix_device_tickets_user_id", table_name="device_tickets")
    op.drop_table("device_tickets")

    op.drop_index("ix_sessions_device_session_id", table_name="sessions")
    op.drop_constraint("fk_sessions_device_session_id_device_sessions", "sessions", type_="foreignkey")
    op.drop_column("sessions", "device_session_id")

    op.drop_index("ix_device_sessions_user_id", table_name="device_sessions")
    op.drop_table("device_sessions")
