"""模型网关 —— 全系统唯一可以访问外网的模块（SPEC 5、11.1、11.7、17.4，设计 docs/design/M2.md 第七节）。

call_model() 依次执行：读取模型 → 调用上限检查 → 出口复检 → 发送（确认未送达或明确拒收时最多重试 2 次；送达不明、追问不重试）→ 每次尝试写一条 llm_calls。
- 出口复检对全部 messages 的 content 拼接后检查（9.8）；拦截时写一条 status=blocked、request_text 为空、
  block_reason 只含类别和位置的记录，然后抛出 GatewayError("BLOCKED")，不发送。
- 请求体：model、messages、temperature、max_tokens，json_mode 开启时加 response_format，再合并附加请求参数。
  附加请求参数不能覆盖 messages（否则可绕过出口复检），该键被忽略。
- llm_calls 用独立的数据库会话写入并立即提交：调用方回滚自己的事务时，外发记录仍然保留。
- 审核调用传 on_delta 时流式接收（V31-U5F-03），只改接收方式，上限、复检、记录与重试不变。
- API 密钥只出现在请求头中；写入 llm_calls 的文字中若出现密钥原文一律替换为 ***；日志只写记录 id、用途、状态、耗时。
- 记账（V351Q-21）：从 usage 读出命中缓存的 token，按内置价格表（llm/pricing.py）算好本次费用写入 llm_calls.cost。
- 余额对账（V351Q-21）：query_balance 用同一密钥只读查询模型接口主机上的账户余额，请求不含任何任务数据，
  不写 llm_calls，日志不写金额。
"""
import json
import logging
import re
import time
import threading
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import LlmCall, LlmModel, ReviewRun, Task
from app.db.base import utcnow
from app.llm import pricing, usage
from app.redaction.recheck import BlockReason, SpotGrant, bind_spot_grants, recheck, recheck_context
from app.security import crypto

logger = logging.getLogger("app.llm.gateway")

RETRY_DELAYS: tuple[float, ...] = (10, 30)  # SPEC 7.5：重试 2 次，间隔 10 秒、30 秒（测试中改为 0）
TRANSPORT: httpx.BaseTransport | None = None  # 测试中注入 httpx.MockTransport
_RESPONSE_KEEP_CHARS = 2000  # 出错时保留的返回内容长度
STREAM_TOTAL_SECONDS = 600
_RETRYABLE_STATUS = {425, 429}  # 明确拒绝过早请求、请求过频；408/409/5xx 不能证明未处理。
TEST_MESSAGE = "这是一条连接测试消息，不含任何业务数据。请只回复：OK"

MESSAGES = {
    "MODEL_UNAVAILABLE": "所选模型已停用，请换一个模型",
    "NOT_CONFIGURED": "模型尚未配置，请联系管理员",
    "CAP_REACHED": "已达本月调用上限，请联系管理员",
    "USER_CAP_REACHED": "已达今日个人调用上限，请明天再试或联系管理员",
    "BLOCKED": "出口复检发现未脱敏的信息，已拦截，未发送",
    "HTTP_ERROR": "模型服务调用失败",
    "TIMEOUT": "模型服务响应超时",
    "BAD_RESPONSE": "模型服务返回的内容无法识别",
    "NOT_SENT": "未建立或取得模型连接，本次未发送",
    "DELIVERY_UNKNOWN": "模型请求送达或完成状态不明，未自动重发，请核对发送记录与费用后再决定是否重试",
    "REVIEW_NOT_ACTIVE": "审核任务或轮次已失效，未发起本次模型调用",
    "TASK_NOT_ACTIVE": "任务不存在或不可访问，未发起本次模型调用",
}


def normalize_error_code(error_code: str | None, error_message: str | None = None) -> str | None:
    """将错误码规范化为受控枚举，兼容存量仅含中文 error_message 的旧记录。"""
    if error_code and error_code in MESSAGES:
        return error_code
    if not error_message:
        return error_code[:40] if error_code else None
    msg = error_message.strip()
    for code, label in MESSAGES.items():
        if msg.startswith(label):
            return code
    return "HTTP_ERROR"


def error_summary_for(error_code: str | None, error_message: str | None = None) -> str | None:
    """返回给常规管理/审计接口的规范化错误摘要，绝不透出自由文本异常或上游回显。"""
    code = normalize_error_code(error_code, error_message)
    if not code:
        return None
    return MESSAGES.get(code, MESSAGES["HTTP_ERROR"])


def read_call_request_text(call: LlmCall, *, key: bytes | None = None) -> str | None:
    """解密读取外发请求正文；已清理记录恒返回 None，过渡期兼容尚未迁移的旧明文行。"""
    if call.body_cleared_at is not None:
        return None
    if call.request_text_enc is not None:
        return crypto.decrypt_text(call.request_text_enc, key=key)
    return call.request_text


def read_call_response_text(call: LlmCall, *, key: bytes | None = None) -> str | None:
    """解密读取外发响应正文；已清理记录恒返回 None，过渡期兼容尚未迁移的旧明文行。"""
    if call.body_cleared_at is not None:
        return None
    if call.response_text_enc is not None:
        return crypto.decrypt_text(call.response_text_enc, key=key)
    return call.response_text


