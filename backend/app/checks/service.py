"""本地校验编排、加密持久化、纯文本摘要与本地查询。"""
import re
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, select

from app.checks.amounts import QuoteTableCheck, check_tables, check_uppercase
from app.checks.consistency import check_consistency, compared_tables, contract_amount
from app.checks.dates import check_dates
from app.checks.content import check_content
from app.checks.installments import check_installments
from app.checks.references import check_references
from app.checks.model import CheckFile, CheckNode, CheckResult, soften_ocr
from app.db.models import DocNode, LocalFinding, TaskFile
from app.redaction.tables import table_cell
from app.security import crypto
from app.laws.index import LawIndex, load as load_laws


@dataclass
class Evaluation:
    results: list[CheckResult]
    tables: list[QuoteTableCheck]


def evaluate(nodes: list[CheckNode], files: list[CheckFile], today: date, laws: LawIndex | None = None,
             aliases=(), *, grids: list[dict] | None = None) -> Evaluation:
    tables, results = check_tables(nodes, files, grids=grids)
    from app.checks.finance import check_finance
    from app.checks.formula import check_formulas
    results += check_finance(nodes)
    results += check_formulas(nodes)
    results += check_uppercase(nodes)
    results += check_consistency(nodes, files, tables, aliases, grids=grids)
    results += check_content(nodes)
    results += check_dates(nodes, today)
    results += check_installments(nodes, files)
    results += check_references(nodes, laws=laws)
    results = soften_ocr(results, nodes)  # L-05、L-13、L-14 等（报价表与大小写已在各自检查内降级）
    order = {code: i for i, code in enumerate(("L-01", "L-02", "L-03", "L-INFO", "L-04", "L-05", "L-06", "L-07", "L-08", "L-09", "L-10", "L-11", "L-13", "L-14", "L-15", "L-16", "L-17", "L-18", "L-19", "L-20", "L-21"))}
    positions = {node.loc: i for i, node in enumerate(nodes)}
    results.sort(key=lambda r: (order[r.code], r.file_seq or 0, positions.get(r.locs[0], -1) if r.locs else -1))
    return Evaluation(results, tables)


def load_inputs(db, task_id: uuid.UUID, *, file_ids=None) -> tuple[list[CheckNode], list[CheckFile]]:
    query = select(TaskFile).where(TaskFile.task_id == task_id)
    if file_ids is not None:
        query = query.where(TaskFile.id.in_(file_ids))
    files = list(db.scalars(query.order_by(TaskFile.seq)))
    seqs = {f.id: f.seq for f in files}
    rows = db.scalars(select(DocNode).join(TaskFile, TaskFile.id == DocNode.file_id)
                      .where(DocNode.task_id == task_id, DocNode.file_id.in_(list(seqs)), DocNode.part == "body").order_by(TaskFile.seq, DocNode.ord))
    nodes = [CheckNode(n.loc, crypto.decrypt_text(n.text_enc) if n.text_enc else "", seqs[n.file_id], n.clause_no,
                       n.hidden_spans, crypto.decrypt_text(n.formula_enc) if n.formula_enc else None,
                       n.sheet, n.cell_ref, n.ocr_conf, n.bbox) for n in rows]
    return nodes, [CheckFile(f.seq, f.is_main, f.ext, f.doc_type, list(f.warnings or [])) for f in files]


def _load_grids(db, task_id: uuid.UUID, *, seqs: set[int] | None = None) -> list[dict]:
    query = select(TaskFile.seq, TaskFile.docx_grid).where(TaskFile.task_id == task_id, TaskFile.docx_grid.is_not(None))
    return [g for seq, g in db.execute(query).all() if isinstance(g, dict) and (seqs is None or seq in seqs)]


def run_checks(db, task, today: date) -> None:
    nodes, files = load_inputs(db, task.id)
    if task.status in ('draft', 'awaiting_confirm') and task.latest_run_id is None:
        parsed = set(db.scalars(select(TaskFile.seq).where(TaskFile.task_id == task.id,
                                 TaskFile.parser_version.is_not(None), TaskFile.parse_error.is_(None))))
        nodes = [n for n in nodes if n.file_seq in parsed]
        files = [f for f in files if f.seq in parsed]
    grids = _load_grids(db, task.id, seqs={f.seq for f in files})
    titles = {title for node in nodes for title in re.findall(r'《([^《》]+)》', node.text)}
    from app.redaction.engine import _load_terms
    aliases = [(term.text, term.alias_of) for term in (_load_terms(db) if len(files) >= 2 else [])
               if term.kind == 'learned' and term.alias_of]
    evaluation = evaluate(nodes, files, today, laws=load_laws(db, titles), aliases=aliases, grids=grids)
    file_ids = dict(db.execute(select(TaskFile.seq, TaskFile.id).where(TaskFile.task_id == task.id)).all())
    loc_files = dict(db.execute(select(DocNode.loc, DocNode.file_id).where(DocNode.task_id == task.id)).all())
    db.execute(delete(LocalFinding).where(LocalFinding.task_id == task.id))
    for result in evaluation.results:
        file_id = loc_files.get(result.locs[0]) if result.locs else None
        db.add(LocalFinding(task_id=task.id, file_id=file_id or file_ids.get(result.file_seq),
                            check_code=result.code, severity=result.severity, locs=result.locs,
                            detail_enc=crypto.encrypt_text(result.detail), ai_summary=result.ai_summary))
    db.flush()


