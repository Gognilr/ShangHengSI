"""V39-I-04 桌面发票夹受限绑定与通知确认。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "invoice_folder_bindings",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Uuid(), nullable=False, unique=True),
        sa.Column("root_digest", sa.CHAR(64), nullable=False),
        sa.Column("inventory_hash", sa.CHAR(64), nullable=False),
        sa.Column("inventory", JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "device_id"),
    )
    op.create_table(
        "invoice_notice_acks",
        sa.Column("binding_id", sa.Uuid(), sa.ForeignKey("invoice_folder_bindings.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("event_id", sa.Uuid(), sa.ForeignKey("invoice_risk_events.id", ondelete="CASCADE"), primary_key=True),
    )


def downgrade():
    op.drop_table("invoice_notice_acks")
    op.drop_table("invoice_folder_bindings")