def migrate_legacy_outbound_bodies(
    db: Session, *, batch_size: int = 200, key: bytes | None = None
) -> dict[str, int]:
    """分批将遗留明文 llm_calls 正文加密并校验后清空旧明文列；支持中断后幂等重试。

    - status='sent'：加密 request_text/response_text，逐条解密校验一致性后再清空明文列。
    - status in ('blocked', 'error')：不保留正文，补齐 request_chars 与规范化 error_code 后清空明文列。
    """
    from sqlalchemy import or_

    if not 1 <= batch_size <= 500:
        raise ValueError("迁移批次须为 1–500")
    stats = {"encrypted": 0, "stripped": 0, "batches": 0}
    while True:
        rows = list(
            db.scalars(
                select(LlmCall)
                .where(or_(LlmCall.request_text.is_not(None), LlmCall.response_text.is_not(None)))
                .order_by(LlmCall.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
            )
        )
        if not rows:
            break
        for row in rows:
            if row.status == "sent":
                if row.request_text is not None:
                    plain_req = row.request_text
                    if row.request_chars == 0:
                        row.request_chars = len(plain_req)
                    if row.request_text_enc is None:
                        enc_req = crypto.encrypt_text(plain_req, key=key)
                        if crypto.decrypt_text(enc_req, key=key) != plain_req:
                            raise RuntimeError("外发请求正文加密校验失败")
                        row.request_text_enc = enc_req
                    row.request_text = None
                if row.response_text is not None:
                    plain_resp = row.response_text
                    if row.response_text_enc is None:
                        enc_resp = crypto.encrypt_text(plain_resp, key=key)
                        if crypto.decrypt_text(enc_resp, key=key) != plain_resp:
                            raise RuntimeError("外发响应正文加密校验失败")
                        row.response_text_enc = enc_resp
                    row.response_text = None
                stats["encrypted"] += 1
            else:
                if row.status == "error":
                    if row.request_text is not None and row.request_chars == 0:
                        row.request_chars = len(row.request_text)
                    row.error_code = normalize_error_code(row.error_code, row.error_message)
                    row.error_message = error_summary_for(row.error_code, row.error_message)
                else:
                    row.request_chars = 0
                    row.error_code = "BLOCKED"
                    row.error_message = None
                row.request_text = None
                row.response_text = None
                row.request_text_enc = None
                row.response_text_enc = None
                stats["stripped"] += 1
        db.commit()
        stats["batches"] += 1
    return stats


@dataclass
class ModelResult:
    content: str
    model_name: str
    tokens_in: int
    tokens_out: int
    duration_ms: int
    llm_call_id: int


class GatewayError(Exception):
    def __init__(self, code: str, message: str | None = None, *, reasons: list[BlockReason] | None = None,
                 llm_call_id: int | None = None, detail: str | None = None, items: list[dict] | None = None):
        super().__init__(message or MESSAGES.get(code, code))
        self.code = code
        self.reasons = reasons or []
        self.llm_call_id = llm_call_id
        self.items = items or []
        # 模型服务返回的出错原因（已去掉密钥）。只在设置页“测试连接”中给管理员看，不写日志（M8-05）
        self.detail = detail


@dataclass
class _Config:
    base_url: str
    api_key: str
    name: str
    temperature: float
    max_tokens: int
    timeout_s: float
    json_mode: bool
    extra_params: dict = field(default_factory=dict)
    monthly_call_cap: int = 0
    id: int | None = None
    chunk_chars: int = 60000


def load_model(db: Session, model_id: int) -> _Config:
    model = db.get(LlmModel, model_id)
    if model is None or not model.enabled:
        raise GatewayError("MODEL_UNAVAILABLE")
    return _Config(
        id=model.id, base_url=model.base_url.strip(), api_key=crypto.decrypt_text(model.api_key_enc),
        name=model.model_name.strip(), temperature=float(model.temperature), max_tokens=model.max_tokens,
        timeout_s=model.timeout_s, json_mode=model.json_mode, extra_params=model.extra_params,
        monthly_call_cap=model.monthly_call_cap, chunk_chars=model.chunk_chars,
    )


def format_reasons(reasons: list[BlockReason]) -> str:
    """拦截原因的文字形式：只有类别和位置，如 “MAP@120；PHONE@356”。"""
    return "；".join(f"{r.category}@{r.position}" for r in reasons)


# 拦截原因的中文说明（V31-U5F-02）：给用户看，只有类别和次数
REASON_LABELS = {
    "MAP": "本任务已替换的内容在别处仍是原文", "TERM": "公司词库：敏感词未替换", "AMOUNT": "金额未替换", "PHONE": "电话未替换",
    "EMAIL": "邮箱未替换", "ACCOUNT": "账号未替换", "IDNO": "证件号未替换", "SWIFT": "银行代码未替换",
    "URL": "网址未替换", "IM": "联系方式未替换", "POSTCODE": "邮编未替换", "REFNO": "编号未替换",
    "PERSON": "人名未替换", "ADDR": "地址未替换", "INVISIBLE": "含不可见字符",
}


def describe_reasons(reasons: list[BlockReason], text: str = "") -> str:
    """概括类别和次数，只从行首标记提取原文节点编号。"""
    counts: dict[str, int] = {}
    for r in reasons:
        label = REASON_LABELS.get(r.category, "未脱敏的信息")
        counts[label] = counts.get(label, 0) + 1
    summary = "、".join(f"{label} {n} 处" for label, n in counts.items())
    locations = {}
    for reason in reasons if text else ():
        start = text.rfind("\n", 0, reason.position) + 1
        marker = re.match(r"(?:⟦(F\d+(?:-[A-Z]+\d+)+)⟧|\[(F\d+(?:-[A-Z]+\d+)+)\] )", text[start:reason.position])
        if marker:
            loc = marker[1] or marker[2]
            locations[loc] = None
    rule_refs = sorted({ref for reason in reasons for ref in reason.rule_refs})
    if rule_refs:
        summary += '。请有权限的管理员在「设置 → 脱敏」按规则编号核对：' + '；'.join(rule_refs[:3])
        if len(rule_refs) > 3:
            summary += f'（另有 {len(rule_refs)-3} 条）'
    if locations:
        summary += "，原文位置 " + "、".join(list(locations)[:5])
    return summary


ASSIST_TITLES = {"chat": "智能助手", "meeting": "会议纪要", "translate": "翻译"}
REVIEW_TITLE = "文件审核"


class _Recorder:
    """用独立会话写 llm_calls 并立即提交。"""

    def __init__(self, db: Session, api_key: str, base: dict):
        self.bind = db.get_bind()
        self.api_key = api_key
        self.base = base

    def _clean(self, text: str | None) -> str | None:
        if text is None or not self.api_key:
            return text
        return text.replace(self.api_key, "***")

    def write(self, **fields) -> int:
        status = fields.get("status")
        raw_req = self._clean(fields.pop("request_text", None))
        raw_resp = self._clean(fields.pop("response_text", None))
        raw_err_msg = self._clean(fields.pop("error_message", None))
        raw_err_code = fields.pop("error_code", None)

        if status == "sent":
            fields["request_chars"] = len(raw_req) if raw_req else 0
            fields["request_text"] = None
            fields["response_text"] = None
            fields["request_text_enc"] = crypto.encrypt_text(raw_req) if raw_req is not None else None
            fields["response_text_enc"] = crypto.encrypt_text(raw_resp) if raw_resp is not None else None
            fields["error_code"] = None
            fields["error_message"] = None
        elif status == "error":
            # 失败记录仅保留请求字数与规范化错误码/短语，不落库请求正文与上游原始回显正文（PRD-A03 / P1-05）。
            fields["request_chars"] = len(raw_req) if raw_req else 0
            fields["request_text"] = None
            fields["response_text"] = None
            fields["request_text_enc"] = None
            fields["response_text_enc"] = None
            code = normalize_error_code(raw_err_code, raw_err_msg)
            fields["error_code"] = code
            # 保留受控中文消息（如含 HTTP 状态码或异常类型名，绝不含上游回显正文）
            if raw_err_msg and code and raw_err_msg.startswith(MESSAGES.get(code, "")):
                fields["error_message"] = raw_err_msg[:120]
            else:
                fields["error_message"] = error_summary_for(code, raw_err_msg)
        else:
            # blocked 拦截记录零正文，仅保留 block_reason（类别与位置）。
            fields["request_chars"] = 0
            fields["request_text"] = None
            fields["response_text"] = None
            fields["request_text_enc"] = None
            fields["response_text_enc"] = None
            fields["error_code"] = "BLOCKED"
            fields["error_message"] = None

        with Session(bind=self.bind) as s:
            base = dict(self.base)
            if base.get("purpose") == "assist" and base.get("task_id") is not None:
                from sqlalchemy import select
                from app.db.models import Task
                # 与会话删除使用同一任务行锁：删除中或删除后落下的调用记录不能重新留下标题。
                task = s.scalar(select(Task).where(Task.id == base["task_id"]).with_for_update())
                # 会话标题取自用户第一句原话或会议主题，未脱敏；外发记录只写用途（V31Q-113）。
                base["task_title"] = ASSIST_TITLES.get(task.purpose, "智能助手") if task is not None else None
                if fields.get("restore_enc") is not None:
                    from sqlalchemy import exists
                    from app.db.models import TaskFile
                    if task is None or task.owner_id != base["user_id"] or s.scalar(select(exists().where(
                        TaskFile.task_id == task.id, TaskFile.original_deleted_at.is_not(None)
                    ))):
                        fields["restore_enc"] = None
            elif base.get("task_id") is not None:
                # 审核任务的主文件名常含对方公司名，管理员只应看到脱敏后的外发内容：同样只写用途（V31Q-115）
                base["task_title"] = REVIEW_TITLE
            row = LlmCall(**base, **fields)
            s.add(row)
            s.commit()
            return row.id


def _admit_review_dispatch(db: Session, *, run_id: uuid.UUID | None, task_id: uuid.UUID | None,
                           user_id: uuid.UUID | None, model_id: int | None) -> None:
    """每一次审核发送的准入点是此独立事务提交，不是打开网络连接或对方确认收到。

    先锁任务、再锁轮次，使删除、策略/状态变更与准入有明确先后。提交后不持锁等待网络；
    已获准的一次尝试不能事后撤回，后续尝试（含重试、分段）必须重新取得准入。
    """
    inactive = "审核任务或轮次已失效，未发起本次模型调用"
    if run_id is None or task_id is None or user_id is None:
        raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
    with Session(bind=db.get_bind()) as audit, audit.begin():
        task = audit.execute(select(Task.kind, Task.purpose, Task.policy, Task.status, Task.latest_run_id,
                                    Task.material_version).where(Task.id == task_id, Task.owner_id == user_id)
                             .with_for_update(read=True)).one_or_none()
        if task is None:
            raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
        if task.policy != "ai":
            raise GatewayError("BLOCKED", "当前任务禁止外发，未发起本次模型调用")
        reviewing = ((task.kind == "review" and task.status == "reviewing")
                     or (task.kind == "assistant" and task.purpose == "chat"
                         and task.status in ("active", "awaiting_confirm")))
        if not reviewing or task.latest_run_id != run_id:
            raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
        run = audit.scalar(select(ReviewRun).where(ReviewRun.id == run_id, ReviewRun.task_id == task_id,
                           ReviewRun.created_by == user_id, ReviewRun.status == "running").with_for_update())
        if (run is None or (run.model_id is not None and run.model_id != model_id)
                or (run.material_version is not None and run.material_version != task.material_version)):
            raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
        # 没有计数器的旧轮同样需通过身份/状态校验；不得凭空补写旧回执。
        if run.receipt is not None and not isinstance(run.receipt, dict):
            raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
        if run.receipt is not None and "dispatches" in run.receipt:
            count = run.receipt["dispatches"]
            if type(count) is not int or count < 0:
                raise GatewayError("REVIEW_NOT_ACTIVE", inactive)
            run.receipt = {**run.receipt, "dispatches": count + 1}


def _build_body(cfg: _Config, messages: list[dict], json_mode: bool) -> dict:
    body: dict = {"model": cfg.name, "messages": messages, "temperature": cfg.temperature,
                  "max_tokens": cfg.max_tokens}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    for key, value in cfg.extra_params.items():
        if key != "messages":  # 不允许替换已通过出口复检的消息
            body[key] = value
    return body


def _parse_response(resp: httpx.Response) -> tuple[str, pricing.Usage]:
    data = resp.json()
    message = data["choices"][0]["message"]
    content = message["content"]
    if not isinstance(content, str):
        raise ValueError("content")
    use = pricing.parse_usage(data.get("usage"))
    if isinstance(message.get("reasoning_content"), str) and message["reasoning_content"]:
        use.thinking = True  # 思考模式输出另有单价的型号按此计价
    return content, use


def _cost_fields(cfg: _Config, use: pricing.Usage) -> dict:
    return {"tokens_in": use.tokens_in, "tokens_out": use.tokens_out, "tokens_cached": use.tokens_cached,
            "cost": pricing.call_cost(cfg.base_url, cfg.name, use, utcnow())}


def call_model(db: Session, *, model_id: int, purpose: str, messages: list[dict],
               user_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None,
               task_title: str | None = None, run_id: uuid.UUID | None = None,
               json_mode: bool | None = None, timeout_s: float | None = None,
               retry: bool = True, on_send=None, on_delta=None, on_content=None, on_attempt=None,
               on_admitted=None, compare_material: tuple[str, ...] | None = None) -> ModelResult:
    """on_send：审核每次尝试前检查分段停止信号；on_admitted：本次调用首次获准后才更新审核进度。
    on_delta：给出时流式接收回复，以本次尝试累计收到的字数回调（审核中“已收到约 n 字”，V31-U5F-03）；
    上限检查、出口复检、记录与重试和非流式完全相同。"""
    return _call_config(db, cfg=load_model(db, model_id), purpose=purpose, messages=messages,
                        user_id=user_id, task_id=task_id, task_title=task_title, run_id=run_id,
                        json_mode=json_mode, timeout_s=timeout_s, retry=retry,
                        on_send=on_send, on_delta=on_delta, on_content=on_content, on_attempt=on_attempt,
                        on_admitted=on_admitted, compare_material=compare_material)


def _refuse_local_only(db: Session, task_id: uuid.UUID | None, user_id: uuid.UUID | None) -> None:
    """外发策略为不外发的任务一律不调用模型，不论用途（V31Q-114：原先只在助手用途检查，审核与追问靠调用方）。"""
    # worker 会话可能保留旧 Task，直接查询策略列以获取当前已提交值。
    if task_id is None:
        return  # 没有任务上下文的连接测试不要求任务。
    query = select(Task.policy).where(Task.id == task_id)
    if user_id is not None:
        query = query.where(Task.owner_id == user_id)
    policy = db.scalar(query)
    if policy is None:
        raise GatewayError("TASK_NOT_ACTIVE", "任务不存在或不可访问，未发起本次模型调用")
    if policy != "ai":
        raise GatewayError("BLOCKED", "当前任务禁止外发，未发起本次模型调用")


def precheck(db: Session, *, model_id: int, purpose: str, messages: list[dict], user_id: uuid.UUID | None = None,
             task_id: uuid.UUID | None = None, task_title: str | None = None, run_id: uuid.UUID | None = None) -> None:
    """只做出口复检、不发送：分段审核在发出任何一段之前先查全部分段，任一段命中即整轮不发（V31-U5F-01）。
    拦截与网关发送前的复检相同：记一条 blocked 的 llm_calls 并抛出 GatewayError("BLOCKED")。真正发送时网关仍会再复检。"""
    _refuse_local_only(db, task_id, user_id)
    cfg = load_model(db, model_id)
    ctx = recheck_context(db, task_id, run_id=run_id)
    reasons = recheck("\n".join(m["content"] for m in messages), real_values=ctx.real_values, terms=ctx.terms,
                      placeholders=ctx.placeholders, kept=ctx.kept, term_refs=ctx.term_refs,
                      spans=getattr(messages, "spans", None))
    if reasons:
        recorder = _Recorder(db, cfg.api_key, {"user_id": user_id, "task_id": task_id, "task_title": task_title,
                                               "run_id": run_id, "purpose": purpose, "model_id": cfg.id,
                                               "model_name": cfg.name[:100]})
        call_id = recorder.write(status="blocked", request_text=None, block_reason=format_reasons(reasons))
        logger.warning("llm_call %s 出口复检拦截（发送前预检） purpose=%s 命中=%s", call_id, purpose, len(reasons))
        raise _blocked_request(db, purpose, task_id, messages, reasons, call_id)
    if task_id is not None and run_id is not None:
        bind_spot_grants(db, task_id, run_id, [g for g in ctx.kept if isinstance(g, SpotGrant)])


def _blocked_request(db, purpose, task_id, messages, reasons, call_id):
    from app.redaction.leaks import review_items
    items = review_items(db, task_id, messages, reasons) if purpose == "review" and task_id is not None else []
    return GatewayError("BLOCKED", reasons=reasons, llm_call_id=call_id, items=items)


def _call_config(
    db: Session,
    *,
    cfg: _Config,
    purpose: str,
    messages: list[dict],
    user_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    task_title: str | None = None,
    run_id: uuid.UUID | None = None,
    json_mode: bool | None = None,
    timeout_s: float | None = None,
    retry: bool = True,
    on_send=None,
    on_delta=None,
    on_content=None,
    on_attempt=None,
    on_admitted=None,
    compare_material: tuple[str, ...] | None = None,
) -> ModelResult:
    """调用模型。成功返回 ModelResult；失败抛出 GatewayError（code 见 MESSAGES）。

    timeout_s 覆盖设置中的超时（追问固定 120 秒，SPEC 13）；retry=False 时失败不重试（追问由用户手动重试）。
    """
    if purpose not in ("review", "chat", "test", "assist", "bid"):
        raise ValueError("purpose")
    _refuse_local_only(db, task_id, user_id)
    if compare_material is not None and (
        purpose != "assist" or json_mode is not True or task_id is None or not compare_material
        or len(messages) < 2 or messages[1]["role"] != "user"
        or any(block not in messages[1]["content"] for block in compare_material)
    ):
        raise ValueError("compare_material")
    if purpose == "assist":
        retry = False  # 比价由用户手动重试，不能因 JSON 对齐失败或网络错误重复计费。
    if not all(isinstance(m.get("content"), str) and isinstance(m.get("role"), str) for m in messages):
        raise ValueError("messages")
    if not (cfg.base_url and cfg.api_key and cfg.name):
        raise GatewayError("NOT_CONFIGURED")
    if timeout_s is not None:
        cfg.timeout_s = float(timeout_s)
    recorder = _Recorder(db, cfg.api_key, {"user_id": user_id, "task_id": task_id, "task_title": task_title,
                                           "run_id": run_id, "purpose": purpose, "model_id": cfg.id, "model_name": cfg.name[:100]})

    # 1. 调用上限：共用月度、个人每日的只读检查。
    reached = usage.cap_reached(db, user_id, purpose, cfg.id)
    if reached:
        raise GatewayError(reached)

    # 2. 出口复检
    ctx = recheck_context(db, task_id, run_id=run_id)
    reasons = recheck("\n".join(m["content"] for m in messages), real_values=ctx.real_values, terms=ctx.terms,
                      placeholders=ctx.placeholders, kept=ctx.kept, term_refs=ctx.term_refs,
                      spans=getattr(messages, "spans", None))
    if reasons:
        call_id = recorder.write(status="blocked", request_text=None, block_reason=format_reasons(reasons))
        logger.warning("llm_call %s 出口复检拦截 purpose=%s 命中=%s", call_id, purpose, len(reasons))
        raise _blocked_request(db, purpose, task_id, messages, reasons, call_id)
    if task_id is not None and run_id is not None:
        bind_spot_grants(db, task_id, run_id, [g for g in ctx.kept if isinstance(g, SpotGrant)])

    # 3. 发送，失败重试
    body = _build_body(cfg, messages, cfg.json_mode if json_mode is None else json_mode)
    if purpose == "assist":
        body["stream"] = False
        on_delta = None
        if json_mode is True:
            body["response_format"] = {"type": "json_object"}
    elif on_delta is not None:
        body["stream"], body["stream_options"] = True, {"include_usage": True}
    request_text = json.dumps(body, ensure_ascii=False)
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
    last: GatewayError | None = None
    for attempt in range(len(RETRY_DELAYS) + 1 if retry else 1):
        if attempt:
            time.sleep(RETRY_DELAYS[attempt - 1])
        if on_attempt is not None:
            on_attempt()
        _refuse_local_only(db, task_id, user_id)
        if on_send is not None and (attempt == 0 or purpose == "review"):
            on_send()
        if purpose == "review":
            _admit_review_dispatch(db, run_id=run_id, task_id=task_id, user_id=user_id, model_id=cfg.id)
        if attempt == 0 and on_admitted is not None:
            on_admitted()
        restore_enc = None
        if purpose in ("review", "chat") and task_id is not None:
            from app.redaction.engine import map_snapshot
            restore_enc = map_snapshot(db, task_id, "\n".join(m["content"] for m in messages if m["role"] == "user"))
        elif compare_material is not None:
            # 比价只冻结实际发出的所选文件块；不复制历史对话、提问或知识库代号。
            from app.redaction.engine import map_snapshot
            restore_enc = map_snapshot(db, task_id, "\n".join(compare_material))
        started = time.monotonic()
        outcome = _send_once(cfg, url, headers, request_text, on_delta, on_content) if on_content is not None else _send_once(cfg, url, headers, request_text, on_delta)
        duration = int((time.monotonic() - started) * 1000)
        if isinstance(outcome, _Failure):
            err = outcome.error
            err.llm_call_id = recorder.write(status="error", request_text=request_text, response_text=None,
                                             error_code=err.code, error_message=str(err), duration_ms=duration)
            logger.error("llm_call %s 失败 purpose=%s 错误=%s 第 %s 次", err.llm_call_id, purpose, err.code,
                         attempt + 1)
            last = err
            if not outcome.retry:
                break
            continue
        content, use = outcome
        call_id = recorder.write(status="sent", request_text=request_text, response_text=content,
                                 duration_ms=duration, restore_enc=restore_enc, **_cost_fields(cfg, use))
        logger.info("llm_call %s 已发送 purpose=%s 耗时=%sms", call_id, purpose, duration)
        return ModelResult(content, cfg.name, use.tokens_in, use.tokens_out, duration, call_id)
    assert last is not None
    raise last


@dataclass
class _Failure:
    error: GatewayError
    retry: bool
    response_text: str | None = None


def _unknown_delivery() -> _Failure:
    # 请求可能已被对方接收或计费。只记录受控类别，不凭部分响应猜测结果或费额。
    return _Failure(GatewayError("DELIVERY_UNKNOWN"), False)


def _transport_failure(exc: httpx.HTTPError, *, response_started: bool) -> _Failure:
    # 没有响应本身不能证明没发；只接受连接建立/取连接阶段的明确失败。
    if not response_started and isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)):
        return _Failure(GatewayError("NOT_SENT", f"{MESSAGES['NOT_SENT']}（{type(exc).__name__}）"), True)
    return _unknown_delivery()


