"""脱敏稿导出（供外部智能体使用）与外部回复本机还原。

安全约束：
- 导出正文绝不包含原始文件名（文件名可能含真实公司名）；
- 导出前必须执行与模型网关一致的出口复检（leaks.find_leaks），命中未处理项时拦截导出；
- 不导出代号对照表；
- 还原仅在内存完成并通过 HTTPS 返回给任务所有者本人，不落库、不写日志。
"""
import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from app.db.models import Task, TaskFile
from app.redaction import engine, leaks, restore
from app.security.errors import AppError

ExportFormat = Literal["md", "txt"]

_LOC_PREFIX = re.compile(r"^\[(F(\d+)-[^\]]+)\]\s*")
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_DATE_NOTICE_PREFIX = "文中日期已整体平移"
_AGENT_NOTE = (
    "本文档已完成企业安全脱敏，文中方括号代号（如 [我方]、[客户_A]、[[ORG_1]]、[金额_1] 等）"
    "均为占位符。分析或修改时请原样保留这些代号，不要臆测或改写，以便返回商衡 SI 本机还原。"
)


@dataclass(frozen=True)
class ExportResult:
    text: str
    filename: str
    chars: int
    blocked: bool
    leak_count: int
    leaks: list[leaks.Leak]


@dataclass(frozen=True)
class RestoreResult:
    text: str
    restored_count: int
    unresolved_codes: list[str]
    date_shifted: bool


def _safe_filename(db: DbSession, task: Task, fmt: ExportFormat) -> str:
    main = db.scalar(
        select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.is_main.desc(), TaskFile.seq)
    )
    stem = (main.original_name if main else None) or task.title or "脱敏稿"
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    cleaned = _BAD_FILENAME.sub("_", stem).strip(" ._")[:60]
    base = cleaned or "脱敏稿"
    return f"{base}-脱敏稿.{fmt}"


def format_outbound_for_agent(
    raw_text: str,
    *,
    fmt: ExportFormat = "md",
    include_locs: bool = False,
    include_header: bool = True,
) -> str:
    """把 build_outbound_text 输出整理为适合发给外部智能体的 Markdown 或纯文本。"""
    lines = raw_text.splitlines()
    idx = 0
    party_line = ""
    date_line = ""
    if idx < len(lines) and lines[idx].startswith("【主体说明】"):
        party_line = lines[idx]
        idx += 1
    if idx < len(lines) and lines[idx].startswith(_DATE_NOTICE_PREFIX):
        date_line = lines[idx]
        idx += 1
    body_lines = [line for line in lines[idx:] if line.strip()]

    file_seqs: list[int] = []
    parsed: list[tuple[int | None, str, str]] = []
    for line in body_lines:
        m = _LOC_PREFIX.match(line)
        if m:
            loc = m.group(1)
            seq = int(m.group(2))
            if seq not in file_seqs:
                file_seqs.append(seq)
            parsed.append((seq, loc, line[m.end():]))
        else:
            parsed.append((None, "", line))
    multi_file = len(file_seqs) > 1

    if fmt == "txt":
        out: list[str] = []
        if include_header:
            out.append(f"【脱敏说明】{_AGENT_NOTE}")
            if party_line:
                out.append(party_line)
            if date_line:
                out.append(f"【日期提示】{date_line}")
            if out:
                out.append("")
        current_seq: int | None = None
        for seq, loc, content in parsed:
            if multi_file and seq is not None and seq != current_seq:
                if current_seq is not None:
                    out.append("")
                out.append(f"--- 文件 {seq} ---")
                current_seq = seq
            out.append(f"[{loc}] {content}" if include_locs and loc else content)
        return "\n".join(out).strip()

    # Markdown 格式
    blocks: list[str] = ["# 脱敏文档"]
    if include_header:
        header_lines = [f"> **脱敏说明**：{_AGENT_NOTE}"]
        if party_line:
            header_lines.append(f"> **主体说明**：{party_line.removeprefix('【主体说明】')}")
        if date_line:
            header_lines.append(f"> **日期提示**：{date_line}")
        blocks.append("\n".join(header_lines))

    current_seq = None
    for seq, loc, content in parsed:
        if multi_file and seq is not None and seq != current_seq:
            blocks.append(f"## 文件 {seq}")
            current_seq = seq
        rendered = f"`[{loc}]` {content}" if include_locs and loc else content
        if content.startswith("【报价明细表："):
            blocks.append(f"> {rendered}")
        else:
            blocks.append(rendered)
    return "\n\n".join(blocks).strip()


def export_for_agent(
    db: DbSession,
    task: Task,
    *,
    fmt: ExportFormat = "md",
    include_locs: bool = False,
    include_header: bool = True,
) -> ExportResult:
    """校验任务脱敏内容并生成可导出文本；出口复检有未处理项时拦截。"""
    if not engine._body_rows(db, task.id):
        raise AppError(422, "NO_REDACTED_CONTENT", "当前任务暂无可导出的脱敏正文")

    filename = _safe_filename(db, task, fmt)
    leak_items, other = leaks.find_leaks(db, task)
    total_leaks = len(leak_items) + other
    if total_leaks > 0:
        return ExportResult(
            text="",
            filename=filename,
            chars=0,
            blocked=True,
            leak_count=total_leaks,
            leaks=leak_items[:50],
        )

    raw_text = engine.build_outbound_text(db, task)
    formatted = format_outbound_for_agent(
        raw_text, fmt=fmt, include_locs=include_locs, include_header=include_header
    )
    return ExportResult(
        text=formatted,
        filename=filename,
        chars=len(formatted),
        blocked=False,
        leak_count=0,
        leaks=[],
    )


def restore_external_text(db: DbSession, task: Task, text: str) -> RestoreResult:
    """用本任务的代号对照表与日期平移记录，在本机还原外部智能体的回复文本。"""
    mapping = engine.load_redaction_map(db, task.id)
    dates = engine.load_date_pairs(db, task.id)
    checked = restore.check(text, mapping, dates=dates, bid=(task.kind == "bid"))
    unresolved = list(dict.fromkeys(
        m.raw for m in checked.marks if m.kind in ("unknown", "variant")
    ))
    return RestoreResult(
        text=checked.text,
        restored_count=checked.restored,
        unresolved_codes=unresolved,
        date_shifted=dates is not None,
    )
