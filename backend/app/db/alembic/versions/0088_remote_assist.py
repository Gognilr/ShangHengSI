"""局域网远程协助：短期在线设备登记与会话授权表（SI-02A）。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0088"
down_revision = "0087"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "assist_presences",
        sa.Column("device_session_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.String(length=64), nullable=False),
        sa.Column("client_version", sa.String(length=40), nullable=True),
        sa.Column("component_version", sa.String(length=40), nullable=True),
        sa.Column("component_ready", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("screen_locked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("busy", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirm_token_hash", sa.CHAR(length=64), nullable=True),
        sa.Column("confirm_payload", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("confirm_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["device_session_id"],
            ["device_sessions.id"],
            name="fk_assist_presences_device_session_id_device_sessions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_assist_presences_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("device_session_id", name="pk_assist_presences"),
    )
    op.create_index("ix_assist_presences_user_id", "assist_presences", ["user_id"])
    op.create_index("ix_assist_presences_expires_at", "assist_presences", ["expires_at"])

    op.create_table(
        "assist_sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("admin_user_id", sa.Uuid(), nullable=False),
        sa.Column("admin_device_session_id", sa.Uuid(), nullable=True),
        sa.Column("admin_device_name", sa.String(length=120), nullable=False),
        sa.Column("admin_instance_id", sa.String(length=64), nullable=False),
        sa.Column("admin_ip", postgresql.INET(), nullable=True),
        sa.Column("target_user_id", sa.Uuid(), nullable=False),
        sa.Column("target_device_session_id", sa.Uuid(), nullable=True),
        sa.Column("target_device_name", sa.String(length=120), nullable=False),
        sa.Column("target_instance_id", sa.String(length=64), nullable=False),
        sa.Column("target_ip", postgresql.INET(), nullable=True),
        sa.Column("requested_mode", sa.String(length=16), nullable=False),
        sa.Column("granted_mode", sa.String(length=16), nullable=True),
        sa.Column("reason_category", sa.String(length=32), nullable=False),
        sa.Column("reason_note", sa.String(length=120), nullable=True),
        sa.Column("screen_id", sa.String(length=64), nullable=True),
        sa.Column("screen_label", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.Column("ended_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invite_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connect_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("admin_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("target_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "requested_mode IN ('view_only', 'control')",
            name="ck_assist_sessions_requested_mode_valid",
        ),
        sa.CheckConstraint(
            "granted_mode IN ('view_only', 'control')",
            name="ck_assist_sessions_granted_mode_valid",
        ),
        sa.CheckConstraint(
            "reason_category IN ('print_issue', 'invoice_issue', 'cad_issue', 'login_issue', 'client_config', 'other')",
            name="ck_assist_sessions_reason_category_valid",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'active', 'ended')",
            name="ck_assist_sessions_status_valid",
        ),
        sa.CheckConstraint(
            "end_reason IN ("
            "'admin_cancelled', 'target_rejected', 'invite_expired', 'connect_timeout', "
            "'admin_ended', 'target_ended', 'heartbeat_timeout', 'max_duration_reached', "
            "'idle_timeout', 'session_invalidated', 'device_changed', 'ip_changed', "
            "'screen_locked', 'permission_revoked', 'connect_failed', 'client_exit'"
            ")",
            name="ck_assist_sessions_end_reason_valid",
        ),
        sa.ForeignKeyConstraint(
            ["admin_user_id"],
            ["users.id"],
            name="fk_assist_sessions_admin_user_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["admin_device_session_id"],
            ["device_sessions.id"],
            name="fk_assist_sessions_admin_device_session_id_device_sessions",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["users.id"],
            name="fk_assist_sessions_target_user_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["target_device_session_id"],
            ["device_sessions.id"],
            name="fk_assist_sessions_target_device_session_id_device_sessions",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["ended_by"],
            ["users.id"],
            name="fk_assist_sessions_ended_by_users",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_assist_sessions"),
    )
    op.create_index("ix_assist_sessions_admin_user_id", "assist_sessions", ["admin_user_id"])
    op.create_index("ix_assist_sessions_admin_device_session_id", "assist_sessions", ["admin_device_session_id"])
    op.create_index("ix_assist_sessions_target_user_id", "assist_sessions", ["target_user_id"])
    op.create_index("ix_assist_sessions_target_device_session_id", "assist_sessions", ["target_device_session_id"])
    op.create_index("ix_assist_sessions_status", "assist_sessions", ["status"])
    op.create_index("ix_assist_sessions_status_created_at", "assist_sessions", ["status", "created_at"])


def downgrade():
    op.drop_index("ix_assist_sessions_status_created_at", table_name="assist_sessions")
    op.drop_index("ix_assist_sessions_status", table_name="assist_sessions")
    op.drop_index("ix_assist_sessions_target_device_session_id", table_name="assist_sessions")
    op.drop_index("ix_assist_sessions_target_user_id", table_name="assist_sessions")
    op.drop_index("ix_assist_sessions_admin_device_session_id", table_name="assist_sessions")
    op.drop_index("ix_assist_sessions_admin_user_id", table_name="assist_sessions")
    op.drop_table("assist_sessions")

    op.drop_index("ix_assist_presences_expires_at", table_name="assist_presences")
    op.drop_index("ix_assist_presences_user_id", table_name="assist_presences")
    op.drop_table("assist_presences")
