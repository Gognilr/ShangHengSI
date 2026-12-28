"""审核覆盖说明的结构化记录和中文描述（SPEC 11.6，设计 docs/design/M5.md 第四节）。"""
import re
from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DocNode, LocalFinding, Task, TaskFile
from app.parsing.model import LOW_OCR_CONF
from app.review.prompt import ReviewContext
from app.review.validate import ValidatedReview, normalize_unable_reason

_FILE_SEQ = re.compile(r"^F(\d+)-")
_PART_LABELS = {
    "header": "页眉",
    "footer": "页脚",
    "comment": "批注",
    "textbox": "文本框",
    "hidden_sheet": "隐藏工作表的单元格",
}
_PART_ORDER = {part: index for index, part in enumerate(_PART_LABELS)}
_LABEL_ORDER = {label: index for index, label in enumerate(_PART_LABELS.values())}
_VERDICTS = ("issue", "ok", "na", "unable")


def ai_instruction_notice(count: int) -> str:
    """L-21 命中时结果页与报告首页的固定提醒（V31Q-67 ①），前端 labels.ts 用同一句。"""
    return f"文件含疑似写给 AI 的指令（{count} 处），结论可能受其影响，请人工核对相关条款"


_GAPS = {"unable": "无法判断", "unanswered": "未答", "failed": "未取得结果"}


def request_part(chunk, planned, result, kind):
    """分母取实际请求的要求，不用返回行反推；仅存位置、标识与判定，不复制原文。"""
    rows = {r.req_id: r for r in result.requirement_results} if result else {}
    states = {}
    for req in planned:
        row = rows.get(req.id)
        states[req.id] = ("failed" if result is None else "unanswered" if row is None or not row.returned
                          else row.verdict)
    return {"kind": kind, "index": chunk.index, "first_loc": chunk.first_loc,
            "last_loc": chunk.last_loc, "states": states,
            "slices": [{"loc": chunk.lines[i][1:piece.prefix-2], "start": piece.start - piece.prefix,
                        "end": piece.end - piece.prefix} for i, piece in enumerate(chunk.pieces) if piece]}


def gap_count(parts):
    return sum(state in _GAPS for part in parts for state in part["states"].values())


def inherited_parts(base, loc_map):
    """仅沿用原证据。增量回复不是对缺失要求的新答复，不能销项。"""
    raw = base.coverage or {}
    previous = []
    for part in raw.get("request_parts", []):
        states = {k: v for k, v in part["states"].items() if v in _GAPS}
        if not states:
            continue
        record = {**part, "states": states, "origin_run_no": part.get("origin_run_no", base.run_no)}
        current = part.get("current_range", [part["first_loc"], part["last_loc"]])
        record["current_range"] = [loc_map[x] for x in current] if current and all(x in loc_map for x in current) else []
        previous.append(record)
    unknown = raw.get("unknown_partial_origin") or (base.run_no if base.status == "partial" and not previous else None)
    return previous, unknown


def gap_notes(parts, req_id=None):
    for part in parts:
        counts = part["states"] if req_id is None else {req_id: part["states"].get(req_id)}
        messages = [label + "：" + "、".join(k for k, v in counts.items() if v == state)
                    for state, label in _GAPS.items() if state in counts.values()]
        if messages:
            where = " 至 ".join(dict.fromkeys(x for x in (part["first_loc"], part["last_loc"]) if x))
            if part.get("slices"):
                where += "；外发行字符 " + "、".join(
                    f"{s['loc']} 第 {s['start'] + 1}～{s['end']} 字" for s in part["slices"])
            unit = "组" if part["kind"] == "group" else "段"
            origin = f"沿用第 {part['origin_run_no']} 轮：" if "origin_run_no" in part else ""
            if origin:
                current = " 至 ".join(dict.fromkeys(part.get("current_range", [])))
                where += "；本稿：" + current if current else "；本稿位置未核实"
            yield origin + f"第 {part['index']} {unit}" + (f"（{where}）" if where else "") + "，" + "；".join(messages)


