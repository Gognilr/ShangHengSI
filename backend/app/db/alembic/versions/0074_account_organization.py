"""账号主归属独立于 OA 来源；旧账号和初始化管理员不回填。"""
import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account_companies",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "account_departments",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("company_id", sa.Uuid(), sa.ForeignKey("account_companies.id"), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("company_id", "name"),
    )
    op.add_column("users", sa.Column("department_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(None, "users", "account_departments", ["department_id"], ["id"])


def downgrade():
    op.drop_constraint("fk_users_department_id_account_departments", "users", type_="foreignkey")
    op.drop_column("users", "department_id")
    op.drop_table("account_departments")
    op.drop_table("account_companies")
