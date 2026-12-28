"""模型输出校验（M2-11，SPEC 11.4，T-10、T-11、A-07）。"""
import json
import os
import uuid
from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, select

from app.admin import settings_store
from app.config import get_settings
from app.db.models import DocNode, LlmCall, ReviewRun, Task, TaskFile
from app.llm import gateway
from app.parsing.docx import parse_docx
from app.redaction import outbound
from app.redaction.engine import NodeIn, compute
from app.review.prompt import ReviewContext, build_messages, note_requirement
from app.review.requirements import Requirement, select_builtin
from app.review.validate import (
    MISSING_NOTE,
    DocNodeView,
    OutputError,
    map_category,
    map_sanctions,
    map_severity,
    quote_matches,
    review_once,
    validate_output,
)
from app.security import crypto
from tests.review_dispatch_scope import active_scope
from tests.mock_llm import MODES, build_content, mock_transport

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "docx"
MANIFEST = yaml.safe_load((FIXTURES / "manifest.yaml").read_text(encoding="utf-8"))["samples"]


def sample(name: str):
    """(ReviewContext, nodes)：用真实的解析和脱敏结果构造。"""
    parsed = parse_docx((FIXTURES / MANIFEST[name]["file"]).read_bytes(), 1)
    body = [n for n in parsed.nodes if n.part == "body"]
    r = compute([NodeIn(n.loc, n.text, n.clause_no) for n in body], "sales")
    text = outbound.build(
        [outbound.PartyInfo(p.code, p.role_label, p.country, p.org_type, p.is_our_party) for p in r.parties],
        [(n.loc, n.clause_no, r.redacted[n.loc]) for n in body],
    )
    reqs = select_builtin("contract", "sales", "incoming") + [note_requirement("请重点看付款")]
    ctx = ReviewContext(task=Task(title=f"{name}.docx"), stance="sales", source="incoming", user_note="请重点看付款",
                        main_doc_type="contract", attachment_types=[], requirements=reqs, company_profile="",
                        outbound_text=text)
    nodes = {n.loc: DocNodeView(n.loc, r.redacted[n.loc], n.text, n.clause_no) for n in body}
    return ctx, nodes


def reply(ctx, mode="normal") -> str:
    return build_content(build_messages(ctx), mode)


# ---------------------------------------------------------------- T-10、T-11、A-07


@pytest.mark.parametrize('raw, reason', [
    ('', '模型未返回正文，请检查思考模式及输出长度设置'),
    ('敏感样本非JSON', '返回内容不是完整、合法的 JSON'),
    ('[]', '返回内容不是要求的 JSON 对象'),
    ('{"findings":[{"title":"敏感样本"}]}', '返回内容缺少必填字段或字段类型不符合要求'),
])
def test_output_failure_public_reason(raw, reason):
    from app.review.validate import parse_output
    with pytest.raises(OutputError) as error:
        parse_output(raw)
    assert error.value.public_reason == reason


@pytest.mark.parametrize("mode", [m for m in MODES if m not in ("non_json", "http_500", "timeout")])
def test_a07_one_result_per_sent_requirement(mode):
    ctx, nodes = sample("contract_basic")
    v = validate_output(reply(ctx, mode), ctx, nodes)
    assert [r.req_id for r in v.requirement_results] == [r.id for r in ctx.requirements]
    assert v.requirement_results[-1].req_source == "note" and v.requirement_results[0].req_text == ctx.requirements[0].text


def test_normal_reply_verified_with_snapshot():
    ctx, nodes = sample("contract_basic")
    v = validate_output(reply(ctx), ctx, nodes)
    (f,) = v.findings
    assert (f.locs, f.cite_status, f.category, f.severity) == (["F1-P1"], "verified", "commercial", "medium")
    assert f.quote_snapshot == nodes["F1-P1"].text and f.quote_model == "国际销售合同"
    assert v.requirement_results[0].verdict == "issue" and {r.verdict for r in v.requirement_results[1:]} == {"ok"}
    assert v.sanctions_level == "none" and v.doc_summary.startswith("模拟摘要")