def _status_failure(resp: httpx.Response, cfg: _Config) -> _Failure:
    # 只有完整收到的明确拒收响应才可沿用有限重试。网关 5xx 等可能在模型处理后产生。
    detail = _error_detail(resp.text, cfg.api_key)
    if resp.status_code >= 500 or resp.status_code in {408, 409}:
        return _Failure(GatewayError("DELIVERY_UNKNOWN", detail=detail), False)
    return _Failure(GatewayError("HTTP_ERROR", f"{MESSAGES['HTTP_ERROR']}（HTTP {resp.status_code}）",
                                 detail=detail), resp.status_code in _RETRYABLE_STATUS)


def _send_once(cfg: _Config, url: str, headers: dict, request_text: str,
               on_delta=None, on_content=None) -> tuple[str, pricing.Usage] | _Failure:
    """发送一次。按连接、响应及终帧证据判定是否允许重试，而不是只看是否超时。"""
    if on_delta is not None:
        return _send_stream(cfg, url, headers, request_text, on_delta, on_content)
    response_started = False
    try:
        with httpx.Client(timeout=cfg.timeout_s, transport=TRANSPORT, trust_env=False,
                          follow_redirects=False) as client:
            with client.stream("POST", url, content=request_text.encode("utf-8"), headers=headers) as resp:
                response_started = True
                resp.read()
                if resp.status_code != 200:
                    return _status_failure(resp, cfg)
                return _parse_response(resp)
    except httpx.HTTPError as exc:
        return _transport_failure(exc, response_started=response_started)
    except (ValueError, KeyError, IndexError, TypeError):
        return _unknown_delivery()


