"""V35-D-02 多稿对比：对齐与暗改（纯函数）、会话里的认稿、改关系、对比与对照表接口。样本全部虚构。"""
import io
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from app.parsing.docx import parse_docx
from app.review.drafts import compare, name_stem
from tests.test_assistant_sessions import BASE, create, mock_ner, parse, session_client  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401

DRAFTS = Path(__file__).parent / "fixtures" / "drafts"
NAMES = ["设备采购合同_第1稿.docx", "设备采购合同_第2稿.docx", "设备采购合同_第3稿.docx"]


def body(name, seq):
    parsed = parse_docx((DRAFTS / name).read_bytes(), seq)
    return [SimpleNamespace(loc=n.loc, kind=n.kind, clause_no=n.clause_no, page=n.page, has_revision=n.has_revision,
                            text=n.text, before=n.text_before) for n in parsed.nodes if n.part == "body"]


def brief(c):
    b = c["brief"]
    return (c["type"], c["clause"], b.get("text", "")[:4] or f"{b['old']}→{b['new']}", c["untracked"])


def test_three_drafts_tracked_and_silent_changes():
    one, two, three = (body(n, i) for i, n in enumerate(NAMES, 1))
    first = compare(one, two)
    # 留痕的两处为“已留痕”；关修订改的争议解决地、删的保密条款、插入的质量保证为“未留痕”；后面自动编号顺延不算变化
    assert [brief(c) for c in first["changes"]] == [
        ("mod", "第 3 条", "30→60", False), ("add", "第 5 条", "质量保证", True), ("mod", "第 6 条", "0.5%→0.1%", False),
        ("del", "第 6 条", "保密条款", True), ("mod", "第 7 条", "甲→乙", True)]
    assert first["summary"] == {"mod": 3, "add": 1, "del": 1, "move": 0, "format": 0, "untracked": 3}
    second = compare(two, three)
    assert [brief(c) for c in second["changes"]] == [
        ("mod", "第 3 条", "60→30", False), ("mod", "第 4 条", "45→60", True), ("format", "第 8 条", "，→；", True)]
    assert second["summary"]["untracked"] == 1  # 只改标点不计入未留痕


def test_mixed_trace_in_one_paragraph_and_move():
    node = lambda loc, text, before=None: SimpleNamespace(loc=loc, kind="paragraph", clause_no=None, page=None,
                                                         has_revision=before is not None, text=text, before=before)
    old = [node("F1-P1", "付款期限为30日，违约金为0.5%。"), node("F1-P2", "保密期限为三年。"), node("F1-P3", "本合同自签字之日起生效。")]
    # 先悄悄把 0.5% 改成 1%，再开修订把 30 改成 60；保密一段挪到最后
    new = [node("F2-P1", "付款期限为60日，违约金为1%。", "付款期限为30日，违约金为1%。"),
           node("F2-P2", "本合同自签字之日起生效。"), node("F2-P3", "保密期限为三年。")]
    changes = compare(old, new)["changes"]
    mod = changes[0]
    assert mod["untracked"] and mod["mixed"]
    assert [(s["s"], s["u"]) for s in mod["segs"] if s["t"] == "ins"] == [("60", False), ("1%", True)]
    assert [c["type"] for c in changes] == ["mod", "move"]  # 两段互换位置只算一处位置调整
    assert compare(old, new, mode="none")["changes"][0]["untracked"] is None  # PDF、扫描件不判断留痕


def test_name_stem_ignores_draft_words():
    assert name_stem("设备采购合同_第2稿.docx") == name_stem("设备采购合同（1）.docx") == name_stem("设备采购合同-v3 20261118.docx")


def _word_nodes(seq, paragraphs, cells=()):
    doc = Document()
    for line in paragraphs:
        doc.add_paragraph(line)
    if cells:
        table = doc.add_table(rows=1, cols=len(cells))
        for cell, text in zip(table.rows[0].cells, cells):
            cell.text = text
    stream = io.BytesIO()
    doc.save(stream)
    return parse_docx(stream.getvalue(), seq).nodes