def test_compact_results_match_legacy_and_keep_conflict_priority():
    ctx, nodes = sample("contract_basic")
    legacy = json.loads(reply(ctx))
    legacy["requirement_results"][-1].update(verdict="unable", note="需人工确认", unable_reason="absent")
    expected = validate_output(json.dumps(legacy), ctx, nodes)
    compact = dict(legacy, requirement_results=[r for r in legacy["requirement_results"] if r["verdict"] != "ok"],
                   ok=[r["req_id"] for r in legacy["requirement_results"] if r["verdict"] == "ok"], na=[])
    # 重复、未知编号与冲突仍按 issue > unable > ok > na 处理。
    compact["ok"] += [ctx.requirements[0].id, "NOTE", compact["ok"][0], "UNKNOWN"]
    compact["na"] = compact["ok"]
    actual = validate_output(json.dumps(compact), ctx, nodes)
    for result in expected.requirement_results:
        if result.verdict == "ok":
            result.note = None
    assert actual == expected


def test_compact_only_lists_preserve_missing_and_na():
    ctx, nodes = sample("contract_basic")
    output = dict(requirement_results=[], findings=[], ok=[ctx.requirements[0].id], na=[ctx.requirements[1].id])
    results = validate_output(json.dumps(output), ctx, nodes).requirement_results
    assert [(r.verdict, r.note, r.returned) for r in results[:3]] == [
        ("ok", None, True), ("na", None, True), ("unable", MISSING_NOTE, False)]


def test_a02_duplicate_promotion_keeps_verified_snapshot_at_first_location():
    """合并待核实与已校验问题后，首个定位必须仍对应已校验的原文快照。"""
    ctx, nodes = sample("contract_basic")
    body = json.loads(reply(ctx))
    first = body["findings"][0]
    first.update(locs=["F1-P1"], quote="这是一段编造的引用")
    second = dict(first, locs=["F1-P2", "F1-P1"], quote=nodes["F1-P2"].redacted_text)
    body["findings"] = [first, second]

    (finding,) = validate_output(json.dumps(body, ensure_ascii=False), ctx, nodes).findings

    assert finding.cite_status == "verified"
    assert finding.locs == ["F1-P2", "F1-P1"]
    assert finding.quote_snapshot == nodes[finding.locs[0]].text


def test_t10_invalid_loc_and_fabricated_quote():
    ctx, nodes = sample("contract_basic")
    bad_loc = validate_output(reply(ctx, "bad_loc"), ctx, nodes).findings[0]
    assert bad_loc.locs == [] and bad_loc.cite_status == "unverified" and bad_loc.quote_snapshot is None
    fake = validate_output(reply(ctx, "fake_quote"), ctx, nodes).findings[0]
    assert fake.locs == ["F1-P1"] and fake.cite_status == "unverified" and fake.quote_snapshot is None


def test_t11_missing_requirement_becomes_unable():
    ctx, nodes = sample("contract_basic")
    v = validate_output(reply(ctx, "missing_requirement"), ctx, nodes)
    last = v.requirement_results[-1]
    assert (last.req_id, last.verdict, last.note) == ("NOTE", "unable", MISSING_NOTE)


def test_fenced_and_non_json():
    ctx, nodes = sample("contract_basic")
    assert len(validate_output(reply(ctx, "fenced"), ctx, nodes).requirement_results) == len(ctx.requirements)
    with pytest.raises(OutputError, match="不是合法的 JSON"):
        validate_output(reply(ctx, "non_json"), ctx, nodes)
    with pytest.raises(OutputError, match="JSON 对象"):
        validate_output("[1, 2]", ctx, nodes)
    with pytest.raises(OutputError, match="requirement_results"):
        validate_output('{"findings": []}', ctx, nodes)
    with pytest.raises(OutputError, match=r"findings\.0\.problem"):
        validate_output('{"requirement_results": [], "findings": [{"title": "t"}]}', ctx, nodes)


