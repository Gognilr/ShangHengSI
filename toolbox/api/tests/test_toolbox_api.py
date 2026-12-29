"""SI-01A 代表性集成测试：匿名隔离、同 IP 不串件、限流、口令内存通道、12 项操作与销毁。"""
from __future__ import annotations

import http.server
import io
import json
import socketserver
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from toolbox.api.app import JOB_TOKEN_HEADER, create_app
from toolbox.api.limits import ToolboxLimits
from toolbox.api.spool_client import SecretBroker, SpoolPdfClient
from toolbox.pdf import adapter as pdf_adapter


def _make_minimal_pdf(num_pages: int, *, signed: bool = False, encrypted: bool = False) -> bytes:
    """构造可通过 pypdfium2 与结构检测的最小虚构 PDF 字节流。"""
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages
    kids_refs = " ".join(f"{3 + i} 0 R" for i in range(num_pages))
    catalog_extra = b" /AcroForm << /SigFlags 3 >>" if signed else b""
    objects.append(f"<< /Type /Catalog /Pages 2 0 R{catalog_extra.decode()} >>".encode())
    objects.append(f"<< /Type /Pages /Kids [{kids_refs}] /Count {num_pages} >>".encode())
    for i in range(num_pages):
        extra = b""
        if signed and i == 0:
            extra = b" /Annots [<< /Type /Sig /SubFilter /adbe.pkcs7.detached /ByteRange [0 10 20 30] >>]"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200]{extra.decode()} >>".encode()
        )
    if encrypted:
        objects.append(b"<< /Filter /Standard /V 2 /R 3 /Length 128 >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode())
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode())

    enc_ref = f" /Encrypt {len(objects)} 0 R" if encrypted else ""
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{enc_ref} >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(out)


