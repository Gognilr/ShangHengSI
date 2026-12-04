"""预览接口（M3-06）：节点接口、原件接口，以及对真实接口重跑 A-06。需要 TEST_DATABASE_URL。"""
import io
import json
import os
import uuid
from dataclasses import asdict
from urllib.parse import quote
from zipfile import ZipFile

import httpx
import pytest
from docx import Document
from docx.oxml.ns import qn
from sqlalchemy import select

from app.config import get_settings
from app.db import jobs
from app.db.base import utcnow
from app.db.models import AuditLog, DocNode, Finding, Job, ReviewRun, Task, TaskFile
from app.main import API_PREFIX
from app.parsing.docx import parse_docx
from app.review import job as _review_job  # noqa: F401 注册审核任务处理器
from app.security import crypto
from app.tasks import storage
from app.tasks.pipeline import handle_parse
from app.worker import process_job
from tests.mock_llm import build_reply
from tests.review_support import env, llm  # noqa: F401
from tests.test_parse_docx import P, make_docx
from tests.test_tasks_api import upload

PDF = b"%PDF-1.7\n" + "虚构内容".encode() + bytes(range(256)) + b"\n%%EOF"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(255, 0, -1))
SECRET = "虚构甲公司付款条款"


@pytest.fixture
def files_dir(tmp_path, monkeypatch):
    key = tmp_path / "master_key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key))
    monkeypatch.setenv("FILES_DIR", str(tmp_path / "files"))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()
    yield tmp_path / "files"
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()


def make_task(sm, owner, files_dir, *, status="awaiting_confirm", deleted=False, name="虚构 合同.pdf", ext="pdf",
              data=PDF):
    now = utcnow()
    with sm() as db:
        t = Task(owner_id=owner.id, title=name, stance="sales", source="outgoing", policy="ai", status=status,
                 created_at=now, updated_at=now)
        db.add(t)
        db.flush()
        key, sha = storage.save_original(data)
        f = TaskFile(task_id=t.id, seq=1, is_main=True, original_name=name, ext=ext, size_bytes=len(data),
                     sha256=sha, storage_key=key, created_at=now,
                     original_deleted_at=now if deleted else None)
        db.add(f)
        db.flush()
        if deleted:
            storage.delete_original(key)
        # 乱序插入，验证按 ord 排序；第二条在保留期清理后 text_enc 为空
        db.add(DocNode(task_id=t.id, file_id=f.id, loc="F1-PG1-B2", ord=2, kind="ocr_block", part="body",
                       page=1, bbox=[10.5, 20, 30, 40], ocr_conf=0.93,
                       text_enc=None if deleted else crypto.encrypt_text("第二段")))
        db.add(DocNode(task_id=t.id, file_id=f.id, loc="F1-PG1-B1", ord=1, kind="paragraph", part="body",
                       page=1, clause_no="1.1", text_enc=None if deleted else crypto.encrypt_text(SECRET)))
        db.commit()
        return t.id, f.id


def url(tid, fid, tail):
    return f"{API_PREFIX}/tasks/{tid}/files/{fid}/{tail}"