def run_table_checks(db, task) -> None:
    """助手只核验表格，不推定会话文件有合同关系。"""
    from app.checks.finance import check_finance
    from app.checks.formula import check_formulas
    nodes, files = load_inputs(db, task.id)
    eligible = {f.seq for f in files if f.ext in ('xlsx', 'xls', 'docx', 'doc', 'pdf', 'jpg', 'png')}
    nodes = [n for n in nodes if n.file_seq in eligible and table_cell(n.loc)]
    table_files = {n.file_seq for n in nodes}
    files = [f for f in files if f.seq in eligible and (f.ext in ('xls', 'xlsx') or f.seq in table_files)]
    grids = _load_grids(db, task.id, seqs={f.seq for f in files})
    _, results = check_tables(nodes, files, grids=grids)
    results += check_uppercase(nodes) + check_finance(nodes) + check_formulas(nodes)
    results = soften_ocr(results, nodes)
    db.execute(delete(LocalFinding).where(LocalFinding.task_id == task.id))
    loc_files = dict(db.execute(select(DocNode.loc, DocNode.file_id).where(DocNode.task_id == task.id)).all())
    file_ids = dict(db.execute(select(TaskFile.seq, TaskFile.id).where(TaskFile.task_id == task.id)).all())
    for result in results:
        file_id = loc_files.get(result.locs[0]) if result.locs else file_ids.get(result.file_seq)
        db.add(LocalFinding(task_id=task.id, file_id=file_id,
                            check_code=result.code, severity=result.severity, locs=result.locs,
                            detail_enc=crypto.encrypt_text(result.detail), ai_summary=result.ai_summary))
    db.flush()


def table_notes(nodes, files, *, grids: list[dict] | None = None) -> dict[str, str]:
    tables, _ = check_tables(nodes, files, grids=grids)
    cross = check_consistency(nodes, files, tables, grids=grids)
    total = contract_amount(nodes, files)
    compared = {t.table for t in compared_tables(nodes, files, tables, grids=grids)}
    notes = {}
    for table in tables:
        if not table.recognized:
            notes[table.table] = "未识别报价表结构，未做金额核验"
            continue
        parts = ["金额未核验" if not table.rows_checked else
                 f"金额计算有 {table.row_errors} 行不一致" if table.row_errors else "金额计算一致"]
        if table.rows_skipped:
            parts.append(f"{len(table.rows_skipped)} 行未核验")
        if table.rows_unsure:
            parts.append(f"{table.rows_unsure} 行数字来自扫描件识读且计算不一致，请核对原件")
        if table.total_ok is not None:
            parts.append("合计一致" if table.total_ok else "合计不一致")
        if total is not None and table.table in compared:
            codes = {r.code for r in cross if r.locs and table_cell(r.locs[-1])
                     and table_cell(r.locs[-1])[0] == table.table}
            parts.append("币种与合同总价不一致" if "L-06" in codes else
                         "合计与合同总价不一致" if "L-05" in codes else "合计与合同总价一致")
        notes[table.table] = "，".join(parts)
    return notes


def local_summary(db, task, file_ids=None) -> str:
    """file_ids 给定时只取这些文件的结果（助手：解析期间可提问，未确认文件的校验摘要不外发）。"""
    query = select(LocalFinding).where(LocalFinding.task_id == task.id, LocalFinding.check_code != 'L-12')
    if file_ids is not None:
        query = query.where(LocalFinding.file_id.in_(list(file_ids)))
    rows = db.scalars(query.order_by(LocalFinding.id))
    if file_ids is not None:
        locs = set(db.scalars(select(DocNode.loc).where(DocNode.task_id == task.id, DocNode.file_id.in_(file_ids))))
        rows = [r for r in rows if r.locs and set(r.locs) <= locs]
    return "\n".join(f"[{r.check_code}] {r.ai_summary}" for r in rows)


