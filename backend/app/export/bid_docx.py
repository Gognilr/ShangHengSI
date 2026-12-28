"""标书初审 Word 问题清单（V35-E-01 定位收缩）：读取结果页共用的结论，在内存中生成。

先写本次检查范围与下一步，再列问题、依据与位置。
"""
import io
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from docx.enum.text import WD_COLOR_INDEX
from docx.shared import Cm, Pt
from sqlalchemy import select

from app.bid import results
from app.bid.conclusion import DECLARATION as CONCLUSION_DECLARATION
from app.db.models import BidBidder, BidProject, BidRequirement, LlmCall, Task, TaskFile, User
from app.export.report_docx import _clean, _font, _heading, _new_document, _table
from app.security import crypto

DECLARATION = CONCLUSION_DECLARATION + "本清单只供招标方经办人员内部使用。"
GROUP = {"qualification": "资格条件", "substantive": "★ 条款", "veto": "否决条款", "pricing": "报价要求",
         "validity": "有效期与保证金", "signing": "签章与格式页", "general": "必须 / 不得", "format": "投标文件格式（范本）"}
GROUP_ORDER = {key: i for i, key in enumerate(("veto", "substantive", "qualification", "pricing", "validity", "signing", "general", "format"))}
METHOD = {"local": "本机检查", "model": "模型补查", "manual": "只列出"}
SIGN = {"stamped": "已盖章", "missing": "缺章", "unclear": "看不清", None: "未标注"}
SECTION = {"tech": "技术参数章节，已降一档", "price": "报价章节，已升一档"}
MAX_TEXT = 600       # 并排对照每侧最多摘录的字数
TOTAL_W = 26.7       # 横向 A4 可用宽度（cm）
STATE = {
    "complete": "本机初审已完成", "scanning": "初步结果 · 扫描页识别中", "updating": "初步结果 · 正在补算",
    "ocr_recheck_failed": "扫描补算失败 · 保留上一版", "expired": "补算已停止 · 保留上一版",
    "coverage_unknown": "历史覆盖未知", "checking": "检查中", "check_failed": "检查失败", "not_started": "尚未检查",
    "clear": "✓", "findings": "发现待核实事项", "insufficient": "材料不足或未覆盖", "manual": "需人工核对",
}
SOURCE = {"local": "本机检查", "model": "模型补查", "manual": "人工标注"}


# ---------------------------------------------------------------- 小工具

_BLOCKED_REPORT_WORDS = ("要求响应矩阵", "报价分析", "签字栏", "评标委员会", "确凿", "需核实", "超最高限价", "投标有效期 60 天")


def _note(row):
    text = row.get("note") or ""
    for word in _BLOCKED_REPORT_WORDS:
        text = text.replace(word, "〔用语省略〕")
    return f"（经办备注：{text}）" if text else ""


def _plain(value) -> str:
    return _clean(value) if value not in (None, "") else "—"


def _para(doc, text, bold=False, size=10.5, indent=None):
    p = doc.add_paragraph()
    if indent:
        p.paragraph_format.left_indent = Pt(indent)
    _font(p.add_run(_clean(text)), size, bold)
    return p


def _sub(doc, title):
    p = doc.add_paragraph()
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.space_before = Pt(6)
    _font(p.add_run(_clean(title)), 10.5, True)


def _widths(first, count, rest=TOTAL_W):
    """首列固定，其余列平分剩余宽度。"""
    each = round((rest - first) / max(count, 1), 2)
    return [first] + [each] * count


def same_spans(text: str, other: str, n: int = 8) -> list[tuple[str, bool]]:
    """两段文字中相同的部分（连续 n 字以上）；与界面并排对照的高亮口径一致。"""
    if len(text) < n or len(other) < n:
        return [(text, False)]
    grams = {other[i:i + n] for i in range(len(other) - n + 1)}
    hit = [False] * len(text)
    for i in range(len(text) - n + 1):
        if text[i:i + n] in grams:
            for j in range(i, i + n):
                hit[j] = True
    out, i = [], 0
    while i < len(text):
        j = i
        while j < len(text) and hit[j] == hit[i]:
            j += 1
        out.append((text[i:j], hit[i]))
        i = j
    return out