def _table_docx(*, horizontal=False, vertical=False, extra_detail_rows=0, introduction=False,
                merge_price=False, title_amount=False):
    def cell(body="", properties=""):
        return f"<w:tc><w:tcPr>{properties}</w:tcPr>{body or P()}</w:tc>"

    def row(*cells, properties=""):
        return f"<w:tr><w:trPr>{properties}</w:trPr>{''.join(cells)}</w:tr>"

    def table(columns, *rows):
        return f"<w:tbl><w:tblGrid>{'<w:gridCol/>' * columns}</w:tblGrid>{''.join(rows)}</w:tbl>"

    title = '报价组（预算人民币 543210.98 元）' if title_amount else '报价组'
    section = cell(P(title), '<w:gridSpan w:val="2"/>') if horizontal else cell(P(title)) + cell()
    group = cell(P("设备组"), '<w:vMerge w:val="restart"/>' if vertical else "")
    next_group = cell(properties="<w:vMerge/>" if vertical else "")
    price = cell(P('10'), '<w:vMerge w:val="restart"/>' if merge_price else '')
    nested = table(1, row(cell(P("虚构规格"))))
    main = table(
        5,
        row(section, properties='<w:gridBefore w:val="1"/><w:gridAfter w:val="2"/>'),
        row(group, cell(P("数量")), cell(P("含税单价")), cell(P("金额")), cell()),
        row(next_group, cell(P("2")), price, cell(P("20")), cell(nested + P())),
        *(row(cell(), cell(P("2")), cell(properties='<w:vMerge/>') if merge_price and i == 0 else cell(P("173845")),
              cell(P("347690")), cell()) for i in range(extra_detail_rows)),
        row(*(cell() for _ in range(5))),
    )
    return make_docx((P('卖方：星河虚构进出口有限公司') if introduction else '') + main)


def _run_parse(db, task_id):
    job = jobs.claim(db, "test-grid", ("parse",))
    assert job.payload["task_id"] == str(task_id)
    handle_parse(db, job.payload)
    jobs.complete(db, job.id)


def _upload_and_parse_grid(client, csrf, sm, data, *, policy="local_only"):
    res = upload(client, csrf, [("虚构报价.docx", data)], policy=policy, allow_duplicate="true")
    assert res.status_code == 201, res.json()
    task_id = uuid.UUID(res.json()["id"])
    with sm() as db:
        _run_parse(db, task_id)
        file_id = db.scalar(select(TaskFile.id).where(TaskFile.task_id == task_id))
    res = client.get(url(task_id, file_id, "nodes"))
    assert res.status_code == 200, res.json()
    return task_id, file_id, res.json()


@pytest.mark.parametrize("merge", ["horizontal", "vertical"])
def test_docx_grid_distinguishes_equal_text_and_preserves_cells(files_dir, make_user, login, db_sessionmaker, merge):
    make_user("grid")
    client, csrf = login("grid")
    plain_bytes, merged_bytes = _table_docx(), _table_docx(**{merge: True})
    _, _, plain = _upload_and_parse_grid(client, csrf, db_sessionmaker, plain_bytes)
    _, _, merged = _upload_and_parse_grid(client, csrf, db_sessionmaker, merged_bytes)
    assert merged["items"] == plain["items"]
    assert merged["docx_grid"] != plain["docx_grid"]
    assert merged["docx_grid"] == asdict(parse_docx(merged_bytes, 1).docx_grid)
    assert merged["docx_grid"]["version"] == 1
    assert merged["docx_grid_notices"] == []
    main, nested = merged["docx_grid"]["tables"]
    assert main["column_count"] == 5
    header, labels, values, empty = main["rows"]
    assert (header["grid_before"], header["grid_after"]) == (1, 2)
    assert header["cells"][0]["col_span"] == (2 if merge == "horizontal" else 1)
    assert labels["cells"][0]["row_span"] == (2 if merge == "vertical" else 1)
    assert values["cells"][0]["merge_master_loc"] == ("F1-T1-R2-C1" if merge == "vertical" else None)
    assert len(empty["cells"]) == 5
    assert nested["parent_loc"] == "F1-T1-R3-C5"
    visible = {n["loc"]: (n["text"], n["parent_loc"]) for n in merged["items"]}
    assert visible == {
        "F1-T1-R1-C2": ("报价组", None),
        "F1-T1-R2-C1": ("设备组", None),
        "F1-T1-R2-C2": ("数量", None),
        "F1-T1-R2-C3": ("含税单价", None),
        "F1-T1-R2-C4": ("金额", None),
        "F1-T1-R3-C2": ("2", None),
        "F1-T1-R3-C3": ("10", None),
        "F1-T1-R3-C4": ("20", None),
        "F1-T1-R3-C5-T1-R1-C1": ("虚构规格", "F1-T1-R3-C5"),
    }


