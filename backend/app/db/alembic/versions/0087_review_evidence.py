"""加密轮次本地依据、逐请求还原依据及追问关联。旧记录不猜测回填。"""
import sqlalchemy as sa
from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("review_runs", sa.Column("local_checks_enc", sa.LargeBinary()))
    op.add_column("llm_calls", sa.Column("restore_enc", sa.LargeBinary()))
    op.add_column("chat_messages", sa.Column("restore_call_id", sa.BigInteger()))
    op.add_column("findings", sa.Column("restore_call_id", sa.BigInteger()))


def downgrade():
    op.drop_column("findings", "restore_call_id")
    op.drop_column("chat_messages", "restore_call_id")
    op.drop_column("llm_calls", "restore_enc")
    op.drop_column("review_runs", "local_checks_enc")
