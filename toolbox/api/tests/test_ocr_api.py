"""TB2-03 工具箱 API 识别操作能力表、输入预检、签章约束与生命周期测试。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from toolbox.api.app import create_app
from toolbox.api.limits import ToolboxLimits
from toolbox.api.spool_client import ExecutionResult


def _make_pdf_bytes(pages: int = 1, *, signed: bool = False) -> bytes:
    """用 Pillow 生成合法 PDF，按需追加最小签章标记用于只读约束测试。"""
    imgs = [Image.new("RGB", (200, 200), "white") for _ in range(pages)]
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    raw = buf.getvalue()
    if signed:
        raw += b"\n% /Type /Sig /ByteRange [0 1 2 3]\n"
    return raw


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 120), "white").save(buf, format="PNG")
    return buf.getvalue()


def _make_minimal_docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def _make_minimal_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
    return buf.getvalue()


class FakeEngine:
    def __init__(self, spool_dir: Path, *, installed: bool = True, healthy: bool = True) -> None:
        self.spool_dir = spool_dir
        self._installed = installed
        self._healthy = healthy
        self.results: dict[str, ExecutionResult] = {}
        self.submitted: list[tuple[str, str, dict[str, Any]]] = []

    def is_installed(self) -> bool:
        return self._installed

    def is_healthy(self) -> bool:
        return self._installed and self._healthy

    def submit(
        self,
        job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
    ) -> None:
        self.submitted.append((job_id, operation, dict(params)))
        ready_dir = self.spool_dir / "ocr" / "ready" / job_id
        ready_dir.mkdir(parents=True, exist_ok=True)
        if operation == "ocr_text":
            p = ready_dir / "result.txt"
            p.write_text("虚构识别文本 0012\n", encoding="utf-8")
            self.results[job_id] = ExecutionResult(
                ok=True, output_path=p, output_mime="text/plain; charset=utf-8", output_extension=".txt", output_bytes=p.stat().st_size, page_count=1
            )
        elif operation == "searchable_pdf":
            p = ready_dir / "result.pdf"
            p.write_bytes(_make_pdf_bytes(1))
            self.results[job_id] = ExecutionResult(
                ok=True, output_path=p, output_mime="application/pdf", output_extension=".pdf", output_bytes=p.stat().st_size, page_count=1
            )
        elif operation == "to_docx":
            p = ready_dir / "result.docx"
            p.write_bytes(_make_minimal_docx_bytes())
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=p,
                output_mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                output_extension=".docx",
                output_bytes=p.stat().st_size,
                page_count=1,
            )
        elif operation == "to_xlsx":
            p = ready_dir / "result.xlsx"
            p.write_bytes(_make_minimal_xlsx_bytes())
            self.results[job_id] = ExecutionResult(
                ok=True,
                output_path=p,
                output_mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                output_extension=".xlsx",
                output_bytes=p.stat().st_size,
                page_count=1,
                item_count=1,
            )
        elif operation == "text_batch":
            p = ready_dir / "result.zip"
            with zipfile.ZipFile(p, "w") as zf:
                zf.writestr("001.txt", "文档一\n")
                zf.writestr("002.txt", "文档二\n")
            self.results[job_id] = ExecutionResult(
                ok=True, output_path=p, output_mime="application/zip", output_extension=".zip", output_bytes=p.stat().st_size, page_count=2, item_count=2
            )

    def poll(self, job_id: str) -> ExecutionResult | None:
        return self.results.get(job_id)

    def cancel(self, job_id: str) -> None:
        self.results.pop(job_id, None)


def test_capabilities_v2_exposes_34_operations_and_ocr_limits(tmp_path: Path) -> None:
    pdf_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    off_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    ocr_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    app = create_app(
        spool_dir=tmp_path,
        executors={"pdf": pdf_ex, "office": off_ex, "ocr": ocr_ex},
        cookie_secure=False,
        enable_background_ticker=False,
    )
    with TestClient(app) as client:
        # 旧版 api_version=1 仍仅返回原 12 项
        v1 = client.get("/api/toolbox/v1/capabilities").json()
        assert len(v1["operations"]) == 12

        # v2 返回全部 34 项（22 PDF + 6 Office + 1 混合合并 + 5 OCR）
        v2 = client.get("/api/toolbox/v1/capabilities?api_version=2").json()
        codes = {op["code"] for op in v2["operations"]}
        assert len(codes) == 34
        assert {"ocr_text", "searchable_pdf", "to_docx", "to_xlsx", "text_batch"} <= codes
        assert v2["service"]["ocr_available"] is True
        assert v2["limits"]["ocr"]["max_pages"] == 30


def test_ocr_operations_preflight_signed_and_single_download_cleanup(tmp_path: Path) -> None:
    pdf_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    off_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    ocr_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    limits = ToolboxLimits(ocr_max_pages=2)
    app = create_app(
        spool_dir=tmp_path,
        limits=limits,
        executors={"pdf": pdf_ex, "office": off_ex, "ocr": ocr_ex},
        cookie_secure=False,
        enable_background_ticker=False,
    )
    with TestClient(app) as client:
        # 1. 图片走 to_xlsx -> 校验 XLSX 输出 -> 单次下载后清理
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "to_xlsx", "file_count": 1, "total_bytes_estimate": 1024},
        )
        assert r.status_code == 201
        job_id = r.json()["job_id"]
        token = r.json()["job_token"]
        headers = {"X-Toolbox-Job-Token": token}

        up = client.post(
            f"/api/toolbox/v1/jobs/{job_id}/input",
            headers=headers,
            files=[("files", ("00.png", _make_png_bytes(), "image/png"))],
            data={"params": json.dumps({"sheet_mode": "by_page"})},
        )
        assert up.status_code == 200
        st = client.get(f"/api/toolbox/v1/jobs/{job_id}", headers=headers).json()
        assert st["status"] == "ready"
        assert st["result"]["output_extension"] == ".xlsx"

        dl = client.get(f"/api/toolbox/v1/jobs/{job_id}/result", headers=headers)
        assert dl.status_code == 200
        assert not (tmp_path / "ocr" / "ready" / job_id).exists()

        # 2. 签章 PDF 走 searchable_pdf 被拒改，走 ocr_text 允许只读识别
        signed_pdf = _make_pdf_bytes(1, signed=True)
        r2 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "searchable_pdf", "file_count": 1, "total_bytes_estimate": len(signed_pdf)},
        )
        jid2, tok2 = r2.json()["job_id"], r2.json()["job_token"]
        up2 = client.post(
            f"/api/toolbox/v1/jobs/{jid2}/input",
            headers={"X-Toolbox-Job-Token": tok2},
            files=[("files", ("00.pdf", signed_pdf, "application/pdf"))],
            data={"params": "{}"},
        )
        assert up2.status_code == 422
        assert up2.json()["error"]["code"] == "signed_pdf_readonly"

        r3 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "ocr_text", "file_count": 1, "total_bytes_estimate": len(signed_pdf)},
        )
        jid3, tok3 = r3.json()["job_id"], r3.json()["job_token"]
        up3 = client.post(
            f"/api/toolbox/v1/jobs/{jid3}/input",
            headers={"X-Toolbox-Job-Token": tok3},
            files=[("files", ("00.pdf", signed_pdf, "application/pdf"))],
            data={"params": json.dumps({"layout_mode": "line"})},
        )
        assert up3.status_code == 200
        client.delete(f"/api/toolbox/v1/jobs/{jid3}", headers={"X-Toolbox-Job-Token": tok3})

        # 3. 超过 OCR 页数上限（limit=2, 上传 3 页）返回 413
        three_page_pdf = _make_pdf_bytes(3)
        r4 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "to_docx", "file_count": 1, "total_bytes_estimate": len(three_page_pdf)},
        )
        jid4, tok4 = r4.json()["job_id"], r4.json()["job_token"]
        up4 = client.post(
            f"/api/toolbox/v1/jobs/{jid4}/input",
            headers={"X-Toolbox-Job-Token": tok4},
            files=[("files", ("00.pdf", three_page_pdf, "application/pdf"))],
            data={"params": "{}"},
        )
        assert up4.status_code == 413
        assert up4.json()["error"]["code"] == "page_limit_exceeded"


def test_ocr_processing_cancel_waits_for_worker_ack_and_recovers_slot(tmp_path: Path) -> None:
    """TB2-03-R1 (03-D): OCR 处理中取消返回 202 cancelling，待 worker 写 ready/{id}.cancelled 后转 cancelled 并释放槽位。"""
    from toolbox.api.spool_client import SpoolEngineClient

    ocr_zone = tmp_path / "ocr"
    api_zone = tmp_path / "api"
    pdf_zone = tmp_path / "pdf"
    ocr_ex = SpoolEngineClient(
        spool_dir=tmp_path,
        engine_name="ocr",
        zone_dir=ocr_zone,
        alive_filename="ocr-worker.alive",
        installed=True,
    )
    pdf_ex = FakeEngine(tmp_path, installed=True, healthy=True)
    off_ex = FakeEngine(tmp_path, installed=True, healthy=True)

    for sub in ("in", "work", "ready"):
        (ocr_zone / sub).mkdir(parents=True, exist_ok=True)
    (ocr_zone / "ocr-worker.alive").touch()

    app = create_app(
        spool_dir=tmp_path,
        executors={"pdf": pdf_ex, "office": off_ex, "ocr": ocr_ex},
        cookie_secure=False,
        enable_background_ticker=False,
    )
    with TestClient(app) as client:
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "ocr_text", "file_count": 1, "total_bytes_estimate": 1024},
        )
        assert r.status_code == 201
        jid = r.json()["job_id"]
        headers = {"X-Toolbox-Job-Token": r.json()["job_token"]}

        up = client.post(
            f"/api/toolbox/v1/jobs/{jid}/input",
            headers=headers,
            files=[("files", ("00.png", _make_png_bytes(), "image/png"))],
            data={"params": "{}"},
        )
        assert up.status_code == 200
        # 模拟 OCR worker 已接单并移入 work/{jid}
        (ocr_zone / "in" / jid).rename(ocr_zone / "work" / jid)

        # 取消：worker 尚未停，必须返回 202 cancelling，且保留 in/{jid}.cancel
        d1 = client.delete(f"/api/toolbox/v1/jobs/{jid}", headers=headers)
        assert d1.status_code == 202
        assert d1.json()["status"] == "cancelling"
        assert d1.json()["cleanup_confirmed"] is False
        assert (ocr_zone / "in" / f"{jid}.cancel").is_file()

        # 模拟 OCR worker 停止、清理 work/{jid} 并原子写 ready/{jid}.cancelled
        import shutil

        shutil.rmtree(ocr_zone / "work" / jid)
        (ocr_zone / "ready" / f"{jid}.cancelled").write_text("cancelled", encoding="utf-8")

        st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers=headers)
        assert st.status_code == 200
        assert st.json()["status"] == "cancelled"
        assert st.json()["cleanup_confirmed"] is True
        assert not (ocr_zone / "in" / f"{jid}.cancel").exists()
        assert not (ocr_zone / "ready" / f"{jid}.cancelled").exists()
        assert not (api_zone / "ready" / jid).exists()
        assert not (pdf_zone / "work" / jid).exists()

        # 槽位已释放，可立即重新申请
        r2 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "ocr_text", "file_count": 1, "total_bytes_estimate": 1024},
        )
        assert r2.status_code == 201
