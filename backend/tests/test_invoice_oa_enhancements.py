"""代表性用例：多 OA 服务器、同公司新旧流程拼接、空附件/特殊文件名放行、ZIP 解压及异常附件闭环。"""
import io
import json
from datetime import UTC, date, datetime, timedelta
from zipfile import ZipFile

import httpx
import pytest
from sqlalchemy import select

from app.db.models import (
    InvoiceOAAttachment, InvoiceOAConnection, InvoiceOAOrder, InvoiceOATemplate,
    InvoiceOrderLink, InvoiceRiskEvent, InvoiceSource, InvoiceSyncState,
)
from app.invoice_folder import ledger, service as folder_service
from app.invoice_oa import config_service, mapper, state, sync
from app.invoice_oa.client import OAClient
from app.security import crypto

BASE_1 = "https://10.10.20.30/seeyon"
BASE_2 = "http://10.10.20.31:8080/seeyon"
TOKEN_REST = "rest-tok"
TOKEN_BOUND = "bound-tok"


@pytest.fixture(autouse=True)
def _master_key(tmp_path, monkeypatch):
    from app.config import get_settings

    key_file = tmp_path / "master_key"
    key_file.write_bytes(b"K" * 32)
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key_file))
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()
    yield
    get_settings.cache_clear()
    crypto.get_master_key.cache_clear()


@pytest.fixture()
def actor(make_user, db_sessionmaker, login):
    from app.db.models import Role, UserRole

    def make(name: str, *permissions: str):
        user = make_user(name)
        if permissions:
            with db_sessionmaker.begin() as db:
                role = Role(name=f"test-{name}", permissions=list(permissions))
                db.add(role)
                db.flush()
                db.add(UserRole(user_id=user.id, role_id=role.id))
        return login(name)
    return make


def _xml(number: str, total: str = "100.00", issued: str = "2026-01-10") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<EInvoice><Header><EIid>{number}</EIid></Header>"
        f"<EInvoiceData><BasicInformation><IssueTime>{issued}</IssueTime></BasicInformation>"
        "<SellerInformation><SellerName>示范销方有限公司</SellerName></SellerInformation>"
        f"<BasicInformation><TotalAmWithoutTax>94.34</TotalAmWithoutTax>"
        f"<TotalTaxAm>5.66</TotalTaxAm><TotalTax-includedAmount>{total}</TotalTax-includedAmount>"
        "</BasicInformation></EInvoiceData></EInvoice>"
    ).encode("utf-8")


def _make_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zf:
        for name, body in entries:
            zf.writestr(name, body)
    return buf.getvalue()


class _FakeOA:
    def __init__(self, *, flows: dict[str, dict], files: dict[str, bytes]):
        self.flows = flows
        self.files = files

    def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/rest/token"):
            body = json.loads(request.content)
            if body.get("loginName"):
                return httpx.Response(200, json={"id": TOKEN_BOUND, "bindingUser": {"loginName": body["loginName"]}})
            return httpx.Response(200, json={"id": TOKEN_REST})
        if "/rest/flow/FromFinish/" in path:
            return httpx.Response(200, json=list(self.flows.keys()))
        if "/rest/flow/state/" in path:
            return httpx.Response(200, json=5)
        if "/rest/flow/data/" in path:
            fid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.flows[fid]["detail"])
        if "/rest/coll/attachments/" in path:
            fid = path.split("/rest/coll/attachments/")[1].split("/")[0]
            return httpx.Response(200, json=self.flows[fid]["attachments"])
        if "/rest/attachment/file/" in path:
            file_id = path.rsplit("/", 1)[-1]
            return httpx.Response(200, content=self.files[file_id])
        return httpx.Response(404)

    def factory(self, base_url, **kwargs):
        return OAClient(base_url, transport=httpx.MockTransport(self.respond), **kwargs)


def _detail(order_no: str, declared: str, ref: str | None) -> dict:
    return {
        "formContent": {
            "values": [
                {"displayName": "申报编号", "value": order_no},
                {"displayName": "申报日期", "value": declared},
                {"displayName": "支付情况", "value": "已支付"},
                {"displayName": "支付时间", "value": declared},
                {"displayName": "电子发票附件", "value": ref if ref is not None else ""},
            ]
        }
    }


def test_mapper_allows_empty_ref_and_sanitizes_filename():
    form = mapper.map_form(_detail("BX-001", "2026-01-23", None))
    assert form.attachment_ref is None
    assert mapper.match_attachments([], "1001", form.attachment_ref) == ()

    refs = mapper.match_attachments(
        [{"subReference": "99", "fileUrl": "8801", "filename": "发票\n2025/09\\a\x00.pdf", "extension": "", "size": 120}],
        "1001",
        "99",
    )
    assert len(refs) == 1
    assert refs[0].extension == "pdf"
    assert "/" not in refs[0].filename and "\\" not in refs[0].filename and refs[0].filename.isprintable()


