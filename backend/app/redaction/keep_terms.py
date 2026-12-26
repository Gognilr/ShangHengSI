"""术语记忆只保留不确定项；规则、词条、签约方与高置信识别始终优先。

安全边界（Q08 / P1-03）：
- 个人保留仅影响本人（user_id == task.owner_id）；
- 2 位及以上不同用户保留同一词仅在管理端产生“待审批共享候选”，未经管理员显式审批绝不跨用户生效；
- 管理员显式审批后（user_id IS NULL）按约定边界生效，撤销后新任务立即恢复默认遮盖；
- 启用的敏感词库与强规则（企业后缀、人名结构、格式化信息、金额、长数字等）始终优先于保留词。
"""
import uuid

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.base import utcnow
from app.db.models import KeepTerm, RedactionSuspect, RedactionTerm
from app.redaction import detect, parties as P, suspects as S
from app.security import crypto

SHARED_CANDIDATE_MIN_USERS = 2
SHARED_SCOPE_LABEL = '全员共享（不含敏感词与强规则）'


def is_strong_rule_protected(text: str) -> bool:
    """强规则保护：企业后缀、人名结构、格式化敏感信息、金额、长数字等绝不被保留词覆盖。"""
    cleaned = text.strip()
    if not cleaned:
        return True
    if P._EN_SUFFIX_RE.search(cleaned):
        return True
    if any(suffix in cleaned for suffix in (*P._BROAD_SUFFIXES, '股份有限公司', '有限责任公司', '有限公司')):
        return True
    if S._is_person_name(cleaned):
        return True
    if detect.find_formatted(cleaned) or detect.find_amounts(cleaned) or detect.find_persons(cleaned):
        return True
    if S._long_digit_candidates(cleaned, context=cleaned):
        return True
    return False


def eligible(text: str, reason: str) -> bool:
    """写入术语记忆前的企业后缀、人名结构与强规则判断。"""
    cleaned = text.strip()
    return (2 <= len(cleaned) <= 50 and S.default_category(cleaned, reason) in ('NAME', 'TERM')
            and not is_strong_rule_protected(cleaned)
            # derived_name 是已识别主体全称派生的字号，不能被术语记忆自动保留（V31Q-114 R6）
            and reason not in ('person_name', 'person_like', 'checksum_fail', 'derived_name'))


def blocked(db) -> set[str]:
    return {P.normalize(crypto.decrypt_text(blob)) for blob in db.scalars(
        select(RedactionTerm.term_enc).where(RedactionTerm.enabled.is_(True)))}


def is_protected(db, text: str) -> bool:
    """是否受启用敏感词库或强规则保护。"""
    return is_strong_rule_protected(text) or P.normalize(text) in blocked(db)


def effective(db, user_id: uuid.UUID) -> dict[str, str]:
    """仅返回本人保留行与管理员已显式审批的共享行（user_id IS NULL），并排除启用敏感词与强规则。"""
    rows = db.scalars(select(KeepTerm).where(or_(KeepTerm.user_id == user_id, KeepTerm.user_id.is_(None))))
    excluded = blocked(db)
    out: dict[str, str] = {}
    for row in rows:
        word = crypto.decrypt_text(row.term_enc)
        key = P.normalize(word)
        if key and key not in excluded and not is_strong_rule_protected(word):
            out[key] = word
    return out


def remember(db, task, user_id: uuid.UUID) -> None:
    """把用户保留原文的不确定项写入本人术语记忆。新写入的词的哈希累计在 task._remembered，供发起审核后提示并可撤销（V321-E-07）。"""
    from app.redaction import engine
    texts = engine.task_texts(db, task)
    excluded = blocked(db)
    for row in db.scalars(select(RedactionSuspect).where(RedactionSuspect.task_id == task.id,
                                                      RedactionSuspect.decision == 'ignore')):
        word = texts.get(row.loc, '')[row.char_start:row.char_end].strip()
        if eligible(word, row.reason) and P.normalize(word) not in excluded:
            digest = engine.term_hash(word)
            added = db.execute(insert(KeepTerm).values(id=uuid.uuid4(), term_hash=digest,
                       term_enc=crypto.encrypt_text(word), user_id=user_id, created_at=utcnow())
                       .on_conflict_do_nothing()).rowcount
            if added:
                task.__dict__.setdefault('_remembered', []).append(digest)
    db.flush()


def forget_personal(db, user_id, word: str) -> None:
    if user_id is None:
        return
    from app.redaction.engine import term_hash
    db.execute(delete(KeepTerm).where(KeepTerm.user_id == user_id, KeepTerm.term_hash == term_hash(word)))


def count_hits(db, user_id, hashes: set[str]) -> None:
    for digest in hashes:
        rows = list(db.scalars(select(KeepTerm).where(
            KeepTerm.term_hash == digest,
            or_(KeepTerm.user_id == user_id, KeepTerm.user_id.is_(None)),
        ).order_by(KeepTerm.id)))
        # V31Q-17：每个词每次解析只计一次；本人行优先，其次已审批共享行（绝不触碰其他用户个人行）。
        row = min(rows, key=lambda r: (r.user_id != user_id, r.user_id is not None)) if rows else None
        if row is not None:
            db.execute(update(KeepTerm).where(KeepTerm.id == row.id)
                       .values(hit_count=KeepTerm.hit_count + 1, last_hit_at=utcnow()))
