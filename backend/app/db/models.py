"""业务表 ORM 模型，含独立的企业发票查重域。

约定见 SPEC 18.1：时间 timestamptz（UTC）；枚举用 varchar + CHECK；_enc 结尾为主密钥加密后的 bytea；
任务下属表的 task_id 外键均 ON DELETE CASCADE。
时间戳的默认值由应用在写入时提供（utcnow），数据库侧只有 SPEC 明确写出的默认值。
"""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    CHAR,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    SmallInteger,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.db.base import TIMESTAMPTZ, Base, enum_check, utcnow, uuid_pk

# ---- 枚举取值（与 SPEC 对应章节一致） ----
STANCES = ["sales", "purchase", "other"]
SOURCES = ["outgoing", "incoming"]
DOC_TYPES = ["contract", "quotation", "order", "inquiry", "letter"]
SEVERITIES = ["high", "medium", "low"]
# 9.2 代码列
REDACTION_CATEGORIES = [
    "OUR", "ORG", "PERSON", "PHONE", "EMAIL", "URL", "ADDR", "POSTCODE", "ACCOUNT",
    "SWIFT", "IDNO", "REFNO", "AMOUNT", "PRICE", "QTY", "CUSTOM", "IM", "PROJECT", "NAME", "TERM", "DATE",
]


def _ts_now() -> Any:
    return mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow)


def _ts_updated() -> Any:
    return mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow, onupdate=utcnow)


def _jsonb_list() -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))


def _jsonb_all() -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text("'[\"all\"]'::jsonb"))


# CompanyRequirement 有名为 text 的字段，会遮住 sqlalchemy.text，类体内改用这两个常量
_TRUE = text("true")
_ZERO = text("0")


def _task_fk() -> Any:
    return mapped_column(Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)


LAW_STATUSES = ['not_yet', 'valid', 'amended', 'repealed']


class Law(Base):
    __tablename__ = 'laws'
    __table_args__ = (
        UniqueConstraint('title', 'published_on', postgresql_nulls_not_distinct=True),
        enum_check('status', LAW_STATUSES),
        enum_check('source', ['builtin', 'import', 'sync']),
        Index('ix_laws_title', 'title'),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    category: Mapped[str] = mapped_column(String(60), nullable=False)
    office: Mapped[Optional[str]] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    published_on: Mapped[Optional[date]] = mapped_column(Date)
    effective_on: Mapped[Optional[date]] = mapped_column(Date)
    repealed_on: Mapped[Optional[date]] = mapped_column(Date)
    replaced_by: Mapped[Optional[str]] = mapped_column(String(300))
    flk_id: Mapped[Optional[str]] = mapped_column(String(32), unique=True)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    fulltext_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class LawArticle(Base):
    __tablename__ = 'law_articles'
    __table_args__ = (
        UniqueConstraint('law_id', 'seq'),
        Index('ix_law_articles_embedding', 'embedding', postgresql_using='hnsw',
              postgresql_ops={'embedding': 'vector_cosine_ops'}),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    law_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('laws.id', ondelete='CASCADE'), nullable=False)
    article_no: Mapped[Optional[str]] = mapped_column(String(30))
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(1024))


class LawImportArticle(Base):
    __tablename__ = 'law_import_articles'
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    import_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey('law_imports.id', ondelete='CASCADE'), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    published_on: Mapped[date] = mapped_column(Date, nullable=False)
    article_no: Mapped[Optional[str]] = mapped_column(String(30))
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class TaskClauseVector(Base):
    __tablename__ = 'task_clause_vectors'
    __table_args__ = (Index('ix_task_clause_vectors_task_id', 'task_id'),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_id: Mapped[uuid.UUID] = _task_fk()
    file_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    first_loc: Mapped[str] = mapped_column(String(20), nullable=False)
    locs: Mapped[list] = mapped_column(JSONB, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(1024), nullable=False)
    model: Mapped[str] = mapped_column(String(60), nullable=False)


class StandardTemplate(Base):
    __tablename__ = 'standard_templates'
    id: Mapped[uuid.UUID] = uuid_pk()
    name_enc: Mapped[bytes] = mapped_column(LargeBinary,nullable=False)
    doc_types: Mapped[Any] = mapped_column(JSONB,nullable=False)
    stances: Mapped[Any] = mapped_column(JSONB,nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean,nullable=False,server_default=text('true'))
    content_hash: Mapped[str] = mapped_column(CHAR(64),nullable=False)
    clause_count: Mapped[int] = mapped_column(Integer,nullable=False)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid,ForeignKey('users.id'))
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class StandardClause(Base):
    __tablename__ = 'standard_clauses'
    __table_args__ = (UniqueConstraint('template_id','seq'),)
    id: Mapped[uuid.UUID] = uuid_pk()
    template_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('standard_templates.id',ondelete='CASCADE'),nullable=False)
    seq: Mapped[int] = mapped_column(Integer,nullable=False)
    title_enc: Mapped[bytes] = mapped_column(LargeBinary,nullable=False)
    text_enc: Mapped[bytes] = mapped_column(LargeBinary,nullable=False)
    stance_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    acceptable_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    escalate_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(1024))


class LawImport(Base):
    __tablename__ = 'law_imports'
    __table_args__ = (
        enum_check('kind', ['catalog', 'fulltext', 'sync']),
        enum_check('status', ['parsing', 'pending', 'applied', 'discarded', 'failed']),
        enum_check('declared_status', LAW_STATUSES),
    )
    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    declared_status: Mapped[Optional[str]] = mapped_column(String(10))
    file_names: Mapped[list] = mapped_column(JSONB, nullable=False)
    added: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    unchanged: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    diff: Mapped[Optional[dict]] = mapped_column(JSONB)
    error: Mapped[Optional[str]] = mapped_column(String(200))
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey('users.id'))
    created_at: Mapped[datetime] = _ts_now()
    applied_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey('users.id'))
    applied_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)


class LawImportFile(Base):
    __tablename__ = 'law_import_files'
    id: Mapped[uuid.UUID] = uuid_pk()
    import_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey('law_imports.id', ondelete='CASCADE'), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    data_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


# ---- 18.3 users ----
class AccountCompany(Base):
    __tablename__ = "account_companies"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(128), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class AccountDepartment(Base):
    __tablename__ = "account_departments"
    __table_args__ = (UniqueConstraint("company_id", "name"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("account_companies.id"))
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        enum_check("status", ["active", "disabled"]),
        enum_check("last_stance", STANCES),
        enum_check("last_source", SOURCES),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    username: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(50), nullable=False)
    department_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("account_departments.id"))
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="active")
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    locked_until: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_stance: Mapped[Optional[str]] = mapped_column(String(10))
    last_source: Mapped[Optional[str]] = mapped_column(String(10))
    last_login_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_login_ip: Mapped[Optional[str]] = mapped_column(INET)
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class ReleaseNoteReceipt(Base):
    __tablename__ = "release_note_receipts"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[str] = mapped_column(String(32), primary_key=True)