def _send_stream(cfg: _Config, url: str, headers: dict, request_text: str,
                 on_delta, on_content=None) -> tuple[str, pricing.Usage] | _Failure:
    """流式发送一次（审核用）：失败分类与 _send_once 相同。服务端忽略 stream、直接返回整段 JSON（application/json）时按普通回复解析。
    两段数据之间超过 cfg.timeout_s 或总时长超过 max(STREAM_TOTAL_SECONDS, cfg.timeout_s) 记为超时。"""
    parts: list[str] = []
    usage_acc: dict = {}
    thought = False
    received = 0
    started = time.monotonic()

    def notify(n: int) -> None:  # 进度回调失败不能影响发送与记录
        try:
            on_delta(n)
        except Exception:
            logger.warning("流式进度回调失败（已忽略）")

    total_s = max(STREAM_TOTAL_SECONDS, cfg.timeout_s)
    response_started = False
    try:
        with httpx.Client(timeout=cfg.timeout_s, transport=TRANSPORT, trust_env=False,
                          follow_redirects=False) as client:
            with client.stream("POST", url, content=request_text.encode("utf-8"), headers=headers) as resp:
                response_started = True
                if resp.status_code != 200:
                    resp.read()
                    return _status_failure(resp, cfg)
                if "application/json" in resp.headers.get("content-type", ""):
                    resp.read()
                    try:
                        content, use = _parse_response(resp)
                    except (ValueError, KeyError, IndexError, TypeError):
                        return _unknown_delivery()
                    notify(len(content))
                    if on_content is not None:
                        on_content(content)
                    return content, use
                complete = False
                pending: list[str] = []
                lines = resp.iter_lines()
                for line in lines:
                    if time.monotonic() - started > total_s:
                        return _unknown_delivery()
                    if line.startswith("data:"):
                        pending.append(line[5:].lstrip(" "))
                        continue
                    if line or not pending:
                        continue
                    data, pending = "\n".join(pending), []
                    if data == "[DONE]":
                        complete = True
                        break
                    payload = json.loads(data)
                    if not isinstance(payload, dict) or "error" in payload:
                        raise ValueError("event")
                    pricing.merge_usage(usage_acc, payload.get("usage"))
                    for choice in payload.get("choices") or []:
                        delta = choice.get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            if not isinstance(piece, str):
                                raise ValueError("content")
                            parts.append(piece)
                            if on_content is not None:
                                on_content(piece)
                            received += len(piece)
                            notify(received)
                        # 推理模型先流式输出思考内容（测试机实测约 2 分钟）：只计字数让用户看到在出字，不保存、不记录
                        thinking = delta.get("reasoning_content")
                        if isinstance(thinking, str) and thinking:
                            thought = True
                            received += len(thinking)
                            notify(received)
                        if choice.get("finish_reason") is not None:
                            complete = True  # 继续读到 [DONE]，用量常在最后一个事件中
                if not complete:
                    return _unknown_delivery()
    except httpx.HTTPError as exc:
        return _transport_failure(exc, response_started=response_started)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return _unknown_delivery()
    try:
        use = pricing.parse_usage(usage_acc)
    except (ValueError, TypeError):
        return _unknown_delivery()
    use.thinking = use.thinking or thought
    return "".join(parts), use


