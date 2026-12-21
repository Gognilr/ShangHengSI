"""新增管理员通知附图表 admin_announcement_images（180 天过期清理索引）。"""
import sqlalchemy as sa
from alembic import op

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_announcement_images",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("announcement_id", sa.Uuid(), nullable=False),
        sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.Column("content_type", sa.String(length=40), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["announcement_id"], ["admin_announcements.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_admin_announcement_images_announcement_id"),
        "admin_announcement_images",
        ["announcement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_admin_announcement_images_expires_at"),
        "admin_announcement_images",
        ["expires_at"],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f("ix_admin_announcement_images_expires_at"), table_name="admin_announcement_images")
    op.drop_index(op.f("ix_admin_announcement_images_announcement_id"), table_name="admin_announcement_images")
    op.drop_table("admin_announcement_images")