class AdminAnnouncement(Base):
    __tablename__ = "admin_announcements"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = _ts_now()


class AdminAnnouncementReceipt(Base):
    __tablename__ = "admin_announcement_receipts"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    announcement_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("admin_announcements.id", ondelete="CASCADE"), primary_key=True)


class AdminAnnouncementImage(Base):
    __tablename__ = "admin_announcement_images"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    announcement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("admin_announcements.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sort_order: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    content_type: Mapped[str] = mapped_column(String(40), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = _ts_now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, index=True)


# ---- 用户快捷 BUG / 功能需求反馈（V3261213-03） ----
FEEDBACK_CATEGORIES = ["bug", "feature"]
FEEDBACK_STATUSES = ["open", "in_progress", "resolved", "wontfix"]


class UserFeedback(Base):
    __tablename__ = "user_feedbacks"
    __table_args__ = (
        enum_check("category", FEEDBACK_CATEGORIES),
        enum_check("status", FEEDBACK_STATUSES),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open", default="open", index=True)
    context_json: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    admin_reply: Mapped[Optional[str]] = mapped_column(Text)
    admin_note: Mapped[Optional[str]] = mapped_column(Text)
    handled_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id"))
    replied_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    user_read_reply_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow, index=True)
    updated_at: Mapped[datetime] = _ts_updated()


class UserFeedbackImage(Base):
    __tablename__ = "user_feedback_images"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    feedback_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("user_feedbacks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sort_order: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    content_type: Mapped[str] = mapped_column(String(40), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = _ts_now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, index=True)


# ---- 角色与权限点（V31-U5F-07）：权限点固定在 app/security/permissions.py ----
class Role(Base):
    __tablename__ = "roles"
    __table_args__ = (enum_check("builtin", ["user", "biz_admin", "sys_admin"]),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    # 内置角色的标识；自定义角色为空
    builtin: Mapped[Optional[str]] = mapped_column(String(10), unique=True)
    permissions: Mapped[list] = _jsonb_list()
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class UserRole(Base):
    __tablename__ = "user_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role_id: Mapped[int] = mapped_column(Integer, ForeignKey("roles.id"), primary_key=True, index=True)


# ---- 18.4 sessions 与桌面持久设备会话（V39-A-01） ----
class DeviceSession(Base):
    __tablename__ = "device_sessions"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True)
    device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    client_version: Mapped[Optional[str]] = mapped_column(String(40))
    ip: Mapped[Optional[str]] = mapped_column(INET)
    user_agent: Mapped[Optional[str]] = mapped_column(String(300))
    created_at: Mapped[datetime] = _ts_now()
    last_seen_at: Mapped[datetime] = _ts_now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_user_id_last_heartbeat_at", "user_id", text("last_heartbeat_at DESC")),
    )

    token_hash: Mapped[str] = mapped_column(CHAR(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False, index=True)
    csrf_token: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_at: Mapped[datetime] = _ts_now()
    last_seen_at: Mapped[datetime] = _ts_now()
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False)
    ip: Mapped[Optional[str]] = mapped_column(INET)
    # 登录设备（V31-U5F-07）：对外引用会话只用 id，不暴露令牌哈希
    id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True, server_default=text("gen_random_uuid()"))
    user_agent: Mapped[Optional[str]] = mapped_column(String(300))
    # 本账号在新 IP 登录时给其他在线会话的提醒，本会话关闭提醒后清空
    notice_ip: Mapped[Optional[str]] = mapped_column(INET)
    notice_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # 关联的桌面持久设备会话（V39-A-01）；普通浏览器会话为空
    device_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("device_sessions.id", ondelete="CASCADE"), nullable=True, index=True
    )