def _clip(text, n=MAX_TEXT):
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"


# ---------------------------------------------------------------- 数据

class _Data:
    def __init__(self, db, task: Task, user: User):
        self.db, self.task, self.user = db, task, user
        self.project = db.get(BidProject, task.id)
        self.bidders = list(db.scalars(select(BidBidder).where(BidBidder.task_id == task.id).order_by(BidBidder.seq)))
        self.names = {str(b.id): crypto.decrypt_text(b.name_enc) for b in self.bidders}
        self.files = list(db.scalars(select(TaskFile).where(TaskFile.task_id == task.id).order_by(TaskFile.seq)))
        self.file_names = {str(f.id): f.original_name for f in self.files}
        self.view = results.check_view(db, task)
        self.findings = {e["id"]: e for e in self.view["conclusion"]["findings"]}
        self.reqs = {str(r["id"]): r for r in self.view["requirements"]}
        # 条款出处：条款原文所在的招标文件
        self.req_files = {str(r.id): self.file_names.get(str((r.locs or [{}])[0].get("file_id")), "")
                          for r in db.scalars(select(BidRequirement).where(BidRequirement.task_id == task.id))}
        self.codes = {str(b.id): b.code.strip("（）()") for b in self.bidders}
        self.models = sorted(db.scalars(select(LlmCall.model_name).where(
            LlmCall.task_id == task.id, LlmCall.purpose == "bid", LlmCall.status == "sent").distinct()))
        self.now = datetime.now(ZoneInfo("Asia/Shanghai"))

    def name(self, bidder_id) -> str:
        return self.names.get(str(bidder_id), "已移除的投标人")

    def who(self, item) -> str:
        return "、".join(self.name(i) for i in item["bidder_ids"])

    def place(self, p) -> str:
        file = p.get("file") or self.file_names.get(str(p.get("file_id")), "文件")
        if p.get("page"):
            return f"{file} 第 {p['page']} 页"
        if p.get("image"):
            return f"{file} 第 {p['image']} 张图片"
        return f"{file} · 节点 {p['loc']}" if p.get("loc") else file


def _scope_counts(row):
    out = []
    if row["bidder_count"] is not None:
        out.append(f"{row['bidder_count']} 家")
    for key, unit in (("file_count", "份比对文件"), ("input_file_count", "份已读投标文件"),
                      ("checked_response_count", "条响应"), ("certificate_file_count", "份证书文件"),
                      ("signing_file_count", "份签章文件")):
        if row.get(key) is not None:
            out.append(f"{row[key]} {unit}")
    if row["finding_ids"]:
        out.append(f"{len(row['finding_ids'])} 条事项")
    elif row.get("excluded_count"):
        out.append(f"已排除 {row['excluded_count']} 条")
    if row["manual_count"]:
        out.append(f"{row['manual_count']} 项人工核对")
    return " · ".join(out)


def _action_text(d, action):
    return " · ".join(filter(None, (action["text"], d.name(action["bidder_id"]) if action.get("bidder_id") else "",
                                    d.place(action) if action.get("file") else "", action.get("reason"))))


def _first_locations(d, entry):
    if entry.get("evidence"):
        sides = entry["evidence"][0]["sides"]
        locations = [
            f"{d.name(bid)} · {d.place((side.get('places') or [side])[0])}"
            for bid, side in sides.items() if bid != "tender"
            and (side.get("places") or side.get("file") or side.get("file_id"))
        ]
        return "；".join(locations[:2]) + (f" 等 {len(locations)} 家" if len(locations) > 2 else "")
    return "；".join(dict.fromkeys(d.place(p) for p in entry.get("places", [])[:2]))