# ---------------------------------------------------------------- 取值映射与整理


def make(results=(), findings=(), sanctions=None, **extra) -> str:
    data = {"doc_summary": "摘要", "requirement_results": list(results), "findings": list(findings), **extra}
    if sanctions is not None:
        data["sanctions"] = sanctions
    return json.dumps(data, ensure_ascii=False)


def finding(**kw) -> dict:
    data = {"title": "违约金比例偏高", "category": "法律", "severity": "高", "req_ids": ["C-06"],
            "locs": ["F1-P23"], "quote": "违约金总额最高不超过合同总价的 5%", "missing": False, "problem": "说明"}
    data.update(kw)
    return data


def test_value_mapping_and_fallbacks():
    assert [map_category(c) for c in ("表述", "逻辑", "法律", "合规与制裁", "商务", "legal", "出口管制", "法规",
                                      "前后矛盾", "措辞", "其他", "")] == [
        "wording", "logic", "legal", "compliance", "commercial", "legal", "compliance", "legal",
        "logic", "wording", "commercial", "commercial"]
    assert [map_severity(s) for s in ("高", "中", "低", "HIGH", "严重", "")] == ["high", "medium", "low", "high",
                                                                               "medium", "medium"]
    assert [map_sanctions(s) for s in ("无明显风险", "需注意", "高风险", "未知", "")] == ["none", "attention", "high",
                                                                                     None, None]


def test_results_filtering_priority_and_extra_fields():
    ctx, nodes = sample("contract_basic")
    first, second = ctx.requirements[0].id, ctx.requirements[1].id
    raw = make(
        results=[{"req_id": first, "verdict": "ok"}, {"req_id": first, "verdict": "issue", "note": "有问题"},
                 {"req_id": first, "verdict": "na"}, {"req_id": "X-99", "verdict": "issue"},
                 {"req_id": second, "verdict": "无法判断"}, {"req_id": "NOTE", "verdict": "maybe"}],
        findings=[finding(category="未知类", severity="特别高", req_ids="C-06", source_url="http://x", locs="F1-P23")],
        sanctions={"level": "需注意", "reasons": "需合规人员确认最新规定", "links": ["http://x"]},
        extra_field="丢弃",
    )
    v = validate_output(raw, ctx, nodes)
    by_id = {r.req_id: r for r in v.requirement_results}
    assert (by_id[first].verdict, by_id[first].note) == ("issue", "有问题")  # issue > unable > ok > na
    assert by_id[second].verdict == "unable"
    assert (by_id["NOTE"].verdict, by_id["NOTE"].note) == ("unable", MISSING_NOTE)  # 无效结论按缺失处理
    assert "X-99" not in by_id and len(v.requirement_results) == len(ctx.requirements)
    (f,) = v.findings
    assert (f.category, f.severity, f.req_ids, f.locs) == ("commercial", "medium", ["C-06"], ["F1-P23"])
    assert not hasattr(f, "source_url")
    assert (v.sanctions_level, v.sanctions_reasons) == ("attention", ["需合规人员确认最新规定"])