class DeviceTicket(Base):
    """桌面端 60 秒有效、单次原子消费的绑定码 / 恢复票据（V39-A-01）。"""

    __tablename__ = "device_tickets"
    __table_args__ = (enum_check("purpose", ["bind", "resume"]),)

    token_hash: Mapped[str] = mapped_column(CHAR(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    device_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("device_sessions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = _ts_now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False)


# ---- 18.4b 账号受控恢复与本人离线应急恢复码（PRD-A02 / P1-12） ----
ACCOUNT_RECOVERY_STATUSES = [
    "pending_approval",
    "ready",
    "completed",
    "rejected",
    "cancelled",
    "expired",
    "frozen_no_channel",
]


class UserRecoveryCode(Base):
    """本人离线一次性应急恢复码，仅保存 Argon2id 单向哈希，任何管理员不可见明文。"""

    __tablename__ = "user_recovery_codes"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    created_at: Mapped[datetime] = _ts_now()


class AccountRecoveryRequest(Base):
    """受控账号恢复工单：管理员发起、独立审批人批准（禁同人自批）、本人凭独立恢复码在短时窗口内设密。"""

    __tablename__ = "account_recovery_requests"
    __table_args__ = (
        enum_check("status", ACCOUNT_RECOVERY_STATUSES),
        Index("ix_account_recovery_requests_user_id_status", "user_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    initiator_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approver_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    created_at: Mapped[datetime] = _ts_now()
    approved_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    updated_at: Mapped[datetime] = _ts_updated()


# ---- 18.5 tasks ----
class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        enum_check("kind", ["review", "assistant", "bid"]),
        enum_check("purpose", ["chat", "meeting", "translate"]),
        enum_check("stance", STANCES),
        enum_check("source", SOURCES),
        enum_check("policy", ["ai", "local_only"]),
        enum_check(
            "status",
            ["parsing", "parse_failed", "awaiting_confirm", "reviewing", "reviewed", "completed_local", "active", "draft"],
        ),
        Index("ix_tasks_owner_id_created_at", "owner_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False, server_default="review")
    # 助手会话的入口（V31-U5）：对话、会议纪要、翻译；审核任务恒为 chat
    purpose: Mapped[str] = mapped_column(String(10), nullable=False, server_default="chat")
    review_intent: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    translation_engine: Mapped[Optional[str]] = mapped_column(String(5))
    stance: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    policy: Mapped[str] = mapped_column(String(12), nullable=False)
    participants_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    user_note_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    user_note_redacted: Mapped[Optional[str]] = mapped_column(Text)
    confirm_ops: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    # V32-A-01：外发材料版本（影响外发正文的提交 +1）与文件序号高水位（序号只增，不复用）
    material_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    outbound_block: Mapped[Optional[dict]] = mapped_column(JSONB)
    reparse_origin: Mapped[Optional[dict]] = mapped_column(JSONB)
    last_file_seq: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    awaiting_since: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    # Q-04：latest_run_id 与 review_runs.task_id 构成循环外键，这里不加外键
    latest_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    high_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()
    last_completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_activity_at: Mapped[datetime] = _ts_now()


# ---- 18.6 task_files ----
class TaskFile(Base):
    __tablename__ = "task_files"
    __table_args__ = (
        UniqueConstraint("task_id", "seq"),
        enum_check("ext", ["docx", "pdf", "xlsx", "jpg", "png", "doc", "xls", "wps", "et", "rtf", "mp3", "m4a", "wav", "amr", "aac", "mp4"]),
        enum_check("doc_type", DOC_TYPES),
        enum_check("doc_type_source", ["auto", "user"]),
        enum_check("storage_mode", ["server", "local"]),
        Index("ix_task_files_local_expiry", "temp_expires_at",
              postgresql_where=text("storage_mode = 'local' AND temp_deleted_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    is_main: Mapped[bool] = mapped_column(Boolean, nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    ext: Mapped[str] = mapped_column(String(10), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    media: Mapped[Optional[Any]] = mapped_column(JSONB)
    media_storage_key: Mapped[Optional[str]] = mapped_column(String(64))
    speakers_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    bidder_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("bid_bidders.id", ondelete="CASCADE"))
    password_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    meta_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    converted_storage_key: Mapped[Optional[str]] = mapped_column(String(64))
    doc_type: Mapped[Optional[str]] = mapped_column(String(12))
    doc_type_source: Mapped[Optional[str]] = mapped_column(String(6))
    parser_version: Mapped[Optional[str]] = mapped_column(String(20))
    docx_grid: Mapped[Optional[dict]] = mapped_column(JSONB)
    parse_error: Mapped[Optional[str]] = mapped_column(Text)
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    has_revisions: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    warnings: Mapped[Any] = _jsonb_list()
    # 本地保留的源文件归用户管理；临时副本清除不等于原件或历史节点已删除。
    storage_mode: Mapped[str] = mapped_column(String(8), nullable=False, server_default="server")
    temp_last_used_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    temp_expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    temp_deleted_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    original_deleted_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = _ts_now()
    # 多稿对比（V35-D-02）：同一会话里的上一稿；一稿最多一个下一稿，上一稿被删除时置空
    prev_file_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("task_files.id", ondelete="SET NULL"), unique=True)


# ---- 标书初审（V34-B-01） ----
class BidProject(Base):
    __tablename__ = "bid_projects"
    __table_args__ = (enum_check("stage", ["preparing", "ready", "checking", "checked"]),
                      enum_check("extract_state", ["redacting", "awaiting", "extracting", "done", "failed"]),
                      enum_check("check_state", ["running", "done", "failed"]),
                      enum_check("model_state", ["preparing", "awaiting", "running", "done", "failed"]))
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    opening_date: Mapped[date] = mapped_column(Date, nullable=False)
    stage: Mapped[str] = mapped_column(String(12), nullable=False, server_default="preparing")
    parameters_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    pricing_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    requirements_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # 模型补充要求清单：本机脱敏 → 待确认 → 发送中 → 完成 / 失败（V34-B-02）
    extract_state: Mapped[Optional[str]] = mapped_column(String(12))
    extract_error: Mapped[Optional[str]] = mapped_column(String(200))
    # 本地检查（V34-B-03）：状态、失败提示、覆盖说明与计数（加密 JSON）
    check_state: Mapped[Optional[str]] = mapped_column(String(12))
    check_error: Mapped[Optional[str]] = mapped_column(String(200))
    check_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    # 模型核对（V34-B-05）：片段脱敏 → 待确认 → 发送中 → 完成 / 失败；片段、批次与进度存加密 JSON
    model_state: Mapped[Optional[str]] = mapped_column(String(12))
    model_error: Mapped[Optional[str]] = mapped_column(String(200))
    model_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    # 初审结论的人工处理：{"dismissed": [条目键]}，即“不是问题”（V35-E-01），加密 JSON
    conclusion_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    # 签章页速览的人工标注（V34-B-06）：{"文件id:页码或节点": stamped / missing / unclear}，不含原文
    signing: Mapped[Optional[Any]] = mapped_column(JSONB)
    # 个人文件夹与全公司分类（V34-B-01a）；删除文件夹时项目回到“未归档”
    folder_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("bid_folders.id", ondelete="SET NULL"))
    category_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("bid_categories.id"))


class BidCategory(Base):
    """标书分类：业务管理员维护，停用后不能再选，已用的项目保留。"""
    __tablename__ = "bid_categories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)


class ContentDraft(Base):
    """从审核结果沉淀的脱敏文本，原条目标识用于去重和撤回。"""
    __tablename__ = "content_drafts"
    __table_args__ = (
        UniqueConstraint("kind", "source_id", "content_hash"),
        enum_check("kind", ["template", "bid"]),
        enum_check("status", ["pending", "approved", "returned", "active", "withdrawn"]),
    )
    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    text_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    doc_type: Mapped[Optional[str]] = mapped_column(String(20))
    stance: Mapped[Optional[str]] = mapped_column(String(12))
    category_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("bid_categories.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    created_at: Mapped[datetime] = _ts_now()
    approved_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)  # 生效时间，沿用首版列名
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(1024))


class BidFolder(Base):
    """个人文件夹，最多三级；删除时子文件夹一并删除。"""
    __tablename__ = "bid_folders"
    __table_args__ = (Index("ix_bid_folders_owner_id", "owner_id"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    parent_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("bid_folders.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)


class BidBidder(Base):
    __tablename__ = "bid_bidders"
    __table_args__ = (UniqueConstraint("task_id", "seq"), UniqueConstraint("task_id", "code"))
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    code: Mapped[str] = mapped_column(String(8), nullable=False)
    # 唱标价（V34-B-06e）：人工录入的小写、大写与备注，加密 JSON
    opening_price_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)


class BidRequirement(Base):
    __tablename__ = "bid_requirements"
    __table_args__ = (CheckConstraint("\"group\" IN ('qualification', 'substantive', 'veto', 'pricing', 'validity', 'signing', 'general', 'format')",
                                      name="group_valid"),
                      enum_check("method", ["local", "model", "manual"]),
                      enum_check("source", ["marked", "model", "default", "manual"]))
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    group: Mapped[str] = mapped_column(String(32), nullable=False)
    text_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    redacted_text: Mapped[Optional[str]] = mapped_column(Text)
    locs: Mapped[Any] = _jsonb_list()
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # ★ / 否决条款的比对参数（工期、交货期、质保期、缺陷责任期、类似业绩），用户改过才写；加密 JSON（V35-E-01）
    param_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)


class BidItem(Base):
    __tablename__ = "bid_items"
    __table_args__ = (Index("ix_bid_items_task_id", "task_id"),
                      enum_check("kind", ["issue", "clue", "normal_dup"]),
                      enum_check("source", ["local", "model"]))
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    bidder_ids: Mapped[Any] = _jsonb_list()
    requirement_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("bid_requirements.id", ondelete="SET NULL"))
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    article: Mapped[Optional[str]] = mapped_column(String(40))
    evidence_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    source: Mapped[str] = mapped_column(String(8), nullable=False)


class BidCell(Base):
    __tablename__ = "bid_cells"
    __table_args__ = (UniqueConstraint("requirement_id", "bidder_id"),
                      enum_check("source", ["local", "model"]))
    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    requirement_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("bid_requirements.id", ondelete="CASCADE"), nullable=False)
    bidder_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("bid_bidders.id", ondelete="CASCADE"), nullable=False)
    verdict: Mapped[str] = mapped_column(String(20), nullable=False)
    locs: Mapped[Any] = _jsonb_list()
    reason_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    cite: Mapped[Optional[str]] = mapped_column(String(12))  # 模型判断的引文校验：verified / unverified（SPEC 11）


class BidImage(Base):
    __tablename__ = "bid_images"
    __table_args__ = (Index("ix_bid_images_file_id", "file_id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("task_files.id", ondelete="CASCADE"), nullable=False)
    page: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String(20), nullable=False)


# ---- 18.7 doc_nodes ----
class DocNode(Base):
    __tablename__ = "doc_nodes"
    __table_args__ = (
        UniqueConstraint("task_id", "loc"),
        enum_check(
            "kind",
            ["heading", "paragraph", "list_item", "table_cell", "sheet_cell", "ocr_block", "utterance"],
        ),
        enum_check("part", ["body", "header", "footer", "comment", "textbox", "hidden_sheet"]),
        Index("ix_doc_nodes_file_id_ord", "file_id", "ord"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = _task_fk()
    file_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("task_files.id", ondelete="CASCADE"), nullable=False
    )
    loc: Mapped[str] = mapped_column(String(64), nullable=False)
    ord: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    part: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_loc: Mapped[Optional[str]] = mapped_column(String(64))
    clause_no: Mapped[Optional[str]] = mapped_column(String(32))
    text_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    redacted_text: Mapped[Optional[str]] = mapped_column(Text)
    t_start_ms: Mapped[Optional[int]] = mapped_column(Integer)
    t_end_ms: Mapped[Optional[int]] = mapped_column(Integer)
    speaker: Mapped[Optional[int]] = mapped_column(SmallInteger)
    low_conf_spans: Mapped[Optional[Any]] = mapped_column(JSONB)
    hidden_spans: Mapped[Optional[Any]] = mapped_column(JSONB)
    formula_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    page: Mapped[Optional[int]] = mapped_column(Integer)
    bbox: Mapped[Optional[Any]] = mapped_column(JSONB)
    sheet: Mapped[Optional[str]] = mapped_column(String(100))
    cell_ref: Mapped[Optional[str]] = mapped_column(String(16))
    ocr_conf: Mapped[Optional[float]] = mapped_column(REAL)
    has_revision: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # “拒绝全部修订”后的原文，只有带修订且与 text 不同的 DOCX 正文节点有值（V35-D-02），随 text_enc 清理
    text_before_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    ocr_original_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)  # PDF 校订前的首份识别稿


# ---- 18.8 parties ----
class Party(Base):
    __tablename__ = "parties"
    __table_args__ = (UniqueConstraint("task_id", "code"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    role_label: Mapped[str] = mapped_column(String(32), nullable=False)
    country: Mapped[Optional[str]] = mapped_column(String(50))
    org_type: Mapped[Optional[str]] = mapped_column(String(20))
    is_our_party: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


# ---- 18.9 redaction_maps ----
class RedactionMap(Base):
    __tablename__ = "redaction_maps"

    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True
    )
    map_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = _ts_updated()


# ---- 18.10 redaction_items ----
class RedactionItem(Base):
    __tablename__ = "redaction_items"
    __table_args__ = (
        enum_check("category", REDACTION_CATEGORIES),
        enum_check(
            "detected_by",
            ["term", "party", "alias", "regex", "amount", "person", "address", "user", "derived", "ner", "uncertain", "date", "recheck"],
        ),
        Index("ix_redaction_items_task_id_loc", "task_id", "loc"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = _task_fk()
    loc: Mapped[str] = mapped_column(String(64), nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    placeholder: Mapped[str] = mapped_column(String(64), nullable=False)
    detected_by: Mapped[str] = mapped_column(String(10), nullable=False)


class NerNodeResult(Base):
    """V2Q-49：节点模型结果及缓存键一并加密，随任务删除。"""
    __tablename__ = 'ner_node_results'
    __table_args__ = (UniqueConstraint('task_id', 'loc'),)

    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    loc: Mapped[str] = mapped_column(String(64), nullable=False)
    data_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = _ts_updated()


class RedactionExclusion(Base):
    """V2-B-05 / PRD-B03：确认页撤销（revoke）与发送前复检单点局部放行（spot）；存量无位置行标 legacy，不再等效为全局白名单。"""
    __tablename__ = "redaction_exclusions"
    __table_args__ = (
        enum_check("scope", ["legacy", "revoke", "spot"]),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    loc: Mapped[str] = mapped_column(String(64), nullable=False)
    text_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="legacy")
    file_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("task_files.id", ondelete="CASCADE"))
    char_start: Mapped[Optional[int]] = mapped_column(Integer)
    char_end: Mapped[Optional[int]] = mapped_column(Integer)
    material_version: Mapped[Optional[int]] = mapped_column(Integer)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64))
    grant_token: Mapped[Optional[str]] = mapped_column(String(64))
    run_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("review_runs.id", ondelete="SET NULL"))
    expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id"))
    created_at: Mapped[datetime] = _ts_now()


# ---- 18.11 redaction_suspects ----
class RedactionSuspect(Base):
    __tablename__ = "redaction_suspects"
    __table_args__ = (
        enum_check("reason", ["org_suffix", "capitalized", "long_digits", "before_company", "person_name", "derived_name", "person_like", "ner", "checksum_fail"]),
        enum_check("decision", ["pending", "replace", "ignore"]),
        enum_check("category", REDACTION_CATEGORIES),
        # decision=replace 时 category 必填
        CheckConstraint("decision <> 'replace' OR category IS NOT NULL", name="replace_needs_category"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    loc: Mapped[str] = mapped_column(String(64), nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    category: Mapped[Optional[str]] = mapped_column(String(10))
    decided_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    decided_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)


# ---- 18.12 redaction_terms ----
class KeepTerm(Base):
    """V31-S-03：明确保留过的术语，正文加密，哈希只用于匹配。"""
    __tablename__ = 'keep_terms'
    __table_args__ = (
        UniqueConstraint('term_hash', 'user_id'),
        Index('uq_keep_terms_shared', 'term_hash', unique=True, postgresql_where=text('user_id IS NULL')),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    term_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    term_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey('users.id', ondelete='CASCADE'))
    approved_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey('users.id', ondelete='SET NULL'))
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    last_hit_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = _ts_now()


class RedactionTerm(Base):
    __tablename__ = "redaction_terms"
    __table_args__ = (
        UniqueConstraint("kind", "term_hash"),
        enum_check("kind", ["learned", "custom"]),
        enum_check("category", ["ORG", "PERSON", "CUSTOM", "PROJECT", "ADDR", "REFNO", "ACCOUNT", "IDNO", "IM", "NAME", "TERM"]),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    term_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    term_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    alias_of: Mapped[Optional[str]] = mapped_column(CHAR(64))
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    is_our_party: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_company_our_party: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    our_party_user_ids: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_hit_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id"))
    created_at: Mapped[datetime] = _ts_now()


# ---- 18.13 local_findings ----
class LocalFinding(Base):
    __tablename__ = "local_findings"
    __table_args__ = (
        enum_check(
            "check_code",
            [f"L-{i:02}" for i in range(1, 23)] + ["L-INFO"],
        ),
        enum_check("severity", SEVERITIES),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    check_code: Mapped[str] = mapped_column(String(8), nullable=False)
    severity: Mapped[str] = mapped_column(String(6), nullable=False)
    locs: Mapped[Any] = _jsonb_list()
    detail_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    ai_summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _ts_now()


# ---- 18.14 review_runs ----
class ReviewRun(Base):
    __tablename__ = "review_runs"
    model_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("llm_models.id"))
    model_label: Mapped[Optional[str]] = mapped_column(String(40))
    __table_args__ = (
        UniqueConstraint("task_id", "run_no"),
        enum_check("status", ["queued", "running", "blocked", "completed", "partial", "failed"]),
        enum_check("stance", STANCES),
        enum_check("source", SOURCES),
        enum_check("main_doc_type", DOC_TYPES),
        enum_check("sanctions_level", ["none", "attention", "high"]),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    task_id: Mapped[uuid.UUID] = _task_fk()
    run_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    stance: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    user_note: Mapped[Optional[str]] = mapped_column(Text)  # 本轮补充说明的代号快照（R4）
    material_version: Mapped[Optional[int]] = mapped_column(Integer)
    # 本轮审核使用的文件；空表示旧轮次的“全部文件”
    file_ids: Mapped[Optional[Any]] = mapped_column(JSONB)
    main_doc_type: Mapped[str] = mapped_column(String(12), nullable=False)
    model_name: Mapped[Optional[str]] = mapped_column(String(100))
    prompt_version: Mapped[Optional[str]] = mapped_column(String(20))
    builtin_req_version: Mapped[Optional[str]] = mapped_column(String(20))
    company_req_version: Mapped[Optional[int]] = mapped_column(Integer)
    template_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid,ForeignKey('standard_templates.id',ondelete='SET NULL'))
    template_name_snapshot_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    # 轮次创建时的对照表快照（与 redaction_maps.map_enc 同一密文，V36-R-03）：旧轮次与当时的追问按它还原
    map_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    local_checks_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    outbound_fingerprint: Mapped[Optional[str]] = mapped_column(String(64))
    template_hash: Mapped[Optional[str]] = mapped_column(CHAR(64))
    use_shared_clauses: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    failed_chunks: Mapped[Any] = _jsonb_list()
    coverage: Mapped[Optional[Any]] = mapped_column(JSONB)
    receipt: Mapped[Optional[Any]] = mapped_column(JSONB)
    doc_summary: Mapped[Optional[str]] = mapped_column(Text)
    sanctions_level: Mapped[Optional[str]] = mapped_column(String(10))
    sanctions_reasons: Mapped[Any] = _jsonb_list()
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False)
    queued_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow)
    started_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # 增量复审（V35-D-03）：full 全文 / delta 只审变化；delta 轮的基准轮
    scope: Mapped[str] = mapped_column(String(5), nullable=False, server_default="full")
    base_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("review_runs.id", ondelete="SET NULL"))


# ---- 18.15 requirement_results ----
class RequirementResult(Base):
    __tablename__ = "requirement_results"
    __table_args__ = (
        UniqueConstraint("run_id", "req_id"),
        enum_check("req_source", ["builtin", "company", "note"]),
        enum_check("verdict", ["issue", "ok", "na", "unable"]),
        enum_check("unable_reason", ["redacted", "absent", "other"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("review_runs.id", ondelete="CASCADE"), nullable=False
    )
    req_id: Mapped[str] = mapped_column(String(16), nullable=False)
    req_source: Mapped[str] = mapped_column(String(8), nullable=False)
    req_text: Mapped[str] = mapped_column(Text, nullable=False)
    dimension: Mapped[Optional[str]] = mapped_column(String(16))
    verdict: Mapped[str] = mapped_column(String(8), nullable=False)
    unable_reason: Mapped[Optional[str]] = mapped_column(String(10))
    note: Mapped[Optional[str]] = mapped_column(Text)


# ---- 18.16 findings ----
class Finding(Base):
    __tablename__ = "findings"
    __table_args__ = (
        UniqueConstraint("run_id", "seq"),
        enum_check("category", ["wording", "logic", "legal", "compliance", "commercial"]),
        enum_check("severity", SEVERITIES),
        enum_check("cite_status", ["verified", "unverified", "missing"]),
        enum_check("handling_status", ["pending", "adopted", "ignored"]),
        enum_check("source", ["model", "template"]),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("review_runs.id", ondelete="CASCADE"), nullable=False
    )
    # 冗余字段，用于权限校验
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    restore_call_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(12), nullable=False)
    severity: Mapped[str] = mapped_column(String(6), nullable=False)
    req_ids: Mapped[Any] = _jsonb_list()
    locs: Mapped[Any] = _jsonb_list()
    missing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    cite_status: Mapped[str] = mapped_column(String(10), nullable=False)
    quote_model: Mapped[Optional[str]] = mapped_column(Text)
    law_refs: Mapped[Any] = _jsonb_list()
    # NULL：旧轮次未做逐条核验。已执行但没有引用以 items=[] 区分，历史记录永不按现库回填。
    law_verification: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    law_unverified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))
    source: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'model'"))
    quote_snapshot_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    quote_orig_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    problem: Mapped[str] = mapped_column(Text, nullable=False)
    impact: Mapped[Optional[str]] = mapped_column(Text)
    suggestion: Mapped[Optional[str]] = mapped_column(Text)
    suggested_text: Mapped[Optional[str]] = mapped_column(Text)
    basis: Mapped[Optional[str]] = mapped_column(Text)
    handling_status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    # 讨论修改稿（代号文本），原 suggested_text 不变（V32）
    discussed_text: Mapped[Optional[str]] = mapped_column(Text)
    discussed_message_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    discussed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # 采纳与修订版取讨论修改稿（V32-B-03）；false 取原审核建议
    use_discussed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # 用户自由填写的处理备注，主密钥加密（V31Q-114）；handling_note 属性透明加解密
    handling_note_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    updated_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # 增量轮（V35-D-03）：new 本轮新增 / persists 仍存在 / unchanged 条款未改动 / resolved 已解决；全文轮为空
    carry: Mapped[Optional[str]] = mapped_column(String(10))
    prev_finding_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("findings.id", ondelete="SET NULL"))
    carry_note: Mapped[Optional[str]] = mapped_column(Text)  # 模型给的一句依据（代号形式）

    @property
    def handling_note(self) -> Optional[str]:
        from app.security import crypto
        return crypto.decrypt_text(self.handling_note_enc) if self.handling_note_enc is not None else None

    @handling_note.setter
    def handling_note(self, value: Optional[str]) -> None:
        from app.security import crypto
        self.handling_note_enc = crypto.encrypt_text(value) if value else None