def _make_png(width: int = 32, height: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(120, 150, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _make_zip_bytes(names: list[str], payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.writestr(name, payload)
    return buf.getvalue()


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _LoopbackStirlingServer:
    """回环地址 Stirling-PDF v0.46.2 REST 测试桩，用于贯通验证 adapter.py 协议与口令流转。"""

    def __init__(self) -> None:
        self.seen_requests: list[dict[str, Any]] = []
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/api/v1/info/status":
                    body = b'{"status":"UP"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                parent.seen_requests.append({"path": self.path, "size": length, "raw": raw})

                if self.path == "/api/v1/security/remove-password" and b"wrong-secret" in raw:
                    err = b"Invalid password supplied for decrypt"
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return

                if self.path in (
                    "/api/v1/general/split-pages",
                    "/api/v1/general/split-by-size-or-count",
                    "/api/v1/convert/pdf/img",
                ):
                    body = _make_zip_bytes(["part1.pdf", "part2.pdf", "part3.pdf"], _make_minimal_pdf(2))
                    ct = "application/zip"
                elif self.path == "/api/v1/misc/compress-pdf":
                    # 故意返回比输入大的数据，测试压缩未减小如实提示
                    body = _make_minimal_pdf(3) + b"\n%" + b"x" * 1024
                    ct = "application/pdf"
                else:
                    body = _make_minimal_pdf(5 if self.path.endswith("merge-pdfs") else 2)
                    ct = "application/pdf"

                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _SynchronousAdapterSpoolExecutor(SpoolPdfClient):
    """基于真实 /spool 和 SecretBroker，提交后直接调用 adapter.process_job_dir 同步完成。"""

    def __init__(
        self,
        spool_dir: Path,
        secret_broker: SecretBroker,
        stirling_base_url: str,
        clock,
    ) -> None:
        super().__init__(spool_dir=spool_dir, secret_broker=secret_broker, clock=clock)
        self._stirling_base_url = stirling_base_url
        self.disk_snapshot_before_adapter: dict[str, bytes] = {}
        self._healthy = True

    def is_healthy(self) -> bool:
        return self._healthy

    def submit(self, job_id, operation, params, files, secrets_payload) -> None:
        super().submit(job_id, operation, params, files, secrets_payload)
        # 记录落盘到 /spool/in/{job_id} 的全部文件内容，供断言口令未落盘
        in_dir = self.spool_dir / "in" / job_id
        self.disk_snapshot_before_adapter = {
            p.name: p.read_bytes() for p in in_dir.iterdir() if p.is_file()
        }
        # 使用真实 SecretBroker.pop（或 Unix Socket）驱动 adapter.py
        pdf_adapter.process_job_dir(
            self.spool_dir,
            job_id,
            base_url=self._stirling_base_url,
            secret_fetcher=lambda _sock, jid, nonce: self.secret_broker.pop(jid, nonce),
        )


@pytest.fixture()
def toolbox_env(tmp_path: Path):
    clock = _FakeClock()
    stirling = _LoopbackStirlingServer()
    spool_dir = tmp_path / "spool"
    broker = SecretBroker(spool_dir / "ipc" / "secret.sock", clock=clock.now)
    limits = ToolboxLimits(
        ip_requests_per_minute=6,
        max_jobs_per_session=1,
        max_jobs_per_ip=2,
        global_active_slots=1,
        global_waiting_slots=4,
    )
    executor = _SynchronousAdapterSpoolExecutor(
        spool_dir=spool_dir,
        secret_broker=broker,
        stirling_base_url=stirling.base_url,
        clock=clock.now,
    )
    app = create_app(
        spool_dir=spool_dir,
        limits=limits,
        executor=executor,
        mono_clock=clock.now,
        wall_clock=clock.now,
        cookie_secure=False,
        enable_background_ticker=False,
    )
    try:
        with TestClient(app) as client:
            yield {
                "app": app,
                "client": client,
                "clock": clock,
                "spool_dir": spool_dir,
                "stirling": stirling,
                "executor": executor,
                "broker": broker,
            }
    finally:
        stirling.close()


def test_capabilities_and_isolation_headers(toolbox_env):
    client: TestClient = toolbox_env["client"]
    resp = client.get("/api/toolbox/v1/capabilities")
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("cache-control", "")
    assert "si_tb_sid" in resp.cookies

    body = resp.json()
    assert body["service"]["pdf_available"] is True
    op_codes = {op["code"] for op in body["operations"]}
    assert op_codes == {
        "merge",
        "rearrange",
        "remove_pages",
        "rotate",
        "split_pages",
        "split_by_count",
        "compress",
        "watermark",
        "add_password",
        "remove_password",
        "pdf_to_img",
        "img_to_pdf",
    }
    assert body["limits"]["pdf"]["max_single_file_bytes"] == 30 * 1024 * 1024
    assert body["limits"]["cad"]["max_file_bytes"] == 15 * 1024 * 1024
    assert body["limits"]["invoice"]["max_files"] == 100


def test_same_ip_two_sessions_cannot_cross_access_or_delete(toolbox_env):
    app = toolbox_env["app"]
    pdf_3p = _make_minimal_pdf(3)
    pdf_2p = _make_minimal_pdf(2)
    same_ip = {"X-Real-IP": "10.20.30.40"}

    with TestClient(app) as client_a, TestClient(app) as client_b:
        r_a = client_a.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "merge", "file_count": 2, "total_bytes_estimate": len(pdf_3p) + len(pdf_2p)},
            headers=same_ip,
        )
        assert r_a.status_code == 201
        job_id = r_a.json()["job_id"]
        token_a = r_a.json()["job_token"]

        # 上传并完成处理
        up = client_a.post(
            f"/api/toolbox/v1/jobs/{job_id}/input",
            headers={**same_ip, JOB_TOKEN_HEADER: token_a},
            files=[
                ("files", ("a.pdf", pdf_3p, "application/pdf")),
                ("files", ("b.pdf", pdf_2p, "application/pdf")),
            ],
        )
        assert up.status_code == 200

        # 会话 B 来自同一 IP，即使知道 job_id 和 token_a 也不能查看、下载或删除
        client_b.get("/api/toolbox/v1/capabilities", headers=same_ip)
        assert client_b.get(
            f"/api/toolbox/v1/jobs/{job_id}",
            headers={**same_ip, JOB_TOKEN_HEADER: token_a},
        ).status_code == 404
        assert client_b.get(
            f"/api/toolbox/v1/jobs/{job_id}/result",
            headers={**same_ip, JOB_TOKEN_HEADER: token_a},
        ).status_code == 404
        assert client_b.delete(
            f"/api/toolbox/v1/jobs/{job_id}",
            headers={**same_ip, JOB_TOKEN_HEADER: token_a},
        ).status_code == 404

        # 会话 A 本人仍可正常取回并清理
        dl = client_a.get(
            f"/api/toolbox/v1/jobs/{job_id}/result",
            headers={**same_ip, JOB_TOKEN_HEADER: token_a},
        )
        assert dl.status_code == 200
        assert dl.content.startswith(b"%PDF-")


def test_merge_split_download_and_immediate_cleanup(toolbox_env):
    client: TestClient = toolbox_env["client"]
    spool_dir: Path = toolbox_env["spool_dir"]
    pdf_3p = _make_minimal_pdf(3)
    pdf_2p = _make_minimal_pdf(2)

    # 1. 合并 3 页 + 2 页
    r = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "merge", "file_count": 2, "total_bytes_estimate": len(pdf_3p) + len(pdf_2p)},
    )
    assert r.status_code == 201
    jid = r.json()["job_id"]
    tok = r.json()["job_token"]
    assert r.json()["status"] == "upload_ready"

    up = client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        files=[
            ("files", ("part1.pdf", pdf_3p, "application/pdf")),
            ("files", ("part2.pdf", pdf_2p, "application/pdf")),
        ],
    )
    assert up.status_code == 200

    st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok})
    assert st.status_code == 200
    assert st.json()["status"] == "ready"
    assert st.json()["result"]["output_mime"] == "application/pdf"
    # 就绪时原件已销毁
    assert not (spool_dir / "in" / jid).exists()
    assert not (spool_dir / "work" / jid).exists()

    # 单次下载后立即销毁结果
    dl = client.get(f"/api/toolbox/v1/jobs/{jid}/result", headers={JOB_TOKEN_HEADER: tok})
    assert dl.status_code == 200
    assert dl.content.startswith(b"%PDF-")
    assert not (spool_dir / "ready" / jid).exists()

    # 不可二次下载
    dl2 = client.get(f"/api/toolbox/v1/jobs/{jid}/result", headers={JOB_TOKEN_HEADER: tok})
    assert dl2.status_code == 409

    # 2. 按每份 2 页拆分为 ZIP
    r_split = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "split_by_count", "file_count": 1, "total_bytes_estimate": len(dl.content)},
    )
    assert r_split.status_code == 201
    sjid = r_split.json()["job_id"]
    stok = r_split.json()["job_token"]
    up_split = client.post(
        f"/api/toolbox/v1/jobs/{sjid}/input",
        headers={JOB_TOKEN_HEADER: stok},
        data={"params": json.dumps({"pages_per_file": 2})},
        files=[("files", ("merged.pdf", dl.content, "application/pdf"))],
    )
    assert up_split.status_code == 200
    assert client.get(f"/api/toolbox/v1/jobs/{sjid}", headers={JOB_TOKEN_HEADER: stok}).json()["status"] == "ready"
    dl_zip = client.get(f"/api/toolbox/v1/jobs/{sjid}/result", headers={JOB_TOKEN_HEADER: stok})
    assert dl_zip.status_code == 200
    assert dl_zip.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(dl_zip.content)) as zf:
        assert len(zf.namelist()) == 3