def test_quote_verification_rules():
    ctx, nodes = sample("contract_basic")
    text = "逾期交货每周按迟交部分货款的 0.5% 计违约金，违约金总额最高不超过合同总价的 5%。"
    assert quote_matches("违约金总额最高不超过合同总价的5%", text)  # 去空白
    assert quote_matches("违约金总额最高不超过合同总价的 5％", text)  # 全角
    assert quote_matches("逾期交货每周按迟交部分货款的 0.5% 计违约金，违约金总额最高不超过合同总价的 6%", text)  # 相似度 ≥ 0.9
    assert not quote_matches("逾期交货每日按全部货款的 1% 计违约金", text)
    assert not quote_matches("", text)
    v = validate_output(make(findings=[
        finding(quote="第2条 价格与付款", locs=["F1-P14"], title="a"),  # 手写编号在原文中
        finding(quote="定义与解释", locs=["F1-P23", "F9-X"], title="b"),
        finding(missing=True, locs=[], quote=None, title="缺少不可抗力条款"),
        finding(quote="2.2 预付款为合同总价的 30%，即 USD [金额_2]", locs=["F1-P16"], title="c"),
    ]), ctx, nodes)
    assert [f.cite_status for f in v.findings] == ["verified", "unverified", "missing", "verified"]
    assert v.findings[2].quote_snapshot is None and v.findings[1].locs == ["F1-P23"]
    # 快照是原文（真实金额），引用校验用的是脱敏文本
    assert "USD 120,000.00" in v.findings[3].quote_snapshot


def test_quote_across_two_locs_and_auto_numbering():
    ctx, nodes = sample("numbering_auto")
    v = validate_output(make(findings=[
        finding(quote="第1条 总则", locs=["F1-P2"], title="a"),  # 自动编号不在 text 中，按显示文字比较
        finding(quote="定义与解释本合同中的“货物”指合同附件所列产品", locs=["F1-P3", "F1-P4"], title="b"),
    ]), ctx, nodes)
    assert [f.cite_status for f in v.findings] == ["verified", "unverified"]
    assert v.findings[0].quote_snapshot == "第1条 总则"


def test_exact_quote_follows_second_location_and_rejects_changed_terms():
    ctx, _ = sample("contract_basic")
    docs = {"F1-P1": "第一次交付只核对数量。", "F1-P2": "本附件约定，验收不得晚于交货后30日。"}
    nodes = {k: DocNodeView(k, v, v) for k, v in docs.items()}
    def resolve(q):
        return validate_output(make(findings=[finding(quote=q, locs=list(docs), title="模拟核对")]), ctx, nodes).findings[0]
    exact = resolve("验收不得晚于交货后30日")
    assert exact.locs[0] == "F1-P2" and exact.quote_snapshot == docs["F1-P2"] and exact.cite_status == "verified"
    for q in ("验收得晚于交货后30日", "验收不得晚于交货后60日", "数量。本附件约定"):
        assert resolve(q).cite_status == "unverified" and resolve(q).quote_snapshot is None
    nodes["F1-P3"] = DocNodeView("F1-P3", docs["F1-P2"], docs["F1-P2"])
    assert resolve("验收不得晚于交货后30日").cite_status == "unverified"


def test_contiguous_quote_cannot_clip_negation_amount_date_or_percentage():
    ctx, _ = sample("contract_basic")
    text = "乙方不得付款；价款为3000元；折扣比例12.5%；交期为2026-10-19；还应支付3000元；卖方负责验收。"
    nodes = {"F1-P8": DocNodeView("F1-P8", text, text)}
    def read(q):
        row, = validate_output(make(findings=[finding(quote=q, locs=["F1-P8"])]), ctx, nodes).findings
        return row.cite_status, row.quote_snapshot
    for q in ("得付款", "付款", "价款为300", "支付300", "000元", "折扣比例12", "交期为2026-10", "10-19"):
        assert read(q) == ("unverified", None)
    for q in ("乙方不得付款", "价款为3000元", "支付3000元", "折扣比例12.5%", "交期为2026-10-19", "负责验收"):
        assert read(q) == ("verified", text)