# ---- 18.17 chat_messages ----
class AssistantMessage(Base):
    """云端消息保存代号文本，本地译稿用主密钥加密，随所属任务删除。"""
    __tablename__ = "assistant_messages"
    model_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("llm_models.id"))
    model_label: Mapped[Optional[str]] = mapped_column(String(40))
    __table_args__ = (
        enum_check("role", ["user", "assistant"]),
        enum_check("template", ["translate", "summary", "reply", "crosscheck", "compare", "minutes"]),
        enum_check("status", ["queued", "streaming", "done", "failed", "stopped"]),
        CheckConstraint("role <> 'user' OR status = 'done'", name="user_done"),
        Index("ix_assistant_messages_task_id_id", "task_id", "id"),
        Index("ix_assistant_messages_one_pending", "task_id", unique=True,
              postgresql_where=text("status IN ('queued','streaming')")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = _task_fk()
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    template: Mapped[Optional[str]] = mapped_column(String(20))
    params: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    content_redacted: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    local_result_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    material_version: Mapped[Optional[int]] = mapped_column(Integer)
    finding_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("findings.id", ondelete="SET NULL"))
    error_code: Mapped[Optional[str]] = mapped_column(String(40))
    extras: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        enum_check("role", ["user", "assistant"]),
        Index("ix_chat_messages_task_id_id", "task_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[uuid.UUID] = _task_fk()
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    content_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    restore_call_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    tokens_in: Mapped[Optional[int]] = mapped_column(Integer)
    tokens_out: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[datetime] = _ts_now()


class LlmModel(Base):
    """模型连接与用途；密钥使用主密钥加密。"""
    __tablename__ = "llm_models"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(String(200))
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    api_key_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    temperature: Mapped[Decimal] = mapped_column(Numeric(3, 2), nullable=False, server_default=text("0.1"))
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("32000"))
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("180"))
    json_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    extra_params: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    chunk_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("60000"))
    monthly_call_cap: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    for_review: Mapped[bool] = mapped_column(Boolean, nullable=False)
    for_assist: Mapped[bool] = mapped_column(Boolean, nullable=False)
    structured_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    structured_tested_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