def _front(doc, d: _Data, scope: str):
    summary = d.view["conclusion"]["project_summary"]
    full = scope == "full"
    scope_findings = [e for e in d.findings.values() if full or e["kind"] == "clue"]
    findings = [e for e in scope_findings if e.get("review_state", "pending") == "pending"]
    actions = [a for a in summary["manual_actions"] if full or not a.get("check") or a["check"] == "comparison"]
    counts = summary["counts"]
    _sub(doc, "本次摘要")
    _para(doc, f"{d.task.title} · 全项目 · {'全部问题' if full else '只含串标线索'}", size=9.5)
    status = STATE[summary["state"]]
    if summary["state"] == "complete" and any(a["type"] in {"unread_file", "pending_scan", "empty_scan", "scan_limit"} for a in actions):
        status += " · 部分材料未覆盖"
    _para(doc, status + "。" + (f"本次纳入 {counts['bidders']} 家、{counts['files']} 份文件。"
          if counts is not None else "实际纳入的家数与文件数未知。"), bold=True)
    comparison = d.view["conclusion"]["collusion"]
    _para(doc, comparison["text"], size=9.5)
    if full:
        next_action = summary["next_action"]
    else:
        next_action = "查看跨家线索的原件证据" if findings else actions[0]["text"] if actions else None
    next_action = next_action or ("重试更新" if summary["state"] == "ocr_recheck_failed" else "查看检查范围")
    _para(doc, f"下一步 · {next_action}", size=9.5)
    if note := summary.get("coverage_note"):
        _para(doc, note, size=9.5)
    _sub(doc, "检查范围")
    if scans := summary.get("scans"):
        _para(doc, f"纳入本次检查的扫描页 {scans['done']} / {scans['total']}", size=9.5)
    for row in summary["checks"]:
        baseline = row.get("baseline_removed") or {}
        removed = (f"已剔除与招标文件相同的句子 {baseline.get('sentences', 0)} 句、图片 {baseline.get('images', 0)} 张"
                   if baseline.get("sentences") or baseline.get("images") else "")
        details = " · ".join(filter(None, (STATE[row["state"]], row["basis"], _scope_counts(row), removed)))
        _para(doc, f"{row['title']} · 全项目 · {details}", size=9.5)
    _sub(doc, "待核实事项")
    # 同一后端处置投影，去除已和发现事项共用键的人工核对项。
    scope_rows = {e["id"]: e for e in scope_findings}
    for action in actions:
        scope_rows.setdefault(action["key"], action)
    state_counts = {status: sum(r.get("review_state", "pending") == status for r in scope_rows.values())
                    for status in ("pending", "confirmed", "dismissed", "clarify")}
    _para(doc, f"本报告范围：待核实 {state_counts['pending']} 项，已确认 {state_counts['confirmed']} 项，"
               f"已排除 {state_counts['dismissed']} 项，需澄清 {state_counts['clarify']} 项。", size=9.5)
    if findings:
        first = findings[0]
        _para(doc, f"{len(findings)} 条{'跨家线索' if not full else '待核实事项'} · 首条：{_clip(first['title'], 110)} · {SOURCE[first['source']]}", size=9.5)
        if locations := _first_locations(d, first):
            _para(doc, locations, size=9.5)
    else:
        text = ("已检查材料未发现待提示事项。" if counts is not None and comparison["coverage"] == "complete"
                else "没有可列出的事项；请结合实际覆盖及未读材料核对。")
        excluded = summary.get("excluded_count") if full else summary["checks"][-1].get("excluded_count")
        _para(doc, text + (f"已排除 {excluded} 条。" if excluded else ""), size=9.5)
    _sub(doc, "人工核对")
    if actions:
        first = next((a for a in actions if a.get("file")), actions[0])
        _para(doc, f"{len(actions)} 项需人工核对 · {_action_text(d, first | {'reason': None})}", size=9.5)
    else:
        _para(doc, "本次结果没有列出人工待办。", size=9.5)
    doc.add_page_break()
    return actions