def test_docx_grid_review_wire_and_comment(make_user, login, db_sessionmaker, llm):
    user = make_user('grid-review')
    client, csrf = login(user.username)
    fixture = _table_docx(horizontal=True, vertical=True, extra_detail_rows=2, introduction=True)
    # 解析器样本只有 document.xml；批注出口需要一个含标准部件关系的 Word 包。
    blank, packaged = io.BytesIO(), io.BytesIO()
    Document().save(blank)
    with ZipFile(io.BytesIO(fixture)) as sample, ZipFile(blank) as base, ZipFile(packaged, 'w') as docx:
        for part in base.infolist():
            content = sample.read(part.filename) if part.filename == 'word/document.xml' else base.read(part)
            docx.writestr(part, content)
    source = packaged.getvalue()
    task_id, _, _ = _upload_and_parse_grid(client, csrf, db_sessionmaker, source, policy='ai')
    root = f'{API_PREFIX}/tasks/{task_id}'
    headers = {'X-CSRF-Token': csrf}
    parties = client.get(root + '/parties').json()['items']
    changed = client.put(root + '/parties', headers=headers, json={'items': [
        {'id': p['id'], 'is_our_party': i == 0, 'country': p['country'], 'org_type': p['org_type']}
        for i, p in enumerate(parties)
    ]})
    assert parties and changed.status_code == 200, changed.text
    pending = client.get(root + '/redaction/outbound').json()
    loc = 'F1-T1-R3-C3'
    price_line = next(line for line in pending['text'].splitlines() if line.startswith(f'[{loc}]'))
    token = price_line.split()[1]
    assert token != '10'
    assert '表头：报价组／含税单价；分组：设备组' in price_line
    assert '表头：报价组／数量；分组：设备组' in pending['text']
    assert '表头：金额；分组：设备组' in pending['text']
    assert all('分组：设备组' not in line for line in pending['text'].splitlines() if '-R4-' in line)
    assert '共 3 行' in pending['text'] and '[F1-T1-R3-C1]' not in pending['text']

    def model_reply(request):
        status, payload = build_reply(json.loads(request.content))
        output = json.loads(payload['choices'][0]['message']['content'])
        output['findings'] = [
            {'title': '虚构单价核对', 'problem': '请核对定价', 'locs': [loc], 'quote': token},
        ]
        payload['choices'][0]['message']['content'] = json.dumps(output, ensure_ascii=False)
        return httpx.Response(status, json=payload)

    requests = llm(handler=model_reply)
    started = client.post(root + '/runs', headers=headers,
                          json={'expected_material_version': pending['material_version']})
    assert started.status_code == 201, started.text
    run_id = started.json()['id']
    with db_sessionmaker() as db:
        job = db.scalar(select(Job).where(Job.type == 'review', Job.payload['run_id'].astext == run_id))
        args = job.id, job.type, job.payload
    process_job(db_sessionmaker, *args, heartbeat_seconds=0.05)
    assert requests
    for request in requests:
        wire = '\n'.join(m['content'] for m in json.loads(request.content)['messages'])
        assert price_line in wire
        assert '173845' not in wire and '347690' not in wire
    detail = client.get(f'{API_PREFIX}/runs/{run_id}').json()
    assert detail['status'] == 'completed'
    finding = next(f for f in detail['findings'] if f['title'] == '虚构单价核对')
    assert finding['locs'] == [loc] and finding['cite_status'] == 'verified'
    annotated = client.get(f'{API_PREFIX}/runs/{run_id}/annotated?file_seq=1')
    assert annotated.status_code == 200 and annotated.headers['X-SI-Unanchored'] == '0'
    document = Document(io.BytesIO(annotated.content))
    comment = next(c for c in document.comments if '虚构单价核对' in c.text)
    mark = next(m for m in document.element.iter(qn('w:commentRangeStart'))
                if m.get(qn('w:id')) == str(comment.comment_id))
    expected_cell = document.tables[0].rows[2].cells[2]
    assert mark.getparent().getparent() is expected_cell._tc
    assert expected_cell.text == '10'