def test_duplicate_findings_merged():
    ctx, nodes = sample("contract_basic")
    v = validate_output(make(findings=[
        finding(title="违约金比例偏高", severity="中", req_ids=["C-06"], quote="编造"),
        finding(title="违约金比例过高", severity="高", req_ids=["G-01"], locs=["F1-P23", "F1-P16"]),
        finding(title="违约金比例偏高", category="商务"),  # 类别不同，不合并
        finding(title="争议解决条款不利", locs=["F1-P23"]),  # 标题不相似，不合并
        finding(title="缺少不可抗力条款", missing=True, locs=[], quote=None),
        finding(title="缺少不可抗力条款。", missing=True, locs=[], quote=None),
    ]), ctx, nodes)
    assert [f.title for f in v.findings] == ["违约金比例偏高", "违约金比例偏高", "争议解决条款不利", "缺少不可抗力条款"]
    merged = v.findings[0]
    assert merged.severity == "high" and merged.locs == ["F1-P23", "F1-P16"]
    assert merged.req_ids == ["C-06", "G-01"] and merged.cite_status == "verified"


def test_long_title_truncated():
    ctx, nodes = sample("contract_basic")
    v = validate_output(make(findings=[finding(title="长" * 300)]), ctx, nodes)
    assert len(v.findings[0].title) == 200


def test_unique_quote_maps_placeholders_and_skips_ratio():
    from app.redaction.engine import ItemOut, _render, redacted_to_original
    from app.review.validate import _quote_original
    text = '联系电话：13812345678，金额 1000 元。'
    items = [ItemOut('F1-P1', 5, 16, 'PHONE', '[电话]', 'regex'),
             ItemOut('F1-P1', 20, 24, 'AMOUNT', '[金额_1]', 'amount')]
    inserts = [(26, '（=合同总价的 30.0%）')]
    redacted = _render(text, items, inserts)
    spans = redacted_to_original(text, items, inserts)
    node = DocNodeView('F1-P1', redacted, text, original_spans=spans)
    assert len(spans) == len(redacted)
    assert _quote_original('联系电话：［电话］', node) == '联系电话：13812345678'
    assert _quote_original('（=合同总价的 30.0%）', node) is None
    duplicate = DocNodeView('F1-P1', redacted * 2, text * 2, original_spans=spans * 2)
    assert _quote_original('联系电话：[电话]', duplicate) is None
    assert _quote_original('无法定位的内容', node) is None


# ---------------------------------------------------------------- review_once（经网关，需要数据库）


@pytest.fixture
def configured(tmp_path, monkeypatch, db_sessionmaker, make_user):
    key = tmp_path / "master_key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()
    monkeypatch.setattr(gateway.time, "sleep", lambda s: None)
    user = make_user("alice")
    ctx, nodes = sample("contract_basic")
    with db_sessionmaker() as db:
        from app.db.models import LlmModel
        db.add(LlmModel(display_name="校验模拟", model_name="mock-model", base_url="https://llm.example.test/v1",
                        api_key_enc=crypto.encrypt_text("sk-test-key-000000"), for_review=True, for_assist=True))
        task = Task(owner_id=user.id, title="合同.docx", stance="sales", source="incoming", policy="ai",
                    status="reviewing")
        db.add(task)
        db.flush()
        f = TaskFile(task_id=task.id, seq=1, is_main=True, original_name="合同.docx", ext="docx", size_bytes=1,
                     sha256="0" * 64, storage_key=uuid.uuid4().hex)
        db.add(f)
        db.flush()
        for i, n in enumerate(nodes.values(), start=1):
            db.add(DocNode(task_id=task.id, file_id=f.id, loc=n.loc, ord=i, kind="paragraph", part="body",
                           clause_no=n.clause_no, text_enc=crypto.encrypt_text(n.text), redacted_text=n.redacted_text))
        db.commit()
        ctx.task = task
        scope = active_scope(db, model_id=1, task_id=task.id, user_id=user.id)
        run = db.get(ReviewRun, scope["run_id"])
    yield user, ctx, run
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()