def test_other_operations_and_password_never_written_to_disk(toolbox_env):
    client: TestClient = toolbox_env["client"]
    clock: _FakeClock = toolbox_env["clock"]
    executor: _SynchronousAdapterSpoolExecutor = toolbox_env["executor"]
    pdf_3p = _make_minimal_pdf(3)
    png_img = _make_png()

    cases = [
        ("rearrange", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"page_numbers": "3,1,2"}, None),
        ("remove_pages", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"page_numbers": "2"}, None),
        ("rotate", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"angle": 90}, None),
        ("split_pages", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"page_numbers": "2"}, None),
        ("compress", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"optimize_level": 2}, None),
        ("watermark", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"watermark_type": "text", "watermark_text": "内部资料"}, None),
        ("add_password", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {}, "MySecretPwd!99"),
        ("remove_password", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {}, "MySecretPwd!99"),
        ("pdf_to_img", [("files", ("doc.pdf", pdf_3p, "application/pdf"))], {"image_format": "png", "dpi": 150}, None),
        ("img_to_pdf", [("files", ("img.png", png_img, "image/png"))], {"fit_option": "fitDocumentToImage"}, None),
    ]

    for idx, (op, files, params, pwd) in enumerate(cases):
        if idx % 5 == 0:
            # 推进滑动窗口避免触及单 IP 每分钟 6 次限频
            clock.advance(61)
        total_est = sum(len(f[1][1]) for f in files)
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": op, "file_count": len(files), "total_bytes_estimate": total_est},
        )
        assert r.status_code == 201, f"{op} create failed: {r.text}"
        jid, tok = r.json()["job_id"], r.json()["job_token"]
        form_data: dict[str, str] = {"params": json.dumps(params)}
        if pwd is not None:
            form_data["password"] = pwd
        up = client.post(
            f"/api/toolbox/v1/jobs/{jid}/input",
            headers={JOB_TOKEN_HEADER: tok},
            data=form_data,
            files=files,
        )
        assert up.status_code == 200, f"{op} upload failed: {up.text}"

        # 关键安全断言：口令绝不落入 /spool 的任何文件
        if pwd is not None:
            for fname, fbytes in executor.disk_snapshot_before_adapter.items():
                assert pwd.encode() not in fbytes, f"口令泄露到磁盘文件 {fname}"

        st = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok}).json()
        assert st["status"] == "ready", f"{op} not ready: {st}"
        if op == "compress":
            assert st["result"]["compression_reduced"] is False

        dl = client.get(f"/api/toolbox/v1/jobs/{jid}/result", headers={JOB_TOKEN_HEADER: tok})
        assert dl.status_code == 200

    # 错密即停验证
    clock.advance(61)
    r_bad = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "remove_password", "file_count": 1, "total_bytes_estimate": len(pdf_3p)},
    )
    jid, tok = r_bad.json()["job_id"], r_bad.json()["job_token"]
    client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        data={"password": "wrong-secret"},
        files=[("files", ("doc.pdf", pdf_3p, "application/pdf"))],
    )
    st_bad = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok}).json()
    assert st_bad["status"] == "failed"
    assert st_bad["error"]["code"] == "wrong_password"


