"""现有角色默认获得公开法规查阅权限。维护权限不变。"""
from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""UPDATE roles SET permissions = permissions || '["content.laws"]'::jsonb
                  WHERE NOT (permissions @> '["content.laws"]'::jsonb)""")


def downgrade():
    # 该权限在旧版本已存在。不能推断哪些授权是管理员自行配置的。
    pass
