"""V39-I-01：独立的企业发票查重域；仅建表，不变更角色及权限。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "invoice_identities",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("identity_hmac", sa.CHAR(64), unique=True, nullable=False),
        sa.Column("canonical_enc", sa.LargeBinary, nullable=False),
        sa.Column("summary_enc", sa.LargeBinary, nullable=True),
        sa.Column("kind", sa.String(32), server_default="unknown", nullable=False),
        sa.Column("confidence", sa.String(24), server_default="verified", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "invoice_oa_connections",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("base_url", sa.Text, nullable=False),
        sa.Column("adapter", sa.String(40), server_default="seeyon", nullable=False),
        sa.Column("rest_username", sa.String(128), nullable=False),
        sa.Column("rest_password_enc", sa.LargeBinary, nullable=False),
        sa.Column("login_name", sa.String(128), nullable=False),
        sa.Column("enabled", sa.Boolean, server_default=sa.text("false"), nullable=False),
    )

    op.create_table(
        "invoice_oa_templates",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("connection_id", sa.Uuid, sa.ForeignKey("invoice_oa_connections.id"), nullable=False),
        sa.Column("template_code", sa.Text, nullable=False),
        sa.Column("company", sa.String(128), nullable=False),
        sa.Column("field_map", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("enabled", sa.Boolean, server_default=sa.text("false"), nullable=False),
        sa.UniqueConstraint("connection_id", "template_code"),
    )

    op.create_table(
        "invoice_oa_orders",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("template_id", sa.Uuid, sa.ForeignKey("invoice_oa_templates.id"), nullable=False),
        sa.Column("flow_id", sa.Text, nullable=False),
        sa.Column("order_number_enc", sa.LargeBinary, nullable=True),
        sa.Column("company", sa.String(128), nullable=False),
        sa.Column("payment_status", sa.String(20), server_default="unconfirmed", nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declared_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("payment_status IN ('paid', 'unconfirmed')", name="payment_status_valid"),
        sa.UniqueConstraint("template_id", "flow_id"),
    )
    op.create_index("ix_invoice_oa_orders_template_id_payment_status", "invoice_oa_orders", ["template_id", "payment_status"])

    op.create_table(
        "invoice_oa_attachments",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("order_id", sa.Uuid, sa.ForeignKey("invoice_oa_orders.id"), nullable=False),
        sa.Column("file_id", sa.Text, nullable=False),
        sa.Column("file_name_enc", sa.LargeBinary, nullable=True),
        sa.Column("file_sha256", sa.CHAR(64), nullable=True),
        sa.Column("parse_status", sa.String(32), server_default="pending", nullable=False),
        sa.UniqueConstraint("order_id", "file_id"),
    )

    op.create_table(
        "invoice_sources",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("identity_id", sa.Uuid, sa.ForeignKey("invoice_identities.id"), nullable=True),
        sa.Column("source_kind", sa.String(8), nullable=False),
        sa.Column("owner_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("device_id", sa.String(128), nullable=True),
        sa.Column("file_sha256", sa.CHAR(64), nullable=False),
        sa.Column("path_digest", sa.CHAR(64), nullable=True),
        sa.Column("directory_digest", sa.CHAR(64), nullable=True),
        sa.Column("attachment_id", sa.Uuid, sa.ForeignKey("invoice_oa_attachments.id"), nullable=True),
        sa.Column("occurrence_key", sa.CHAR(64), unique=True, nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("is_baseline", sa.Boolean, server_default=sa.text("false"), nullable=False),
        sa.Column("recognition_version", sa.String(40), server_default="1", nullable=False),
        sa.Column("parse_status", sa.String(32), server_default="pending", nullable=False),
        sa.CheckConstraint("source_kind IN ('local', 'oa')", name="source_kind_valid"),
        sa.CheckConstraint(
            "(source_kind = 'local' AND attachment_id IS NULL) OR "
            "(source_kind = 'oa' AND attachment_id IS NOT NULL AND owner_id IS NULL)",
            name="origin_valid",
        ),
    )
    op.create_index("ix_invoice_sources_identity_id_observed_at", "invoice_sources", ["identity_id", "observed_at"])
    op.create_index("ix_invoice_sources_owner_id_observed_at", "invoice_sources", ["owner_id", "observed_at"])
    op.create_index("ix_invoice_sources_attachment_id", "invoice_sources", ["attachment_id"])

    op.create_table(
        "invoice_order_links",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("identity_id", sa.Uuid, sa.ForeignKey("invoice_identities.id"), nullable=False),
        sa.Column("order_id", sa.Uuid, sa.ForeignKey("invoice_oa_orders.id"), nullable=False),
        sa.UniqueConstraint("identity_id", "order_id"),
    )
    op.create_index("ix_invoice_order_links_order_id", "invoice_order_links", ["order_id"])

    op.create_table(
        "invoice_sync_state",
        sa.Column("template_id", sa.Uuid, sa.ForeignKey("invoice_oa_templates.id"), primary_key=True),
        sa.Column("window_cursor", sa.Text, nullable=True),
        sa.Column("covered_from", sa.Date, nullable=True),
        sa.Column("covered_to", sa.Date, nullable=True),
        sa.Column("failures", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unpaid_cursor", sa.Text, nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(covered_from IS NULL AND covered_to IS NULL) OR "
            "(covered_from IS NOT NULL AND covered_to IS NOT NULL AND covered_from <= covered_to)",
            name="coverage_valid",
        ),
    )

    op.create_table(
        "invoice_risk_events",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("event_key", sa.CHAR(64), unique=True, nullable=False),
        sa.Column("identity_id", sa.Uuid, sa.ForeignKey("invoice_identities.id"), nullable=True),
        sa.Column("source_id", sa.Uuid, sa.ForeignKey("invoice_sources.id"), nullable=True),
        sa.Column("risk_type", sa.String(48), nullable=False),
        sa.Column("is_late", sa.Boolean, server_default=sa.text("false"), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("source_ids", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("order_ids", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("status", sa.String(12), server_default="open", nullable=False),
        sa.Column("verified_by", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note_enc", sa.LargeBinary, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("severity IN ('low', 'medium', 'high')", name="severity_valid"),
        sa.CheckConstraint("status IN ('open', 'verified')", name="status_valid"),
    )
    op.create_index("ix_invoice_risk_events_identity_id_created_at", "invoice_risk_events", ["identity_id", "created_at"])
    op.create_index("ix_invoice_risk_events_source_id", "invoice_risk_events", ["source_id"])
    op.create_index("ix_invoice_risk_events_status_created_at", "invoice_risk_events", ["status", "created_at"])


def downgrade():
    op.drop_table("invoice_risk_events")
    op.drop_table("invoice_sync_state")
    op.drop_table("invoice_order_links")
    op.drop_table("invoice_sources")
    op.drop_table("invoice_oa_attachments")
    op.drop_table("invoice_oa_orders")
    op.drop_table("invoice_oa_templates")
    op.drop_table("invoice_oa_connections")
    op.drop_table("invoice_identities")
