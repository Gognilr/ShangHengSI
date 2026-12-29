"""TB2-02 Office 转换、批量输出与混合文件合并集成测试。

覆盖：
1. capabilities v2 多引擎状态与独立停用（Office 故障不影响 PDF 及仅含 PDF+图片的混合合并）；
2. Office 预检：PPT/PPTX 独立结构校验、宏拒绝、加密拒绝、普通 ZIP 伪装拒绝；
3. word_pdf / excel_pdf / slides_pdf / doc_docx / xls_xlsx / office_batch 端到端与输出复检；
4. mixed_merge 顺序保持、调序前后顺序变化、统一 A4、连续页码、中途坏件 file_index 定位与中间件清零。
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from toolbox.api.app import JOB_TOKEN_HEADER, create_app
from toolbox.api.limits import ToolboxLimits
from toolbox.api.spool_client import ExecutionResult
from toolbox.api.tests.test_toolbox_api import _make_minimal_pdf, _make_png


class _FakeClock:
    def __init__(self) -> None:
        self._t = 1_700_000_000.0

    def mono(self) -> float:
        return self._t

    def wall(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += seconds


def _make_ooxml(kind: str, *, macro: bool = False, missing_main: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        ct = (
            '<Types ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/>'
            if macro
            else "<Types/>"
        )
        zf.writestr("[Content_Types].xml", ct)
        if not missing_main:
            if kind == "docx":
                zf.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
                )
            elif kind == "xlsx":
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>',
                )
            elif kind == "pptx":
                zf.writestr(
                    "ppt/presentation.xml",
                    '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
                )
    return buf.getvalue()


class _RecordingEngineExecutor:
    """可编程引擎替身：在真实 spool ready 目录落盘有效产物，记录每次调用顺序与参数。"""

    def __init__(self, spool_dir: Path, engine_name: str, subroot: str | None = None) -> None:
        self.spool_dir = spool_dir
        self.engine_name = engine_name
        self.zone_dir = spool_dir / subroot if subroot else spool_dir
        self.installed = True
        self.healthy = True
        self.calls: list[dict[str, Any]] = []
        self.results: dict[str, ExecutionResult] = {}
        self.fail_next_office_call_index: int | None = None
        self._office_call_counter = 0
        self.custom_office_batch_zip: bytes | None = None
        self.custom_doc_docx_bytes: bytes | None = None
        self.hold_office_jobs: bool = False
        self.cancelled_ids: list[str] = []

    def is_installed(self) -> bool:
        return self.installed

    def is_healthy(self) -> bool:
        return self.installed and self.healthy

    def is_job_running(self, job_id: str) -> bool:
        work_dir = self.zone_dir / "work" / job_id
        if not work_dir.exists():
            return False
        if (self.zone_dir / "ready" / f"{job_id}.cancelled").is_file():
            return False
        if (self.zone_dir / "ready" / job_id / "result.json").is_file():
            return False
        return True

    def submit(
        self,
        job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
    ) -> None:
        self.calls.append(
            {
                "job_id": job_id,
                "operation": operation,
                "params": dict(params),
                "exts": [ext for ext, _ in files],
                "sizes": [len(b) for _, b in files],
                "first_bytes": [b[:32] for _, b in files],
            }
        )
        if self.engine_name == "office" and self.hold_office_jobs:
            (self.zone_dir / "work" / job_id).mkdir(parents=True, exist_ok=True)
            return

        ready_dir = self.zone_dir / "ready" / job_id
        ready_dir.mkdir(parents=True, exist_ok=True)

        if self.engine_name == "office":
            idx_call = self._office_call_counter
            self._office_call_counter += 1
            if self.fail_next_office_call_index is not None and idx_call == self.fail_next_office_call_index:
                self.results[job_id] = ExecutionResult(
                    ok=False,
                    error_code="office_convert_failed",
                    error_message="文档转换失败",
                    file_index=0,
                )
                return

            if operation == "doc_docx":
                data = self.custom_doc_docx_bytes if self.custom_doc_docx_bytes is not None else _make_ooxml("docx")
                out = ready_dir / "result.docx"
                out.write_bytes(data)
                self.results[job_id] = ExecutionResult(
                    ok=True,
                    output_path=out,
                    output_mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    output_extension=".docx",
                    output_bytes=len(data),
                    item_count=1,
                )
                return
            if operation == "xls_xlsx":
                data = _make_ooxml("xlsx")
                out = ready_dir / "result.xlsx"
                out.write_bytes(data)
                self.results[job_id] = ExecutionResult(
                    ok=True,
                    output_path=out,
                    output_mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    output_extension=".xlsx",
                    output_bytes=len(data),
                    item_count=1,
                )
                return
            if operation == "office_batch":
                if self.custom_office_batch_zip is not None:
                    data = self.custom_office_batch_zip
                else:
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        for i in range(len(files)):
                            zf.writestr(f"{i + 1:03d}.pdf", _make_minimal_pdf(1, with_text=True))
                    data = buf.getvalue()
                out = ready_dir / "result.zip"
                out.write_bytes(data)
                self.results[job_id] = ExecutionResult(
                    ok=True,
                    output_path=out,
                    output_mime="application/zip",
                    output_extension=".zip",
                    output_bytes=len(data),
                    item_count=len(files),
                )
                return

            # word_pdf / excel_pdf / slides_pdf：按文档类型返回不同页数，便于验证混合合并页数与顺序
            pages = 2 if operation == "word_pdf" else 1
            marker = f"%MARKER:{operation}:{len(files[0][1])}\n".encode("ascii")
            data = _make_minimal_pdf(pages, with_text=True) + marker
            out = ready_dir / "result.pdf"
            out.write_bytes(data)
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=out,
                output_mime="application/pdf",
                output_extension=".pdf",
                output_bytes=len(data),
                page_count=pages,
                warnings=({"code": "office_layout_check", "pages": [], "message": "请核对字体与分页"},),
            )
            return

        # PDF 引擎替身：支持 img_to_pdf / merge / page_numbers
        if operation == "img_to_pdf":
            data = _make_minimal_pdf(1, with_text=False) + b"%MARKER:img\n"
            out = ready_dir / "result.pdf"
            out.write_bytes(data)
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=out,
                output_mime="application/pdf",
                output_extension=".pdf",
                output_bytes=len(data),
                page_count=1,
            )
            return
        if operation == "merge":
            # 合并页数为各输入 PDF 页数之和，同时把每个输入的最后标记拼接记录便于断言顺序
            total_pages = 0
            markers = []
            for _, raw in files:
                total_pages += raw.count(b"/Type /Page\n") or raw.count(b"/Type /Page ")
                for line in raw.splitlines():
                    if line.startswith(b"%MARKER:"):
                        markers.append(line.decode("ascii"))
            self.calls[-1]["merged_markers"] = markers
            data = _make_minimal_pdf(max(1, total_pages), with_text=True)
            out = ready_dir / "result.pdf"
            out.write_bytes(data)
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=out,
                output_mime="application/pdf",
                output_extension=".pdf",
                output_bytes=len(data),
                page_count=max(1, total_pages),
            )
            return
        if operation == "page_numbers":
            data = files[0][1]
            out = ready_dir / "result.pdf"
            out.write_bytes(data)
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=out,
                output_mime="application/pdf",
                output_extension=".pdf",
                output_bytes=len(data),
            )
            return

        raise AssertionError(f"Unexpected op: {operation}")

    def poll(self, job_id: str) -> ExecutionResult | None:
        return self.results.get(job_id)

    def cancel(self, job_id: str) -> None:
        self.cancelled_ids.append(job_id)
        cancel_marker = self.zone_dir / "in" / f"{job_id}.cancel"
        cancel_marker.parent.mkdir(parents=True, exist_ok=True)
        cancel_marker.write_text("cancel", encoding="utf-8")
        self.results.pop(job_id, None)


@pytest.fixture
def office_env(tmp_path: Path):
    spool_dir = tmp_path / "spool"
    clock = _FakeClock()
    pdf_ex = _RecordingEngineExecutor(spool_dir, "pdf", subroot=None)
    office_ex = _RecordingEngineExecutor(spool_dir, "office", subroot="office")
    ocr_ex = _RecordingEngineExecutor(spool_dir, "ocr", subroot="ocr")
    ocr_ex.installed = False

    app = create_app(
        spool_dir=spool_dir,
        limits=ToolboxLimits(),
        executors={"pdf": pdf_ex, "office": office_ex, "ocr": ocr_ex},
        mono_clock=clock.mono,
        wall_clock=clock.wall,
        cookie_secure=False,
        enable_background_ticker=False,
    )
    with TestClient(app) as client:
        yield {
            "app": app,
            "client": client,
            "spool_dir": spool_dir,
            "clock": clock,
            "pdf_ex": pdf_ex,
            "office_ex": office_ex,
        }


def test_capabilities_v2_exposes_office_and_degrades_independently(office_env):
    client: TestClient = office_env["client"]
    office_ex: _RecordingEngineExecutor = office_env["office_ex"]

    # v1 仍只返回原 12 项
    r1 = client.get("/api/toolbox/v1/capabilities").json()
    assert len(r1["operations"]) == 12

    # v2 返回 22 PDF + 6 Office + 1 混合合并 = 29 项
    r2 = client.get("/api/toolbox/v1/capabilities?api_version=2").json()
    codes = {op["code"] for op in r2["operations"]}
    assert {"word_pdf", "excel_pdf", "slides_pdf", "doc_docx", "xls_xlsx", "office_batch", "mixed_merge"} <= codes
    assert len(codes) == 29
    assert r2["engines"]["office"]["available"] is True

    # Office 引擎故障：仅影响 Office 与含 Office 的混合合并；仅含 PDF+图片的混合合并仍可用
    office_ex.healthy = False
    r_word = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "word_pdf", "file_count": 1, "total_bytes_estimate": 1024},
    )
    assert r_word.status_code == 503
    assert r_word.json()["error"]["code"] == "office_service_unavailable"

    r_mix_office = client.post(
        "/api/toolbox/v1/jobs",
        json={
            "operation": "mixed_merge",
            "file_count": 2,
            "total_bytes_estimate": 2048,
            "input_kinds": ["docx", "pdf"],
        },
    )
    assert r_mix_office.status_code == 503

    r_mix_pdf_img = client.post(
        "/api/toolbox/v1/jobs",
        json={
            "operation": "mixed_merge",
            "file_count": 2,
            "total_bytes_estimate": 2048,
            "input_kinds": ["pdf", "png"],
        },
    )
    assert r_mix_pdf_img.status_code == 201
    assert client.delete(
        f"/api/toolbox/v1/jobs/{r_mix_pdf_img.json()['job_id']}",
        headers={JOB_TOKEN_HEADER: r_mix_pdf_img.json()["job_token"]},
    ).status_code == 200


def test_office_preflight_rejects_macro_plain_zip_and_wrong_pptx(office_env):
    client: TestClient = office_env["client"]
    clock: _FakeClock = office_env["clock"]

    # 1. 含宏 DOCX 被拒（422 macro_not_allowed）
    macro_docx = _make_ooxml("docx", macro=True)
    r = client.post("/api/toolbox/v1/jobs", json={"operation": "word_pdf", "file_count": 1, "total_bytes_estimate": len(macro_docx)})
    jid, tok = r.json()["job_id"], r.json()["job_token"]
    up = client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        files=[("files", ("a.docx", macro_docx, "application/octet-stream"))],
    )
    assert up.status_code == 422
    assert up.json()["error"]["code"] == "macro_not_allowed"
    assert up.json()["error"]["file_index"] == 0

    # 2. 用 XLSX 伪装成 PPTX 必须被 PPTX 独立结构校验拦截
    fake_pptx = _make_ooxml("xlsx")
    r2 = client.post("/api/toolbox/v1/jobs", json={"operation": "slides_pdf", "file_count": 1, "total_bytes_estimate": len(fake_pptx)})
    jid2, tok2 = r2.json()["job_id"], r2.json()["job_token"]
    up2 = client.post(
        f"/api/toolbox/v1/jobs/{jid2}/input",
        headers={JOB_TOKEN_HEADER: tok2},
        files=[("files", ("slides.pptx", fake_pptx, "application/octet-stream"))],
    )
    assert up2.status_code == 400
    assert up2.json()["error"]["code"] == "unsupported_file"

    # 3. 批量转 PDF 中第 2 件为普通 ZIP 冒充 DOCX，必须精准报 file_index=1
    clock.advance(61)
    plain_zip = _make_ooxml("docx", missing_main=True)
    good_docx = _make_ooxml("docx")
    r3 = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "office_batch", "file_count": 2, "total_bytes_estimate": len(good_docx) + len(plain_zip)},
    )
    jid3, tok3 = r3.json()["job_id"], r3.json()["job_token"]
    up3 = client.post(
        f"/api/toolbox/v1/jobs/{jid3}/input",
        headers={JOB_TOKEN_HEADER: tok3},
        files=[
            ("files", ("01.docx", good_docx, "application/octet-stream")),
            ("files", ("02.docx", plain_zip, "application/octet-stream")),
        ],
    )
    assert up3.status_code == 400
    assert up3.json()["error"]["file_index"] == 1


def test_office_all_six_operations_and_output_mime_distinction(office_env):
    client: TestClient = office_env["client"]
    clock: _FakeClock = office_env["clock"]
    fixtures = Path(__file__).resolve().parents[3] / "backend" / "tests" / "fixtures" / "legacy"
    doc_bytes = (fixtures / "contract_basic.doc").read_bytes()
    xls_bytes = (fixtures / "quotation.xls").read_bytes()
    docx_bytes = _make_ooxml("docx")
    xlsx_bytes = _make_ooxml("xlsx")
    pptx_bytes = _make_ooxml("pptx")

    cases = [
        ("word_pdf", [("files", ("a.docx", docx_bytes, "application/octet-stream"))], {"page_numbers": "1-2"}, "application/pdf", ".pdf"),
        ("excel_pdf", [("files", ("b.xlsx", xlsx_bytes, "application/octet-stream"))], {"fit_to_page_width": True}, "application/pdf", ".pdf"),
        ("slides_pdf", [("files", ("c.pptx", pptx_bytes, "application/octet-stream"))], {"page_numbers": "all"}, "application/pdf", ".pdf"),
        ("doc_docx", [("files", ("d.doc", doc_bytes, "application/octet-stream"))], {}, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
        ("xls_xlsx", [("files", ("e.xls", xls_bytes, "application/octet-stream"))], {}, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
        (
            "office_batch",
            [
                ("files", ("1.docx", docx_bytes, "application/octet-stream")),
                ("files", ("2.xlsx", xlsx_bytes, "application/octet-stream")),
            ],
            {},
            "application/zip",
            ".zip",
        ),
    ]

    for idx, (op, files, params, expect_mime, expect_ext) in enumerate(cases):
        if idx % 4 == 0:
            clock.advance(61)
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": op, "file_count": len(files), "total_bytes_estimate": sum(len(f[1][1]) for f in files)},
        )
        assert r.status_code == 201, f"{op}: {r.text}"
        jid, tok = r.json()["job_id"], r.json()["job_token"]
        up = client.post(
            f"/api/toolbox/v1/jobs/{jid}/input",
            headers={JOB_TOKEN_HEADER: tok},
            data={"params": json.dumps(params)},
            files=files,
        )
        assert up.status_code == 200, f"{op}: {up.text}"
        st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok}).json()
        assert st["status"] == "ready", f"{op}: {st}"
        assert st["result"]["output_mime"] == expect_mime
        assert st["result"]["output_extension"] == expect_ext
        dl = client.get(f"/api/toolbox/v1/jobs/{jid}/result", headers={JOB_TOKEN_HEADER: tok})
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith(expect_mime)


def test_mixed_merge_order_swap_a4_page_numbers_and_mid_failure_cleanup(office_env):
    client: TestClient = office_env["client"]
    clock: _FakeClock = office_env["clock"]
    spool_dir: Path = office_env["spool_dir"]
    pdf_ex: _RecordingEngineExecutor = office_env["pdf_ex"]
    office_ex: _RecordingEngineExecutor = office_env["office_ex"]

    docx_bytes = _make_ooxml("docx")  # 模拟 2 页
    xlsx_bytes = _make_ooxml("xlsx")  # 模拟 1 页
    pdf_2p = _make_minimal_pdf(2, with_text=True) + b"%MARKER:raw_pdf\n"
    png_1p = _make_png()

    # 1. D3 场景：调换前两件（报价表 XLSX 在前，投标函 DOCX 在后）+ 2 页 PDF + 1 页图片 = 6 页，统一 A4 + 连续页码
    r = client.post(
        "/api/toolbox/v1/jobs",
        json={
            "operation": "mixed_merge",
            "file_count": 4,
            "total_bytes_estimate": len(xlsx_bytes) + len(docx_bytes) + len(pdf_2p) + len(png_1p),
            "input_kinds": ["xlsx", "docx", "pdf", "png"],
        },
    )
    assert r.status_code == 201
    jid, tok = r.json()["job_id"], r.json()["job_token"]
    up = client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        data={"params": json.dumps({"page_size": "a4", "add_page_numbers": True})},
        files=[
            ("files", ("quote.xlsx", xlsx_bytes, "application/octet-stream")),
            ("files", ("bid.docx", docx_bytes, "application/octet-stream")),
            ("files", ("spec.pdf", pdf_2p, "application/pdf")),
            ("files", ("cert.png", png_1p, "image/png")),
        ],
    )
    assert up.status_code == 200

    # 轮询推进多步管线直到就绪
    st = {}
    for _ in range(10):
        st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok}).json()
        if st["status"] == "ready":
            break
    assert st["status"] == "ready", st
    assert st["result"]["page_count"] == 6
    assert st["result"]["output_mime"] == "application/pdf"

    # 验证 merge 调用时顺序严格为：excel_pdf -> word_pdf -> raw_pdf -> img
    merge_call = next(c for c in pdf_ex.calls if c["operation"] == "merge")
    assert merge_call["params"]["page_size"] == "a4"
    assert [m.split(":")[1] for m in merge_call["merged_markers"]] == [
        "excel_pdf",
        "word_pdf",
        "raw_pdf",
        "img",
    ]
    # 且确实执行了连续页码步骤
    assert any(c["operation"] == "page_numbers" for c in pdf_ex.calls)

    # 下载后所有中间与最终目录清零
    dl = client.get(f"/api/toolbox/v1/jobs/{jid}/result", headers={JOB_TOKEN_HEADER: tok})
    assert dl.status_code == 200
    assert list((spool_dir / "ready").iterdir()) == []
    assert list((spool_dir / "office" / "ready").iterdir()) == []

    # 2. 中途坏件失败：第 2 件（index=1）Office 转换失败，必须精准定位 file_index=1 且清零所有中间件
    clock.advance(61)
    office_ex._office_call_counter = 0
    office_ex.fail_next_office_call_index = 1
    r2 = client.post(
        "/api/toolbox/v1/jobs",
        json={
            "operation": "mixed_merge",
            "file_count": 3,
            "total_bytes_estimate": len(docx_bytes) + len(xlsx_bytes) + len(pdf_2p),
            "input_kinds": ["docx", "xlsx", "pdf"],
        },
    )
    jid2, tok2 = r2.json()["job_id"], r2.json()["job_token"]
    up2 = client.post(
        f"/api/toolbox/v1/jobs/{jid2}/input",
        headers={JOB_TOKEN_HEADER: tok2},
        data={"params": json.dumps({"page_size": "a4", "add_page_numbers": False})},
        files=[
            ("files", ("bid.docx", docx_bytes, "application/octet-stream")),
            ("files", ("bad.xlsx", xlsx_bytes, "application/octet-stream")),
            ("files", ("spec.pdf", pdf_2p, "application/pdf")),
        ],
    )
    assert up2.status_code == 200
    for _ in range(6):
        st2 = client.get(f"/api/toolbox/v1/jobs/{jid2}", headers={JOB_TOKEN_HEADER: tok2}).json()
        if st2["status"] == "failed":
            break
    assert st2["status"] == "failed"
    assert st2["error"]["file_index"] == 1
    assert list((spool_dir / "ready").iterdir()) == []
    assert list((spool_dir / "office" / "ready").iterdir()) == []


def test_02a_shared_office_check_core_between_main_site_and_toolbox():
    """02-A：主站 filecheck 与匿名工具箱 office_check 必须共享同一校验核心且保持各自边界。"""
    import sys

    backend_dir = str(Path(__file__).resolve().parents[3] / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    from app.tasks import filecheck as main_fc
    from app.security.errors import AppError
    from toolbox.api import office_check as tb_oc

    assert hasattr(tb_oc, "check_ooxml_core")
    assert hasattr(tb_oc, "check_ole_core")
    assert tb_oc.check_ooxml_core.__code__.co_code == main_fc.check_ooxml_core.__code__.co_code
    assert tb_oc.check_ole_core.__code__.co_code == main_fc.check_ole_core.__code__.co_code

    good_docx = _make_ooxml("docx")
    good_pptx = _make_ooxml("pptx")
    macro_docx = _make_ooxml("docx", macro=True)

    # 合法 DOCX：两边均放行
    main_fc.check_ooxml(io.BytesIO(good_docx), "docx", "a.docx")
    assert tb_oc.inspect_office_bytes(good_docx, ".docx").ext == "docx"

    # 合法 PPTX：主站拒绝，匿名端放行
    with pytest.raises(AppError) as main_err:
        main_fc.check_ooxml(io.BytesIO(good_pptx), "pptx", "s.pptx")
    assert main_err.value.code == "FILE_CONTENT_MISMATCH"
    assert tb_oc.inspect_office_bytes(good_pptx, ".pptx").ext == "pptx"

    # 含宏 DOCX：两边均拒绝
    with pytest.raises(AppError) as main_macro:
        main_fc.check_ooxml(io.BytesIO(macro_docx), "docx", "m.docx")
    assert main_macro.value.code == "MACRO_NOT_ALLOWED"
    with pytest.raises(tb_oc.OfficeCheckError) as tb_macro:
        tb_oc.inspect_office_bytes(macro_docx, ".docx")
    assert tb_macro.value.code == "macro_not_allowed"


def test_02b_office_batch_reopens_every_pdf_checks_order_count_pages_and_cleans(tmp_path: Path):
    """02-B：批量 PDF 输出必须逐件重开、核页数、核件数与 001..NNN 顺序，坏件报序号并清理后可重做。"""
    spool_dir = tmp_path / "spool"
    clock = _FakeClock()
    pdf_ex = _RecordingEngineExecutor(spool_dir, "pdf", subroot=None)
    office_ex = _RecordingEngineExecutor(spool_dir, "office", subroot="office")
    ocr_ex = _RecordingEngineExecutor(spool_dir, "ocr", subroot="ocr")
    ocr_ex.installed = False

    app = create_app(
        spool_dir=spool_dir,
        limits=ToolboxLimits(max_batch_pages=3),
        executors={"pdf": pdf_ex, "office": office_ex, "ocr": ocr_ex},
        mono_clock=clock.mono,
        wall_clock=clock.wall,
        cookie_secure=False,
        enable_background_ticker=False,
    )
    docx_bytes = _make_ooxml("docx")
    xlsx_bytes = _make_ooxml("xlsx")

    with TestClient(app) as client:
        # 1. 第 2 件只有 %PDF- 头但内容损坏：不能仅查文件头就放行，必须报 corrupted_output + file_index=1 并清理
        bad_zip_buf = io.BytesIO()
        with zipfile.ZipFile(bad_zip_buf, "w") as zf:
            zf.writestr("001.pdf", _make_minimal_pdf(1, with_text=True))
            zf.writestr("002.pdf", b"%PDF-1.4\nCORRUPTED_NOT_A_VALID_PDF_BODY\n")
        office_ex.custom_office_batch_zip = bad_zip_buf.getvalue()

        r1 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "office_batch", "file_count": 2, "total_bytes_estimate": len(docx_bytes) + len(xlsx_bytes)},
        )
        assert r1.status_code == 201
        j1, t1 = r1.json()["job_id"], r1.json()["job_token"]
        up1 = client.post(
            f"/api/toolbox/v1/jobs/{j1}/input",
            headers={JOB_TOKEN_HEADER: t1},
            files=[
                ("files", ("a.docx", docx_bytes, "application/octet-stream")),
                ("files", ("b.xlsx", xlsx_bytes, "application/octet-stream")),
            ],
        )
        assert up1.status_code == 200
        st1 = client.get(f"/api/toolbox/v1/jobs/{j1}", headers={JOB_TOKEN_HEADER: t1}).json()
        assert st1["status"] == "failed", st1
        assert st1["error"]["code"] == "corrupted_output"
        assert st1["error"]["file_index"] == 1
        assert list((spool_dir / "office" / "ready").iterdir()) == []

        # 2. 编号乱序/缺件必须被拒
        wrong_order_buf = io.BytesIO()
        with zipfile.ZipFile(wrong_order_buf, "w") as zf:
            zf.writestr("002.pdf", _make_minimal_pdf(1, with_text=True))
            zf.writestr("001.pdf", _make_minimal_pdf(1, with_text=True))
        office_ex.custom_office_batch_zip = wrong_order_buf.getvalue()

        r2 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "office_batch", "file_count": 2, "total_bytes_estimate": len(docx_bytes) + len(xlsx_bytes)},
        )
        assert r2.status_code == 201
        j2, t2 = r2.json()["job_id"], r2.json()["job_token"]
        assert client.post(
            f"/api/toolbox/v1/jobs/{j2}/input",
            headers={JOB_TOKEN_HEADER: t2},
            files=[
                ("files", ("a.docx", docx_bytes, "application/octet-stream")),
                ("files", ("b.xlsx", xlsx_bytes, "application/octet-stream")),
            ],
        ).status_code == 200
        st2 = client.get(f"/api/toolbox/v1/jobs/{j2}", headers={JOB_TOKEN_HEADER: t2}).json()
        assert st2["status"] == "failed", st2
        assert st2["error"]["code"] == "corrupted_output"

        # 3. 累计页数超限（max_batch_pages=3，2 件各 2 页合计 4 页）必须被拒并清理
        too_many_pages_buf = io.BytesIO()
        with zipfile.ZipFile(too_many_pages_buf, "w") as zf:
            zf.writestr("001.pdf", _make_minimal_pdf(2, with_text=True))
            zf.writestr("002.pdf", _make_minimal_pdf(2, with_text=True))
        office_ex.custom_office_batch_zip = too_many_pages_buf.getvalue()

        r3 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "office_batch", "file_count": 2, "total_bytes_estimate": len(docx_bytes) + len(xlsx_bytes)},
        )
        j3, t3 = r3.json()["job_id"], r3.json()["job_token"]
        assert client.post(
            f"/api/toolbox/v1/jobs/{j3}/input",
            headers={JOB_TOKEN_HEADER: t3},
            files=[
                ("files", ("a.docx", docx_bytes, "application/octet-stream")),
                ("files", ("b.xlsx", xlsx_bytes, "application/octet-stream")),
            ],
        ).status_code == 200
        st3 = client.get(f"/api/toolbox/v1/jobs/{j3}", headers={JOB_TOKEN_HEADER: t3}).json()
        assert st3["status"] == "failed", st3
        assert st3["error"]["code"] == "page_limit_exceeded"
        assert st3["error"]["file_index"] == 1

        # 4. 清理后可立即重做并成功，且返回真实累计页数
        good_zip_buf = io.BytesIO()
        with zipfile.ZipFile(good_zip_buf, "w") as zf:
            zf.writestr("001.pdf", _make_minimal_pdf(1, with_text=True))
            zf.writestr("002.pdf", _make_minimal_pdf(2, with_text=True))
        office_ex.custom_office_batch_zip = good_zip_buf.getvalue()

        r4 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "office_batch", "file_count": 2, "total_bytes_estimate": len(docx_bytes) + len(xlsx_bytes)},
        )
        j4, t4 = r4.json()["job_id"], r4.json()["job_token"]
        assert client.post(
            f"/api/toolbox/v1/jobs/{j4}/input",
            headers={JOB_TOKEN_HEADER: t4},
            files=[
                ("files", ("a.docx", docx_bytes, "application/octet-stream")),
                ("files", ("b.xlsx", xlsx_bytes, "application/octet-stream")),
            ],
        ).status_code == 200
        st4 = client.get(f"/api/toolbox/v1/jobs/{j4}", headers={JOB_TOKEN_HEADER: t4}).json()
        assert st4["status"] == "ready", st4
        assert st4["result"]["item_count"] == 2
        assert st4["result"]["page_count"] == 3


def test_02c_mixed_cancel_waits_for_office_ack_and_blocks_merge(office_env):
    """02-C：混合合并在 Office 转换中取消，须返回 202 等待停止确认，绝不继续合并或编号。"""
    client: TestClient = office_env["client"]
    spool_dir: Path = office_env["spool_dir"]
    pdf_ex: _RecordingEngineExecutor = office_env["pdf_ex"]
    office_ex: _RecordingEngineExecutor = office_env["office_ex"]

    office_ex.hold_office_jobs = True
    docx_bytes = _make_ooxml("docx")
    pdf_1p = _make_minimal_pdf(1, with_text=True)

    r = client.post(
        "/api/toolbox/v1/jobs",
        json={
            "operation": "mixed_merge",
            "file_count": 2,
            "total_bytes_estimate": len(docx_bytes) + len(pdf_1p),
            "input_kinds": ["docx", "pdf"],
        },
    )
    assert r.status_code == 201
    jid, tok = r.json()["job_id"], r.json()["job_token"]
    up = client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        data={"params": json.dumps({"page_size": "a4", "add_page_numbers": True})},
        files=[
            ("files", ("a.docx", docx_bytes, "application/octet-stream")),
            ("files", ("b.pdf", pdf_1p, "application/pdf")),
        ],
    )
    assert up.status_code == 200
    assert len(office_ex.calls) == 1
    sub_id = office_ex.calls[0]["job_id"]

    # 转换中发起取消：必须返回 202（cancelling）且保留 .cancel 标记
    del_resp = client.delete(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok})
    assert del_resp.status_code == 202
    assert del_resp.json()["status"] == "cancelling"
    assert del_resp.json()["cleanup_confirmed"] is False
    assert (spool_dir / "office" / "in" / f"{sub_id}.cancel").is_file()

    # 模拟 Office 执行端杀进程、清 work 并原子写 ready/{sub_id}.cancelled（不写 result.json）
    import shutil

    shutil.rmtree(spool_dir / "office" / "work" / sub_id, ignore_errors=True)
    (spool_dir / "office" / "ready").mkdir(parents=True, exist_ok=True)
    (spool_dir / "office" / "ready" / f"{sub_id}.cancelled").write_text("cancelled", encoding="utf-8")

    # 轮询确认完成清理，且未触发任何 PDF merge 或 page_numbers 调用
    st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok}).json()
    assert st["status"] == "cancelled"
    assert st["cleanup_confirmed"] is True
    assert pdf_ex.calls == []
    assert not (spool_dir / "office" / "in" / f"{sub_id}.cancel").exists()
    assert not (spool_dir / "office" / "ready" / f"{sub_id}.cancelled").exists()