_DETAIL_MAX = 300
_KEY_LIKE = re.compile(r"\b(?:sk|key|token)-[A-Za-z0-9_\-]{6,}", re.IGNORECASE)


def _error_detail(text: str | None, api_key: str) -> str | None:
    """取 OpenAI 兼容格式的 error.message（取不到时用返回内容开头），去掉密钥与类似密钥的串、合并空白，截断。"""
    if not text:
        return None
    try:
        data = json.loads(text)
        err = data.get("error") if isinstance(data, dict) else None
        msg = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else None
    except ValueError:
        msg = None
    msg = msg if isinstance(msg, str) and msg.strip() else text
    if api_key:
        msg = msg.replace(api_key, "***")
    msg = _KEY_LIKE.sub("***", " ".join(msg.split()))
    return msg[:_DETAIL_MAX] or None


STRUCTURED_MESSAGE = '请只输出以下 JSON，不要添加其他文字：{"ok": true, "items": [{"n": 1}, {"n": 2}]}'


def test_config(db: Session, cfg: _Config, user_id: uuid.UUID | None, *, structured: bool) -> ModelResult:
    """固定测试消息同样经出口复检与记录；不受业务调用上限限制。"""
    result = _call_config(db, cfg=cfg, purpose="test", user_id=user_id, retry=False,
                          messages=[{"role": "user", "content": STRUCTURED_MESSAGE if structured else TEST_MESSAGE}],
                          json_mode=cfg.json_mode if structured else False)
    if structured:
        content = result.content.strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*\n?", "", content, count=1, flags=re.IGNORECASE)
            content = re.sub(r"\s*```$", "", content)
        try:
            data = json.loads(content)
            valid = (isinstance(data, dict) and set(data) == {"ok", "items"} and data["ok"] is True
                     and isinstance(data["items"], list) and len(data["items"]) == 2
                     and all(isinstance(item, dict) and set(item) == {"n"} and type(item["n"]) is int
                             and item["n"] == n for item, n in zip(data["items"], (1, 2))))
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise GatewayError("BAD_RESPONSE", llm_call_id=result.llm_call_id)
    return result