# ---- 18.18 llm_calls ----
class LlmCall(Base):
    __tablename__ = "llm_calls"
    model_id: Mapped[Optional[int]] = mapped_column(Integer)
    __table_args__ = (
        enum_check("purpose", ["review", "chat", "test", "assist", "bid"]),
        enum_check("status", ["sent", "blocked", "error"]),
        Index("ix_llm_calls_created_at", text("created_at DESC")),
        Index("ix_llm_calls_user_id_created_at", "user_id", text("created_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id"))
    # 不设外键：任务删除后保留记录
    task_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    task_title: Mapped[Optional[str]] = mapped_column(String(255))
    run_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    purpose: Mapped[str] = mapped_column(String(8), nullable=False)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    request_text: Mapped[Optional[str]] = mapped_column(Text)
    response_text: Mapped[Optional[str]] = mapped_column(Text)
    restore_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    request_text_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    response_text_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    request_chars: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    block_reason: Mapped[Optional[str]] = mapped_column(Text)
    error_code: Mapped[Optional[str]] = mapped_column(String(40))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    body_cleared_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # 命中缓存的输入 token（含在 tokens_in 中）与按内置价格表当场算出的费用（元）；cost 为空表示未收录价格（V351Q-21）
    tokens_cached: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cost: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 6))
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[datetime] = _ts_now()


