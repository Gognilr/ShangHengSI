"""新增用户反馈表 user_feedbacks 与截图表 user_feedback_images（180 天过期清理索引）。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_feedbacks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("context_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("admin_reply", sa.Text(), nullable=True),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("handled_by", sa.Uuid(), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_read_reply_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("category IN ('bug', 'feature')", name=op.f("ck_user_feedbacks_category_valid")),
        sa.CheckConstraint(
            "status IN ('open', 'in_progress', 'resolved', 'wontfix')",
            name=op.f("ck_user_feedbacks_status_valid"),
        ),
        sa.ForeignKeyConstraint(["handled_by"], ["users.id"], name=op.f("fk_user_feedbacks_handled_by_users")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_feedbacks_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_feedbacks")),
    )
    op.create_index(op.f("ix_user_feedbacks_created_at"), "user_feedbacks", ["created_at"], unique=False)
    op.create_index(op.f("ix_user_feedbacks_status"), "user_feedbacks", ["status"], unique=False)
    op.create_index(op.f("ix_user_feedbacks_user_id"), "user_feedbacks", ["user_id"], unique=False)

    op.create_table(
        "user_feedback_images",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("feedback_id", sa.Uuid(), nullable=False),
        sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.Column("content_type", sa.String(length=40), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["feedback_id"],
            ["user_feedbacks.id"],
            name=op.f("fk_user_feedback_images_feedback_id_user_feedbacks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_feedback_images")),
    )
    op.create_index(
        op.f("ix_user_feedback_images_expires_at"),
        "user_feedback_images",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_feedback_images_feedback_id"),
        "user_feedback_images",
        ["feedback_id"],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f("ix_user_feedback_images_feedback_id"), table_name="user_feedback_images")
    op.drop_index(op.f("ix_user_feedback_images_expires_at"), table_name="user_feedback_images")
    op.drop_table("user_feedback_images")
    op.drop_index(op.f("ix_user_feedbacks_user_id"), table_name="user_feedbacks")
    op.drop_index(op.f("ix_user_feedbacks_status"), table_name="user_feedbacks")
    op.drop_index(op.f("ix_user_feedbacks_created_at"), table_name="user_feedbacks")
    op.drop_table("user_feedbacks")