def test_docx_grid_quote_summary_omits_nested_details():
    from app.redaction import engine, outbound, quotes, tables

    parsed = parse_docx(_table_docx(horizontal=True, vertical=True, extra_detail_rows=201,
                                    merge_price=True, title_amount=True), 1)
    nodes = [engine.NodeIn(n.loc, n.text) for n in parsed.nodes]
    grids = [asdict(parsed.docx_grid)]
    result = engine.compute(nodes, 'sales', docx_grids=grids)
    contexts = tables.docx_contexts(nodes, grids)
    (summary,) = quotes.find_quote_tables(nodes, result.redacted, docx=contexts)
    assert summary.rows == 201 and not summary.detailed
    rows = [(n.loc, None, result.redacted[n.loc]) for n in nodes]
    detailed = outbound.build([], rows, docx=contexts)
    assert detailed.count('预算人民币') > 1 and '543210.98' not in detailed
    assert '[F1-T1-R4-C3]' not in detailed
    sent = outbound.build([], rows, [summary], docx=contexts)
    assert sent.splitlines() == ['【主体说明】无', '[F1-T1] 【报价明细表：共 201 行，币种 CNY】']


def test_docx_reparse_preserves_legacy_review_and_handles_deleted_original(
    files_dir, make_user, login, db_sessionmaker,
):
    make_user("grid_owner")
    make_user("grid_other")
    client, csrf = login("grid_owner")
    other, other_csrf = login("grid_other")
    task_id, file_id, updated = _upload_and_parse_grid(
        client, csrf, db_sessionmaker, _table_docx(horizontal=True, vertical=True), policy="ai",
    )
    anchor = "F1-T1-R1-C2"
    with db_sessionmaker() as db:
        task = db.get(Task, task_id)
        task.status = "reviewed"
        task.material_version = 7
        old_file = db.get(TaskFile, file_id)
        old_file.docx_grid = None
        old_file.parser_version = "docx-4"
        run = ReviewRun(task_id=task_id, run_no=1, status="completed", stance=task.stance, source=task.source,
                        main_doc_type="quotation", material_version=7, file_ids=[str(file_id)], created_by=task.owner_id)
        db.add(run)
        db.flush()
        task.latest_run_id = run.id
        finding = Finding(
            task_id=task_id, run_id=run.id, seq=1, title="核对虚构报价组", category="commercial", severity="medium",
            locs=[anchor], cite_status="verified", quote_orig_enc=crypto.encrypt_text("报价组"), problem="虚构问题",
            handling_status="adopted",
        )
        db.add(finding)
        db.flush()
        finding_id, run_id = finding.id, run.id
        db.commit()

    endpoint = f"{API_PREFIX}/tasks/{task_id}/reparse"
    nodes_url = url(task_id, file_id, "nodes")
    legacy = client.get(nodes_url).json()
    assert legacy["items"] == updated["items"]
    assert legacy["docx_grid"] is None and legacy["docx_grid_notices"] == ["旧版解析，合并关系未知"]
    assert other.post(endpoint, headers={"X-CSRF-Token": other_csrf}).status_code == 404
    response = client.post(endpoint, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 201, response.json()
    origin = {"task_id": str(task_id), "material_version": 7}
    assert response.json()["reparse_origin"] == origin
    assert response.json()["material_version"] == 8
    new_id = uuid.UUID(response.json()["id"])
    assert new_id != task_id
    with db_sessionmaker() as db:
        _run_parse(db, new_id)
        new_file = db.scalar(select(TaskFile).where(TaskFile.task_id == new_id))
        old_file = db.get(TaskFile, file_id)
        assert new_file.sha256 == old_file.sha256 and new_file.storage_key != old_file.storage_key
        assert new_file.parser_version == "docx-5"
        new_file_id = new_file.id
        run, finding = db.get(ReviewRun, run_id), db.get(Finding, finding_id)
        assert (run.task_id, run.material_version, run.file_ids) == (task_id, 7, [str(file_id)])
        assert (finding.locs, finding.handling_status) == ([anchor], "adopted")
        assert crypto.decrypt_text(finding.quote_orig_enc) == "报价组"
    current = client.get(url(new_id, new_file_id, "nodes")).json()
    assert current["docx_grid"] == updated["docx_grid"] and current["items"] == legacy["items"]
    assert current["material_version"] == 9 and client.get(nodes_url).json() == legacy
    assert client.get(f"{API_PREFIX}/tasks/{new_id}").json()["latest_run"] is None

    with db_sessionmaker() as db:
        file = db.get(TaskFile, file_id)
        file.original_deleted_at = utcnow()
        storage.delete_original(file.storage_key)
        for node in db.scalars(select(DocNode).where(DocNode.file_id == file_id)):
            node.text_enc = None
        db.commit()
    cleared = client.get(nodes_url).json()
    assert not cleared["text_available"] and cleared["items"][0]["loc"] == anchor
    assert cleared["docx_grid_notices"] == ["旧版解析，合并关系未知", "原件已按保留期限删除，无法重新解析"]
    rejected = client.post(endpoint, headers={"X-CSRF-Token": csrf})
    assert rejected.status_code == 409 and rejected.json()["code"] == "ORIGINAL_DELETED"
    assert client.get(nodes_url).json() == cleared
    assert client.get(f"{API_PREFIX}/tasks/{task_id}").json()["latest_run"]["id"] == str(run_id)


def test_nodes_sorted_decrypted_with_all_fields(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "nodes"))
    assert r.status_code == 200
    body = r.json()
    assert body["text_available"] is True
    assert [n["loc"] for n in body["items"]] == ["F1-PG1-B1", "F1-PG1-B2"]
    first, second = body["items"]
    assert first["text"] == SECRET and first["clause_no"] == "1.1" and first["bbox"] is None
    assert second["text"] == "第二段" and second["bbox"] == [10.5, 20.0, 30.0, 40.0]
    assert (second["page"], second["kind"], second["part"], second["ocr_conf"]) == (1, "ocr_block", "body", pytest.approx(0.93, abs=1e-3))
    assert set(first) == {"loc", "kind", "part", "text", "clause_no", "page", "bbox", "sheet", "cell_ref",
                          "ocr_conf", "ocr_corrected", "ocr_editable", "parent_loc", "t_start_ms", "t_end_ms",
                          "speaker", "low_conf_spans"}
    assert all(first[field] is None for field in ('t_start_ms', 't_end_ms', 'speaker', 'low_conf_spans'))