def _cover(doc, d: _Data, scope: str):
    bidders = "、".join(d.names.values()) or "—"
    tenders = "\n".join(f.original_name for f in d.files if f.bidder_id is None) or "—"
    from app.bid.folders import category_name
    category = category_name(d.db, d.project.category_id)
    rows = [("项目名称", d.task.title), *([("项目分类", category)] if category else []),
            ("任务填写的开标日期", d.project.opening_date.isoformat()), ("经办人", d.user.display_name),
            ("生成时间", d.now.strftime("%Y-%m-%d %H:%M")), ("投标人", f"{len(d.bidders)} 家（按录入顺序）：{bidders}"),
            ("招标文件", tenders), ("范围", "全部问题" if scope == "full" else "只含串标线索")]
    _table(doc, ("项目", "内容"), rows, (3.5, 23.2))
    _heading(doc, "检查方式")
    _para(doc, "文件属性、相同图片、联系信息、相似段落、报价与确定性检查（多个报价、大小写、合计、证书有效期，以及 ★ 与否决条款中的工期、"
               "交货期、质保期、类似业绩等）均在本机完成，招标文件与投标文件原文不外发。")
    if d.task.policy == "local_only":
        _para(doc, "本项目只做本地检查，未调用模型。")
    elif d.project.model_state == "done" and d.models:
        _para(doc, f"★ 与否决条款中本机判断不了的，由 {'、'.join(d.models)} 补查：只发送检索出的相关片段（已在本机保护企业与个人信息），"
                   "投标人以代号表示，结果在本机还原。")
    p = _para(doc, CONCLUSION_DECLARATION, bold=True)
    p.paragraph_format.space_before = Pt(6)


def _coverage(doc, d: _Data):
    _sub(doc, "覆盖说明与限制")
    notes = list(d.view["coverage"])
    # 补算中断时文件可能已更新，本轮以冻结的检查说明为准。
    if d.view["ocr_result"]["state"] == "final":
        seen = set(notes)
        for f in d.files:
            for warning in f.warnings or []:
                line = f"{f.original_name}：{warning}"
                if "正在后台识别" not in warning and line not in seen:
                    seen.add(line)
                    notes.append("当前文件识别提示（不改变本轮检查范围）：" + line)
    if d.task.policy == "local_only":
        notes.append("本项目只做本地检查，未调用模型。")
    elif d.project.model_state == "done":
        notes.append("模型补查只覆盖检索出的相关片段，未检索到的内容可能被遗漏；引文待核实的请对照原件。")
    if d.task.policy != "local_only":
        from app.bid import model
        notes.extend(model._state(d.project).get("notes", []))
    notes.append("清单未列出的事项不代表投标文件没有问题。")
    for n in notes:
        _para(doc, "· " + n, indent=12)


def _evidence(d: _Data, item) -> list:
    """一条问题或线索的证据文字（不含并排对照）：每行 [(文字, 高亮)]。"""
    lines = []
    for row in item.get("rows", []):
        label, value = row.get("label", ""), row.get("value")
        head = label
        if row.get("count"):
            head += f"（{row['count']} 处）"
        if row.get("chars"):
            head += f"（约 {row['chars']} 字，{row.get('sentences', 0)} 句" + (f"；{SECTION[row['section']]}" if row.get("section") in SECTION else "") + "）"
        if row.get("sha256"):
            value = f"{(value + '，') if value else ''}SHA-256 {row['sha256'][:16]}…，{row.get('width', 0)}×{row.get('height', 0)} 像素"
        if value or row.get("count") or row.get("chars"):
            lines.append(f"{head}：{_clean(value)}" if value else head)
        for bid, file in (row.get("files") or {}).items():
            lines.append(f"  {d.name(bid)}：{_clean(file)}")
        for bid, places in (row.get("places") or {}).items():
            owner = "招标文件" if bid == "tender" else d.name(bid)
            for p in places:
                lines.append(f"  {owner} · {d.place(p)}" + (f"：{_clean(_clip(p['excerpt'], 160))}" if p.get("excerpt") else ""))
    return [x if isinstance(x, list) else [(x, False)] for x in lines]


def _pairs(item) -> list:
    return [(r["left"], r["right"]) for r in item.get("rows", []) if r.get("left") and r.get("right")]


def _price_rows(item) -> list:
    return [r["items"] for r in item.get("rows", []) if r.get("items")]