# ---- 18.19 jobs ----
class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        enum_check("type", ["parse", "review", "backup", "retention", "law_import", "law_embed", "law_sync", "template_embed", "assist", "kb_import", "transcribe", "translate", "bid", "invoice", "invoice_oa_sync"]),
        enum_check("status", ["queued", "running", "done", "failed"]),
        Index("ix_jobs_status_run_after", "status", "run_after"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[Any] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("3"))
    run_after: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, server_default=text("now()"))
    locked_by: Mapped[Optional[str]] = mapped_column(String(64))
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    progress: Mapped[Optional[Any]] = mapped_column(JSONB)  # 解析阶段上报（V321-E-06），不含文件名与正文
    created_at: Mapped[datetime] = _ts_now()
    finished_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)


# ---- 18.20 settings ----
class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    updated_at: Mapped[datetime] = _ts_updated()


# ---- 18.21 company_requirements ----
# CO 编号序列（Q-107，迁移 0002）：删除后编号不复用。不挂在 metadata 上，由迁移创建。
company_requirement_code_seq = Sequence("company_requirement_code_seq")


class CompanyRequirement(Base):
    __tablename__ = "company_requirements"

    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[str] = mapped_column(String(8), nullable=False, unique=True)
    text: Mapped[str] = mapped_column(String(300), nullable=False)
    doc_types: Mapped[Any] = _jsonb_all()
    stances: Mapped[Any] = _jsonb_all()
    sources: Mapped[Any] = _jsonb_all()
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


# ---- 18.22 requirement_versions ----
class RequirementVersion(Base):
    __tablename__ = "requirement_versions"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    created_at: Mapped[datetime] = _ts_now()


# ---- 18.23 backup_records ----
class BackupRecord(Base):
    __tablename__ = "backup_records"
    __table_args__ = (
        enum_check("trigger", ["schedule", "manual"]),
        enum_check("status", ["running", "success", "failed"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trigger: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    file_name: Mapped[Optional[str]] = mapped_column(String(100))
    size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    db_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    dir_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    dir_free_bytes: Mapped[Optional[int]] = mapped_column(BigInteger)
    sha256: Mapped[Optional[str]] = mapped_column(CHAR(64))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)


# ---- 18.24 audit_logs ----
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    target_type: Mapped[Optional[str]] = mapped_column(String(32))
    target_id: Mapped[Optional[str]] = mapped_column(String(64))
    detail: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    ip: Mapped[Optional[str]] = mapped_column(INET)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, default=utcnow, index=True)


class KbDoc(Base):
    __tablename__ = "kb_docs"
    __table_args__ = (
        enum_check("status", ["parsing", "ready", "failed"]),
        UniqueConstraint("content_hash"),
        Index("ix_kb_docs_status_enabled", "status", "enabled"),
    )
    id: Mapped[uuid.UUID] = uuid_pk()
    name_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_ZERO)
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _ts_now()
    updated_at: Mapped[datetime] = _ts_updated()


