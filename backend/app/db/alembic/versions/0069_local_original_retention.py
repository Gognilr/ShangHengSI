"""V39-D-02：长期原件与独立临时副本的生命周期分离。"""
import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade():
    # 既有行全部仍是服务器保留，无需重写存储键、删除标记或历史内容。
    op.add_column("task_files", sa.Column("storage_mode", sa.String(8), nullable=False, server_default="server"))
    for name in ("temp_last_used_at", "temp_expires_at", "temp_deleted_at"):
        op.add_column("task_files", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(op.f("ck_task_files_storage_mode_valid"), "task_files",
                               "storage_mode IN ('server', 'local')")
    op.create_index("ix_task_files_local_expiry", "task_files", ["temp_expires_at"],
                    postgresql_where=sa.text("storage_mode = 'local' AND temp_deleted_at IS NULL"))


def downgrade():
    # 旧版本无本地保留语义。宁可中止，也不能把临时原件隐式还原为长期保留。
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM task_files WHERE storage_mode = 'local') THEN
                RAISE EXCEPTION 'Cannot downgrade while local-retention task files exist';
            END IF;
        END $$
    """)
    op.drop_index("ix_task_files_local_expiry", table_name="task_files")
    op.drop_constraint(op.f("ck_task_files_storage_mode_valid"), "task_files", type_="check")
    for name in ("temp_deleted_at", "temp_expires_at", "temp_last_used_at", "storage_mode"):
        op.drop_column("task_files", name)