def test_review_stream_blank_and_split_fence_does_not_repeat_dispatch(configured, db_sessionmaker, monkeypatch):
    from tests.test_gateway_stream import transport
    user, ctx, run = configured
    raw = reply(ctx)
    ticks = chr(96)
    requests = transport(monkeypatch, [" ", "\n\n", ticks, ticks, ticks + "json\n", "\n", raw, "\n" + ticks * 3])
    hits = []
    with db_sessionmaker() as db:
        checked = review_once(db, ctx, run=run, user_id=user.id, on_delta=lambda _: None, on_finding=hits.append)
        assert db.get(ReviewRun, run.id).receipt["dispatches"] == 1
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 1
    assert len(requests) == 1 and len(checked.llm_call_ids) == 1 and len(hits) == len(checked.findings) == 1


def test_review_once_retries_once_on_bad_output(configured, db_sessionmaker, monkeypatch):
    user, ctx, run = configured
    requests = []
    monkeypatch.setattr(gateway, "TRANSPORT", mock_transport(["non_json", "normal"], requests))
    with db_sessionmaker() as db:
        v = review_once(db, ctx, run=run, user_id=user.id)
        rows = list(db.scalars(select(LlmCall).order_by(LlmCall.id)))
        assert db.get(ReviewRun, run.id).receipt["dispatches"] == 2
    assert len(v.requirement_results) == len(ctx.requirements) and v.findings[0].cite_status == "verified"
    assert v.findings[0].quote_snapshot == "国际销售合同"
    assert [r.status for r in rows] == ["sent", "sent"] and v.llm_call_ids == [r.id for r in rows]
    assert {r.run_id for r in rows} == {run.id} and v.tokens_in == sum(r.tokens_in for r in rows)
    second = json.loads(requests[1].content)["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    assert "不是合法的 JSON" in second[-1]["content"]


def test_review_once_fails_after_second_bad_output(configured, db_sessionmaker, monkeypatch):
    user, ctx, run = configured
    monkeypatch.setattr(gateway, "TRANSPORT", mock_transport("non_json"))
    with db_sessionmaker() as db:
        with pytest.raises(OutputError) as exc:
            review_once(db, ctx, run=run, user_id=user.id)
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 2
    assert len(exc.value.llm_call_ids) == 2 and exc.value.tokens_in > 0


# ---------------------------------------------------------------- 分段与合并（M5-01）


def _chunk(index, total, locs):
    from app.review.chunking import Chunk

    return Chunk(index=index, total=total, lines=[], first_loc=locs[0], last_loc=locs[-1], locs=frozenset(locs))


def test_chunk_keeps_only_its_own_locs():
    ctx, nodes = sample("contract_basic")
    quote = nodes["F1-P23"].redacted_text[:12]
    raw = make(findings=[finding(locs=["F1-P23", "F1-P2"], quote=quote)])
    whole = validate_output(raw, ctx, nodes)
    assert whole.findings[0].locs == ["F1-P23", "F1-P2"]
    part = validate_output(raw, ctx, nodes, _chunk(2, 2, ["F1-P20", "F1-P23", "F1-P26"]))
    assert part.findings[0].locs == ["F1-P23"] and part.findings[0].cite_status == "verified"
    other = validate_output(raw, ctx, nodes, _chunk(1, 2, ["F1-P1", "F1-P2"]))
    assert other.findings[0].locs == ["F1-P2"] and other.findings[0].cite_status == "unverified"


def test_q72_summary_loc_mapped_to_table_header():
    ctx, nodes = sample("contract_basic")
    nodes["F1-T1"] = DocNodeView("F1-T1", "【报价明细表：共 3 行，产品 A、B，币种 USD】",
                                 "【报价明细表：共 3 行，产品 A、B，币种 USD】", None, target_loc="F1-T1-R1-C1")
    raw = make(findings=[finding(locs=["F1-T1"], quote="共 3 行，产品 A、B")])
    (f,) = validate_output(raw, ctx, nodes).findings
    assert f.locs == ["F1-T1-R1-C1"] and f.cite_status == "unverified"
    assert f.quote_snapshot is None and f.quote_original is None
    # 汇总行和它的表头单元格同时被引用时只保留一个位置
    raw = make(findings=[finding(locs=["F1-T1", "F1-T1-R1-C1"], quote="共 3 行")])
    nodes["F1-T1-R1-C1"] = DocNodeView("F1-T1-R1-C1", "品名", "品名")
    assert validate_output(raw, ctx, nodes).findings[0].locs == ["F1-T1-R1-C1"]


def test_merge_reviews_rules():
    from app.review.validate import ChunkOutcome, merge_reviews

    ctx, nodes = sample("contract_basic")
    ids = [r.id for r in ctx.requirements]
    a, b, c = ids[0], ids[1], ids[2]
    r1 = validate_output(make(
        results=[{"req_id": a, "verdict": "ok", "note": "1ok"}, {"req_id": b, "verdict": "na", "note": "1na"},
                 {"req_id": c, "verdict": "unable", "note": "1unable"}],
        findings=[finding(title="缺少仲裁条款", missing=True, locs=[], quote=None, severity="中")],
        sanctions={"level": "需注意", "reasons": ["原因一"]}, doc_summary="第一段摘要"), ctx, nodes)
    r1.tokens_in, r1.tokens_out = 10, 5
    r1.summary_call_id, r1.sanctions_call_ids = 101, [[101]]
    for rr in r1.requirement_results:
        rr.restore_call_id = 101
    r2 = validate_output(make(
        results=[{"req_id": a, "verdict": "issue", "note": "2issue"}, {"req_id": b, "verdict": "ok", "note": "2ok"}],
        findings=[finding(title="缺少仲裁条款", missing=True, locs=[], quote=None, severity="高"),
                  finding(locs=["F1-P23"], quote=nodes["F1-P23"].redacted_text[:10])],
        sanctions={"level": "无明显风险", "reasons": ["原因一", "原因二"]}, doc_summary="第二段摘要"), ctx, nodes)
    r2.tokens_in, r2.tokens_out = 20, 7
    r2.summary_call_id, r2.sanctions_call_ids = 202, [[202], [202]]
    for rr in r2.requirement_results:
        rr.restore_call_id = 202
    outcomes = [ChunkOutcome(_chunk(1, 3, ["F1-P1"]), r1), ChunkOutcome(_chunk(2, 3, ["F1-P2"]), r2),
                ChunkOutcome(_chunk(3, 3, ["F1-P3"]), None, "模型服务调用失败", 3, 1)]
    m = merge_reviews(ctx, outcomes)
    verdicts = {r.req_id: (r.verdict, r.note) for r in m.requirement_results}
    assert verdicts[a] == ("issue", "2issue") and verdicts[b] == ("ok", "2ok") and verdicts[c] == ("unable", "1unable")
    # 两段都没有给出的要求：unable，备注“模型未返回结论”；每条发送的要求恰好一条结论（A-07）
    assert [r.req_id for r in m.requirement_results] == ids
    assert all(verdicts[i] == ("unable", MISSING_NOTE) for i in ids[3:])
    assert m.doc_summary == "第一段摘要" and m.sanctions_level == "attention"
    assert m.sanctions_reasons == ["原因一", "原因二"]
    assert m.summary_call_id == 101 and m.sanctions_call_ids == [[101, 202], [202]]
    provenance = {r.req_id: r.restore_call_id for r in m.requirement_results}
    assert provenance[a] == provenance[b] == 202 and provenance[c] == 101
    # 缺失型问题跨段合并，取较高严重程度
    titles = [(f.title, f.severity) for f in m.findings]
    assert titles == [("缺少仲裁条款", "high"), ("违约金比例偏高", "high")]
    assert (m.tokens_in, m.tokens_out) == (33, 13)
    with pytest.raises(ValueError):
        merge_reviews(ctx, [outcomes[2]])


def test_merge_sanctions_high_wins_and_none_ignored():
    from app.review.validate import ChunkOutcome, merge_reviews

    ctx, nodes = sample("contract_basic")
    reviews = [validate_output(make(sanctions={"level": lv, "reasons": []}), ctx, nodes)
               for lv in ("无明显风险", "高风险", "看不懂")]
    m = merge_reviews(ctx, [ChunkOutcome(_chunk(i + 1, 3, ["F1-P1"]), r) for i, r in enumerate(reviews)])
    assert m.sanctions_level == "high"


def test_finding_stream_yields_only_complete_top_level_items():
    from app.review.validate import FindingStream
    seen = []
    stream = FindingStream(seen.append)
    raw = '```json\n{"other":{"findings":[{"title":"忽略"}]},"findings":[{"title":"甲\\"乙","problem":"一"},{"title":"二","problem":"二"}],"ok":[]}\n```'
    for char in raw:
        stream.feed(char)
    assert [item["title"] for item in seen] == ['甲"乙', '二']


def test_f01_catch_all_finding_merged_into_other_group():
    """V321Q-25：同一首位置、不同审核组，兜底项（G-02/G-11/G-12 或无要求）并入实质问题；两条实质问题不合并；未关联要求的一条也并入。"""
    from app.review.requirements import Requirement
    from app.review.validate import FindingView, _merge_cross_group

    reqs = [Requirement(i, "builtin", d, "") for i, d in
            (("G-02", "表述"), ("G-12", "商务"), ("C-07", "法律"), ("C-02", "商务"), ("C-16", "商务"))]

    def f(title, req_ids, loc, severity="medium"):
        return FindingView(title, "commercial", severity, req_ids, [loc], False, "verified", None, None,
                           "", None, None, None, None)

    out = _merge_cross_group([f("对方可单方解除", ["G-12"], "F1-P11", "high"), f("单方解除权", ["C-07"], "F1-P11"),
                              f("预付无担保", ["C-02"], "F1-P7"), f("发票未约定", ["C-16"], "F1-P7"),
                              f("期限含糊", ["G-02"], "F1-P6"), f("期限含糊又一条", [], "F1-P6")], reqs)
    assert [(x.title, x.req_ids, x.severity) for x in out] == [
        ("单方解除权", ["C-07", "G-12"], "high"), ("预付无担保", ["C-02"], "medium"),
        ("发票未约定", ["C-16"], "medium"), ("期限含糊", ["G-02"], "medium")]


def test_coverage_keeps_planned_holes_independently_of_best_verdict():
    from app.review.coverage import request_part, gap_count, describe
    from app.review.validate import ChunkOutcome, merge_reviews

    ctx, nodes = sample("contract_basic")
    ctx.requirements = ctx.requirements[:2]
    a, b = (r.id for r in ctx.requirements)
    outcomes = []
    for no, results in enumerate((
        [{"req_id": a, "verdict": "ok"}, {"req_id": b, "verdict": "issue"}],
        [],
        [{"req_id": a, "verdict": "na"}, {"req_id": b, "verdict": "ok"}],
    ), 1):
        chunk = _chunk(no, 3, [f"F1-P{no}"])
        current = validate_output(make(results=results, findings=[]), ctx, nodes)
        outcomes.append(ChunkOutcome(chunk, current))
    parts = [request_part(o.chunk, ctx.requirements, o.review, "chunk") for o in outcomes]
    best = merge_reviews(ctx, outcomes)
    assert [r.verdict for r in best.requirement_results] == ["ok", "issue"]
    assert [p["states"][a] for p in parts] == ["ok", "unanswered", "na"]
    assert gap_count(parts) == 2 and gap_count(parts[:1]) == 0
    assert any("F1-P2" in s and a in s and b in s for s in describe({"request_parts": parts}, {}))
    failed_group = request_part(outcomes[0].chunk, ctx.requirements[:1], None, "group")
    assert failed_group["states"] == {a: "failed"} and gap_count([failed_group]) == 1