test_config.__test__ = False


def stream_model(db: Session, *, model_id: int, purpose: str, messages: list[dict], on_delta,
                 user_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None,
                 task_title: str | None = None, json_mode: bool = False) -> ModelResult:
    """助手 SSE 发送唯一入口：上限、整包复检、单次发送、独立记录；流式失败不重试。"""
    if purpose != "assist":
        raise ValueError("purpose")
    if not messages or not all(isinstance(m.get("content"), str) and m.get("role") in ("system", "user", "assistant") for m in messages):
        raise ValueError("messages")
    _refuse_local_only(db, task_id, user_id)
    cfg = load_model(db, model_id)
    if not (cfg.base_url and cfg.api_key and cfg.name):
        raise GatewayError("NOT_CONFIGURED")
    reached = usage.cap_reached(db, user_id, purpose, cfg.id)
    if reached:
        raise GatewayError(reached)
    recorder = _Recorder(db, cfg.api_key, {"user_id": user_id, "task_id": task_id, "task_title": task_title,
                                          "purpose": purpose, "model_id": cfg.id, "model_name": cfg.name[:100]})
    ctx = recheck_context(db, task_id)
    reasons = recheck("\n".join(m["content"] for m in messages), real_values=ctx.real_values,
                      terms=ctx.terms, placeholders=ctx.placeholders, kept=ctx.kept, term_refs=ctx.term_refs,
                      spans=getattr(messages, "spans", None))
    if reasons:
        cid = recorder.write(status="blocked", request_text=None, block_reason=format_reasons(reasons))
        logger.warning("llm_call %s 出口复检拦截 purpose=assist 命中=%s", cid, len(reasons))
        raise GatewayError("BLOCKED", reasons=reasons, llm_call_id=cid)
    body = _build_body(cfg, messages, json_mode)
    body["stream"], body["stream_options"] = True, {"include_usage": True}
    request_text = json.dumps(body, ensure_ascii=False)
    started = last_received = time.monotonic()
    parts, usage_acc, thought = [], {}, False
    complete, stopped, pending = False, False, []

    def event(data):
        nonlocal complete, stopped, thought
        if data == "[DONE]":
            complete = True
            return False
        payload = json.loads(data)
        if not isinstance(payload, dict) or "error" in payload:
            raise ValueError("event")
        pricing.merge_usage(usage_acc, payload.get("usage"))
        choices = payload.get("choices")
        if not isinstance(choices, list):
            raise ValueError("choices")
        if choices:
            choice = choices[0]
            delta = choice.get("delta") or {}
            if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
                thought = True
            content = delta.get("content")
            if content is not None:
                if not isinstance(content, str):
                    raise ValueError("content")
                parts.append(content)
                if on_delta(content) is False:
                    stopped = True
                    return False
            if choice.get("finish_reason") is not None:
                complete = True
        return True

    error = None
    deadline_hit = threading.Event()
    deadline_timer = None
    _refuse_local_only(db, task_id, user_id)
    try:
        with httpx.Client(timeout=min(cfg.timeout_s, STREAM_TOTAL_SECONDS), transport=TRANSPORT, trust_env=False,
                          follow_redirects=False) as client:
            with client.stream("POST", cfg.base_url.rstrip("/") + "/chat/completions",
                               headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
                               content=request_text.encode("utf-8")) as response:
                if response.status_code != 200:
                    raise GatewayError("HTTP_ERROR")

                def expire():
                    deadline_hit.set()
                    try:
                        response.close()
                    except Exception:
                        pass  # 只用于唤醒阻塞读取，不记录响应或异常原文。

                deadline_timer = threading.Timer(max(0, STREAM_TOTAL_SECONDS - (time.monotonic() - started)), expire)
                deadline_timer.daemon = True
                deadline_timer.start()
                for line in response.iter_lines():
                    now = time.monotonic()
                    if deadline_hit.is_set() or now - started >= STREAM_TOTAL_SECONDS or now - last_received > cfg.timeout_s:
                        raise GatewayError("TIMEOUT")
                    last_received = now
                    if line.startswith("data:"):
                        pending.append(line[5:].lstrip(" "))
                    elif not line and pending:
                        data, pending = "\n".join(pending), []
                        if not event(data):
                            break
                if pending and not stopped:
                    event("\n".join(pending))
                if not (complete or stopped):
                    raise GatewayError("BAD_RESPONSE")
    except httpx.TimeoutException:
        error = GatewayError("TIMEOUT")
    except httpx.HTTPError:
        error = GatewayError("HTTP_ERROR")
    except GatewayError as exc:
        error = exc
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        error = GatewayError("BAD_RESPONSE")
    except Exception:
        # 消费方写库失败也必须留下本次已开始的外发记录，再交 worker 统一收尾。
        error = GatewayError("HTTP_ERROR")
    finally:
        if deadline_timer is not None:
            deadline_timer.cancel()
    if deadline_hit.is_set():
        error = GatewayError("TIMEOUT")
    duration = int((time.monotonic() - started) * 1000)
    content = "".join(parts)
    try:
        use = pricing.parse_usage(usage_acc)
    except (ValueError, TypeError):
        use, error = pricing.Usage(), error or GatewayError("BAD_RESPONSE")
    use.thinking = use.thinking or thought
    # 中途出错的流式调用厂商同样按已用 token 计费，费用照记；失败记录不保存正文，统计只计 sent。
    cid = recorder.write(status="error" if error else "sent", request_text=request_text,
                         response_text=None if error else content,
                         duration_ms=duration, **_cost_fields(cfg, use),
                         **({"error_code": error.code, "error_message": str(error)} if error else {}))
    logger.info("llm_call %s 流式结束 purpose=assist 状态=%s 耗时=%sms", cid, "error" if error else "sent", duration)
    if error:
        error.llm_call_id = cid
        raise error
    return ModelResult(content, cfg.name, use.tokens_in, use.tokens_out, duration, cid)


