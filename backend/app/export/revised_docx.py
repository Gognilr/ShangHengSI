"""服务端确定性 DOCX 原生修订引擎（V39-D-01，Web 与 Desktop 共用）。

- 仅在内存中修改 word/document.xml，原包其余部件逐字节保留，原件永远不改；
- 复用 docx_anchor.py（load_anchors / Anchors.locate / split_runs）、annotated_docx.py 与 restore.py；
- 确定性拒止：缺失条款、未精确核验、未精确定位、未还原/字面风险 marks（未经人工确认修订）、
  多段换行、同段落字符跨度冲突一律拒绝猜改并返回明确原因码；
- 同段落多条无冲突修订按偏移倒序应用，生成标准 <w:del> / <w:ins>（作者 商衡SI，继承 w:rPr）；
- 生成后内存重开执行双态回环校验（拒绝==原文、接受==预期、其他部件逐字节不变），失败 500 拦截。
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
import logging
import re
import uuid
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Finding, ReviewRun, Task, TaskFile
from app.tasks import storage
from app.export.annotated_docx import _belongs, _parts, load_source, safe_xml
from app.export.docx_anchor import Anchor, Anchors, split_runs
from app.export.report_docx import _clean
from app.export.schemas import (
    RevisionConflict,
    RevisionGenerateRequest,
    RevisionMarkOut,
    RevisionPreviewItem,
    RevisionPreviewRequest,
    RevisionPreviewResponse,
)
from app.redaction.engine import load_date_pairs, load_local_values, run_redaction_map
from app.redaction.restore import check
from app.review.service import FindingOut, chosen_text, run_detail
from app.security import crypto
from app.security.errors import AppError

logger = logging.getLogger(__name__)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_MUTABLE_REVISED = {"word/document.xml"}
_AUTHOR = "商衡SI"
_UNSAFE_ANCESTORS = {
    qn("w:sdt"),
    qn("w:ins"),
    qn("w:del"),
    qn("w:moveTo"),
    qn("w:moveFrom"),
    qn("w:txbxContent"),
}
_OVERRIDE_BLOCKED_MARK_KINDS = {"unknown", "variant", "shared", "note"}
_CONTEXT_CHARS = 60

REASON_TEXTS = {
    "MISSING_CLAUSE": "缺失型条款无原文可替换，请在原文件中手工补写",
    "NO_SUGGESTION": "该问题没有可应用的建议条文",
    "NO_CHANGE": "建议条文与原文一致，无需生成修订",
    "UNVERIFIED_CITE": "原文引用未经精确核验，为避免误改已跳过",
    "MULTILINE_REPLACEMENT": "建议条文包含多段换行，暂不支持自动应用到单段落",
    "UNRESOLVED_MARKS": "建议条文含未还原代号或待核对字面信息，请核对修正后再应用",
    "ANCHOR_NOT_PRECISE": "原文在文档中无法唯一精确定位（可能重复出现、跨段或位于域/超链接/已有修订/控件内）",
    "CONFLICT": "与同段落其他已选修订存在字符范围重叠，请择一应用或先讨论合并",
}


class RevisionValidationError(Exception):
    """生成后双态校验失败原因代码（不含文档内容）。"""


@dataclass
class _Span:
    paragraph_elem: object
    char_start: int
    char_end: int
    para_text: str


@dataclass
class _Evaluated:
    finding: FindingOut
    item: RevisionPreviewItem
    anchor: Anchor | None = None
    span: _Span | None = None
    replacement_clean: str | None = None


def check_available(run: ReviewRun, file: TaskFile) -> None:
    if run.status not in ("completed", "partial"):
        raise AppError(409, "REVISED_UNAVAILABLE", "本轮尚未完成，无法生成修订版")
    if run.file_ids is not None and str(file.id) not in run.file_ids:
        raise AppError(409, "REVISED_UNAVAILABLE", "该文件未参加本轮审核")
    if file.ext not in ("docx", "doc", "wps", "rtf"):
        raise AppError(409, "REVISED_UNAVAILABLE", "该文件格式不支持生成修订版，请使用审核报告或问题清单")
    if file.original_deleted_at is not None:
        raise AppError(409, "ORIGINAL_DELETED", "原件已按保留期删除，无法生成修订版")
    if file.ext != "docx" and not file.converted_storage_key:
        raise AppError(409, "REVISED_UNAVAILABLE", "该文件缺少转换副本，请重新上传后审核")


def _output_filename(file: TaskFile, *, clean: bool = False) -> str:
    stem = file.original_name.rsplit(".", 1)[0]
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", stem) or "文件"
    label = "已修改" if clean else "商衡SI修订"
    return f"{stem}_{label}_{datetime.now(ZoneInfo('Asia/Shanghai')):%Y%m%d}.docx"


def _compute_span(anchor: Anchor) -> _Span | None:
    """在修改 XML 前计算精确定位在段落所有文本节点中的字符跨度，用于冲突检测与上下文提取。"""
    if not anchor.precise or anchor.start_run is None or anchor.end_run is None:
        return None
    p = anchor.paragraph._p
    if any(a.tag in _UNSAFE_ANCESTORS for a in p.iterancestors()):
        return None
    first, last = anchor.start_run._r, anchor.end_run._r
    parts: list[str] = []
    pos = 0
    start_char = end_char = None
    for child in p:
        if child.tag == qn("w:r"):
            t = child.find(qn("w:t"))
            text = (t.text or "") if t is not None else ""
            if child is first:
                start_char = pos + anchor.start_offset
            if child is last:
                end_char = pos + anchor.end_offset
            parts.append(text)
            pos += len(text)
        elif child.tag in (qn("w:ins"), qn("w:hyperlink"), qn("w:fldSimple"), qn("w:sdt")):
            for t in child.iter(qn("w:t")):
                if any(a.tag in (qn("w:del"), qn("w:moveFrom")) for a in t.iterancestors()):
                    continue
                text = t.text or ""
                parts.append(text)
                pos += len(text)
    if start_char is None or end_char is None or end_char <= start_char:
        return None
    return _Span(paragraph_elem=p, char_start=start_char, char_end=end_char, para_text="".join(parts))


def _context_slice(span: _Span | None) -> tuple[str, str]:
    if span is None:
        return "", ""
    before = span.para_text[max(0, span.char_start - _CONTEXT_CHARS):span.char_start]
    after = span.para_text[span.char_end:span.char_end + _CONTEXT_CHARS]
    if span.char_start > _CONTEXT_CHARS:
        before = "…" + before
    if span.char_end + _CONTEXT_CHARS < len(span.para_text):
        after = after + "…"
    return before, after


def _warnings_for(quote: str, replacement: str) -> list[str]:
    warnings: list[str] = []
    if len(quote.strip()) < 6:
        warnings.append("SHORT_QUOTE")
    if len(replacement) > max(len(quote) * 3, len(quote) + 120):
        warnings.append("LARGE_EXPANSION")
    return warnings


def _load_file_findings(db: Session, run: ReviewRun, file: TaskFile) -> tuple[list[FindingOut], dict[uuid.UUID, Finding]]:
    detail = run_detail(db, run)
    is_main = file.is_main if run.file_ids is None else run.file_ids[0] == str(file.id)
    findings = sorted(
        (
            f for f in detail.findings
            if f.handling_status != "ignored"
            and f.carry != "resolved"
            and _belongs(f.locs, file.seq, is_main)
        ),
        key=lambda f: f.seq,
    )
    rows = {
        row.id: row
        for row in db.scalars(select(Finding).where(Finding.run_id == run.id))
        if _belongs(row.locs, file.seq, is_main)
    }
    return findings, rows


def _evaluate_all(
    db: Session,
    run: ReviewRun,
    file: TaskFile,
    anchors: Anchors,
    findings: list[FindingOut],
    rows: dict[uuid.UUID, Finding],
    overrides: dict[uuid.UUID, str],
) -> tuple[list[_Evaluated], list[RevisionConflict]]:
    task = db.get(Task, run.task_id)
    mapping = run_redaction_map(db, run)
    dates = load_date_pairs(db, task.id)
    evaluated: list[_Evaluated] = []

    for f in findings:
        row = rows.get(f.id)
        loc = f.locs[0] if f.locs else None
        has_override = f.id in overrides and overrides[f.id] is not None
        quote_orig = crypto.decrypt_text(row.quote_orig_enc) if (row is not None and row.quote_orig_enc is not None) else None

        # 确定建议条文来源与复检 marks
        local_vals = load_local_values(db, task.id, loc) if loc else {}
        if has_override:
            raw_override = overrides[f.id]
            checked = check(raw_override, mapping, clause=True, dates=dates, local=local_vals)
            # 人工修订后的文本：不允许残留未还原代号（unknown/variant/shared/note）；人工填入的真实数字/日期放行
            blocking_marks = [m for m in checked.marks if m.kind in _OVERRIDE_BLOCKED_MARK_KINDS]
            replacement = checked.text
            text_source = "override"
        else:
            raw_model_text = None
            text_source = "none"
            if row is not None and row.use_discussed and row.discussed_text:
                raw_model_text = row.discussed_text
                text_source = "discussed"
            elif row is not None and row.suggested_text:
                raw_model_text = row.suggested_text
                text_source = "suggested"
            else:
                chosen, field_name = chosen_text(f)
                if chosen:
                    raw_model_text = chosen
                    text_source = "discussed" if field_name == "discussed_text" else "suggested"
            if raw_model_text:
                checked = check(raw_model_text, mapping, clause=True, dates=dates, local=local_vals)
                blocking_marks = list(checked.marks)
                replacement = checked.text
            else:
                blocking_marks = []
                replacement = None

        marks_out = [
            RevisionMarkOut(start=m.start, end=m.end, kind=m.kind, raw=m.raw)
            for m in blocking_marks
        ]

        # 尝试精确定位以提供上下文（即使后续因 marks/multiline 被拒止，也便于用户对照原文）
        anchor: Anchor | None = None
        span: _Span | None = None
        if not f.missing and f.cite_status == "verified" and quote_orig:
            candidate = anchors.locate(loc, quote_orig)
            if candidate.precise:
                computed = _compute_span(candidate)
                if computed is not None:
                    anchor = candidate
                    span = computed

        ctx_before, ctx_after = _context_slice(span)

        # 按确定性拒止顺序判定
        reason_code: str | None = None
        editable_for_marks = False
        if f.missing:
            reason_code = "MISSING_CLAUSE"
        elif f.cite_status != "verified" or not quote_orig:
            reason_code = "UNVERIFIED_CITE"
        elif anchor is None or span is None:
            reason_code = "ANCHOR_NOT_PRECISE"
        elif replacement is None or not replacement.strip():
            reason_code = "NO_SUGGESTION"
        elif "\n" in replacement or "\r" in replacement:
            reason_code = "MULTILINE_REPLACEMENT"
        elif blocking_marks:
            reason_code = "UNRESOLVED_MARKS"
            editable_for_marks = True
        elif replacement == quote_orig:
            reason_code = "NO_CHANGE"

        applicable = reason_code is None
        warnings = _warnings_for(quote_orig, replacement) if (applicable and quote_orig and replacement) else []

        item = RevisionPreviewItem(
            finding_id=f.id,
            seq=f.seq,
            title=f.title,
            severity=f.severity,
            category=f.category,
            handling_status=f.handling_status,
            location=f.location,
            loc=loc,
            applicable=applicable,
            reason_code=reason_code,
            reason_text=REASON_TEXTS.get(reason_code) if reason_code else None,
            warnings=warnings,
            quote=quote_orig or f.quote,
            context_before=ctx_before,
            context_after=ctx_after,
            replacement=replacement,
            text_source=text_source,
            has_marks=bool(marks_out),
            marks=marks_out,
            editable_for_marks=editable_for_marks,
            conflict_with=[],
            default_selected=False,
        )
        # 令牌绑定审核者实际看到的内容，不含待处理/已采纳状态，采纳本身不改变正文。
        item.preview_token = hashlib.sha256(json.dumps([
            str(run.id), str(file.id), file.sha256, str(f.id), loc, item.quote,
            item.replacement, text_source, reason_code,
        ], ensure_ascii=False).encode()).hexdigest()
        evaluated.append(
            _Evaluated(
                finding=f,
                item=item,
                anchor=anchor if applicable else None,
                span=span if applicable else None,
                replacement_clean=_clean(replacement) if (applicable and replacement is not None) else None,
            )
        )

    # 检测同段落可应用条目之间的字符跨度重叠冲突
    conflicts = _detect_conflicts(evaluated)

    # 默认勾选：可应用、无冲突、且已采纳（若全部都未采纳，也不强行全选，由用户在弹窗勾选）
    for ev in evaluated:
        ev.item.default_selected = (
            ev.item.applicable
            and not ev.item.conflict_with
            and ev.finding.handling_status == "adopted"
        )
    return evaluated, conflicts


def _detect_conflicts(evaluated: list[_Evaluated]) -> list[RevisionConflict]:
    by_para: dict[int, list[_Evaluated]] = {}
    for ev in evaluated:
        if ev.item.applicable and ev.span is not None:
            by_para.setdefault(id(ev.span.paragraph_elem), []).append(ev)

    conflicts: list[RevisionConflict] = []
    for group in by_para.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda e: (e.span.char_start, e.span.char_end))
        for i in range(len(group)):
            a = group[i]
            for j in range(i + 1, len(group)):
                b = group[j]
                if a.span.char_start < b.span.char_end and b.span.char_start < a.span.char_end:
                    if b.finding.id not in a.item.conflict_with:
                        a.item.conflict_with.append(b.finding.id)
                    if a.finding.id not in b.item.conflict_with:
                        b.item.conflict_with.append(a.finding.id)
                    conflicts.append(
                        RevisionConflict(
                            loc=a.item.loc or b.item.loc,
                            finding_ids=[a.finding.id, b.finding.id],
                            reason=REASON_TEXTS["CONFLICT"],
                        )
                    )
    return conflicts


def _filter_requested_findings(
    all_findings: list[FindingOut],
    requested_ids: list[uuid.UUID] | None,
) -> list[FindingOut]:
    if requested_ids is None:
        return all_findings
    by_id = {f.id: f for f in all_findings}
    selected: list[FindingOut] = []
    seen: set[uuid.UUID] = set()
    for fid in requested_ids:
        if fid in seen:
            continue
        seen.add(fid)
        if fid not in by_id:
            raise AppError(404, "FINDING_NOT_FOUND", "所选问题不存在或不属于该轮次与文件")
        selected.append(by_id[fid])
    return selected


def preview_revisions(
    db: Session,
    run: ReviewRun,
    file: TaskFile,
    req: RevisionPreviewRequest,
) -> RevisionPreviewResponse:
    file = storage.business_file(db, file)
    check_available(run, file)
    all_findings, rows = _load_file_findings(db, run, file)
    findings = _filter_requested_findings(all_findings, req.finding_ids)
    _, anchors = load_source(db, file)

    overrides: dict[uuid.UUID, str] = {}
    for k, v in req.overrides.items():
        try:
            overrides[uuid.UUID(k)] = v
        except ValueError:
            raise AppError(400, "INVALID_FINDING_ID", "修订条目标识格式无效") from None

    evaluated, conflicts = _evaluate_all(db, run, file, anchors, findings, rows, overrides)
    items = [ev.item for ev in evaluated]
    applicable_count = sum(1 for it in items if it.applicable)
    return RevisionPreviewResponse(
        run_id=run.id,
        run_no=run.run_no,
        file_seq=file.seq,
        file_name=file.original_name,
        file_sha256=file.sha256,
        output_filename=_output_filename(file),
        items=items,
        conflicts=conflicts,
        applicable_count=applicable_count,
        skipped_count=len(items) - applicable_count,
    )


def _max_wid(root) -> int:
    wid_attr = qn("w:id")
    max_id = 0
    for el in root.iter():
        val = el.get(wid_attr)
        if val is not None:
            try:
                num = int(val)
                if num > max_id:
                    max_id = num
            except ValueError:
                pass
    return max_id


def _para_text_all(p) -> str:
    return "".join(
        e.text or ""
        for e in p.iter()
        if e.tag in (_W + "t", _W + "delText", _W + "instrText")
    )


def _para_text_state(p, *, accept: bool, new_del_ids: set[str], new_ins_ids: set[str]) -> str:
    """按拒绝或接受本轮新增修订 ID 的状态提取段落文本，原有历史修订保持原样。"""
    chunks: list[str] = []

    def walk(node):
        tag = node.tag
        if tag == _W + "del":
            wid = node.get(_W + "id")
            if wid in new_del_ids:
                if accept:
                    return  # 接受删除 = 丢弃被删文字
                # 拒绝删除 = 恢复被删文字
                for child in node:
                    walk(child)
                return
        elif tag == _W + "ins":
            wid = node.get(_W + "id")
            if wid in new_ins_ids:
                if not accept:
                    return  # 拒绝插入 = 丢弃新增文字
                for child in node:
                    walk(child)
                return
        if tag in (_W + "t", _W + "delText", _W + "instrText"):
            chunks.append(node.text or "")
            return
        for child in node:
            walk(child)

    walk(p)
    return "".join(chunks)


def _doc_text_state(root, *, accept: bool, new_del_ids: set[str], new_ins_ids: set[str]) -> str:
    chunks: list[str] = []

    def walk(node):
        tag = node.tag
        if tag == _W + "del":
            wid = node.get(_W + "id")
            if wid in new_del_ids:
                if accept:
                    return
                for child in node:
                    walk(child)
                return
        elif tag == _W + "ins":
            wid = node.get(_W + "id")
            if wid in new_ins_ids:
                if not accept:
                    return
                for child in node:
                    walk(child)
                return
        if tag in (_W + "t", _W + "delText", _W + "instrText"):
            chunks.append(node.text or "")
            return
        for child in node:
            walk(child)

    walk(root)
    return "".join(chunks)


def _apply_one_revision(ev: _Evaluated, next_id: list[int], timestamp: str, new_del_ids: set[str], new_ins_ids: set[str]) -> tuple[str, str]:
    """将单条精确定位的修订写入段落 XML，返回 (实际被删原文, 实际插入新文)。"""
    assert ev.anchor is not None and ev.replacement_clean is not None
    runs = split_runs(ev.anchor)
    if not ev.anchor.precise or not runs:
        raise RevisionValidationError("SPLIT_RUNS_FAILED")

    first_r = runs[0]._r
    first_rPr = first_r.find(qn("w:rPr"))
    deleted_text = "".join((r._r.find(qn("w:t")).text or "") for r in runs)

    # 1. 构造 <w:del>
    del_id = str(next_id[0])
    next_id[0] += 1
    new_del_ids.add(del_id)
    w_del = OxmlElement("w:del")
    w_del.set(qn("w:id"), del_id)
    w_del.set(qn("w:author"), _AUTHOR)
    w_del.set(qn("w:date"), timestamp)

    # 插入到首个被删 run 之前，避免破坏夹杂在 runs 之间的书签/批注边界
    first_r.addprevious(w_del)
    for r in runs:
        r_elem = r._r
        t_elem = r_elem.find(qn("w:t"))
        if t_elem is not None:
            del_text_el = OxmlElement("w:delText")
            del_text_el.set(_XML_SPACE, "preserve")
            del_text_el.text = t_elem.text or ""
            r_elem.replace(t_elem, del_text_el)
        w_del.append(r_elem)

    # 2. 构造 <w:ins>（紧跟在 <w:del> 之后，继承首删 run 的 w:rPr）
    ins_id = str(next_id[0])
    next_id[0] += 1
    new_ins_ids.add(ins_id)
    w_ins = OxmlElement("w:ins")
    w_ins.set(qn("w:id"), ins_id)
    w_ins.set(qn("w:author"), _AUTHOR)
    w_ins.set(qn("w:date"), timestamp)

    ins_r = OxmlElement("w:r")
    if first_rPr is not None:
        ins_r.append(deepcopy(first_rPr))
    ins_t = OxmlElement("w:t")
    ins_t.set(_XML_SPACE, "preserve")
    ins_t.text = ev.replacement_clean
    ins_r.append(ins_t)
    w_ins.append(ins_r)
    w_del.addnext(w_ins)

    return deleted_text, ev.replacement_clean


def validate_revised(
    original: bytes,
    result: bytes,
    *,
    expected_para_texts: list[str],
    new_del_ids: set[str],
    new_ins_ids: set[str],
) -> None:
    """内存双态回环校验：拒绝==原文、接受==预期、其他部件逐字节不变。"""
    Document(BytesIO(result))
    before, after = _parts(original), _parts(result)

    if set(before) != set(after) or any(
        after.get(name) != value for name, value in before.items() if name not in _MUTABLE_REVISED
    ):
        raise RevisionValidationError("PART_CHANGED")

    orig_root = safe_xml(before["word/document.xml"])
    res_root = safe_xml(after["word/document.xml"])

    # 1. 拒绝本轮新增修订 == 原件全文
    orig_full = _doc_text_state(orig_root, accept=False, new_del_ids=set(), new_ins_ids=set())
    rejected_full = _doc_text_state(res_root, accept=False, new_del_ids=new_del_ids, new_ins_ids=new_ins_ids)
    if rejected_full != orig_full:
        raise RevisionValidationError("REJECT_MISMATCH")

    # 2. 逐段核对：拒绝 == 原段、接受 == 预期段
    orig_paras = list(orig_root.iter(_W + "p"))
    res_paras = list(res_root.iter(_W + "p"))
    if len(orig_paras) != len(res_paras) or len(res_paras) != len(expected_para_texts):
        raise RevisionValidationError("PARAGRAPH_COUNT_CHANGED")

    for op, rp, expected in zip(orig_paras, res_paras, expected_para_texts):
        if _para_text_state(rp, accept=False, new_del_ids=new_del_ids, new_ins_ids=new_ins_ids) != _para_text_all(op):
            raise RevisionValidationError("PARAGRAPH_REJECT_MISMATCH")
        if _para_text_state(rp, accept=True, new_del_ids=new_del_ids, new_ins_ids=new_ins_ids) != expected:
            raise RevisionValidationError("PARAGRAPH_ACCEPT_MISMATCH")


def _save_revised(anchors: Anchors, original: bytes) -> bytes:
    stream = BytesIO()
    anchors.document.save(stream)
    generated = _parts(stream.getvalue())
    output = BytesIO()
    with ZipFile(BytesIO(original)) as source, ZipFile(output, "w") as target:
        for info in source.infolist():
            target.writestr(
                info,
                generated[info.filename] if info.filename in _MUTABLE_REVISED else source.read(info.filename),
            )
    return output.getvalue()


def _para_all_span(p, anchor: Anchor) -> tuple[int, int]:
    """在 _para_text_all(p) 坐标系中定位 (start_run, start_offset) 到 (end_run, end_offset) 的精确切片。"""
    assert anchor.start_run is not None and anchor.end_run is not None
    first_t = anchor.start_run._r.find(qn("w:t"))
    last_t = anchor.end_run._r.find(qn("w:t"))
    pos = 0
    abs_start = abs_end = None
    for el in p.iter():
        if el.tag in (_W + "t", _W + "delText", _W + "instrText"):
            text = el.text or ""
            if el is first_t:
                abs_start = pos + anchor.start_offset
            if el is last_t:
                abs_end = pos + anchor.end_offset
            pos += len(text)
    if abs_start is None or abs_end is None or abs_end <= abs_start:
        raise RevisionValidationError("EXPECTED_SPAN_INVALID")
    return abs_start, abs_end


def _compute_expected_para_text(p, group: list[_Evaluated]) -> str:
    """在修改 XML 前，独立通过纯字符串切片算出该段落接受本轮修订后的预期全文。"""
    text = _para_text_all(p)
    slices = []
    for ev in group:
        assert ev.anchor is not None and ev.replacement_clean is not None
        s, e = _para_all_span(p, ev.anchor)
        slices.append((s, e, ev.replacement_clean))
    slices.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for s, e, repl in slices:
        text = text[:s] + repl + text[e:]
    return text


def generate_revised(
    db: Session,
    run: ReviewRun,
    file: TaskFile,
    req: RevisionGenerateRequest,
) -> tuple[str, bytes, int, int, dict[str, int]]:
    """生成 DOCX 原生修订版，返回 (filename, content_bytes, applied_count, skipped_count, skip_reasons)。"""
    file = storage.business_file(db, file)
    check_available(run, file)
    if req.file_sha256.lower() != file.sha256.lower():
        raise AppError(409, "FILE_SHA256_MISMATCH", "原文件指纹已变化，请刷新页面后重试")

    all_findings, rows = _load_file_findings(db, run, file)
    requested_ids = [item.finding_id for item in req.items]
    if req.skip_blocked_adoptions and req.draft_mode != "clean":
        raise AppError(400, "INVALID_DRAFT_MODE", "只能在工作稿清稿中略过待人工核对项")
    if req.draft_mode is not None:
        # 本轮本文件内撤销或忽略的采纳属于真实竞态；其他文件/轮次或不存在的 ID 仍是 404。
        if any(fid not in rows for fid in requested_ids):
            raise AppError(404, "FINDING_NOT_FOUND", "所选问题不存在或不属于该轮次与文件")
        adopted = {f.id for f in all_findings if f.handling_status == "adopted"}
        if set(requested_ids) != adopted or len(requested_ids) != len(adopted):
            raise AppError(409, "DRAFT_CHANGED", "已采纳条目发生变化，请刷新工作稿再保存")
    findings = _filter_requested_findings(all_findings, requested_ids)
    overrides = {item.finding_id: item.text for item in req.items if item.text is not None}

    original, anchors = load_source(db, file)
    if req.draft_mode is not None and file.ext == "docx" and hashlib.sha256(original).hexdigest() != file.sha256.lower():
        raise AppError(409, "FILE_SHA256_MISMATCH", "送审原件指纹不符，未输出文件")
    evaluated, conflicts = _evaluate_all(db, run, file, anchors, findings, rows, overrides)

    if req.draft_mode is not None:
        tokens = {it.finding_id: it.preview_token for it in req.items}
        if any(tokens[ev.finding.id] != ev.item.preview_token for ev in evaluated):
            raise AppError(409, "DRAFT_CHANGED", "建议或讨论稿已变化，请刷新后核对，未输出文件")
    if conflicts and not req.skip_blocked_adoptions:
        raise AppError(409, "REVISION_CONFLICT", "所选修订中存在同段落重叠冲突，请择一应用或先讨论合并")

    # 只从完整、重新核验过的采纳集合中写入；重叠双方全部保留给人工决定。
    applicable_list = [ev for ev in evaluated if ev.item.applicable and not ev.item.conflict_with]
    skip_reasons: dict[str, int] = {}
    for ev in evaluated:
        reason = "CONFLICT" if ev.item.conflict_with else ev.item.reason_code
        if reason:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

    if req.draft_mode is not None:
        if skip_reasons and not req.skip_blocked_adoptions:
            reason = next(iter(skip_reasons))
            raise AppError(409, reason, "工作稿未生成：" + REASON_TEXTS[reason])
    if not applicable_list:
        first_reason = next(iter(skip_reasons), "NO_APPLICABLE_REVISIONS")
        detail_msg = REASON_TEXTS.get(first_reason, "所选问题均不满足自动修订条件")
        raise AppError(409, "NO_APPLICABLE_REVISIONS", f"未能应用任何修订：{detail_msg}")

    # 按段落分组
    by_para: dict[int, list[_Evaluated]] = {}
    for ev in applicable_list:
        assert ev.span is not None
        by_para.setdefault(id(ev.span.paragraph_elem), []).append(ev)

    # 在修改 XML 前，独立计算每个段落接受本轮修订后的预期文本
    all_paras = list(anchors.document.element.iter(_W + "p"))
    expected_para_texts: list[str] = []
    for p in all_paras:
        group = by_para.get(id(p))
        expected_para_texts.append(_compute_expected_para_text(p, group) if group else _para_text_all(p))

    next_id = [_max_wid(anchors.document.element) + 1]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_del_ids: set[str] = set()
    new_ins_ids: set[str] = set()

    try:
        for group in by_para.values():
            # 同段落无冲突多条按偏移从右到左倒序应用
            group.sort(key=lambda e: (e.span.char_start, e.span.char_end), reverse=True)
            for ev in group:
                _apply_one_revision(ev, next_id, timestamp, new_del_ids, new_ins_ids)

        result = _save_revised(anchors, original)
        validate_revised(
            original,
            result,
            expected_para_texts=expected_para_texts,
            new_del_ids=new_del_ids,
            new_ins_ids=new_ins_ids,
        )
        if req.draft_mode == "clean":
            # 只接受刚才生成的两组唯一 ID；绝不能按作者名或全篇接受。
            root = anchors.document.element
            for el in list(root.iter(_W + "del")):
                if el.get(_W + "id") in new_del_ids:
                    el.getparent().remove(el)
            for el in list(root.iter(_W + "ins")):
                if el.get(_W + "id") in new_ins_ids:
                    for child in list(el):
                        el.addprevious(child)
                    el.getparent().remove(el)
            result = _save_revised(anchors, original)
            _validate_clean(original, result, expected_para_texts)
    except AppError:
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RevisionValidationError) else "BUILD_FAILED"
        logger.error("修订版校验失败 task=%s run=%s reason=%s", run.task_id, run.id, reason)
        raise AppError(500, "REVISED_VALIDATION_FAILED", "生成修订版时校验未通过，未输出文件") from None

    return _output_filename(file, clean=req.draft_mode == "clean"), result, len(applicable_list), len(evaluated) - len(applicable_list), skip_reasons

def _validate_clean(original: bytes, result: bytes, expected: list[str]) -> None:
    """重开实际交付的清稿，核验段落正文、原有修订、其他包部件。"""
    from lxml import etree
    Document(BytesIO(result))
    before, after = _parts(original), _parts(result)
    if before.keys() != after.keys() or any(after[k] != v for k, v in before.items() if k not in _MUTABLE_REVISED):
        raise RevisionValidationError("CLEAN_PART_CHANGED")
    old, new = (safe_xml(parts["word/document.xml"]) for parts in (before, after))
    if [_para_text_all(p) for p in new.iter(_W + "p")] != expected:
        raise RevisionValidationError("CLEAN_TEXT_CHANGED")

    def history(root):
        return [etree.tostring(el, method="c14n", exclusive=True) for el in root.iter()
                if el.tag in (_W + "del", _W + "ins", _W + "moveFrom", _W + "moveTo")]

    if history(old) != history(new):
        raise RevisionValidationError("CLEAN_HISTORY_CHANGED")
