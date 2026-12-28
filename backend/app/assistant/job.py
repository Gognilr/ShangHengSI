"""助手 worker：分段提交代号正文，停止与失败均保留已生成部分，不自动重发。"""
import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assistant import prompt, service
from app.redaction import engine
from app.db.models import AssistantMessage, Task
from app.llm import gateway
from app.security.errors import AppError
from app.worker import job_handler

logger = logging.getLogger("app.assistant.job")


@job_handler("assist")
def handle_assist(db: Session, payload: dict) -> None:
    tid, mid = uuid.UUID(str(payload["task_id"])), int(payload["message_id"])
    task = db.scalar(select(Task).where(Task.id == tid, Task.kind == "assistant").with_for_update())
    row = db.get(AssistantMessage, mid, with_for_update=True)
    if task is None or row is None or row.task_id != tid or row.role != "assistant" or row.status not in ("queued", "streaming"):
        db.rollback()
        return
    if row.content_redacted or row.status == "streaming":
        row.status, row.error_code = "failed", "ASSIST_INTERRUPTED"
        db.commit()
        return
    content, stored, last = "", 0, time.monotonic()
    compare_tokens = None
    stopped = False
    try:
        service._writable(db, task)
        user_row = service.owned_message(db, task, int(row.extras.get("user_message_id", 0)))
        if user_row.role != "user":
            raise AppError(409, "ASSIST_INTERRUPTED", "原始消息不存在")
        model_id = row.model_id
        from app.models_api import select_model
        select_model(db, model_id, "assist", structured=row.template == "compare")
        owner_id, title = task.owner_id, task.title
        template, params = user_row.template, user_row.params
        if user_row.finding_id:
            service._discussion_check(db, task, user_row.finding_id, params, user_row.content_redacted, model_id)
        from app.assistant.refs import prepare
        references, reference_metadata = prepare(db, task, user_row)
        row.extras = {**row.extras, **reference_metadata}
        if template == "translate":
            from app.assistant.translate import task_segments
            service._preflight(db, task, template, params, model_id)
            parts = task_segments(db, task, params)
            row.extras = {**row.extras, "segments_total": len(parts), "segments_done": 0,
                          "translation": {}, "translation_unaligned": []}
        else:
            parts = [None]
        if template == "crosscheck":
            _crosscheck(db, task, row, user_row, references, model_id)
            return
        if template == "compare":
            messages = prompt.build_messages(db, task, user_row, references=references, model_id=model_id)
            from app.assistant.compare import accepted_mapping, capture, normalize
            files = prompt.selected_files(db, task, params)
            seqs, file_ids = [f.seq for f in files], [str(f.id) for f in files]
            evidence, material = capture(db, task, files, messages)
            row.status = "streaming"
            db.commit()
            outcome = gateway.call_model(db, model_id=model_id, purpose="assist", messages=messages, user_id=owner_id,
                                         task_id=tid, task_title=title, json_mode=True, retry=False,
                                         compare_material=material or None)
            compare_tokens = (outcome.tokens_in, outcome.tokens_out)
            try:
                mapping = accepted_mapping(db, task, outcome.llm_call_id, file_ids)
                comparison = normalize(outcome.content, mapping, seqs, evidence=evidence)
                comparison["call_id"], comparison["file_ids"] = outcome.llm_call_id, file_ids
            except (ValueError, TypeError, KeyError):
                raise gateway.GatewayError("BAD_RESPONSE") from None
            row = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                            .execution_options(populate_existing=True))
            if row is not None:
                row.content_redacted = comparison["notes"]
                row.extras = {**row.extras, "compare": comparison}
                if row.status == "streaming":
                    row.status = "stopped" if row.extras.get("stop_requested") else "done"
                row.tokens_in, row.tokens_out = outcome.tokens_in, outcome.tokens_out
                db.commit()
            return
        row.status = "streaming"
        db.commit()

        def write(delta):
            nonlocal content, stored, last, stopped
            content += delta
            current = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                                .execution_options(populate_existing=True))
            if current is None:
                stopped = True
                db.rollback()
                return False
            stopped = bool(current.extras.get("stop_requested")) or current.status != "streaming"
            now = time.monotonic()
            if stopped or len(content) - stored >= 200 or now - last >= 0.5:
                current.content_redacted = content
                db.commit()
                stored, last = len(content), now
            else:
                db.rollback()
            return not stopped

        for number, part in enumerate(parts, 1):
            row = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                            .execution_options(populate_existing=True))
            if row is None:
                db.rollback()
                return
            if row.status != "streaming" or row.extras.get("stop_requested"):
                stopped = True
                db.rollback()
                break
            # 本段消息在开始发送前完成组装，之后不持有消息行锁。
            messages = prompt.build_messages(db, task, user_row, nodes=part, references=references, model_id=model_id)
            db.commit()
            if number > 1:
                content += "\n"
            outcome = gateway.stream_model(db, model_id=model_id, purpose="assist", messages=messages, user_id=owner_id,
                                           task_id=tid, task_title=title, on_delta=write)
            row = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                            .execution_options(populate_existing=True))
            if row is None:
                db.rollback()
                return
            row.content_redacted = content
            row.tokens_in += outcome.tokens_in
            row.tokens_out += outcome.tokens_out
            stopped = stopped or bool(row.extras.get("stop_requested")) or row.status != "streaming"
            if template == "translate" and not stopped:
                from app.assistant.translate import align
                aligned, unaligned = align(outcome.content, part)
                row.extras = {**row.extras, "segments_done": number,
                              "translation": {**row.extras["translation"], **aligned},
                              "translation_unaligned": row.extras["translation_unaligned"] + ([number] if unaligned else [])}
            db.commit()
            if stopped:
                break
        row = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                        .execution_options(populate_existing=True))
        if row is not None:
            row.content_redacted = content
            if row.status == "streaming":
                row.status = "stopped" if stopped or row.extras.get("stop_requested") else "done"
            db.commit()
    except (gateway.GatewayError, AppError) as exc:
        db.rollback()
        row = db.get(AssistantMessage, mid, with_for_update=True)
        if row is not None:
            row.content_redacted = content or row.content_redacted
            row.status, row.error_code = "failed", exc.code
            if isinstance(exc, AppError) and exc.code.startswith('DISCUSSION_'):
                row.extras = {**row.extras, 'discussion_error': exc.message}
            if isinstance(exc, gateway.GatewayError) and exc.code == 'BLOCKED' and exc.reasons:
                row.extras = {**row.extras, 'outbound_error': '本次请求被发送前复检拦截：' + gateway.describe_reasons(exc.reasons)}
            if compare_tokens is not None:
                row.tokens_in, row.tokens_out = compare_tokens
            db.commit()
        logger.warning("助手生成失败 cid=assist-%s task=%s code=%s", mid, tid, exc.code)
    except Exception as exc:
        db.rollback()
        row = db.get(AssistantMessage, mid, with_for_update=True)
        if row is not None:
            row.content_redacted = content or row.content_redacted
            row.status, row.error_code = "failed", "ASSIST_INTERRUPTED"
            db.commit()
        logger.error("助手生成异常 cid=assist-%s task=%s 错误=%s", mid, tid, type(exc).__name__)
        raise