@pytest.mark.parametrize("status", ["parsing", "parse_failed"])
def test_nodes_empty_while_parsing_or_failed(files_dir, make_user, login, db_sessionmaker, status):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir, status=status)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "nodes"))
    assert r.status_code == 200 and r.json()["items"] == []


def test_nodes_text_unavailable_after_retention_cleanup(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir, status="reviewed", deleted=True)
    c, _ = login("alice")
    body = c.get(url(tid, fid, "nodes")).json()
    assert body["text_available"] is False
    assert [n["text"] for n in body["items"]] == [None, None]
    assert body["items"][0]["loc"] == "F1-PG1-B1"  # 位置信息仍在


def test_raw_bytes_and_headers(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    name = "虚构 合同.pdf"
    tid, fid = make_task(db_sessionmaker, alice, files_dir, name=name)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "raw"))
    assert r.status_code == 200
    assert r.content == PDF
    h = r.headers
    assert h["content-type"] == "application/pdf"
    assert h["content-disposition"] == f"inline; filename*=UTF-8''{quote(name, safe='')}"
    assert h["cache-control"] == "no-store"
    assert h["x-content-type-options"] == "nosniff"
    assert h["content-security-policy"] == "default-src 'none'; sandbox"


@pytest.mark.parametrize("ext,data,media", [("png", PNG, "image/png"), ("jpg", b"\xff\xd8\xff" + b"\x00" * 20, "image/jpeg")])
def test_raw_images(files_dir, make_user, login, db_sessionmaker, ext, data, media):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir, name=f"图.{ext}", ext=ext, data=data)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "raw"))
    assert r.status_code == 200 and r.content == data and r.headers["content-type"] == media