def test_numeric_values_remain_substantive_and_party_names_stay_in_place():
    old = _word_nodes(1, ['甲方：星桥公司', '乙方：云岬公司'], ('1,000元', '12.5%', '5台', '8.3 万元'))
    new = _word_nodes(2, ['甲方：云岬公司', '乙方：星桥公司'], ('2,000元', '13.5%', '8台', '8.5 万元'))
    changes = compare(old, new)['changes']
    assert [(c['type'], c.get('detail_type')) for c in changes] == [('mod', None)] * 6


def test_ordered_pairing_uses_best_match_and_finds_real_short_move():
    old = _word_nodes(1, ['本设备由甲方负责保管。', '本设备由乙方负责现场安装。', '沿海交接', '双方签章后生效。'])
    filler = ['安全库存独立盘点。'] * 8
    new = _word_nodes(2, [*filler, '本设备由乙方负责现场调试。', '双方签章后生效。', '沿海移交'])
    changes = compare(old, new)['changes']
    assert [(c['type'], c['prev_loc'], c['loc']) for c in changes if c['type'] != 'add'] == [
        ('del', 'F1-P1', None), ('mod', 'F1-P2', 'F2-P9'), ('move', 'F1-P3', 'F2-P11'),
    ]
    from app.review.drafts import moved_text_changed
    from app.export.diff_docx import side_text, change_type
    move = next(c for c in changes if c['type'] == 'move')
    assert moved_text_changed(move) and change_type(move) == '位置与文字改动'
    old_text, new_text = side_text(move)
    assert '沿海交接' in old_text and '沿海移交' in new_text


def test_inserted_clause_groups_numbering_but_keeps_each_delta_position():
    old = _word_nodes(1, ['第一条 合同设备随附证明。', '第二条 到场后进行联合验收。', '第三条 交付日以签收单为准。'])
    new = _word_nodes(2, ['第一条 合同设备随附证明。', '第二条 附图由双方签章。', '第三条 到场后进行联合验收。', '第四条 交付日以签收单为准。'])
    [added, numbering] = compare(old, new, compact_numbering=True)['changes']
    assert added['type'] == 'add' and numbering['detail_type'] == 'numbering'
    assert numbering['brief']['text'] == '第二条起编号顺延 2 处'
    diff = compare(old, new, with_map=True)
    assert [c['loc'] for c in diff['changes'] if c.get('detail_type') == 'numbering'] == ['F2-P3', 'F2-P4']
    assert [diff['map'][loc] for loc in ('F1-P2', 'F1-P3')] == ['F2-P3', 'F2-P4']


def _upload(client, headers, sid, name, draft_of=None):
    data = {"draft_of": draft_of} if draft_of else None
    response = client.post(f"{BASE}/{sid}/files", headers=headers, data=data,
                           files=[("files", (name, (DRAFTS / name).read_bytes(), "application/octet-stream"))])
    assert response.status_code == 200, response.text
    return response.json()


def test_session_links_drafts_diff_and_export(files_dir, session_client, db_sessionmaker, make_user, login):
    c, h, _ = session_client
    sid = create(c, h)["id"]
    _upload(c, h, sid, NAMES[0])
    parse(db_sessionmaker, sid)
    _upload(c, h, sid, NAMES[1])
    parse(db_sessionmaker, sid)
    files = c.get(f"{BASE}/{sid}").json()["files"]
    one, two = files
    assert (one["draft_no"], two["draft_no"], two["prev_file_id"]) == (1, 2, one["id"])  # 相似度自动认稿
    diff = c.get(f"{BASE}/{sid}/diff", params={"file_id": two["id"]}).json()
    assert diff["summary"]["untracked"] == 3 and diff["trace"] == "exact" and diff["prev_no"] == 1
    assert c.get(f"{BASE}/{sid}/diff", params={"file_id": one["id"]}).status_code == 404
    exported = c.get(f"{BASE}/{sid}/diff/export", params={"file_id": two["id"]})
    assert exported.status_code == 200
    table = Document(io.BytesIO(exported.content)).tables[0]
    assert [row.cells[3].text for row in table.rows[1:]] == ["已留修订痕迹", "未留痕", "已留修订痕迹", "未留痕", "未留痕"]
    # 改为独立文件，再改回
    detail = c.put(f"{BASE}/{sid}/files/{two['id']}/draft", headers=h, json={"prev_file_id": None}).json()
    assert all(f["draft_no"] is None for f in detail["files"])
    assert c.put(f"{BASE}/{sid}/files/{one['id']}/draft", headers=h, json={"prev_file_id": two["id"]}).json()["files"][0]["draft_no"] == 2
    assert c.put(f"{BASE}/{sid}/files/{two['id']}/draft", headers=h, json={"prev_file_id": one["id"]}).status_code == 422  # 成环
    # “传新一稿”：直接接在链的最新一稿后面，不靠相似度
    third = _upload(c, h, sid, NAMES[2], draft_of=two["id"])["files"][-1]
    assert third["prev_file_id"] == one["id"] and third["draft_no"] == 3
    # 非本人一律 404
    other, csrf = login(make_user("drafts_other").username)
    assert other.get(f"{BASE}/{sid}/diff", params={"file_id": two["id"]}).status_code == 404
    assert other.put(f"{BASE}/{sid}/files/{two['id']}/draft", headers={"X-CSRF-Token": csrf}, json={"prev_file_id": None}).status_code == 404