def _pair_table(doc, d: _Data, item, left, right):
    """两家原文并排，相同文字高亮。"""
    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.autofit = False
    sides = (left, right)
    for cell, side in zip(table.rows[0].cells, sides):
        _font(cell.paragraphs[0].add_run(_clean(f"{d.name(side['bidder_id'])} · {'、'.join(dict.fromkeys(d.place(p) for p in side.get('places', [])))}")), 9, True)
    for cell, side, other in zip(table.rows[1].cells, sides, reversed(sides)):
        for text, hit in same_spans(_clip(side.get("text", "")), _clip(other.get("text", ""))):
            run = cell.paragraphs[0].add_run(_clean(text))
            _font(run, 9)
            if hit:
                run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    for row in table.rows:
        for cell in row.cells:
            cell.width = Cm(TOTAL_W / 2)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def _file_props(f: TaskFile) -> str:
    if f.meta_enc is None:
        return "—"
    props = (json.loads(crypto.decrypt_text(f.meta_enc)) or {}).get("props") or {}
    parts = []
    for key, label in (("creator", "创建程序" if f.ext == 'pdf' else "作者"), ("author", "作者"), ("last_modified_by", "最后保存者"), ("company", "公司"),
                       ("application", "软件"), ("producer", "生成软件"), ("created", "创建")):
        if props.get(key) and f"{label}：{props[key]}" not in parts:
            parts.append(f"{label}：{props[key]}")
    return _clean("；".join(parts)) if parts else "—"


def _entry(doc, d: _Data, e, items, *, bold=False):
    """一条问题：投标人与问题一句话，下面写依据（条款或法条）与位置。"""
    _para(doc, f"{'、'.join(d.name(b) for b in e['bidder_ids'])}：{e['title']} · {SOURCE[e['source']]}", bold=bold)
    req = d.reqs.get(str(e["requirement_id"])) if e.get("requirement_id") else None
    if req:
        _para(doc, f"依据：招标文件{GROUP.get(req['group'], '')}第 {req['seq']} 条：{_clip(req['text'], 200)}", size=9.5, indent=12)
    if e.get("article"):
        law = ("《招标投标法实施条例》第四十条" if e["category"] in ("串通", "串标线索")
               else "《招标投标法实施条例》" if "第五十一条" in e["article"] else "")
        _para(doc, f"依据：{law}{e['article']}", size=9.5, indent=12)
    item = items.get(e.get("item_id") or "")
    if item:
        for line in _evidence(d, item):
            _para(doc, "".join(t for t, _ in line), size=9.5, indent=12)


def _fact_locations(doc, d, fact):
    for bid, side in fact["sides"].items():
        prices = side.get("prices") or []
        if prices:
            owner = d.name(bid)
            for p in prices:
                location = f" · {d.place(p['place'])}" if p.get("place") else ""
                _para(doc, f"{owner} · {p['name']} · {p['value']}{location}", size=9.5, indent=12)


def _case(doc, d, case, items):
    names = "、".join(f"{d.codes.get(str(i), '')} {d.name(i)}" for i in case["bidder_ids"])
    priority = {"priority": "优先核对", "review": "待核对", "reference": "供参考"}[case["priority"]]
    _sub(doc, f"{names} · {priority}")
    _para(doc, f"下一步：{case['next_action']}", size=9.5, indent=12)
    finding = next((f for f in d.findings.values() if f["case_id"] == case["id"]), None)
    facts = (finding or {}).get("evidence", [])
    for n, e in enumerate(case["evidence"], 1):
        fact = facts[n - 1] if n <= len(facts) else None
        _para(doc, f"{n}　{fact['title'] if fact else e['fact']} · 本机检查", bold=True, indent=6)
        item = items[e["item_id"]]
        single = {**item, "rows": [item["rows"][e["row"]]]}
        for line in _evidence(d, single):
            _para(doc, "".join(text for text, _hit in line), size=9.5, indent=12)
        for left, right in _pairs(single):
            _pair_table(doc, d, item, left, right)
        if fact:
            _fact_locations(doc, d, fact)
    baseline = case["baseline"]
    if baseline.get("sentences") or baseline.get("images"):
        _para(doc, f"已剔除：与招标文件相同的句子 {baseline.get('sentences', 0)} 句、图片 {baseline.get('images', 0)} 张")
    for reason in case["normal"]:
        _para(doc, f"常见的正常原因：{reason}", size=9.5, indent=12)