class KbChunk(Base):
    __tablename__ = "kb_chunks"
    __table_args__ = (
        UniqueConstraint("doc_id", "seq"),
        Index("ix_kb_chunks_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    doc_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("kb_docs.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    text_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(1024))


# ---- V3.9 企业发票查重域（独立于临时批量打印工具） ----


class InvoiceIdentity(Base):
    """全公司共享身份；票号（含前导零、负号）和 Decimal 金额只写入密文。"""

    __tablename__ = "invoice_identities"

    id: Mapped[uuid.UUID] = uuid_pk()
    identity_hmac: Mapped[str] = mapped_column(CHAR(64), unique=True)
    canonical_enc: Mapped[bytes] = mapped_column(LargeBinary)
    summary_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    kind: Mapped[str] = mapped_column(String(32), server_default="unknown")
    confidence: Mapped[str] = mapped_column(String(24), server_default="verified")
    created_at: Mapped[datetime] = _ts_now()


class InvoiceOAConnection(Base):
    """只保存对接所需的配置，密码通过主密钥加密。"""

    __tablename__ = "invoice_oa_connections"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[Optional[str]] = mapped_column(String(128))
    base_url: Mapped[str] = mapped_column(Text)
    adapter: Mapped[str] = mapped_column(String(40), server_default="seeyon")
    rest_username: Mapped[str] = mapped_column(String(128))
    rest_password_enc: Mapped[bytes] = mapped_column(LargeBinary)
    login_name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class InvoiceOATemplate(Base):
    """两家公司分别配置模板；映射只含字段名，不存报销单原始 JSON。"""

    __tablename__ = "invoice_oa_templates"
    __table_args__ = (
        UniqueConstraint("connection_id", "template_code"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    connection_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_connections.id"))
    template_code: Mapped[str] = mapped_column(Text)
    company: Mapped[str] = mapped_column(String(128))
    flow_name: Mapped[Optional[str]] = mapped_column(String(128))
    field_map: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class InvoiceOAOrder(Base):
    """OA 长整数标识保留文本原值；仅保存本次风险判断所需的报销摘要。"""

    __tablename__ = "invoice_oa_orders"
    __table_args__ = (
        CheckConstraint("payment_status IN ('paid', 'unconfirmed')", name="payment_status_valid"),
        UniqueConstraint("template_id", "flow_id"),
        Index("ix_invoice_oa_orders_affair", "template_id", "affair_id"),
        Index("ix_invoice_oa_orders_template_id_payment_status", "template_id", "payment_status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    template_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_templates.id"))
    flow_id: Mapped[str] = mapped_column(Text)
    attachment_pending: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    affair_id: Mapped[Optional[str]] = mapped_column(Text)
    flow_state: Mapped[Optional[int]] = mapped_column(SmallInteger)
    order_number_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    company: Mapped[str] = mapped_column(String(128))
    payment_status: Mapped[str] = mapped_column(String(20), server_default="unconfirmed")
    paid_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    declared_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # OA 仅提供年月日时不能推断当天的先后顺序。
    declared_day_only: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    paid_day_only: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class InvoiceOAAttachment(Base):
    """同一 OA 附件可解析出多张票，只保留引用与识别状态。"""

    __tablename__ = "invoice_oa_attachments"
    __table_args__ = (
        UniqueConstraint("order_id", "file_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    order_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_orders.id"))
    file_id: Mapped[str] = mapped_column(Text)
    file_name_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    file_sha256: Mapped[Optional[str]] = mapped_column(CHAR(64))
    parse_status: Mapped[str] = mapped_column(String(32), server_default="pending")


class InvoiceSource(Base):
    """每条观测对应文件中的一张票或一个待核验结果，不留文件原文和原始路径。"""

    __tablename__ = "invoice_sources"
    __table_args__ = (
        CheckConstraint("source_kind IN ('local', 'oa')", name="source_kind_valid"),
        CheckConstraint(
            "(source_kind = 'local' AND attachment_id IS NULL) OR "
            "(source_kind = 'oa' AND attachment_id IS NOT NULL AND owner_id IS NULL)",
            name="origin_valid",
        ),
        Index("ix_invoice_sources_identity_id_observed_at", "identity_id", "observed_at"),
        Index("ix_invoice_sources_owner_id_observed_at", "owner_id", "observed_at"),
        Index("ix_invoice_sources_attachment_id", "attachment_id"),
        Index("ix_invoice_sources_folder_receipts", "folder_receipts", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    identity_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("invoice_identities.id"))
    source_kind: Mapped[str] = mapped_column(String(8))
    owner_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    device_id: Mapped[Optional[str]] = mapped_column(String(128))
    file_sha256: Mapped[str] = mapped_column(CHAR(64))
    path_digest: Mapped[Optional[str]] = mapped_column(CHAR(64))
    directory_digest: Mapped[Optional[str]] = mapped_column(CHAR(64))
    attachment_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("invoice_oa_attachments.id"))
    occurrence_key: Mapped[str] = mapped_column(CHAR(64), unique=True)
    # 不可逆的外层收录摘要 → 本文件应有的回执行数；ZIP 重新封装不覆盖旧关联。
    folder_receipts: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    local_facts_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    observed_at: Mapped[datetime] = _ts_now()
    # 服务器首收时间，重放或离线补送时不得被设备提供的观察时间改写。
    received_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=text("now()"))
    is_baseline: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    recognition_version: Mapped[str] = mapped_column(String(40), server_default="1")
    parse_status: Mapped[str] = mapped_column(String(32), server_default="pending")
    storage_key: Mapped[Optional[str]] = mapped_column(String(64))
    file_ext: Mapped[Optional[str]] = mapped_column(String(16))


class InvoiceOrderLink(Base):
    """关联粒度是身份与报销单，而非附件；防止同一单据复印件产生重复报警。"""

    __tablename__ = "invoice_order_links"
    __table_args__ = (
        UniqueConstraint("identity_id", "order_id"),
        Index("ix_invoice_order_links_order_id", "order_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    identity_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_identities.id"))
    order_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_orders.id"))


class InvoiceArchiveItem(Base):
    """目录发现记录。完成后留下去重键，不保存 OA 标题、正文或附件。"""

    __tablename__ = "invoice_archive_items"
    __table_args__ = (
        Index("ix_invoice_archive_due", "template_id", "due_at"),
    )

    template_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_templates.id"), primary_key=True)
    affair_id: Mapped[str] = mapped_column(Text, primary_key=True)
    flow_id: Mapped[Optional[str]] = mapped_column(Text)
    due_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    priority: Mapped[int] = mapped_column(Integer)


class InvoiceSyncState(Base):
    """每个模板独立记已成功覆盖的连续时间段；失败列表不存异常原文。"""

    __tablename__ = "invoice_sync_state"
    __table_args__ = (
        CheckConstraint(
            "(covered_from IS NULL AND covered_to IS NULL) OR "
            "(covered_from IS NOT NULL AND covered_to IS NOT NULL AND covered_from <= covered_to)",
            name="coverage_valid",
        ),
        CheckConstraint(
            "(ocr_start_hour IS NULL AND ocr_end_hour IS NULL) OR "
            "(ocr_start_hour IS NOT NULL AND ocr_end_hour IS NOT NULL AND "
            "ocr_start_hour BETWEEN 0 AND 23 AND ocr_end_hour BETWEEN 0 AND 23 "
            "AND ocr_start_hour <> ocr_end_hour)",
            name="ocr_window_valid",
        ),
        CheckConstraint(
            "history_end IS NULL OR history_start IS NULL OR history_end >= history_start",
            name="history_range_valid",
        ),
    )

    template_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_oa_templates.id"), primary_key=True)
    window_cursor: Mapped[Optional[str]] = mapped_column(Text)
    covered_from: Mapped[Optional[date]] = mapped_column(Date)
    covered_to: Mapped[Optional[date]] = mapped_column(Date)
    failures: Mapped[list] = _jsonb_list()
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_archive_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    archive_page: Mapped[Optional[int]] = mapped_column(Integer)
    archive_scan: Mapped[Optional[dict]] = mapped_column(JSONB)
    last_backfill_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    next_drain_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_tracking_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    tracking_cursor: Mapped[Optional[str]] = mapped_column(Text)
    unpaid_cursor: Mapped[Optional[str]] = mapped_column(Text)
    history_start: Mapped[Optional[date]] = mapped_column(Date)
    history_end: Mapped[Optional[date]] = mapped_column(Date)
    paused: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_success_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_incremental_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_unpaid_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    last_paid_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    paid_cursor: Mapped[Optional[str]] = mapped_column(Text)
    ocr_start_hour: Mapped[Optional[int]] = mapped_column(SmallInteger)
    ocr_end_hour: Mapped[Optional[int]] = mapped_column(SmallInteger)
    updated_at: Mapped[datetime] = _ts_updated()


class InvoiceRiskEvent(Base):
    """重复同步按稳定事件键合并；核实只改变本条事件，历史不删除。"""

    __tablename__ = "invoice_risk_events"
    __table_args__ = (
        CheckConstraint("severity IN ('low', 'medium', 'high')", name="severity_valid"),
        CheckConstraint("status IN ('open', 'verified')", name="status_valid"),
        Index("ix_invoice_risk_events_identity_id_created_at", "identity_id", "created_at"),
        Index("ix_invoice_risk_events_source_id", "source_id"),
        Index("ix_invoice_risk_events_status_created_at", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    event_key: Mapped[str] = mapped_column(CHAR(64), unique=True)
    identity_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("invoice_identities.id"))
    source_id: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("invoice_sources.id"))
    risk_type: Mapped[str] = mapped_column(String(48))
    is_late: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    severity: Mapped[str] = mapped_column(String(10))
    source_ids: Mapped[list] = _jsonb_list()
    order_ids: Mapped[list] = _jsonb_list()
    status: Mapped[str] = mapped_column(String(12), server_default="open")
    verified_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    verified_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    note_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = _ts_now()


class InvoiceFolderBinding(Base):
    """按所有者/已验证设备绑定。即使设备会话被撤销也留首次导入凭证，避免重登重发基线。"""
    __tablename__ = "invoice_folder_bindings"
    __table_args__ = (UniqueConstraint("owner_id", "device_id"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    device_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    generation: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    root_digest: Mapped[str] = mapped_column(CHAR(64))
    inventory_hash: Mapped[str] = mapped_column(CHAR(64))
    inventory: Mapped[dict] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)


class InvoiceNoticeAck(Base):
    """仅保存已投递的最小事件引用，不保存通知正文或文件路径。"""
    __tablename__ = "invoice_notice_acks"
    binding_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_folder_bindings.id", ondelete="CASCADE"), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("invoice_risk_events.id", ondelete="CASCADE"), primary_key=True)


# ---- 局域网远程协助（SI-02A）：短期在线设备登记与协助会话 ----
ASSIST_MODES = ["view_only", "control"]
ASSIST_REASON_CATEGORIES = [
    "print_issue",
    "invoice_issue",
    "cad_issue",
    "login_issue",
    "client_config",
    "other",
]
ASSIST_STATUSES = ["pending", "accepted", "active", "ended"]
ASSIST_END_REASONS = [
    "admin_cancelled",
    "target_rejected",
    "invite_expired",
    "connect_timeout",
    "admin_ended",
    "target_ended",
    "heartbeat_timeout",
    "max_duration_reached",
    "idle_timeout",
    "session_invalidated",
    "device_changed",
    "ip_changed",
    "screen_locked",
    "permission_revoked",
    "connect_failed",
    "client_exit",
]


class AssistPresence(Base):
    """桌面端远程协助短期在线登记（不顺延登录会话有效期）。"""

    __tablename__ = "assist_presences"

    device_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("device_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    instance_id: Mapped[str] = mapped_column(String(64), nullable=False)
    client_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    component_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    capabilities: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    component_ready: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    ip: Mapped[Optional[str]] = mapped_column(INET, nullable=True)
    screen_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    busy: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reported_at: Mapped[datetime] = _ts_now()
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False, index=True)
    # 管理员原生端对本次发起协助的 30 秒单次确认令牌（只存 SHA-256，绝不存明文）
    confirm_token_hash: Mapped[Optional[str]] = mapped_column(CHAR(64), nullable=True)
    confirm_payload: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True), nullable=True)
    confirm_expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)