def test_signed_pdf_readonly_and_limits_rejection(toolbox_env):
    client: TestClient = toolbox_env["client"]
    signed_pdf = _make_minimal_pdf(2, signed=True)

    # 签章文件禁止改写类操作（如旋转）
    r = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "rotate", "file_count": 1, "total_bytes_estimate": len(signed_pdf)},
    )
    jid, tok = r.json()["job_id"], r.json()["job_token"]
    up = client.post(
        f"/api/toolbox/v1/jobs/{jid}/input",
        headers={JOB_TOKEN_HEADER: tok},
        data={"params": json.dumps({"angle": 90})},
        files=[("files", ("signed.pdf", signed_pdf, "application/pdf"))],
    )
    assert up.status_code == 422
    assert up.json()["error"]["code"] == "signed_pdf_readonly"

    # 签章文件允许只读操作（pdf_to_img）
    r2 = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "pdf_to_img", "file_count": 1, "total_bytes_estimate": len(signed_pdf)},
    )
    jid2, tok2 = r2.json()["job_id"], r2.json()["job_token"]
    up2 = client.post(
        f"/api/toolbox/v1/jobs/{jid2}/input",
        headers={JOB_TOKEN_HEADER: tok2},
        data={"params": json.dumps({"image_format": "png"})},
        files=[("files", ("signed.pdf", signed_pdf, "application/pdf"))],
    )
    assert up2.status_code == 200
    assert client.delete(f"/api/toolbox/v1/jobs/{jid2}", headers={JOB_TOKEN_HEADER: tok2}).status_code == 200

    # 超单批上限拒收
    r_big = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "compress", "file_count": 1, "total_bytes_estimate": 101 * 1024 * 1024},
    )
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "batch_size_exceeded"


def test_cancel_expiry_and_cleanup_degraded_pause(toolbox_env):
    app = toolbox_env["app"]
    client: TestClient = toolbox_env["client"]
    clock: _FakeClock = toolbox_env["clock"]
    spool_dir: Path = toolbox_env["spool_dir"]
    pdf_2p = _make_minimal_pdf(2)

    # 1. 取消任务立即释放并清理
    r = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "rotate", "file_count": 1, "total_bytes_estimate": len(pdf_2p)},
    )
    jid, tok = r.json()["job_id"], r.json()["job_token"]
    del_resp = client.delete(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok})
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "cancelled"

    # 2. 结果保留超过 3 分钟自动过期清理
    r2 = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "rotate", "file_count": 1, "total_bytes_estimate": len(pdf_2p)},
    )
    jid2, tok2 = r2.json()["job_id"], r2.json()["job_token"]
    client.post(
        f"/api/toolbox/v1/jobs/{jid2}/input",
        headers={JOB_TOKEN_HEADER: tok2},
        data={"params": json.dumps({"angle": 90})},
        files=[("files", ("a.pdf", pdf_2p, "application/pdf"))],
    )
    assert client.get(f"/api/toolbox/v1/jobs/{jid2}", headers={JOB_TOKEN_HEADER: tok2}).json()["status"] == "ready"
    assert (spool_dir / "ready" / jid2).exists()

    clock.advance(181)
    st_exp = client.get(f"/api/toolbox/v1/jobs/{jid2}", headers={JOB_TOKEN_HEADER: tok2}).json()
    assert st_exp["status"] == "expired"
    assert not (spool_dir / "ready" / jid2).exists()

    # 3. 清理异常时暂停接单（返回 503）
    app.state.cleanup_manager._degraded = True
    r_paused = client.post(
        "/api/toolbox/v1/jobs",
        json={"operation": "rotate", "file_count": 1, "total_bytes_estimate": len(pdf_2p)},
    )
    assert r_paused.status_code == 503
    assert client.get("/api/toolbox/v1/health").json()["cleanup_degraded"] is True