def _basis(d: _Data, e) -> str:
    """依据：招标文件条款（文件 · 分组 · 第 n 条与条款摘录），或法条。"""
    parts = []
    req = d.reqs.get(str(e["requirement_id"])) if e.get("requirement_id") else None
    if req:
        where = "招标文件" + (f"《{d.req_files[str(req['id'])]}》" if d.req_files.get(str(req["id"])) else "")
        parts.append(f"{where}{GROUP.get(req['group'], '')}第 {req['seq']} 条：{_clip(req['text'], 120)}")
    if e.get("article"):
        law = "《招标投标法实施条例》第四十条" if e["category"] in ("串通", "串标线索") else "《招标投标法实施条例》" if "第五十一条" in e["article"] else ""
        parts.append(f"{law}{e['article']}")
    return "\n".join(parts) or "—"


def _where(d: _Data, e, bidder) -> str:
    """位置：这一家的文件 · 页（最多 3 处）。"""
    own = [p for p in e.get("places", []) if str(p["bidder_id"]) == bidder] or [p for p in e.get("places", []) if p["bidder_id"] == "tender"]
    if e.get("requirement_id") and e.get("item_id") and any(p["bidder_id"] == "tender" for p in e.get("places", [])):
        tender = [p for p in e["places"] if p["bidder_id"] == "tender"]
        own = [own[0], tender[0], *own[1:], *tender[1:]] if own else tender
    out = list(dict.fromkeys(d.place(p) for p in own))
    return "、".join(out[:3]) + (f" 等 {len(out)} 处" if len(out) > 3 else "") if out else "—"


def _problem(d: _Data, e, bidder, cases) -> str:
    """问题：一句话写事实；两家之间的线索写成“与某家：相同内容”，不写结论性措辞。"""
    case = cases.get(e.get("case_id") or "")
    if case:
        facts = {}
        for ev in case["evidence"]:
            if bidder in ev["bidder_ids"]:
                for other in ev["bidder_ids"]:
                    if other != bidder:
                        facts.setdefault(other, []).append(ev["fact"])
        return "\n".join(f"与 {d.codes.get(o, '')} {d.name(o)}：{'；'.join(dict.fromkeys(f))}" for o, f in facts.items()) or e["title"]
    title = e["title"]
    others = [b for b in e["bidder_ids"] if b != bidder]
    if others and e["category"] == "串标线索":
        title = f"与 {'、'.join(d.name(o) for o in others)}：{title}"
    return title + f"（{SOURCE[e['source']]}）"


def _by_bidder(doc, d: _Data):
    """全部问题按投标人分节：严重、提示各一张“问题 / 依据 / 位置”表（澄明 8.5）。"""
    c = d.view["conclusion"]
    cases = {case["id"]: case for case in c["cases"]}
    _heading(doc, "问题清单")
    serious = sum(1 for b in c["bidders"] if b["severe"])
    _para(doc, f"{len(c['bidders'])} 家投标人中，{serious} 家列出严重问题。每条写问题、依据与位置，请对照原件核实。")
    if c["sub"]:
        _para(doc, c["sub"])
    project_notes = [e for e in c["hint"] if not e["bidder_ids"]]
    if project_notes:
        _sub(doc, "项目日期 · 人工核对")
        _table(doc, ("问题", "来源", "位置"), [(e["title"] + _note(d.findings.get(e["id"], {})), "任务填写 / 招标原文", _where(d, e, "tender"))
                                          for e in project_notes], (11.2, 8.5, 7.0))
    for b in c["bidders"]:
        bid = str(b["id"])
        severe = [d.findings[e["id"]] for e in c["severe"] if bid in e["bidder_ids"]]
        hint = [d.findings[e["id"]] for e in c["hint"] if bid in e["bidder_ids"]]
        _heading(doc, f"{d.codes.get(bid, '')}　{b['name']}")
        if not severe and not hint:
            _para(doc, "未列出问题。")
            continue
        for label, rows in (("严重", severe), ("提示", hint)):
            if rows:
                _sub(doc, f"{label} {len(rows)} 条")
                _table(doc, ("问题", "依据", "位置"), [(_problem(d, e, bid, cases) + _note(e), _basis(d, e), _where(d, e, bid)) for e in rows],
                       (11.2, 8.5, 7.0))