def test_multi_server_and_company_merged_legacy_new_flows(actor, monkeypatch, db_sessionmaker):
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", f"{BASE_1},{BASE_2}")
    fake = _FakeOA(flows={}, files={})
    monkeypatch.setattr(config_service, "OAClient", fake.factory)
    admin, csrf = actor("oa-multi", "sys.invoice_oa")
    headers = {"X-CSRF-Token": csrf}

    # 1. 保存两台 OA 服务器（第二台为 HTTP 并独立确认）
    r1 = admin.post("/api/v1/admin/invoice-oa/connections", headers=headers, json={
        "name": "总部 OA", "base_url": BASE_1, "rest_username": "r1", "login_name": "u1",
        "password": "p1", "enabled": True, "allow_http": False,
    })
    assert r1.is_success, r1.text
    c1 = r1.json()["connections"][0]["id"]

    cfg = admin.get("/api/v1/admin/invoice-oa/config").json()
    r2 = admin.post("/api/v1/admin/invoice-oa/connections", headers=headers, json={
        "name": "子公司 OA", "base_url": BASE_2, "rest_username": "r2", "login_name": "u2",
        "password": "p2", "enabled": True, "allow_http": True, "save_http_revision": cfg["http_revision"],
    })
    assert r2.is_success, r2.text
    conns = {c["name"]: c for c in r2.json()["connections"]}
    assert len(conns) == 2 and conns["子公司 OA"]["http_confirmed"] is True
    c2 = conns["子公司 OA"]["id"]

    # 2. 同一公司挂接新/旧两个流程，外加第三家公司连第二台 OA
    cfg = admin.get("/api/v1/admin/invoice-oa/config").json()
    rs = admin.put("/api/v1/admin/invoice-oa/sources", headers=headers, json={
        "sources_revision": cfg["sources_revision"],
        "templates": [
            {"connection_id": c1, "company": "甲公司", "flow_name": "费用报销（旧版）", "template_code": "A_OLD", "enabled": True},
            {"connection_id": c1, "company": "甲公司", "flow_name": "费用报销（新版）", "template_code": "A_NEW", "enabled": True},
            {"connection_id": c2, "company": "乙公司", "flow_name": "通用报销", "template_code": "B_MAIN", "enabled": True},
        ],
    })
    assert rs.is_success, rs.text
    from uuid import UUID
    tpls = {t["template_code"]: UUID(t["id"]) for t in rs.json()["templates"]}
    assert len(tpls) == 3

    # 3. 模拟旧流程归档到 2024-06-30、新流程从 2024-07-01 覆盖至今，验证无缝拼接与断档判定
    today = datetime.now(sync._ZONE).date()
    now = datetime.now(UTC)
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    with db_sessionmaker.begin() as db:
        db.add_all([
            InvoiceSyncState(
                template_id=tpls["A_OLD"], paused=False,
                history_start=date(2021, 5, 1), history_end=date(2024, 6, 30),
                covered_from=date(2021, 5, 1), covered_to=date(2024, 6, 30), last_success_at=now,
            ),
            InvoiceSyncState(
                template_id=tpls["A_NEW"], paused=False,
                history_start=date(2024, 7, 1), history_end=None,
                covered_from=date(2024, 7, 1), covered_to=today, last_success_at=now,
            ),
            InvoiceSyncState(
                template_id=tpls["B_MAIN"], paused=False,
                history_start=date(2023, 1, 1), history_end=None,
                covered_from=date(2023, 1, 1), covered_to=today, last_success_at=now,
            ),
        ])
    with db_sessionmaker() as db:
        cov = state.folder_coverage(db)
        assert cov["ready"] is True
        assert cov["company_count"] == 2
        assert cov["covered_from"] == date(2023, 1, 1) and cov["covered_to"] == today
        by_co = {c["company"]: c for c in cov["companies"]}
        assert by_co["甲公司"]["covered_from"] == date(2021, 5, 1)
        assert by_co["甲公司"]["complete"] is True and by_co["甲公司"]["archived_count"] == 1
        # 旧流程已归档后不再调度 incremental 或 history
        old_state = db.get(InvoiceSyncState, tpls["A_OLD"])
        assert "incremental" not in sync.due_modes(old_state, now)
        assert "history" not in sync.due_modes(old_state, now)

        # 若旧流程与新流程间存在日期断档，不能判为完整
        old_state.covered_to = date(2024, 5, 31)
        db.flush()
        gap_cov = state.folder_coverage(db)
        assert gap_cov["ready"] is False
        gap_a = next(c for c in gap_cov["companies"] if c["company"] == "甲公司")
        assert gap_a["gap_between_flows"] is True and gap_a["complete"] is False


