"""为 llm_calls 新增外发正文加密列、请求字数、规范化错误码与正文清理时间（PRD-A03 / P1-05）。"""
import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("llm_calls", sa.Column("request_text_enc", sa.LargeBinary(), nullable=True))
    op.add_column("llm_calls", sa.Column("response_text_enc", sa.LargeBinary(), nullable=True))
    op.add_column(
        "llm_calls",
        sa.Column("request_chars", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("llm_calls", sa.Column("error_code", sa.String(length=40), nullable=True))
    op.add_column("llm_calls", sa.Column("body_cleared_at", sa.DateTime(timezone=True), nullable=True))
    # 回填存量记录的请求字数，便于后续迁移清空旧明文列后列表与统计计数保持准确。
    op.execute(
        sa.text(
            "UPDATE llm_calls SET request_chars = char_length(request_text) "
            "WHERE status <> 'blocked' AND request_text IS NOT NULL AND request_chars = 0"
        )
    )


def downgrade():
    op.drop_column("llm_calls", "body_cleared_at")
    op.drop_column("llm_calls", "error_code")
    op.drop_column("llm_calls", "request_chars")
    op.drop_column("llm_calls", "response_text_enc")
    op.drop_column("llm_calls", "request_text_enc")