def _crosscheck(db: Session, task: Task, row: AssistantMessage, user_row: AssistantMessage, references, model_id) -> None:
    """单证核对（V34-A-08）：结果表由本机生成；只有本机在某份文件中没找到的项目才请模型定位，模型不给结论。"""
    import json
    from app.assistant import crosscheck
    from app.models_api import select_model
    from app.redaction.restore import restore
    from app.security import crypto
    mid = row.id
    files = prompt.selected_files(db, task, user_row.params)
    result, redacted = crosscheck.local_result(db, task, files)
    gaps = crosscheck.missing(result["rows"], result["files"])
    tokens = (0, 0)
    if gaps and not select_model(db, model_id, "assist").structured_ok:
        result["notes"].append("当前模型不支持结构化输出，本机没找到的项目未请模型定位")
    elif gaps:
        try:
            messages = prompt.build_messages(db, task, user_row, references=references, model_id=model_id)
            messages[-1]["content"] += "\n" + crosscheck.request_text(gaps)
            row.status = "streaming"
            db.commit()
            outcome = gateway.call_model(db, model_id=model_id, purpose="assist", messages=messages, user_id=task.owner_id,
                                         task_id=task.id, task_title=task.title, json_mode=True, retry=False)
            tokens = (outcome.tokens_in, outcome.tokens_out)
            mapping = engine.load_redaction_map(db, task.id)
            shift = service._shift_days(db, task)
            crosscheck.merge_located(result["rows"], gaps, outcome.content, redacted,
                                     lambda text: service.dates_unshift(restore(text, mapping), shift))
        except (gateway.GatewayError, AppError, ValueError, TypeError, KeyError, AttributeError):
            db.rollback()
            result["notes"].append("未能请模型定位本机没找到的项目，表中只有本机识别的结果")
    row = db.scalar(select(AssistantMessage).where(AssistantMessage.id == mid).with_for_update()
                    .execution_options(populate_existing=True))
    if row is None:
        db.rollback()
        return
    row.local_result_enc = crypto.encrypt_text(json.dumps(result, ensure_ascii=False))
    row.content_redacted = crosscheck.summary(result)
    row.tokens_in, row.tokens_out = tokens
    if tokens == (0, 0):
        row.model_label = None  # 没有调用模型：回复下不显示模型名
    row.status = "stopped" if row.extras.get("stop_requested") else "done"
    db.commit()
