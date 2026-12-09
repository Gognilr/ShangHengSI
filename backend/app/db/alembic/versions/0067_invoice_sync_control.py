"""V39-I-03：复用既有发票域保存分窗、复查与 OCR 配置；保留 OA 日期精度。"""
import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


_OLD_JOBS = ("parse", "review", "backup", "retention", "law_import", "law_embed", "law_sync", "template_embed",
             "assist", "kb_import", "transcribe", "translate", "bid", "invoice")


def _job_types(allowed):
    op.drop_constraint(op.f("ck_jobs_type_valid"), "jobs", type_="check")
    op.create_check_constraint(op.f("ck_jobs_type_valid"), "jobs",
                               "type IN (" + ", ".join(repr(kind) for kind in allowed) + ")")


def upgrade():
    _job_types((*_OLD_JOBS, "invoice_oa_sync"))
    for field in ("paid", "declared"):
        op.add_column("invoice_oa_orders", sa.Column(
            field + "_day_only", sa.Boolean(), nullable=False, server_default=sa.false(),
        ))
        # 老记录未标明午夜值是精确时刻还是仅有日期。保守标记，不能用午夜抢先于收票时间。
        op.execute(f"UPDATE invoice_oa_orders SET {field}_day_only = true "
                   f"WHERE ({field}_at AT TIME ZONE 'Asia/Shanghai')::time = time '00:00:00'")
    table = "invoice_sync_state"
    op.add_column(table, sa.Column("history_start", sa.Date(), nullable=True))
    op.add_column(table, sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.true()))
    for name in ("last_success_at", "last_incremental_at", "last_unpaid_at", "last_paid_at"):
        op.add_column(table, sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column(table, sa.Column("paid_cursor", sa.Text(), nullable=True))
    for name in ("ocr_start_hour", "ocr_end_hour"):
        op.add_column(table, sa.Column(name, sa.SmallInteger(), nullable=True))
    op.create_check_constraint(op.f("ck_invoice_sync_state_ocr_window_valid"), table,
        "(ocr_start_hour IS NULL AND ocr_end_hour IS NULL) OR "
        "(ocr_start_hour IS NOT NULL AND ocr_end_hour IS NOT NULL AND "
        "ocr_start_hour BETWEEN 0 AND 23 AND ocr_end_hour BETWEEN 0 AND 23 "
        "AND ocr_start_hour <> ocr_end_hour)")


def downgrade():
    # 降级后旧 worker 不认识新任务。仅删除该类型队列项，不删除任何发票或审计数据。
    op.execute("DELETE FROM jobs WHERE type = 'invoice_oa_sync'")
    _job_types(_OLD_JOBS)
    table = "invoice_sync_state"
    op.drop_constraint(op.f("ck_invoice_sync_state_ocr_window_valid"), table, type_="check")
    for name in ("ocr_end_hour", "ocr_start_hour", "paid_cursor", "last_paid_at", "last_unpaid_at",
                 "last_incremental_at", "last_success_at", "paused", "history_start"):
        op.drop_column(table, name)
    for field in ("declared_day_only", "paid_day_only"):
        op.drop_column("invoice_oa_orders", field)
