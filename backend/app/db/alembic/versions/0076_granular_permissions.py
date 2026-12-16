"""细化权限点：拆分发票批量打印、知识库/范本查阅、审计外发记录与企业发票审计查阅，平滑迁移已有角色。"""
import json
import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None

_NEW_CODES = ("use.invoice_batch", "use.templates", "use.kb", "content.invoice_audit_view", "sys.audit")


def upgrade():
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, builtin, permissions FROM roles")).fetchall()
    for role_id, builtin, raw in rows:
        perms = list(raw or [])
        added = False
        def grant(code: str) -> None:
            nonlocal added
            if code not in perms:
                perms.append(code)
                added = True

        if "use.export" in perms:
            grant("use.invoice_batch")
        if "sys.data" in perms:
            grant("sys.audit")
        if "content.invoice_audit" in perms:
            grant("content.invoice_audit_view")
        if builtin == "user" or "content.templates" in perms:
            grant("use.templates")
        if builtin == "user" or "content.kb" in perms:
            grant("use.kb")

        if added:
            conn.execute(
                sa.text("UPDATE roles SET permissions = CAST(:perms AS jsonb) WHERE id = :id"),
                {"perms": json.dumps(perms), "id": role_id},
            )


def downgrade():
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, permissions FROM roles")).fetchall()
    for role_id, raw in rows:
        perms = [p for p in (raw or []) if p not in _NEW_CODES]
        if perms != list(raw or []):
            conn.execute(
                sa.text("UPDATE roles SET permissions = CAST(:perms AS jsonb) WHERE id = :id"),
                {"perms": json.dumps(perms), "id": role_id},
            )
