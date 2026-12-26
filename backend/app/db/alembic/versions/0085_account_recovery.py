"""新增本人离线应急恢复码表与受控账号恢复工单表（PRD-A02 / P1-12）。"""
import sqlalchemy as sa
from alembic import op

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_recovery_codes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_recovery_codes_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_recovery_codes")),
    )
    op.create_index(op.f("ix_user_recovery_codes_user_id"), "user_recovery_codes", ["user_id"], unique=False)

    op.create_table(
        "account_recovery_requests",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("initiator_id", sa.Uuid(), nullable=True),
        sa.Column("approver_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending_approval', 'ready', 'completed', 'rejected', 'cancelled', 'expired', 'frozen_no_channel')",
            name=op.f("ck_account_recovery_requests_status_valid"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_account_recovery_requests_user_id_users"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["initiator_id"], ["users.id"], name=op.f("fk_account_recovery_requests_initiator_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["approver_id"], ["users.id"], name=op.f("fk_account_recovery_requests_approver_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_recovery_requests")),
    )
    op.create_index(op.f("ix_account_recovery_requests_user_id"), "account_recovery_requests", ["user_id"], unique=False)
    op.create_index(
        "ix_account_recovery_requests_user_id_status",
        "account_recovery_requests",
        ["user_id", "status"],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_account_recovery_requests_user_id_status", table_name="account_recovery_requests")
    op.drop_index(op.f("ix_account_recovery_requests_user_id"), table_name="account_recovery_requests")
    op.drop_table("account_recovery_requests")
    op.drop_index(op.f("ix_user_recovery_codes_user_id"), table_name="user_recovery_codes")
    op.drop_table("user_recovery_codes")
