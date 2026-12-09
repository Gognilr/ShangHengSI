"""系统设置的读写（SPEC 15、18.20）。

settings 表一个键一行，值为 JSON；表中没有的键返回 18.20 的默认值。
模型连接与密钥保存在 llm_models，本表只留默认模型与跨模型个人上限。
本模块的写函数不提交事务，由调用方提交。
"""
import copy
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Setting

# SPEC 18.20：键名及默认值
DEFAULTS: dict[str, Any] = {
    "assistant.kb_enabled": False,
    "assistant.translate_segment_chars": 4000,
    "laws.refs_enabled": False,
    "lawsync.enabled": False,
    "lawsync.interval": "monthly",
    "lawsync.last_run_at": None,
    "lawsync.last_status": None,
    "model.default_review_id": None,
    "model.default_assist_id": None,
    "model.user_daily_cap": 0,
    "model.balance_watch": {},  # 余额对账状态，按“接口主机|密钥摘要”分账户（V351Q-21）
    "redaction.mask_quantity": False,
    "redaction.date_shift": True,  # V31-E-09：E-07 评测 B 组不低于 A 组，默认开
    "review.company_profile": "",
    "review.send_ratios": False,
    "backup.time": "02:00",
    "backup.keep": 7,
    "retention.temp_idle_hours": 24,
    "retention.original_days": 30,
    "retention.result_days": 365,
    "retention.outbound_days": 180,
    "retention.audit_days": 0,
    "retention.unfinished_days": 30,
    "retention.review_pending": False,
    "auth.desktop_session_days": 30,
}


def get_setting(db: Session, key: str) -> Any:
    """读取设置；未知的键抛出 KeyError。返回值是副本，修改它不影响默认值。"""
    if key not in DEFAULTS:
        raise KeyError(key)
    row = db.get(Setting, key)
    return copy.deepcopy(row.value if row is not None else DEFAULTS[key])


def get_settings_map(db: Session, prefix: str) -> dict[str, Any]:
    """一次取出某一组设置（如 "model."），键为去掉前缀后的短名。"""
    return {k[len(prefix):]: get_setting(db, k) for k in DEFAULTS if k.startswith(prefix)}


def set_setting(db: Session, key: str, value: Any, user_id: uuid.UUID | None) -> None:
    """写入设置（不提交）。未知的键抛出 KeyError。"""
    if key not in DEFAULTS:
        raise KeyError(key)
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value, updated_by=user_id))
    else:
        row.value = value
        row.updated_by = user_id
    db.flush()