def test_sync_empty_ref_zip_extraction_and_attachment_closure(actor, monkeypatch, db_sessionmaker):
    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE_1)
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    admin, csrf = actor("oa-zip", "sys.invoice_oa")
    headers = {"X-CSRF-Token": csrf}

    today = datetime.now(sync._ZONE).date()
    day = today.isoformat()
    num1, num2 = "26370000000000000101", "26370000000000000102"
    good_zip = _make_zip([
        ("__MACOSX/._junk.xml", b"junk"),
        ("a.xml", _xml(num1, "100.00", day)),
        ("a_copy.xml", _xml(num1, "100.00", day)),  # 同票自动去重
        ("b.xml", _xml(num2, "200.00", day)),
    ])
    ignored_docx = b"not-an-invoice-word-doc"
    bad_bin = b"unknown-binary-attachment"
    fake = _FakeOA(
        flows={
            "9001": {"detail": _detail("BX-EMPTY", day, None), "attachments": []},
            "9002": {
                "detail": _detail("BX-ZIP", day, "77"),
                "attachments": [
                    {"subReference": "77", "fileUrl": "501", "filename": "合并/发票包\n.zip", "extension": "zip", "size": len(good_zip)},
                    {"subReference": "77", "fileUrl": "502", "filename": "行程单.docx", "extension": "docx", "size": len(ignored_docx)},
                    {"subReference": "77", "fileUrl": "503", "filename": "未知附件.bin", "extension": "bin", "size": len(bad_bin)},
                ],
            },
        },
        files={"501": good_zip, "502": ignored_docx, "503": bad_bin},
    )

    with db_sessionmaker.begin() as db:
        conn = InvoiceOAConnection(
            name="总部 OA", base_url=BASE_1, rest_username="r", login_name="u",
            rest_password_enc=crypto.encrypt_text("pw"), enabled=True,
        )
        db.add(conn)
        db.flush()
        tpl = InvoiceOATemplate(connection_id=conn.id, template_code="T_ZIP", company="示范公司", flow_name="费用报销", enabled=True)
        db.add(tpl)
        db.flush()
        db.add(InvoiceSyncState(template_id=tpl.id, paused=False, history_start=today))
        tid = tpl.id

    with db_sessionmaker() as db:
        res = sync.run_template(db, tid, now=datetime.now(UTC), client_factory=fake.factory, kind="history")
        assert res["status"] == "partial" and res["code"] == "attachment_review_required"

    # 空附件报销单与 ZIP 内的 2 张去重发票均已入库；docx 自动忽略不阻塞；未知二进制格式记为待核对附件并保留净化文件名
    att_resp = admin.get(f"/api/v1/admin/invoice-oa/sync/{tid}/attachments").json()
    assert att_resp["total"] == 1
    bad_item = att_resp["items"][0]
    assert bad_item["order_number"] == "BX-ZIP"
    assert bad_item["file_name"] == "未知附件.bin"
    assert bad_item["reason_code"] == "UNSUPPORTED_FORMAT"

    with db_sessionmaker() as db:
        assert db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == "9001")) is not None
        links = db.scalars(select(InvoiceOrderLink)).all()
        assert len(links) == 2  # num1 去重 + num2

    # 人工确认忽略后，缺口自动解除
    ign = admin.post(
        f"/api/v1/admin/invoice-oa/sync/attachments/{bad_item['attachment_id']}/ignore",
        headers=headers, json={"reason": "non_invoice"},
    )
    assert ign.is_success, ign.text
    assert ign.json()["gap_cleared"] is True
    assert ign.json()["sync"]["templates"][0]["unresolved_attachments"] == 0

    # 立即重试接口可清除退避并入队
    retry_resp = admin.post(f"/api/v1/admin/invoice-oa/sync/{tid}/retry", headers=headers)
    assert retry_resp.is_success, retry_resp.text


def test_oa_zip_supports_toll_nested_archive_and_legacy_filename_bytes():
    from app.invoice_folder import archives
    from app.security.errors import AppError

    xml_a, xml_b = _xml("26370000000000000201", "88.00"), _xml("26370000000000000202", "99.00")
    # 1. 票根网两层嵌套包：invoice.zip + invoiceDetail.zip（附属明细包跳过，真实发票展开）
    toll_zip = _make_zip([
        ("invoice.zip", _make_zip([("toll_1.xml", xml_a), ("toll_2.xml", xml_b)])),
        ("invoiceDetail.zip", _make_zip([("summary.pdf", b"%PDF-1.4 detail")])),
    ])
    members = archives.expand_oa_zip(toll_zip)
    assert members == [("xml", xml_a), ("xml", xml_b)]

    # 2. 三层嵌套（如外层 7z/zip 包裹票根网两层通行费 zip）受控放行，四层仍被拒绝防止深度递归
    three_layer = _make_zip([("l1.zip", _make_zip([("l2.zip", _make_zip([("a.xml", xml_a)]))]))])
    assert archives.expand_oa_zip(three_layer) == [("xml", xml_a)]
    four_layer = _make_zip([("l0.zip", three_layer)])
    with pytest.raises(AppError):
        archives.expand_oa_zip(four_layer)

    # 3. 非 UTF-8 乱码导致的 C1 字符（如 \x8e）文件名不再被 OA ZIP 误杀
    c1_zip = _make_zip([("dzfp_\u008e_demo.xml", xml_a)])
    assert archives.expand_oa_zip(c1_zip) == [("xml", xml_a)]


