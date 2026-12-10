"""V39Q-20：合成招投标文件。正向证据、反例和历史投影共用生产判定。"""
from datetime import date

import pytest

from app.bid import certificates as C
from app.bid.compliance import BidNode
from tests.review_support import env  # noqa: F401
from tests.test_bid_checks import _checked, _summary_doc
from tests.test_bid_projects import owner  # noqa: F401

DAY = date(2026, 11, 16)
RULE = "投标人须提供在开标日有效的安全生产许可证，否则否决其投标。"
OLD = "安全生产许可证，有效期至：2025-06-30。"


def node(text, file="tender", page=1, loc="P1", conf=None):
    return BidNode(loc, text, 1, None, file_id=file, page=page, ocr_conf=conf)


def locate(n, a, b):
    return {"file_id": n.file_id, "loc": n.loc, "page": n.page, "excerpt": n.text[a:b],
            "low_ocr": n.ocr_conf is not None and n.ocr_conf < C.LOW_OCR_CONF}


def findings(tender=RULE, opening="开标日期：2026-11-16", cert=OLD, *, others=(), partial=False,
             tender_conf=None, cert_conf=None, missing=False, edited=None):
    n = node(tender, loc="T8", page=8, conf=tender_conf)
    ref = {"file_id": n.file_id, "loc": n.loc, "start": 0, "end": len(n.text)}
    rules = C.tender_clauses([n], [("r1", edited or tender, [ref] if not missing else [])])
    dates = C.opening_dates([node(opening, page=4)])
    ns = [node(cert, "bid", 16, "B16", cert_conf)] + [node(t, "bid", 20+i, f"B{20+i}") for i,t in enumerate(others)]
    return list(C.expired_issues("b", ns, DAY, dates, rules, locate, partial))


def test_precise_clause_requires_both_original_locations_and_calendar_basis():
    [issue] = findings()
    assert issue["level"] == "veto" and C.verified_item(issue | {"bidder_ids":["b"]})
    assert issue["rows"][0]["places"]["b"][0]["page"] == 16
    assert issue["rows"][1]["places"]["tender"][0]["page"] == 8
    assert issue["rows"][2]["places"]["tender"][0]["page"] == 4


@pytest.mark.parametrize("kwargs", [
    {"tender":"投标人应具备安全生产许可证。违反任何条款均可能废标。"},
    {"tender":RULE.replace("安全生产许可证", "营业执照")}, {"tender":RULE.replace("开标日", "履约期")},
    {"tender":RULE.replace("否则否决其投标", "不符合要求也不否决其投标")},
    {"tender":RULE.replace("开标日有效", "开标日提供")},
    {"tender":RULE.replace("，否则", "，保证金未缴纳的，")},
    {"cert_conf":0.0}, {"tender_conf":0.2}, {"missing":True}, {"edited":RULE+"补充"},
    {"cert":"资质汇总清单：" + OLD}, {"cert":"本次招标要求提供" + OLD},
    {"tender":RULE.replace("投标人","分包商")},
    {"partial":True}, {"opening":"开标日期暂定，另行通知"}, {"opening":"开标日期：2026-11-18"},
    {"others":["安全生产许可证，有效期至：日期不可辨认"]},
    {"cert": OLD.replace("2025-06-30", "日期不清")}, {"cert":OLD.replace("安全生产许可证", "虚构凭证")},
])
def test_incomplete_evidence_never_promotes(kwargs):
    issues = findings(**kwargs)
    assert issues and all(x["level"] == "hint" for x in issues)


def test_peer_certificate_boundary_and_exact_type():
    assert not findings(others=["安全生产许可证，有效期至：2026-11-16"])
    [different] = findings(others=["营业执照，有效期至：2027-01-01"])
    assert different["level"] == "veto"
    [fixed] = findings(tender=RULE.replace("开标日","2026-11-01"), opening="开标日：2026-11-18")
    assert fixed["level"] == "veto"
    iso = RULE.replace("安全生产许可证","ISO9001认证证书")
    [unrelated] = findings(tender=iso, cert=OLD.replace("安全生产许可证","ISO9001认证证书"),
                           others=["ISO14001认证证书，有效期至：2027-01-01"])
    assert unrelated["level"] == "veto"


def test_deadline_requires_explicit_equivalence_and_never_mutates_task():
    deadline = node("投标截止时间：2026-11-18。", loc="T2", page=2)
    link = node("开标时间与投标截止时间相同。", loc="T3", page=3)
    assert C.date_conflict(DAY, C.opening_dates([deadline]), locate) is None
    assert C.date_conflict(DAY, C.opening_dates([deadline, node(link.text, file="other")]), locate) is None
    title, rows = C.date_conflict(DAY, C.opening_dates([deadline, link]), locate)
    assert "任务填写 2026-11-16" in title and "招标原文 2026-11-18" in title
    assert [p["loc"] for p in rows[1]["places"]["tender"]] == ["T2","T3"]
    assert C.opening_dates([node("投标截止时间（即开标时间）：2026-11-18。")])[0][0] == date(2026,11,18)