@pytest.mark.parametrize("ext", ["docx", "xlsx"])
def test_raw_not_available_for_other_formats(files_dir, make_user, login, db_sessionmaker, ext):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir, name=f"a.{ext}", ext=ext, data=b"PK\x03\x04x")
    c, _ = login("alice")
    r = c.get(url(tid, fid, "raw"))
    assert r.status_code == 404 and r.json()["code"] == "RAW_NOT_AVAILABLE"


def test_raw_original_deleted(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir, status="reviewed", deleted=True)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "raw"))
    assert r.status_code == 404
    assert r.json()["code"] == "ORIGINAL_DELETED"
    assert r.json()["message"] == "原件已按保留期限删除"


def test_raw_missing_file_on_disk_is_original_deleted(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir)
    with db_sessionmaker() as db:
        storage.delete_original(db.get(TaskFile, fid).storage_key)
    c, _ = login("alice")
    r = c.get(url(tid, fid, "raw"))
    assert r.status_code == 404 and r.json()["code"] == "ORIGINAL_DELETED"


def test_raw_writes_no_audit_log(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir)
    c, _ = login("alice")
    with db_sessionmaker() as db:
        before = len(db.scalars(select(AuditLog)).all())
    c.get(url(tid, fid, "raw"))
    c.get(url(tid, fid, "nodes"))
    with db_sessionmaker() as db:
        assert len(db.scalars(select(AuditLog)).all()) == before


def test_file_of_another_task_and_bad_ids_404(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    t1, f1 = make_task(db_sessionmaker, alice, files_dir)
    t2, f2 = make_task(db_sessionmaker, alice, files_dir)
    c, _ = login("alice")
    for tail in ("nodes", "raw"):
        assert c.get(url(t1, f2, tail)).status_code == 404  # 文件不属于该任务
        assert c.get(url(t1, uuid.uuid4(), tail)).status_code == 404
        assert c.get(url(t1, "不是uuid", tail)).status_code == 404


def test_a06_others_and_admin_get_404(files_dir, make_user, login, db_sessionmaker):
    alice = make_user("alice")
    make_user("bob")
    make_user("carl", role="admin")
    tid, fid = make_task(db_sessionmaker, alice, files_dir)
    ghost = uuid.uuid4()
    for who in ("bob", "carl"):
        c, _ = login(who)
        for tail in ("nodes", "raw"):
            r = c.get(url(tid, fid, tail))
            g = c.get(url(ghost, fid, tail))
            assert r.status_code == 404, (who, tail)
            assert r.json() == g.json()  # 与“任务不存在”完全相同
            assert SECRET.encode() not in r.content
    c, _ = login("alice")
    assert c.get(url(tid, fid, "nodes")).status_code == 200


def test_unauthenticated_gets_401(files_dir, make_user, db_sessionmaker, api):
    alice = make_user("alice")
    tid, fid = make_task(db_sessionmaker, alice, files_dir)
    assert api.get(url(tid, fid, "nodes")).status_code == 401
    assert api.get(url(tid, fid, "raw")).status_code == 401