# 余额对账（V351Q-21）：价格表 balance 字段对应的查询路径（各家官方文档）
BALANCE_PATHS = {"deepseek": "/user/balance", "moonshot": "/v1/users/me/balance"}


def query_balance(base_url: str, api_key: str, kind: str) -> Decimal:
    """查询账户可用余额（元）。只访问模型接口地址的同一主机，请求只有密钥、没有任何任务数据。
    失败抛出 GatewayError（HTTP_ERROR / TIMEOUT / BAD_RESPONSE）；不写 llm_calls，余额不写日志。"""
    parts = urlsplit(base_url.strip())
    url = f"{parts.scheme}://{parts.netloc}{BALANCE_PATHS[kind]}"
    try:
        with httpx.Client(timeout=15, transport=TRANSPORT, trust_env=False, follow_redirects=False) as client:
            resp = client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    except httpx.TimeoutException:
        raise GatewayError("TIMEOUT") from None
    except httpx.HTTPError as exc:
        raise GatewayError("HTTP_ERROR", f"{MESSAGES['HTTP_ERROR']}（{type(exc).__name__}）") from None
    if resp.status_code != 200:
        raise GatewayError("HTTP_ERROR", f"{MESSAGES['HTTP_ERROR']}（HTTP {resp.status_code}）")
    try:
        data = resp.json()
        if kind == "deepseek":
            # 只对人民币账户对账：美元账户与人民币价格表无法比较
            return next(Decimal(str(i["total_balance"])) for i in data["balance_infos"] if i.get("currency") == "CNY")
        return Decimal(str(data["data"]["available_balance"]))
    except (ValueError, KeyError, TypeError, StopIteration, ArithmeticError):
        raise GatewayError("BAD_RESPONSE") from None