def test_ledger_detail_owner_isolation_and_delete_protection(actor, db_sessionmaker):
    owner_client, owner_csrf = actor("inv-owner", "use.invoice_folder")
    other_client, other_csrf = actor("inv-other", "use.invoice_folder")

    with db_sessionmaker.begin() as db:
        from app.db.models import User
        owner = db.scalar(select(User).where(User.username == "inv-owner"))
        s_free = InvoiceSource(
            source_kind="local", owner_id=owner.id, file_sha256="a" * 64,
            occurrence_key="1" * 64, parse_status="PARSE_UNVERIFIED",
        )
        s_risk = InvoiceSource(
            source_kind="local", owner_id=owner.id, file_sha256="b" * 64,
            occurrence_key="2" * 64, parse_status="PARSE_UNVERIFIED",
        )
        db.add_all([s_free, s_risk])
        db.flush()
        db.add(InvoiceRiskEvent(
            event_key="3" * 64, risk_type="local_duplicate", severity="medium",
            source_id=s_risk.id, source_ids=[str(s_risk.id)], order_ids=[], status="open",
        ))
        free_id, risk_id = str(s_free.id), str(s_risk.id)

    # 非本人访问单票详情与删除均返回 404
    assert other_client.get(f"/api/v1/invoice-folder/ledger/{free_id}").status_code == 404
    assert other_client.delete(f"/api/v1/invoice-folder/ledger/{free_id}", headers={"X-CSRF-Token": other_csrf}).status_code == 404

    # 本人查看单票详情
    d_free = owner_client.get(f"/api/v1/invoice-folder/ledger/{free_id}")
    assert d_free.is_success and d_free.json()["removable"] is True
    d_risk = owner_client.get(f"/api/v1/invoice-folder/ledger/{risk_id}")
    assert d_risk.is_success and d_risk.json()["removable"] is False

    # 有风险关联的记录禁止移除（409），无风险关联的可移除
    assert owner_client.delete(f"/api/v1/invoice-folder/ledger/{risk_id}", headers={"X-CSRF-Token": owner_csrf}).status_code == 409
    assert owner_client.delete(f"/api/v1/invoice-folder/ledger/{free_id}", headers={"X-CSRF-Token": owner_csrf}).is_success
    assert owner_client.get(f"/api/v1/invoice-folder/ledger/{free_id}").status_code == 404


def _vint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _rar5_block(btype: int, flags: int, body: bytes, data: bytes = b"") -> bytes:
    import struct
    import zlib

    content = _vint(btype) + _vint(flags)
    if flags & 0x0002:
        content += _vint(len(data))
    content += body
    hdr = _vint(len(content)) + content
    crc = struct.pack("<I", zlib.crc32(hdr) & 0xFFFFFFFF)
    return crc + hdr + data


def _make_rar5(entries: list[tuple[str, bytes]]) -> bytes:
    """构造最小合规 RAR5（无压缩存储），用于测试 libarchive 内存展开。"""
    import struct
    import zlib

    out = bytearray(b"Rar!\x1a\x07\x01\x00")
    # Main archive header (type=1, flags=0, archive_flags=0)
    out += _rar5_block(1, 0, _vint(0))
    for name, payload in entries:
        name_b = name.encode("utf-8")
        # File header (type=2, flags=0x0002 data present)
        # file_flags=0x0004 (CRC32 present), unpacked_size, attr=0x20, crc32, comp_info=0 (store), host_os=0, name_len, name
        body = (
            _vint(0x0004)
            + _vint(len(payload))
            + _vint(0x20)
            + struct.pack("<I", zlib.crc32(payload) & 0xFFFFFFFF)
            + _vint(0)
            + _vint(0)
            + _vint(len(name_b))
            + name_b
        )
        out += _rar5_block(2, 0x0002, body, payload)
    # End of archive header (type=5, flags=0, end_flags=0)
    out += _rar5_block(5, 0, _vint(0))
    return bytes(out)