def _issues(doc, d: _Data, scope):
    c = d.view["conclusion"]
    items = {str(i["id"]): i for i in d.view["items"]}
    full = scope == "full"
    cases = [case for case in c["cases"] if case["id"] not in {e["id"] for e in c["dismissed"]}]
    standalone = [e for e in d.findings.values() if e["kind"] == "clue" and not e["case_id"] and not e["dismissed"]]
    if full:
        _by_bidder(doc, d)
    if cases or standalone or not full:
        _heading(doc, "附：跨家线索的原件证据" if full else "串标线索")
    if standalone and not full:
        _para(doc, "多家共同出现的现象仅供参考，不拆作两两关联。", size=9.5)
    for case in cases:
        _case(doc, d, case, items)
        if not full and (note := _note(d.findings.get(case["id"], {}))):
            _para(doc, note, size=9.5)
    if not cases and not standalone and not full:
        _para(doc, c["collusion"]["text"])
    for e in standalone:
        first = (e.get("evidence") or [{}])[0]
        _entry(doc, d, e | {"article": first.get("article"), "title": e["title"] + (_note(e) if not full else "")}, items)
        item = items.get(e.get("item_id") or "")
        if item:
            for left, right in _pairs(item):
                _pair_table(doc, d, item, left, right)
        for fact in e.get("evidence", []):
            _fact_locations(doc, d, fact)
        if first.get("normal"):
            _para(doc, f"常见的正常原因：{first['normal']}", size=9.5, indent=12)
    _coverage(doc, d)


def _appendix(doc, d: _Data):
    _heading(doc, "附录一 条款清单")
    all_reqs = sorted(d.db.scalars(select(BidRequirement).where(BidRequirement.task_id == d.task.id)), key=lambda r: (GROUP_ORDER.get(r.group, 9), r.seq))
    _table(doc, ("分组", "条款", "检查方式", "启用"),
           [(GROUP.get(r.group, r.group), f"{r.seq}. " + crypto.decrypt_text(r.text_enc), METHOD.get(r.method, r.method), "是" if r.enabled else "否")
            for r in all_reqs], (3.5, 17, 4.5, 1.7))
    _heading(doc, "附录二 文件清单与属性")
    owner = {str(b.id): crypto.decrypt_text(b.name_enc) for b in d.bidders}
    _table(doc, ("所属", "文件名", "格式", "页数", "文件属性"),
           [(owner.get(str(f.bidder_id), "招标文件") if f.bidder_id else "招标文件", f.original_name, f.ext, f.page_count or "—", _file_props(f)) for f in d.files],
           (5, 8.5, 1.8, 1.6, 9.8))
    _heading(doc, "附录三 签章页核对结果")
    sign = d.view["signing"]
    if not sign:
        _para(doc, "没有识别到要求盖章签字的格式页。")
    else:
        _para(doc, "标注由经办人在系统中人工核对；本系统不识别印章与签名。")
        _table(doc, ("投标人", "格式页", "文件与位置", "核对结果"),
               [(d.name(s["bidder_id"]), s["title"], f"{s['file']}" + (f" 第 {s['page']} 页" if s.get("page") else ""), SIGN.get(s.get("mark"), "未标注"))
                for s in sign], (6, 6, 10.5, 4.0))


_PRESELECT_ITEMS = {"row_calc", "sum_rows", "sum_total", "tax_calc", "uppercase", "low_price", "manual_total_diff",
                    "multi_total", "deviation_conflict", "deviation", "deviation_contradiction"}