def test_v395_b01_alignment_boundaries():
    """D01–06：按人工对应位置核查，普通差异 map 不能直接作为回稿承诺。"""
    payment = "验收合格后支付尾款。"
    stable = ["全部设备随附资料。", "保密期限为三年。"]
    moved = compare(_word_nodes(1, [payment, *stable]), _word_nodes(2, [*stable, payment]), with_map=True)
    assert moved["map"]["F1-P1"] == "F2-P3"
    assert [(c["type"], c["prev_loc"], c["loc"]) for c in moved["changes"]] == [("move", "F1-P1", "F2-P3")]

    # D02：原稿两句一模一样，制作样本时删的是第一句；算法无法从文本证明哪句被删。
    repeated = compare(_word_nodes(1, [payment, payment]), _word_nodes(2, [payment]), with_map=True)
    assert repeated["summary"]["del"] == 1
    print("B01-D02 ambiguous=1 mapped_deleted=", int(repeated["map"].get("F1-P1") == "F2-P1"))

    assert not repeated["map"]
    assert set(repeated["ambiguous_locs"]) == {"F1-P1", "F1-P2"}

    # D03、05：改写和转表应至少保留两侧变更，不把“看见增删”当作“找到了原条款”。
    for case, revised, target in [
        ("D03", _word_nodes(2, ["所有费用改为分批预付，交接手续均以签收记录为准。"]), "F2-P1"),
        ("D05", _word_nodes(2, [], [payment]), "F2-T1-R1-C1"),
    ]:
        diff = compare(_word_nodes(1, [payment]), revised, with_map=True)
        assert {c["prev_loc"] for c in diff["changes"] if c["prev_loc"]} == {"F1-P1"}
        assert {c["loc"] for c in diff["changes"] if c["loc"]} == {target}
        assert not diff["map"] and not diff["ambiguous_locs"]
        print("B01-" + case, "paired=", int(diff["map"].get("F1-P1") == target))

    # D04 编号顺延两处已有独立样本。D06 原句虽在，新加例外不能漏报。
    exception = "首批设备不受上述验收条件限制。"
    result = compare(_word_nodes(1, [payment]), _word_nodes(2, [payment, exception]), with_map=True)
    assert result["map"]["F1-P1"] == "F2-P1"
    assert [(c["type"], c["loc"]) for c in result["changes"]] == [("add", "F2-P2")]


def test_v395_b02_repeat_count_is_not_a_position():
    p = "验收合格后支付尾款。"
    old = _word_nodes(1, [p, p, "保密期为三年。", "质保期为十年。", "签订后30天内交货。"])
    new = _word_nodes(2, [p, "保密期为三年。", "签订后60天内交货。"])
    result = compare(old, new, with_map=True)
    assert result["map"] == {"F1-P3": "F2-P2", "F1-P5": "F2-P3"}
    assert set(result["ambiguous_locs"]) == {"F1-P1", "F1-P2"}
    assert any(c["type"] == "del" and c["prev_loc"] == "F1-P4" for c in result["changes"])
    # 反向从一句变两句同样不能认定旧句对应哪一句；完全相同的两稿不受影响。
    reverse = compare(new, old, with_map=True)
    assert "F2-P1" not in reverse["map"] and reverse["ambiguous_locs"] == ["F2-P1"]
    same = compare(old, old, with_map=True)
    assert not same["ambiguous_locs"] and len(same["map"]) == 5