def test_rar5_archive_and_non_invoice_auto_filter():
    from app.invoice import intake, layout, recognize
    from app.invoice_folder import archives, identity

    xml_body = _xml("26370000000000000301", "128.00")
    rar_bytes = _make_rar5([("folder/fapiao.xml", xml_body), ("__MACOSX/._junk.xml", b"junk")])
    assert intake._sniff("rar", rar_bytes) is True
    assert intake._sniff("7z", b"7z\xbc\xaf\x27\x1c" + b"\x00" * 16) is True
    members = archives.expand_oa_archive(rar_bytes, "rar")
    assert members == [("fapiao.xml", "xml", xml_body)]

    # 财政电子票据（医疗收费/非税收入）不再自动忽略，而是自动识别并规范化为 fiscal:{代码}:{号码}
    fiscal_text = "山东省医疗门诊收费票据（电子）票据代码:37060125票据号码:1410410539开票日期:2026-07-12金额合计(小写)100.00"
    assert recognize.is_certain_non_invoice(fiscal_text, source="text", has_qr=False) is False
    fiscal_rows = layout.build_rows([
        layout.Seg("山东省医疗门诊收费票据（电子）", 100, 10, 400, 30),
        layout.Seg("票据代码:37060125", 10, 40, 180, 56),
        layout.Seg("票据号码:1410410539", 300, 40, 480, 56),
        layout.Seg("开票日期:2026-07-12", 300, 60, 480, 76),
        layout.Seg("金额合计(小写)100.00", 10, 100, 260, 116),
    ])
    finv = layout.read_invoice(fiscal_rows, source="text", low_conf=0.85)
    fnorm = identity.normalize_invoice(finv)
    assert fnorm.kind == "fiscal" and fnorm.canonical == "fiscal:37060125:1410410539" and str(fnorm.total) == "100.00"

    # 马来西亚电子签证官方收据自动识别为 other:MY-EVISA:{Receipt No}
    evisa_rows = layout.build_rows([
        layout.Seg("IMMIGRATION DEPARTMENT OFFICIAL RECEIPT", 50, 10, 400, 30),
        layout.Seg("Receipt No.: V266333124", 300, 40, 500, 56),
        layout.Seg("Date: 07/09/2026", 300, 60, 460, 76),
        layout.Seg("Total ********137.30", 300, 100, 500, 116),
        layout.Seg("This is computer generated by VLN System.", 50, 130, 400, 146),
    ])
    einv = layout.read_invoice(evisa_rows, source="text", low_conf=0.85)
    enorm = identity.normalize_invoice(einv)
    assert enorm.kind == "other" and enorm.canonical == "other:MY-EVISA:V266333124" and str(enorm.total) == "137.30"

    # 手机付款截图自动识别为非发票
    assert recognize.is_certain_non_invoice(
        "付款详情实付金额人民币伍拾元整商户交易已完成支付时间二零二六年三月十二日", source="photo", has_qr=False
    ) is True
    # 原生文字层业务报表（不含任何发票词）自动识别为非发票
    assert recognize.is_certain_non_invoice(
        "设备年度维护巡检记录表本次巡检覆盖厂区全部供电与循环水装置运行状态良好无异常隐患请相关班组确认归档保存",
        source="text",
        has_qr=False,
    ) is True
    # 含税务发票关键词或带二维码时绝不误判为非发票
    assert recognize.is_certain_non_invoice(
        "电子发票普通发票发票号码26370000000000000301备注", source="text", has_qr=False
    ) is False
    assert recognize.is_certain_non_invoice(
        "付款详情实付金额人民币伍拾元整商户交易已完成", source="photo", has_qr=True
    ) is False