def test_spoofed_x_forwarded_for_cannot_bypass_ip_rate_limit(toolbox_env):
    """客户端伪造 X-Forwarded-For 不能绕过单 IP 在途上限与每分钟限频。"""
    app = toolbox_env["app"]
    pdf_2p = _make_minimal_pdf(2)
    payload = {"operation": "rotate", "file_count": 1, "total_bytes_estimate": len(pdf_2p)}

    # 1. 网关已覆写 X-Real-IP 时，即便每次更换伪造 X-Forwarded-For 仍受同一 IP 约束
    with TestClient(app) as c1, TestClient(app) as c2, TestClient(app) as c3:
        r1 = c1.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Real-IP": "10.20.30.50", "X-Forwarded-For": "198.51.100.1"},
        )
        assert r1.status_code == 201
        r2 = c2.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Real-IP": "10.20.30.50", "X-Forwarded-For": "198.51.100.2, 10.20.30.50"},
        )
        assert r2.status_code == 201

        # 第 3 个并发在途任务应触发单 IP 在途上限（max_jobs_per_ip=2）
        r3 = c3.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Real-IP": "10.20.30.50", "X-Forwarded-For": "198.51.100.3"},
        )
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "ip_busy"

        # 释放前 2 个任务后继续更换 X-Forwarded-For 提交，仍应触发单 IP 每分钟 6 次限频
        assert c1.delete(
            f"/api/toolbox/v1/jobs/{r1.json()['job_id']}",
            headers={JOB_TOKEN_HEADER: r1.json()["job_token"]},
        ).status_code == 200
        assert c2.delete(
            f"/api/toolbox/v1/jobs/{r2.json()['job_id']}",
            headers={JOB_TOKEN_HEADER: r2.json()["job_token"]},
        ).status_code == 200

        # 此前 10.20.30.50 已有 3 次请求记录（r1/r2/r3），再发 3 次达 6 次上限，第 7 次应 429 rate_limited
        for i in range(3):
            r_ok = c1.post(
                "/api/toolbox/v1/jobs",
                json=payload,
                headers={"X-Real-IP": "10.20.30.50", "X-Forwarded-For": f"198.51.100.{10 + i}"},
            )
            assert r_ok.status_code == 201
            assert c1.delete(
                f"/api/toolbox/v1/jobs/{r_ok.json()['job_id']}",
                headers={JOB_TOKEN_HEADER: r_ok.json()["job_token"]},
            ).status_code == 200

        r_limited = c1.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Real-IP": "10.20.30.50", "X-Forwarded-For": "198.51.100.99"},
        )
        assert r_limited.status_code == 429
        assert r_limited.json()["error"]["code"] == "rate_limited"

    # 2. 缺失 X-Real-IP 时亦不采信伪造 X-Forwarded-For，统一回退到直连对端地址
    with TestClient(app) as d1, TestClient(app) as d2, TestClient(app) as d3:
        assert d1.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Forwarded-For": "203.0.113.1"},
        ).status_code == 201
        assert d2.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Forwarded-For": "203.0.113.2"},
        ).status_code == 201
        r_direct_busy = d3.post(
            "/api/toolbox/v1/jobs",
            json=payload,
            headers={"X-Forwarded-For": "203.0.113.3"},
        )
        assert r_direct_busy.status_code == 429
        assert r_direct_busy.json()["error"]["code"] == "ip_busy"