def _clarify(doc, d):
    _heading(doc, "拟澄清事项草稿")
    entries = list(d.findings.values())
    project = d.view["conclusion"]["project_summary"]
    actions = {a["key"]: a for a in project["manual_actions"] if a["key"] not in d.findings}
    selected = [e for e in entries if e.get("review_state") == "clarify"]
    selected_actions = [a for a in actions.values() if a.get("review_state") == "clarify"]
    if not selected and not selected_actions:
        items = {str(i["id"]): i["type"] for i in d.view["items"]}
        selected = [e for e in entries if not e["dismissed"] and items.get(e.get("item_id")) in _PRESELECT_ITEMS]
        selected_actions = [a for a in actions.values() if a["type"] == "low_scan_confidence" and a.get("review_state") != "dismissed"]
        _para(doc, "系统预选草稿，请核对删减。")
    else:
        _para(doc, "仅列经办人标记的拟澄清事项，请核对原件后使用。")
    if not selected and not selected_actions:
        _para(doc, "当前无拟澄清事项，不代表全部材料已核实。")
    for bid in [None, *d.names]:
        own = [e for e in selected if bid in e["bidder_ids"] or (bid is None and not e["bidder_ids"])]
        manual = [a for a in selected_actions if a.get("bidder_id") == bid]
        if not own and not manual:
            continue
        _sub(doc, f"{d.codes.get(bid, '')} {d.name(bid)}".strip() if bid else "项目共用事项")
        rows = []
        for e in own:
            rows.append((_basis(d, e), _where(d, e, bid or "tender"), e["title"], e.get("note") or "—"))
        for a in manual:
            req = d.reqs.get(str(a.get("requirement_id")))
            basis = f"招标条款第 {req['seq']} 条：{_clip(req['text'], 120)}" if req else "未关联具体招标条款"
            place = d.place(a) if a.get("file_id") or a.get("file") else "未记录位置，请对照原件"
            rows.append((basis, place, a["text"], a.get("note") or "—"))
        _table(doc, ("招标依据", "投标文件位置", "拟澄清问题", "备注"), rows, (7.2, 6.0, 8.0, 5.5))
    _para(doc, "本草稿仅供人工复核；不代替正式澄清流程、评审决定或中标推荐。", size=9)


def build_bid_report(db, task: Task, user: User, scope: str = "full") -> tuple[str, bytes]:
    """scope：full 全部问题；clues 只导出串标线索。返回 (文件名, 内容)。"""
    d = _Data(db, task, user)
    if scope == "clarify_docx":
        doc = _new_document("标书初审拟澄清事项草稿")
        _clarify(doc, d)
        data = io.BytesIO()
        doc.save(data)
        return f"拟澄清事项草稿_{d.now:%Y%m%d}.docx", data.getvalue()
    doc = _new_document("标书初审问题清单" if scope == "full" else "标书初审串标线索")
    actions = _front(doc, d, scope)
    _cover(doc, d, scope)
    _issues(doc, d, scope)
    if actions:
        _heading(doc, "人工核对明细")
        for action in actions:
            _para(doc, _action_text(d, action), size=9.5)
    if scope == "full":
        from app.bid import model
        previous = model.previous_cells_view(db, task)
        if previous:
            _heading(doc, "模型补查上次判断（仅供历史核对）")
            _para(doc, "历史判断不替代本轮结果；缺答、重复或身份不符的本轮事项保持待核。")
            labels = {"yes": "响应", "no": "疑似不响应", "missing": "未找到", "unclear": "待核"}
            _table(doc, ("投标人 / 要求", "上次判断及理由", "本轮判断及理由"),
                   [(f"{r['bidder']} / 要求 {r['seq']}",
                     labels.get(r["previous_verdict"], "无历史判断") + " · " + r["previous_reason"],
                     labels.get(r["current_verdict"], "无本轮判断") + " · " + r["current_reason"]) for r in previous],
                   (5.0, 10.8, 10.8))
        _appendix(doc, d)
    _para(doc, DECLARATION, size=9)
    data = io.BytesIO()
    doc.save(data)
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", task.title) or "项目"
    prefix = "标书初审问题清单" if scope == "full" else "标书初审串标线索"
    return f"{prefix}_{stem}_{d.now:%Y%m%d}.docx", data.getvalue()
