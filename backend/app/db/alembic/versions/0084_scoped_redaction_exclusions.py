"""为 redaction_exclusions 增加局部放行作用域、位置、材料版本、内容指纹与发送授权绑定（PRD-B03 / P1-04）。"""
import sqlalchemy as sa
from alembic import op

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "redaction_exclusions",
        sa.Column("scope", sa.String(length=16), server_default="legacy", nullable=False),
    )
    op.add_column("redaction_exclusions", sa.Column("file_id", sa.Uuid(), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("char_start", sa.Integer(), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("char_end", sa.Integer(), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("material_version", sa.Integer(), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("grant_token", sa.String(length=64), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.add_column("redaction_exclusions", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_redaction_exclusions_scope_valid"),
        "redaction_exclusions",
        "scope IN ('legacy', 'revoke', 'spot')",
    )
    op.create_foreign_key(
        op.f("fk_redaction_exclusions_file_id_task_files"),
        "redaction_exclusions",
        "task_files",
        ["file_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_redaction_exclusions_run_id_review_runs"),
        "redaction_exclusions",
        "review_runs",
        ["run_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade():
    op.drop_constraint(
        op.f("fk_redaction_exclusions_run_id_review_runs"),
        "redaction_exclusions",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_redaction_exclusions_file_id_task_files"),
        "redaction_exclusions",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_redaction_exclusions_scope_valid"),
        "redaction_exclusions",
        type_="check",
    )
    op.drop_column("redaction_exclusions", "expires_at")
    op.drop_column("redaction_exclusions", "run_id")
    op.drop_column("redaction_exclusions", "grant_token")
    op.drop_column("redaction_exclusions", "content_hash")
    op.drop_column("redaction_exclusions", "material_version")
    op.drop_column("redaction_exclusions", "char_end")
    op.drop_column("redaction_exclusions", "char_start")
    op.drop_column("redaction_exclusions", "file_id")
    op.drop_column("redaction_exclusions", "scope")