def list_findings(db, task, *, file_ids=None) -> list[dict]:
    if task.status in ("parsing", "parse_failed"):
        return []
    file_query = select(TaskFile).where(TaskFile.task_id == task.id)
    if file_ids is not None:
        file_query = file_query.where(TaskFile.id.in_(file_ids))
    files = {f.id: f for f in db.scalars(file_query)}
    # 位置只取未加密元数据；报告在原文清理后仍可复用。
    nodes = {r.loc: r for r in db.execute(select(DocNode.loc, DocNode.sheet, DocNode.cell_ref, DocNode.clause_no)
                                         .where(DocNode.task_id == task.id, DocNode.file_id.in_(list(files))))}
    query = select(LocalFinding).where(LocalFinding.task_id == task.id)
    if file_ids is not None:
        query = query.where(LocalFinding.file_id.in_(list(files)))
    rows = list(db.scalars(query.order_by(LocalFinding.id)))
    if file_ids is not None:
        rows = [r for r in rows if r.locs and set(r.locs) <= nodes.keys()]
    rows.sort(key=lambda r: ({"high": 0, "medium": 1, "low": 2}[r.severity], r.id))
    out = []
    for row in rows:
        file = files.get(row.file_id)
        name = file.original_name if file else ""
        loc = row.locs[0] if row.locs else ""
        node = nodes.get(loc)
        table = re.search(r"-T(\d+)-R(\d+)-C\d+$", loc)
        if node and node.sheet and node.cell_ref:
            shown = f"{node.sheet} {node.cell_ref}"
        elif table:
            shown = f"表{table[1]} 第{table[2]}行"
        else:
            shown = node.clause_no if node and node.clause_no else loc
        out.append(dict(id=row.id, check_code=row.check_code, severity=row.severity, locs=row.locs,
                        file_id=str(row.file_id) if row.file_id else None, file_name=name,
                        location=" ".join(x for x in (name, shown) if x), detail=crypto.decrypt_text(row.detail_enc)))
    return out


def local_evidence(db, task, file_ids):
    """只存不可逆的核对依据；没有独立密文快照时，不跨重算猜测历史记录。"""
    from types import SimpleNamespace
    from app.redaction.leaks import review_fingerprint
    rows = list_findings(db, task, file_ids=file_ids)
    proof = review_fingerprint([], SimpleNamespace(real_values=(), terms=(), placeholders=(), kept=()),
                               "review-local-v1", [str(i) for i in file_ids], rows)
    return proof, rows


def run_findings(db, task, run):
    """历史接口与 Word 共用：旧范围、来源缺失或内容已变更时不给最新检查。"""
    from app.security.errors import AppError
    def unavailable():
        return AppError(409, "RUN_LOCAL_UNAVAILABLE", "本轮本地校验依据缺失或已失效，无法回溯")
    if run.task_id != task.id or not run.file_ids or not (run.receipt or {}).get("local_proof_v1"):
        raise unavailable()
    try:
        ids = [uuid.UUID(fid) for fid in run.file_ids]
    except (TypeError, ValueError, AttributeError):
        raise unavailable() from None
    available = set(db.scalars(select(TaskFile.id).where(TaskFile.task_id == task.id, TaskFile.id.in_(ids),
                                                        TaskFile.original_deleted_at.is_(None))))
    if available != set(ids):
        raise unavailable()
    if run.local_checks_enc is None:
        raise unavailable()
    import json
    try:
        return json.loads(crypto.decrypt_text(run.local_checks_enc))
    except (ValueError, crypto.DecryptionError):
        raise unavailable() from None


def freeze_template_findings(db, run, task):
    """本轮所选材料的范本未匹配项没有正文锚点，只能按该轮来源快照展示。"""
    import json
    if run.task_id != task.id or not run.file_ids or not run.local_checks_enc:
        return
    rows = json.loads(crypto.decrypt_text(run.local_checks_enc))
    rows = [r for r in rows if r.get("check_code") != "L-12"]
    # compare.start 刚按当前审核范围重建的 L-12；不查其他任务或其他轮次。
    for row in db.scalars(select(LocalFinding).where(LocalFinding.task_id == task.id,
                                                    LocalFinding.check_code == "L-12").order_by(LocalFinding.id)):
        rows.append(dict(id=row.id, check_code=row.check_code, severity=row.severity, locs=[],
                         file_id=None, file_name="", location="本轮所选材料·范本对照",
                         detail=crypto.decrypt_text(row.detail_enc)))
    run.local_checks_enc = crypto.encrypt_text(json.dumps(rows, ensure_ascii=False))
    db.commit()