class AssistSession(Base):
    """局域网远程协助会话授权与生命周期记录（不含画面、键鼠或官方信令原文）。"""

    __tablename__ = "assist_sessions"
    __table_args__ = (
        enum_check("requested_mode", ASSIST_MODES),
        enum_check("granted_mode", ASSIST_MODES),
        enum_check("reason_category", ASSIST_REASON_CATEGORIES),
        enum_check("status", ASSIST_STATUSES),
        enum_check("end_reason", ASSIST_END_REASONS),
        Index("ix_assist_sessions_status_created_at", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    admin_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False, index=True)
    admin_device_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("device_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    admin_device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    admin_instance_id: Mapped[str] = mapped_column(String(64), nullable=False)
    admin_ip: Mapped[Optional[str]] = mapped_column(INET, nullable=True)

    target_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False, index=True)
    target_device_session_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid, ForeignKey("device_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    target_instance_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_ip: Mapped[Optional[str]] = mapped_column(INET, nullable=True)

    requested_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    granted_mode: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    reason_category: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_note: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    screen_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    screen_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    end_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    ended_by: Mapped[Optional[uuid.UUID]] = mapped_column(Uuid, ForeignKey("users.id"), nullable=True)

    created_at: Mapped[datetime] = _ts_now()
    invite_expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, nullable=False)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    connect_expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    connected_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    requested_scope: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    granted_scope: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True))
    last_activity_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ)
    # 仅用于读取 0088 历史记录。新会话无固定结束时间。
    max_expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    admin_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    target_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
    ended_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMPTZ, nullable=True)