def build_coverage(db: Session, task: Task, ctx: ReviewContext, review: ValidatedReview | None,
                   chunk_count: int, failed_chunks: list[dict]) -> dict:
    """只保存统计、位置编号和固定警告，不复制节点原文或审核文件名。"""
    requirement_counts = dict.fromkeys(_VERDICTS, 0)
    unable: list[dict] = []
    unable_by_reason = dict.fromkeys(("redacted", "absent", "other"), 0)
    if review is not None:
        for result in review.requirement_results:
            if result.verdict in requirement_counts:
                requirement_counts[result.verdict] += 1
            if result.verdict == "unable":
                unable_by_reason[normalize_unable_reason(result.verdict, result.unable_reason)] += 1
                unable.append({"req_id": result.req_id, "note": result.note})

    excluded: Counter[tuple[int, str]] = Counter()
    low_pages: dict[int, set[int]] = defaultdict(set)
    query = (
        select(TaskFile.seq, DocNode.part, DocNode.page, DocNode.ocr_conf)
        .join(TaskFile, TaskFile.id == DocNode.file_id)
        .where(DocNode.task_id == task.id)
        .order_by(TaskFile.seq, DocNode.ord)
    )
    if ctx.file_ids is not None:
        query = query.where(TaskFile.id.in_(ctx.file_ids))
    for seq, part, page, confidence in db.execute(query):
        if part != "body":
            excluded[(seq, part)] += 1
        if (part == "body" and confidence is not None
                and confidence < LOW_OCR_CONF and page is not None):
            low_pages[seq].add(page)

    excluded_rows = [
        {"file": seq, "part": part, "count": count}
        for (seq, part), count in sorted(
            excluded.items(), key=lambda item: (item[0][0], _PART_ORDER.get(item[0][1], 99), item[0][1])
        )
    ]
    ocr_low = [{"file": seq, "pages": sorted(pages)} for seq, pages in sorted(low_pages.items()) if pages]

    quote_tables = []
    for table in ctx.quote_tables:
        match = _FILE_SEQ.match(table.loc)
        if match and not table.detailed:
            quote_tables.append({"file": int(match.group(1)), "loc": table.loc, "rows": table.rows})

    warnings: list[dict] = []
    query = select(TaskFile).where(TaskFile.task_id == task.id)
    if ctx.file_ids is not None:
        query = query.where(TaskFile.id.in_(ctx.file_ids))
    files = db.scalars(query.order_by(TaskFile.seq))
    for file in files:
        for warning in file.warnings or []:
            warnings.append({"file": file.seq, "text": str(warning)})

    # V31Q-67 ①：L-21 只计数量，结果页与报告首页据此加固定提醒
    query = select(LocalFinding.id).where(LocalFinding.task_id == task.id, LocalFinding.check_code == "L-21")
    if ctx.file_ids is not None:
        query = query.where(LocalFinding.file_id.in_(ctx.file_ids))
    ai_instructions = len(db.scalars(query).all())

    is_chunked = chunk_count > 1
    failed = [
        {key: chunk.get(key) for key in ("index", "first_loc", "last_loc", "reason")}
        for chunk in failed_chunks
    ]
    return {
        "requirements": {"total": len(ctx.requirements), **requirement_counts},
        "unable": unable,
        "unable_by_reason": unable_by_reason,
        "excluded": excluded_rows,
        "quote_tables": quote_tables,
        "ocr_low": ocr_low,
        "warnings": warnings,
        "chunked": is_chunked,
        "chunk_count": chunk_count,
        "failed_chunks": failed,
        "no_cross_chunk_check": is_chunked,
        "sanctions_offline": True,
        "law_refs": dict(ctx.law_stats),
        "template": dict(ctx.template_stats),
        "ai_instructions": ai_instructions,
    }