def test_v395_b03_return_check_text_not_compliance():
    from app.review.drafts import compare_return

    clause = "验收合格后支付尾款。"
    extra = "首批设备不受上述验收条件限制。"
    price = "采购总价为10000元。"
    change = "采购总价为20000元。"
    old = _word_nodes(1, [clause, price, "另行约定。"])
    new = _word_nodes(3, [clause, extra, change])
    result = compare_return(old, new, {"F1-P1": clause, "F1-P2": price, "F1-P3": "另行协商。"})
    assert [(r["verdict"], r["loc"]) for r in result["items"]] == [
        ("same", "F3-P1"), ("changed", "F3-P3"), ("unknown", None)]
    assert result["items"][1]["returned"] == change
    assert any(c["type"] == "add" and c["after"] == extra for c in result["changes"])
    assert any(c["type"] == "del" and c["before"] == "另行约定。" for c in result["changes"])
    assert compare_return(old, new, {"F1-P2": change})["items"][0]["verdict"] == "same"

    # B02 的歧义列表针对旧位置。即便重复数不变、或只在表格里找到，也不能猜配。
    for a, b in [
        (_word_nodes(1, [clause, clause]), _word_nodes(2, [clause])),
        (_word_nodes(1, [clause, clause]), _word_nodes(2, [clause, clause])),
        (_word_nodes(1, [clause]), _word_nodes(2, [], [clause])),
        (_word_nodes(1, [clause]), _word_nodes(2, [clause], [clause])),
        (_word_nodes(1, [clause]), _word_nodes(2, ["费用全额预付，交接凭签收单办理。"])),
    ]:
        [item] = compare_return(a, b, {"F1-P1": clause})["items"]
        assert item["verdict"] == "unknown" and not item["loc"] and not item["returned"] and item["reason"]
    stable = ["设备随附证明。", "资料保存三年。"]
    [moved] = compare_return(_word_nodes(1, [clause, *stable]), _word_nodes(2, [*stable, clause]),
                             {"F1-P1": clause})["items"]
    assert moved["verdict"] == "same" and moved["loc"] == "F2-P3"


def test_v395_b03_local_wording_requires_independent_anchors():
    from app.review.drafts import compare_return

    left, right = "交付凭证由双方签章。", "结算单寄往指定地点。"
    original = "验收合格后按月支付尾款。"
    target = "验收合格后按季支付尾款。"
    extra = "首批设备不受上述验收条件限制。"
    first = _word_nodes(1, [left, original, right])
    revised = _word_nodes(2, [left, target, right])

    def check(a, b, wanted=target):
        return compare_return(a, b, {"F1-P2": wanted})["items"][0]

    row = check(first, revised)
    assert (row["verdict"], row["loc"], row["returned"]) == ("same", "F2-P2", target)
    # 改变拟核对文字不应影响该位置的定位证据。
    row = check(first, revised, original)
    assert (row["verdict"], row["loc"], row["returned"]) == ("changed", "F2-P2", target)
    # 回稿有完全一致的目标文字，也不能倒推定位。
    for other in [
        _word_nodes(2, [left, right, target]),  # 重排
        _word_nodes(2, [left, target, right, target]),  # 重复
        _word_nodes(2, [left, right], [target]),  # 转表
        _word_nodes(2, [left, target, extra, right]),  # 邻接新增例外
        _word_nodes(2, [left, target, "仍需另行核对。"]),  # 右锚点变化
    ]:
        row = check(first, other)
        assert (row["verdict"], row["loc"]) == ("unknown", None)
    changes = compare_return(first, _word_nodes(2, [left, target, extra, right]), {"F1-P2": target})["changes"]
    assert any(c["after"] == extra for c in changes)
    twin = "验收合格后按日支付尾款。"
    assert check(_word_nodes(1, [left, original, right, twin]),
                 _word_nodes(2, [left, target, right, twin]))["verdict"] == "unknown"
    rewrite = "双方另行签订补充协议。"
    assert check(first, _word_nodes(2, [left, rewrite, right]), rewrite)["verdict"] == "unknown"
