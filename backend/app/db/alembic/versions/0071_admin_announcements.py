"""管理员通知与按账号的已读回执。"""
import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_announcements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "admin_announcement_receipts",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("announcement_id", sa.Uuid(), sa.ForeignKey("admin_announcements.id", ondelete="CASCADE"), primary_key=True),
    )


def downgrade():
    op.drop_table("admin_announcement_receipts")
    op.drop_table("admin_announcements")