@pytest.mark.usefixtures("env")
def test_api_and_word_share_determination_and_preserve_legacy(owner, db_sessionmaker):
    import io
    import json

    from docx import Document
    from app.db.models import BidItem, BidProject
    from app.security import crypto

    c,h,_ = owner
    base, _, [bid] = _checked(c, h, db_sessionmaker, [("虚构证书样本.docx", _summary_doc(OLD))],
                              tender_bytes=_summary_doc("虚构招标要求", "开标日期：2026-11-16", RULE))
    get = lambda: c.get(base + "/check").json()
    entry, = [e for e in get()["conclusion"]["severe"] if "证书有效期" in e["title"]]
    assert entry["requirement_id"] and {p["bidder_id"] for p in entry["places"]} == {"tender",bid}
    def word():
        resp = c.get(base + "/report", headers=h)
        assert resp.status_code == 200, resp.text[:100] if resp.status_code != 200 else ""
        return Document(io.BytesIO(resp.content))
    def issue_cells(doc,title):
        return next([c.text for c in row.cells] for t in doc.tables for row in t.rows if title in row.cells[0].text)
    cells = issue_cells(word(), entry["title"])
    assert "安全生产许可证" in cells[1] and "虚构证书样本.docx" in cells[2] and "虚构招标文件.docx" in cells[2]

    with db_sessionmaker() as db:
        record = db.get(BidItem, entry["item_id"])
        val = json.loads(crypto.decrypt_text(record.evidence_enc))
        val["rows"] = val["rows"][:1]
        record.level, record.requirement_id = "general", None
        record.evidence_enc = crypto.encrypt_text(json.dumps(val,ensure_ascii=False))
        raw = bytes(record.evidence_enc)
        db.commit()
    v = get()
    historic = next(i for i in v["items"] if i["id"] == entry["item_id"])
    assert historic["level"] == "hint" and historic["rows"] == val["rows"]
    assert any(e["id"] == entry["id"] for e in v["conclusion"]["hint"])
    assert not any(e["id"] == entry["id"] for e in v["conclusion"]["severe"])
    doc = word()
    assert "虚构证书样本.docx" in issue_cells(doc, entry["title"])[2]
    from docx.oxml.ns import qn
    siblings = doc.element.body.iterchildren()
    last_paragraph = ""
    for child in siblings:
        if child.tag == qn("w:p"):
            last_paragraph = "".join(child.itertext())
        if child.tag == qn("w:tbl") and entry["title"] in "".join(child.itertext()):
            assert "提示" in last_paragraph
            break
    else:
        pytest.fail("未检出历史证书所在的 Word 提示表")
    with db_sessionmaker() as db:
        record = db.get(BidItem, entry["item_id"])
        assert record.level == "general" and bytes(record.evidence_enc) == raw
        assert db.get(BidProject, base.rsplit("/",1)[-1]).opening_date == DAY


@pytest.mark.usefixtures("env")
def test_date_conflict_publishes_sources_without_changing_task(owner, db_sessionmaker):
    c, h, _ = owner
    base, project, [bid] = _checked(c, h, db_sessionmaker, [("虚构证书.docx", _summary_doc(OLD))],
                                     tender_bytes=_summary_doc(RULE, "开标时间：2026-11-19"))
    view = c.get(base + "/check").json()
    clash, = [i for i in view["items"] if i["type"] == "opening_date_conflict"]
    assert clash["level"] == "hint" and {r["value"] for r in clash["rows"]} == {"2026-11-16","2026-11-19"}
    assert clash["rows"][1]["places"]["tender"][0]["loc"] and project["opening_date"] == DAY.isoformat()
    assert not [i for i in view["conclusion"]["severe"] if "证书" in i["title"]]
    assert not clash["bidder_ids"] and any(e["item_id"] == clash["id"] for e in view["conclusion"]["hint"])
    assert view["conclusion"]["bidders"][0]["hint"] == sum(bid in e["bidder_ids"] for e in view["conclusion"]["hint"])
    from tests.test_bid_report import _text
    text = _text(c.get(base + "/report", headers=h).content)
    assert "项目日期 · 人工核对" in text and clash["title"] in text and "任务填写 / 招标原文" in text


def test_separate_deadline_date_is_a_certificate_basis_but_not_an_opening_conflict():
    fixed = node("投标截止日期：2026-11-18")
    assert C.date_conflict(DAY, C.opening_dates([fixed]), locate) is None
    [issue] = findings(tender=RULE.replace("开标日","投标截止日"), opening=fixed.text)
    assert C.verified_item(issue | {"bidder_ids":["b"]})
    assert issue["rows"][2]["value"] == "截标日 2026-11-18"
    assert all(i["level"] == "hint" for i in findings(opening="开标日期：2026-11-16或2026-11-17"))


def test_source_dates_in_adjacent_table_cells_and_low_ocr_wording():
    values = [node("开标时间", loc="F1-T1-R2-C1"), node("2026-11-18", loc="F1-T1-R2-C2", conf=0.)]
    title, rows = C.date_conflict(DAY, C.opening_dates(values), locate)
    assert "低置信" in title and len(rows[1]["places"]["tender"]) == 2
    values[1] = node("2026-11-18", loc="F1-T1-R3-C2")
    assert not C.opening_dates(values)


def test_missing_date_is_not_a_proof_or_a_comparison_exception():
    n = node(OLD, file="b")
    [issue] = C.expired_issues("b", [n], None, [], [], locate)
    assert issue["level"] == "hint"


def test_incomplete_stored_proof_is_always_a_hint():
    [issue] = findings()
    item = issue | {"bidder_ids":["b"]}
    assert C.verified_item(item)
    item["rows"][2]["places"] = {}
    assert not C.verified_item(item)


@pytest.mark.parametrize("notice", ["本项目开标日期变更为2026-12-16。",
                                    "现将本项目开标时间由2026-11-16调整为2026-12-16。"])
def test_correction_notice_cannot_be_silently_ignored(notice):
    dates = C.opening_dates([node("开标日期：2026-11-16。"), node(notice, loc="ERRATUM")])
    assert {v.isoformat() for v, _ in dates} == {"2026-11-16", "2026-12-16"}
    assert any(p["loc"] == "ERRATUM" for r in C.date_conflict(DAY, dates, locate)[1] for p in r.get("places", {}).get("tender", []))
    [issue] = findings(opening="开标日期：2026-11-16。" + notice)
    assert issue["level"] == "hint"