def delta_note(delta: dict) -> str:
    """增量复审的覆盖说明（diff.md 4.3），结果页与报告首页共用。"""
    priors = int(delta.get("priors_sent", 0))
    return (f"增量复审：对照第 {delta.get('prev_no')} 稿，审核了变化的 {int(delta.get('changed_clauses', 0))} 条条款"
            + (f"与上轮 {priors} 个问题" if priors else "") + f"；其余 {int(delta.get('unchanged_clauses', 0))} 条未改动的条款"
            f"沿用第 {delta.get('base_run_no')} 轮结论，没有重新审核。")


def describe(coverage: dict, file_names: dict[int, str]) -> list[str]:
    """把结构化覆盖信息转成结果页和报告共用的固定中文句子。"""
    notes: list[str] = []
    delta = coverage.get("delta")
    if isinstance(delta, dict):
        notes.append(delta_note(delta))
    notes.extend(gap_notes(coverage.get("request_parts", [])))
    if unknown := coverage.get("unknown_partial_origin"):
        notes.append(f"第 {unknown} 轮只有部分结果，未保留完整分段依据；本轮只审变化，不能认定已补齐，请全文重审。")
    template=coverage.get('template',{})
    if template.get('blocked'):
        notes.append('公司范本对照未通过出口复检，本次未发送')
    elif template.get('total',0)>template.get('sent',0):
        notes.append(f"范本对照共 {template['total']} 对，因长度只发送前 {template['sent']} 对")
    laws = coverage.get('law_refs', {})
    if laws.get('enabled'):
        notes.append(f"本次附带相关法条 {int(laws.get('sent',0))} 条（因出口复检丢弃 {int(laws.get('dropped',0))} 条）")

    def file_name(seq: int) -> str:
        return file_names.get(seq, f"文件{seq}")

    grouped: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for item in coverage.get("excluded", []):
        part = item.get("part")
        label = _PART_LABELS.get(part)
        if label and int(item.get("count", 0)) > 0:
            grouped[int(item["file"])].append((label, int(item["count"])))
    for seq in sorted(grouped):
        grouped[seq].sort(key=lambda row: _LABEL_ORDER.get(row[0], 99))
        parts = "、".join(
            f"{label} {count} {'个' if label == '隐藏工作表的单元格' else '处'}"
            for label, count in grouped[seq]
        )
        notes.append(f"{file_name(seq)}：{parts}未参与 AI 审核")

    for item in coverage.get("quote_tables", []):
        notes.append(
            f"{file_name(int(item['file']))} {item['loc']} 报价明细表共 {int(item['rows'])} 行，"
            "超过 200 行，只把汇总信息发给 AI，行级数据未逐行审核"
        )

    low_files: set[int] = set()
    for item in coverage.get("ocr_low", []):
        seq = int(item["file"])
        pages = sorted({int(page) for page in item.get("pages", [])})
        if pages:
            low_files.add(seq)
            page_text = "、".join(str(page) for page in pages)
            notes.append(f"{file_name(seq)} 第 {page_text} 页 OCR 识别置信度低，请核对原件")

    for item in coverage.get("warnings", []):
        seq, warning = int(item["file"]), str(item["text"])
        if "OCR 识别置信度低" in warning and seq in low_files:
            continue
        notes.append(f"{file_name(seq)}：{warning}")

    unable = coverage.get("unable", [])
    if unable:
        entries = []
        for item in unable:
            req_id = str(item["req_id"])
            note = item.get("note")
            # note 允许为 null；此时只展示编号，避免构造模型未提供的解释。
            entries.append(f"{req_id}（{note}）" if note else req_id)
        notes.append("无法判断的审核要求：" + "、".join(entries))

    if coverage.get("chunked"):
        notes.append(f"文件较长，分 {int(coverage.get('chunk_count', 0))} 段审核，未做跨分段的一致性检查")

    for item in coverage.get("failed_chunks", []):
        notes.append(
            f"第 {item['index']} 段（{item['first_loc']} 至 {item['last_loc']}）审核失败："
            f"{item['reason']}，该部分没有审核结果"
        )
    return notes
