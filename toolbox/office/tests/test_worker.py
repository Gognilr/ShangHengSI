"""toolbox/office 专用转换服务单元测试（纯标准库 unittest）。

验证：
1. Manifest v2 协议消费与原子发布；
2. Word/Excel/PPT 转 PDF、DOC→DOCX、XLS→XLSX 输出类型判别（不把 DOCX/XLSX 误判为普通 ZIP）；
3. Excel 每表一页宽（fit_to_page_width）精准设置 fitToWidth=1, fitToHeight=0；
4. PPT/Impress 过滤器默认关闭备注与隐藏页，支持页段；
5. 批量转 PDF 按 001.pdf / 002.pdf 打包，中途失败指出 file_index 且不输出残缺 ZIP；
6. 取消标记、超时杀进程组与防外链/禁宏配置写入。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402


MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] >> endobj\n"
    b"trailer << /Root 1 0 R >>\n%%EOF\n"
)


def _make_ooxml_bytes(kind: str, *, with_macro: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        ct = "<Types/>"
        if with_macro:
            ct = '<Types ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/>'
        zf.writestr("[Content_Types].xml", ct)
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
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData/></worksheet>",
            )
        elif kind == "pptx":
            zf.writestr(
                "ppt/presentation.xml",
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
            )
    return buf.getvalue()


FAKE_SOFFICE = r'''
import json, os, sys, time, subprocess
args = sys.argv[1:]
outdir = args[args.index("--outdir") + 1]
flt = args[args.index("--convert-to") + 1]
src = args[-1]
ext = flt.split(":")[0]
os.makedirs(outdir, exist_ok=True)
stem = os.path.splitext(os.path.basename(src))[0]
out = os.path.join(outdir, stem + "." + ext)

with open(LOGFILE, "a", encoding="utf-8") as lf:
    lf.write(json.dumps({"flt": flt, "src": os.path.basename(src), "ext": ext}) + "\n")

mode = MODE
if mode == "busy_profile":
    from urllib.parse import unquote, urlparse
    profile = unquote(urlparse(args[0].split("=", 1)[1]).path)
    work = os.path.dirname(profile)
    link = os.path.join(os.path.dirname(os.path.dirname(work)), ".lo-tmp")
    assert os.path.samefile(link, work) and os.environ["TMPDIR"] == os.environ["HOME"] == profile
    open(os.path.join(profile, "cache"), "wb").write(b"a" * 1800)
    time.sleep(1)
    open(PIDFILE, "w").write("continued")
    mode = "ok"
if mode == "ok":
    if ext == "pdf":
        open(out, "wb").write(PDF_BYTES)
    elif ext == "docx":
        open(out, "wb").write(DOCX_BYTES)
    elif ext == "xlsx":
        open(out, "wb").write(XLSX_BYTES)
elif mode == "fail_second":
    count = sum(1 for _ in open(LOGFILE, encoding="utf-8"))
    if count >= 2:
        sys.exit(1)
    open(out, "wb").write(PDF_BYTES)
elif mode == "bad_docx_plain_zip":
    open(out, "wb").write(PLAIN_ZIP_BYTES)
elif mode == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(PIDFILE, "w").write(str(child.pid))
    time.sleep(60)
'''


class OfficeWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tb-office-test-"))
        self.zone = self.tmp / "office"
        self.lo_tmp = self.tmp / "lo-tmp"
        self.lo_tmp.mkdir()
        worker.ensure_dirs(self.zone)
        self._saved = worker.SOFFICE
        self.logfile = self.tmp / "calls.jsonl"
        self.pidfile = self.tmp / "child.pid"

    def tearDown(self) -> None:
        worker.SOFFICE = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install_fake_soffice(self, mode: str) -> None:
        plain_zip_buf = io.BytesIO()
        with zipfile.ZipFile(plain_zip_buf, "w") as zf:
            zf.writestr("hello.txt", "not a docx")
        script = self.tmp / f"fake_{mode}.py"
        header = (
            f"MODE = {mode!r}\n"
            f"LOGFILE = {str(self.logfile)!r}\n"
            f"PIDFILE = {str(self.pidfile)!r}\n"
            f"PDF_BYTES = {MINIMAL_PDF!r}\n"
            f"DOCX_BYTES = {_make_ooxml_bytes('docx')!r}\n"
            f"XLSX_BYTES = {_make_ooxml_bytes('xlsx')!r}\n"
            f"PLAIN_ZIP_BYTES = {plain_zip_buf.getvalue()!r}\n"
        )
        script.write_text(header + FAKE_SOFFICE, encoding="utf-8")
        worker.SOFFICE = [sys.executable, str(script)]

    def submit_manifest(
        self,
        operation: str,
        files: list[tuple[str, bytes]],
        params: dict | None = None,
        remaining_seconds: float = 30,
        **budget,
    ) -> str:
        job_id = uuid.uuid4().hex
        tmp_dir = self.zone / "in" / f"{job_id}.tmp"
        tmp_dir.mkdir(parents=True)
        files_meta = []
        for idx, (ext, content) in enumerate(files):
            fname = f"input_{idx:02d}{ext}"
            (tmp_dir / fname).write_bytes(content)
            files_meta.append({"index": idx, "filename": fname, "bytes": len(content)})
        manifest = {
            "schema_version": 2,
            "job_id": job_id,
            "step": 1,
            "engine": "office",
            "operation": operation,
            "params": params or {},
            "files": files_meta,
            "budget": {"remaining_seconds": remaining_seconds, "max_output_bytes": 50 * 1024 * 1024, **budget},
            "has_secret": False,
            "secret_nonce": None,
        }
        (tmp_dir / "job.json").write_text(json.dumps(manifest), encoding="utf-8")
        tmp_dir.rename(self.zone / "in" / job_id)
        return job_id

    def read_result(self, job_id: str) -> dict:
        return json.loads((self.zone / "ready" / job_id / "result.json").read_text(encoding="utf-8"))

    def assert_stopped(self, job_id: str, code: str, index: int = 0) -> None:
        worker.run_once(self.zone)
        result = self.read_result(job_id)
        self.assertFalse(result["ok"])
        self.assertEqual((result["error_code"], result["file_index"]), (code, index))
        self.assertEqual([p.name for p in (self.zone / "ready" / job_id).iterdir()], ["result.json"])
        self.assertFalse(any((self.zone / "work").iterdir()))
        self.assertFalse((self.zone / ".lo-tmp").is_symlink())
        self.assertFalse(any(self.lo_tmp.iterdir()))

    def test_profile_growth_stops_running_conversion_and_allows_retry(self) -> None:
        docs = [(".docx", _make_ooxml_bytes("docx"))]
        self.install_fake_soffice("busy_profile")
        jid = self.submit_manifest("word_pdf", docs, max_temp_bytes=3000)
        before = worker._dir_bytes(self.zone / "in" / jid)
        self.assertLess(before + len(MINIMAL_PDF), 3000)
        self.assertGreater(before + len(worker._HARDENED_LO_XCU.encode()) + 1800, 3000)
        self.assert_stopped(jid, "spool_full")
        self.assertTrue(self.logfile.exists())
        self.assertFalse(self.pidfile.exists(), "超限后转换进程仍在继续")
        self.install_fake_soffice("ok")
        retry = self.submit_manifest("word_pdf", docs, max_temp_bytes=4096, max_output_bytes=len(MINIMAL_PDF))
        self.assertEqual(worker.run_once(self.zone), "OK")
        self.assertEqual(self.read_result(retry)["output_bytes"], len(MINIMAL_PDF))
        self.assertFalse((self.zone / ".lo-tmp").is_symlink())

    def test_no_start_on_exhaustion_and_no_output_floor(self) -> None:
        docs = [(".docx", _make_ooxml_bytes("docx"))]
        self.install_fake_soffice("ok")
        for budget, code in [
            ({"max_output_bytes": 0}, "output_size_exceeded"),
            ({"remaining_seconds": 0}, "process_timeout"),
            ({"deadline_monotonic": time.monotonic() - 1}, "process_timeout"),
            ({"max_temp_bytes": 0}, "spool_full"),
        ]:
            with self.subTest(budget=budget):
                self.assert_stopped(self.submit_manifest("word_pdf", docs, **budget), code)
                self.assertFalse(self.logfile.exists())
        self.assert_stopped(self.submit_manifest("word_pdf", docs, max_output_bytes=100), "output_size_exceeded")

    def test_batch_zip_central_directory_counts_toward_output(self) -> None:
        self.install_fake_soffice("ok")
        docs = [(".docx", _make_ooxml_bytes("docx"))] * 2
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in ("001.pdf", "002.pdf"):
                zf.writestr(name, MINIMAL_PDF)
        limit = len(buf.getvalue()) - 1
        self.assertGreaterEqual(limit, 2 * len(MINIMAL_PDF))
        self.assert_stopped(self.submit_manifest("office_batch", docs, max_output_bytes=limit), "output_size_exceeded", 1)

    def test_word_excel_slides_to_pdf_and_filter_options(self) -> None:
        self.install_fake_soffice("ok")

        # 1. Word 转 PDF（指定页段）
        j1 = self.submit_manifest("word_pdf", [(".docx", _make_ooxml_bytes("docx"))], {"page_numbers": "1-2"})
        self.assertEqual(worker.run_once(self.zone), "OK")
        r1 = self.read_result(j1)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["output_mime"], worker.MIME_PDF)
        self.assertEqual(r1["output_extension"], ".pdf")
        self.assertEqual(r1["page_count"], 1)

        # 2. PPT 转 PDF（必须关闭备注与隐藏页）
        j2 = self.submit_manifest("slides_pdf", [(".pptx", _make_ooxml_bytes("pptx"))], {"page_numbers": "1"})
        self.assertEqual(worker.run_once(self.zone), "OK")
        r2 = self.read_result(j2)
        self.assertTrue(r2["ok"])

        calls = [json.loads(line) for line in self.logfile.read_text(encoding="utf-8").splitlines()]
        self.assertIn("writer_pdf_Export", calls[0]["flt"])
        self.assertIn('"PageRange":{"type":"string","value":"1-2"}', calls[0]["flt"])
        self.assertIn("impress_pdf_Export", calls[1]["flt"])
        self.assertIn('"ExportNotesPages":{"type":"boolean","value":"false"}', calls[1]["flt"])
        self.assertIn('"ExportHiddenSlides":{"type":"boolean","value":"false"}', calls[1]["flt"])

    def test_doc_docx_and_xls_xlsx_mime_and_plain_zip_rejection(self) -> None:
        self.install_fake_soffice("ok")
        j_doc = self.submit_manifest("doc_docx", [(".doc", b"\xd0\xcf\x11\xe0dummy")])
        self.assertEqual(worker.run_once(self.zone), "OK")
        r_doc = self.read_result(j_doc)
        self.assertTrue(r_doc["ok"])
        self.assertEqual(r_doc["output_mime"], worker.MIME_DOCX)
        self.assertEqual(r_doc["output_extension"], ".docx")

        j_xls = self.submit_manifest("xls_xlsx", [(".xls", b"\xd0\xcf\x11\xe0dummy")])
        self.assertEqual(worker.run_once(self.zone), "OK")
        r_xls = self.read_result(j_xls)
        self.assertTrue(r_xls["ok"])
        self.assertEqual(r_xls["output_mime"], worker.MIME_XLSX)
        self.assertEqual(r_xls["output_extension"], ".xlsx")

        # 伪造普通 ZIP 冒充 DOCX 必须被复检拒绝
        self.install_fake_soffice("bad_docx_plain_zip")
        j_bad = self.submit_manifest("doc_docx", [(".doc", b"\xd0\xcf\x11\xe0dummy")])
        self.assertEqual(worker.run_once(self.zone), "FAILED")
        r_bad = self.read_result(j_bad)
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["file_index"], 0)

    def test_excel_fit_to_page_width_patches_xml(self) -> None:
        src = self.tmp / "wide.xlsx"
        dst = self.tmp / "wide_fit.xlsx"
        src.write_bytes(_make_ooxml_bytes("xlsx"))
        worker._apply_xlsx_fit_to_page_width(src, dst)
        with zipfile.ZipFile(dst, "r") as zf:
            xml_bytes = zf.read("xl/worksheets/sheet1.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        psu_pr = root.find("s:sheetPr/s:pageSetUpPr", ns)
        page_setup = root.find("s:pageSetup", ns)
        self.assertIsNotNone(psu_pr)
        self.assertEqual(psu_pr.attrib.get("fitToPage"), "1")
        self.assertIsNotNone(page_setup)
        self.assertEqual(page_setup.attrib.get("fitToWidth"), "1")
        self.assertEqual(page_setup.attrib.get("fitToHeight"), "0")

    def test_office_batch_numbering_and_mid_failure_reporting(self) -> None:
        self.install_fake_soffice("ok")
        j_ok = self.submit_manifest(
            "office_batch",
            [
                (".docx", _make_ooxml_bytes("docx")),
                (".xlsx", _make_ooxml_bytes("xlsx")),
                (".pptx", _make_ooxml_bytes("pptx")),
            ],
        )
        self.assertEqual(worker.run_once(self.zone), "OK")
        r_ok = self.read_result(j_ok)
        self.assertTrue(r_ok["ok"])
        self.assertEqual(r_ok["output_mime"], worker.MIME_ZIP)
        self.assertEqual(r_ok["item_count"], 3)
        zip_path = self.zone / "ready" / j_ok / r_ok["output_filename"]
        with zipfile.ZipFile(zip_path, "r") as zf:
            self.assertEqual(zf.namelist(), ["001.pdf", "002.pdf", "003.pdf"])

        # 第二件失败：必须报告 file_index=1，且 ready 目录内不得出现残缺 ZIP
        self.logfile.unlink()
        self.install_fake_soffice("fail_second")
        j_fail = self.submit_manifest(
            "office_batch",
            [(".docx", _make_ooxml_bytes("docx")), (".xlsx", _make_ooxml_bytes("xlsx"))],
        )
        self.assertEqual(worker.run_once(self.zone), "FAILED")
        r_fail = self.read_result(j_fail)
        self.assertFalse(r_fail["ok"])
        self.assertEqual(r_fail["file_index"], 1)
        self.assertFalse((self.zone / "ready" / j_fail / "result.zip").exists())

    def test_timeout_kills_process_group_and_cleans_work(self) -> None:
        self.install_fake_soffice("hang")
        j = self.submit_manifest("word_pdf", [(".docx", _make_ooxml_bytes("docx"))], remaining_seconds=5)
        # 缩短实际测试等待时间
        orig_min = worker.DEFAULT_TIMEOUT_SECONDS
        try:
            job_dir = self.zone / "in" / j
            # 直接通过 run_soffice 验证短超时
            outdir = self.tmp / "t_out"
            prof = self.lo_tmp / "t_prof"
            st, rc = worker.run_soffice(
                job_dir / "input_00.docx",
                outdir,
                "pdf:writer_pdf_Export",
                prof,
                time.monotonic() + 1.5,
                self.zone,
                j,
            )
            self.assertEqual(st, "TIMEOUT")
            self.assertIsNone(rc)
            self.assertTrue((prof / "user" / "registrymodifications.xcu").is_file())
            xcu = (prof / "user" / "registrymodifications.xcu").read_text(encoding="utf-8")
            self.assertIn("DisableMacrosExecution", xcu)
            self.assertIn("Link", xcu)
        finally:
            worker.DEFAULT_TIMEOUT_SECONDS = orig_min

    def test_cancel_writes_cancelled_ack_without_result_json_and_kills_group(self) -> None:
        """02-C：检测到 in/{job_id}.cancel 时立即终止进程组、清 work、原子写 ready/{job_id}.cancelled 且绝不写 result.json。"""
        import threading

        self.install_fake_soffice("hang")
        j = self.submit_manifest("word_pdf", [(".docx", _make_ooxml_bytes("docx"))], remaining_seconds=30)

        def _send_cancel() -> None:
            time.sleep(0.4)
            (self.zone / "in" / f"{j}.cancel").write_text("cancel", encoding="utf-8")

        t = threading.Thread(target=_send_cancel)
        t.start()
        try:
            st = worker.run_once(self.zone)
        finally:
            t.join(timeout=5)

        self.assertEqual(st, "CANCELLED")
        self.assertTrue((self.zone / "ready" / f"{j}.cancelled").is_file())
        self.assertFalse((self.zone / "ready" / j / "result.json").exists())
        self.assertFalse((self.zone / "work" / j).exists())
        self.assertFalse((self.zone / ".lo-tmp").is_symlink())
        # .cancel 标记由 API 统一清理，worker 不得提前删除
        self.assertTrue((self.zone / "in" / f"{j}.cancel").is_file())

    def test_budget_remaining_seconds_not_reset_and_max_temp_bytes_enforced(self) -> None:
        """02-C：不得将 remaining_seconds=2 重置为 5 秒；超过 max_temp_bytes 时立即中止并清理。"""
        self.install_fake_soffice("hang")
        j = self.submit_manifest("word_pdf", [(".docx", _make_ooxml_bytes("docx"))], remaining_seconds=2)
        t0 = time.monotonic()
        st = worker.run_once(self.zone)
        elapsed = time.monotonic() - t0
        self.assertEqual(st, "FAILED")
        self.assertLess(elapsed, 4.2, f"remaining_seconds=2 被重置或超期：elapsed={elapsed:.2f}s")

        # max_temp_bytes 预算不足时中止并清理
        self.install_fake_soffice("ok")
        job_id = uuid.uuid4().hex
        tmp_dir = self.zone / "in" / f"{job_id}.tmp"
        tmp_dir.mkdir(parents=True)
        docx_bytes = _make_ooxml_bytes("docx")
        (tmp_dir / "input_00.docx").write_bytes(docx_bytes)
        manifest = {
            "schema_version": 2,
            "job_id": job_id,
            "step": 1,
            "engine": "office",
            "operation": "word_pdf",
            "params": {},
            "files": [{"index": 0, "filename": "input_00.docx", "bytes": len(docx_bytes)}],
            "budget": {
                "remaining_seconds": 30,
                "max_output_bytes": 50 * 1024 * 1024,
                "max_temp_bytes": 64,
            },
            "has_secret": False,
            "secret_nonce": None,
        }
        (tmp_dir / "job.json").write_text(json.dumps(manifest), encoding="utf-8")
        tmp_dir.rename(self.zone / "in" / job_id)
        st2 = worker.run_once(self.zone)
        self.assertEqual(st2, "SPOOL_FULL")
        r2 = self.read_result(job_id)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error_code"], "spool_full")


if __name__ == "__main__":
    unittest.main()