def test_partial_zip_display_ignore_preserves_invoices_and_online_preview(actor, monkeypatch, db_sessionmaker):
    from PIL import Image

    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE_1)
    monkeypatch.setenv("INVOICE_OA_SYNC_APPROVED", "1")
    admin, csrf = actor("oa-prev-admin", "sys.invoice_oa")
    other, _ = actor("oa-prev-other", "use.invoice_folder")
    headers = {"X-CSRF-Token": csrf}

    today = datetime.now(sync._ZONE).date()
    day = today.isoformat()
    num1 = "26370000000000000401"
    img_buf = io.BytesIO()
    Image.new("RGB", (320, 200), (245, 245, 245)).save(img_buf, format="PNG")
    blank_png = img_buf.getvalue()

    # 含 1 张有效发票 + 1 张空白图片（无可读文字，不会误触发自动忽略，因此形成 partial）+ 1 个 xlsx（自动跳过）
    mixed_zip = _make_zip([
        ("inv_1.xml", _xml(num1, "88.00", day)),
        ("photo.png", blank_png),
        ("detail.xlsx", b"spreadsheet-bytes"),
    ])
    fake = _FakeOA(
        flows={
            "9101": {
                "detail": _detail("BX-PARTIAL", day, "88"),
                "attachments": [
                    {"subReference": "88", "fileUrl": "601", "filename": "混合票据.zip", "extension": "zip", "size": len(mixed_zip)},
                    {"subReference": "88", "fileUrl": "602", "filename": "汇总表.xlsx", "extension": "xlsx", "size": 32},
                ],
            }
        },
        files={"601": mixed_zip, "602": b"excel-bytes"},
    )
    monkeypatch.setattr(sync, "OAClient", fake.factory)

    with db_sessionmaker.begin() as db:
        conn = InvoiceOAConnection(
            name="总部 OA", base_url=BASE_1, rest_username="r", login_name="u",
            rest_password_enc=crypto.encrypt_text("pw"), enabled=True,
        )
        db.add(conn)
        db.flush()
        tpl = InvoiceOATemplate(connection_id=conn.id, template_code="T_PREV", company="示范公司", flow_name="费用报销", enabled=True)
        db.add(tpl)
        db.flush()
        db.add(InvoiceSyncState(template_id=tpl.id, paused=False, history_start=today))
        tid = tpl.id

    with db_sessionmaker() as db:
        res = sync.run_template(db, tid, now=datetime.now(UTC), client_factory=fake.factory, kind="history")
        assert res["status"] == "partial" and res["code"] == "attachment_review_required"

    # xlsx 已自动忽略，不进入待处理清单；partial ZIP 正确显示 PARTIAL_UNVERIFIED 与未识别计数
    att_resp = admin.get(f"/api/v1/admin/invoice-oa/sync/{tid}/attachments").json()
    assert att_resp["total"] == 1
    item = att_resp["items"][0]
    assert item["parse_status"] == "partial"
    assert item["reason_code"] == "PARTIAL_UNVERIFIED"
    assert item["recognized_count"] == 1
    assert item["failed_count"] == 1
    assert item["preview_kind"] == "archive"
    att_id = item["attachment_id"]

    # 无 sys.invoice_oa 权限不可预览
    assert other.get(f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/preview-info").status_code == 403

    # 管理员可在线读取压缩包成员清单并预览图片成员为 PNG
    pinfo = admin.get(f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/preview-info")
    assert pinfo.is_success, pinfo.text
    members = pinfo.json()["members"]
    png_member = next(m for m in members if m["ext"] == "png")
    assert png_member["preview_kind"] == "image"

    ppage = admin.get(f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/preview-page", params={"page": 1, "member": png_member["index"]})
    assert ppage.is_success
    assert ppage.headers["content-type"].startswith("image/jpeg")
    assert ppage.headers["cache-control"] == "no-store"
    assert ppage.content.startswith(b"\xff\xd8\xff")

    # 确认忽略后缺口解除，且已提取的那 1 张发票保留在 InvoiceOrderLink 中
    ign = admin.post(f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/ignore", headers=headers, json={"reason": "non_invoice"})
    assert ign.is_success and ign.json()["gap_cleared"] is True
    with db_sessionmaker() as db:
        assert len(db.scalars(select(InvoiceOrderLink)).all()) == 1

    # 撤销忽略后恢复为 partial，可继续人工补录新票据入账（如境外收据），补录后变为 recognized 且总计 2 张关联
    unign = admin.post(f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/unignore", headers=headers)
    assert unign.is_success and unign.json()["item"]["parse_status"] == "partial"

    man = admin.post(
        f"/api/v1/admin/invoice-oa/sync/attachments/{att_id}/manual-entries",
        headers=headers,
        json={
            "entries": [{"kind": "other", "code": "GRAB", "number": "A-AW243JQGX9UFAV", "issue_date": day, "total": "9.30"}],
            "mark_resolved": True,
        },
    )
    assert man.is_success, man.text
    assert man.json()["item"]["parse_status"] == "recognized"
    assert man.json()["item"]["recognized_count"] == 2
    with db_sessionmaker() as db:
        assert len(db.scalars(select(InvoiceOrderLink)).all()) == 2


def test_read_ofd_layout_fallback_without_einvoice_or_custom_tag():
    """纯版面 OFD（无 EInvoice XML、无 CustomTag，且动态值 TextObject 使用整页 Boundary + TextCode X/Y）可准确识别。"""
    from decimal import Decimal
    from app.invoice import structured

    content_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">
  <ofd:Content>
    <ofd:Layer ID="1">
      <ofd:TextObject ID="1" Boundary="62 7 64 6" Font="1" Size="6">
        <ofd:TextCode X="0" Y="5">电子发票（普通发票）</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="2" Boundary="140 12 20 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">发票号码：</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="3" Boundary="0 0 210 297" Font="1" Size="3.5">
        <ofd:TextCode X="160" Y="15">26370000000000009876</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="4" Boundary="140 18 20 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">开票日期：</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="5" Boundary="0 0 210 297" Font="1" Size="3.5">
        <ofd:TextCode X="160" Y="21">2026年06月18日</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="6" Boundary="15 32 14 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">名称：</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="7" Boundary="0 0 210 297" Font="1" Size="3.5">
        <ofd:TextCode X="30" Y="35">示例购买方有限公司</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="8" Boundary="115 32 14 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">名称：</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="9" Boundary="0 0 210 297" Font="1" Size="3.5">
        <ofd:TextCode X="130" Y="35">示例销售方有限公司</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="10" Boundary="15 92 26 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">价税合计（大写）</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="11" Boundary="130 92 16 4" Font="1" Size="3.5">
        <ofd:TextCode X="0" Y="3">（小写）</ofd:TextCode>
      </ofd:TextObject>
      <ofd:TextObject ID="12" Boundary="0 0 210 297" Font="1" Size="3.5">
        <ofd:TextCode X="148" Y="95">¥128.50</ofd:TextCode>
      </ofd:TextObject>
    </ofd:Layer>
  </ofd:Content>
</ofd:Page>""".encode("utf-8")
    ofd_bytes = _make_zip([
        ("OFD.xml", b"<ofd:OFD xmlns:ofd='http://www.ofdspec.org/2016'/>"),
        ("Doc_0/Pages/Page_0/Content.xml", content_xml),
    ])
    inv = structured.read_ofd(ofd_bytes, single=True)
    assert not isinstance(inv, str), inv
    assert inv.number == "26370000000000009876"
    assert inv.date == "2026-06-18"
    assert inv.total == Decimal("128.50")
    assert inv.kind == "数电票（普通发票）"
    assert inv.buyer_name == "示例购买方有限公司"
    assert inv.seller_name == "示例销售方有限公司"


def test_ocr_auto_rotates_sideways_scanned_invoice(monkeypatch):
    """扫描件旋转 90° 躺倒时，正向 OCR 未读出票号会自动按 90°/270°/180° 转正重试并识别。"""
    from decimal import Decimal
    from PIL import Image
    from app.invoice import recognize
    from app.invoice.layout import Seg

    # 原始横图宽 400 高 200（顺时针旋转后）；转 90° CCW 变为宽 200 高 400
    sideways = Image.new("RGB", (400, 200), "white")

    def fake_ocr(img):
        if img.size == (400, 200):
            # 躺倒时的竖条框（h > w）
            return [Seg("票", 10, 10, 25, 90, 0.9), Seg("据", 40, 10, 55, 90, 0.9)]
        if img.size == (200, 400):
            return [
                Seg("医疗门诊收费票据（电子）", 20, 20, 180, 40, 0.98),
                Seg("票据代码：37010126", 20, 60, 180, 78, 0.98),
                Seg("票据号码：1411602117", 20, 82, 180, 100, 0.98),
                Seg("开票日期：2026-09-16", 20, 104, 180, 122, 0.98),
                Seg("金额合计（大写）陆拾元整", 20, 180, 160, 198, 0.98),
                Seg("（小写）¥60.00", 20, 200, 140, 218, 0.98),
            ]
        return []

    monkeypatch.setattr(recognize, "_ocr_segs", fake_ocr)
    monkeypatch.setattr(recognize.qr, "decode", lambda _img, scale=1.0: [])
    res = recognize.FileResult()
    recognize._ocr_with_rotation("体检单.pdf", sideways, [], "scan", 1, "oa", res, single=True)
    assert len(res.invoices) == 1 and not res.failures
    inv = res.invoices[0]
    assert inv.code == "37010126"
    assert inv.number == "1411602117"
    assert inv.total == Decimal("60.00")
    assert inv.date == "2026-09-16"


def test_foreign_hotel_receipt_auto_recognition():
    """境外酒店住宿收据（如马来西亚 Hotel Receipt）可自动提取收据号、日期与外币金额。"""
    from decimal import Decimal
    from app.invoice import layout
    from app.invoice.layout import Seg
    from app.invoice_folder import identity

    segs = [
        Seg("Example Guest Hotel & Spa Sdn. Bhd.", 40, 20, 320, 40, 0.98),
        Seg("Receipt", 140, 60, 220, 80, 0.98),
        Seg("Room : 315", 20, 90, 120, 108, 0.98),
        Seg("No. : RPT 131330", 220, 90, 360, 108, 0.98),
        Seg("Folio No. : FN 147043", 20, 115, 160, 132, 0.98),
        Seg("Date : 23/10/2026 8:57:47 PM", 220, 115, 380, 132, 0.98),
        Seg("Amount : 645.00 RM", 180, 150, 340, 168, 0.98),
    ]
    inv = layout.read_invoice(layout.build_rows(segs), source="photo", low_conf=0.8)
    assert inv.code == "HOTEL"
    assert inv.number == "RPT131330"
    assert inv.date == "2026-10-23"
    assert inv.total == Decimal("645.00")
    norm = identity.normalize_invoice(inv)
    assert norm.kind == "other" and norm.canonical == "other:HOTEL:RPT131330"


def test_oa_webhook_sync_in_progress_and_cancel_releases_invoices(actor, db_sessionmaker, monkeypatch):
    """致远 CIP Webhook 收到在途流程发起后立即拉取入库（空支付状态记为待支付），撤销后释放发票占用。"""
    from app.db.models import InvoiceOAConnection, InvoiceOAOrder, InvoiceOATemplate, InvoiceOrderLink
    from app.invoice_oa import approval, sync
    from app.security import crypto

    monkeypatch.setenv("INVOICE_OA_ALLOWED_BASE_URLS", BASE_1)
    admin, csrf = actor("oa-webhook-admin", "sys.invoice_oa")
    headers = {"X-CSRF-Token": csrf}

    # 1. 管理员获取回调密钥，未携带或错误密钥直接 401
    wh = admin.get("/api/v1/admin/invoice-oa/webhook")
    assert wh.is_success, wh.text
    secret = wh.json()["token"]
    assert admin.post("/api/v1/invoice-oa/webhook/flow", json={"templateCode": "T_WH", "summaryId": "5001"}).status_code == 401

    # 2. 准备已启用连接、模板与同步总开关
    with db_sessionmaker.begin() as db:
        approval.switch(db, True, None)
        conn = InvoiceOAConnection(
            name="总部OA", base_url=BASE_1, rest_username="r", login_name="u",
            rest_password_enc=crypto.encrypt_text("pw"), enabled=True,
        )
        db.add(conn)
        db.flush()
        tpl = InvoiceOATemplate(connection_id=conn.id, template_code="T_WH", company="示例公司", flow_name="费用报销", enabled=True)
        db.add(tpl)
        db.flush()
        tid = tpl.id

    # 3. 推送在途发起事件成功入队
    resp = admin.post(
        "/api/v1/invoice-oa/webhook/flow",
        headers={"X-Webhook-Token": secret},
        json={"templateCode": "T_WH", "summaryId": "5001", "action": "start"},
    )
    assert resp.is_success and resp.json()["queued"] is True

    # 4. 模拟拉取在途单据（支付情况字段为空），应降级为 unconfirmed 并入库关联发票
    xml_bytes = _xml("26370000000000005001", "188.00")
    fake = _FakeOA(
        flows={
            "5001": {
                "detail": {
                    "formContent": {
                        "values": [
                            {"displayName": "申报编号", "value": "BX-INPROG-1"},
                            {"displayName": "申报日期", "value": "2026-12-15"},
                            {"displayName": "支付情况", "value": ""},
                            {"displayName": "电子发票附件", "value": "7001"},
                        ]
                    }
                },
                "attachments": [
                    {"subReference": "7001", "fileUrl": "8001", "filename": "f1.xml", "extension": "xml", "size": len(xml_bytes)}
                ],
            }
        },
        files={"8001": xml_bytes},
    )
    with db_sessionmaker() as db:
        res = sync.sync_single_flow(db, tid, "5001", action="start", client_factory=fake.factory)
        assert res["status"] == "done" and res["code"] == "ok"
        order = db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == "5001"))
        assert order is not None and order.payment_status == "unconfirmed"
        assert len(db.scalars(select(InvoiceOrderLink).where(InvoiceOrderLink.order_id == order.id)).all()) == 1

    # 5. 模拟撤销事件，保留撤销历史并释放发票关联
    fake.flows["5001"]["detail"].update(flowId="5001", flowState=5)
    payment_field = fake.flows["5001"]["detail"]["formContent"]["values"][2]
    payment_field["value"] = "虚构待判断"
    with db_sessionmaker() as db:
        assert sync.sync_single_flow(db, tid, "5001", action="cancel", client_factory=fake.factory)["code"] == "flow_review"
        assert len(db.scalars(select(InvoiceOrderLink)).all()) == 1
    payment_field["value"] = ""
    with db_sessionmaker() as db:
        res2 = sync.sync_single_flow(db, tid, "5001", action="cancel", client_factory=fake.factory)
        assert res2["status"] == "done" and res2["code"] == "cancelled"
        assert db.scalar(select(InvoiceOAOrder).where(InvoiceOAOrder.flow_id == "5001")).flow_state == 5
        assert len(db.scalars(select(InvoiceOrderLink)).all()) == 0


def test_oa_toll_summary_sheet_multipage_auto_ignored(monkeypatch):
    """票根网《收费公路通行费电子票据汇总单》及其跨页续页在 OA 识别路径下自动归为非发票辅助材料。"""
    import pdfplumber
    import pypdfium2
    from app.invoice import recognize

    assert recognize.is_certain_non_invoice(
        "收费公路通行费电子票据汇总单购买方纳税人识别号税额税率价税合计通行费财政票据",
        source="text",
        has_qr=False,
    ) is True

    class _FakePage:
        width = 595.0

        def __init__(self, words):
            self._words = words
            self.chars = [{"text": ch} for w in words for ch in w["text"]]

        def dedupe_chars(self):
            return self

        def extract_words(self, **kwargs):
            return self._words

    class _FakePdf:
        def __init__(self, pages):
            self.pages = pages

        def close(self):
            pass

    class _FakePdfiumDoc:
        def __init__(self, data):
            pass

        def close(self):
            pass

    p1 = _FakePage([
        {"text": "收费公路通行费电子票据汇总单", "x0": 150, "top": 20, "x1": 450, "bottom": 36},
        {"text": "购买方名称：示例单位", "x0": 40, "top": 60, "x1": 220, "bottom": 74},
        {"text": "税额合计", "x0": 40, "top": 90, "x1": 120, "bottom": 104},
        {"text": "价税合计（小写）120.00", "x0": 40, "top": 120, "x1": 240, "bottom": 134},
    ])
    p2 = _FakePage([
        {"text": "续页明细记录", "x0": 40, "top": 20, "x1": 200, "bottom": 34},
        {"text": "本汇总单仅供通行费电子发票与通行费财政电子票据归集对账使用", "x0": 40, "top": 60, "x1": 480, "bottom": 74},
    ])
    monkeypatch.setattr(pdfplumber, "open", lambda bio: _FakePdf([p1, p2]))
    monkeypatch.setattr(pypdfium2, "PdfDocument", _FakePdfiumDoc)
    monkeypatch.setattr(recognize, "_render", lambda doc, i, dpi: (None, 1.0))
    monkeypatch.setattr(recognize.qr, "decode", lambda img, scale=1.0: [])

    res = recognize.recognize("summary.pdf", "pdf", b"%PDF-1.4 fake", ocr_budget=0, source_id="oa")
    assert res.invoices == []
    assert res.failures == [(1, recognize.MSG_NON_INVOICE), (2, recognize.MSG_NON_INVOICE)]
