"""断网 PDF 适配器单元测试：白名单、回环限制、超输出中止与取消不落盘。"""
from __future__ import annotations

import http.server
import json
import socketserver
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolbox.pdf import adapter


def test_image_watermark_has_positive_height_and_keeps_source(tmp_path: Path):
    pdf, mark = tmp_path / "input.pdf", tmp_path / "mark.png"
    pdf.write_bytes(b"%PDF")
    mark.write_bytes(b"image")
    _, fields, files = adapter.build_stirling_request(
        "watermark", {"watermark_type": "image", "opacity": 0.35, "rotation": 45}, [pdf, mark])
    form = dict(fields)
    assert float(form["fontSize"]) > 0  # 0.46.2 的图高与文字字号共用此字段
    assert (form["opacity"], form["rotation"], form["convertPDFToImage"]) == ("0.35", "45", "false")
    assert files[1][0] == "watermarkImage" and files[1][-1] == mark.read_bytes()


def test_one_deadline_for_handoff_stirling_and_qpdf(tmp_path: Path, monkeypatch):
    """仅余 4 秒，交接耗 1 秒，Stirling 耗 2 秒，qpdf 剩 1 秒，不能再启动下一次。"""
    now = [101.0]
    times = []

    def stirling(**kwargs):
        times.append(kwargs["timeout_seconds"])
        now[0] += 2
        kwargs["dest_path"].write_bytes(b"%PDF")
        return True, 4, "application/pdf", b"%PDF", ""

    def qpdf(args, **kwargs):
        times.append(kwargs["timeout"])
        now[0] += 1
        Path(args[-1]).write_bytes(b"%PDF")
        return SimpleNamespace(returncode=0, stdout=b"{}")

    monkeypatch.setattr(adapter, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(adapter, "_log", lambda _: None)
    monkeypatch.setattr(adapter, "_qpdf_available", lambda: True)
    monkeypatch.setattr(adapter, "_call_stirling_to_file", stirling)
    monkeypatch.setattr(adapter.subprocess, "run", qpdf)
    jid = "c" * 32
    for sub in ("in", "work", "ready"):
        (tmp_path / sub).mkdir()
    inbox = tmp_path / "in" / jid
    inbox.mkdir()
    (inbox / "input.pdf").write_bytes(b"%PDF")
    (inbox / "job.json").write_text(json.dumps({
        "job_id": jid, "operation": "merge", "params": {"page_size": "a4"},
        "files": [{"filename": "input.pdf"}],
        "budget": {"deadline_monotonic": 104.0, "remaining_seconds": 4, "max_temp_bytes": 4096},
    }))
    adapter.process_job_dir(tmp_path, jid)
    assert times == [3.0, 1.0]
    result = json.loads((tmp_path / "ready" / jid / "result.json").read_bytes())
    assert not result["ok"] and result["error_code"] == "process_timeout"
    assert not (tmp_path / "work" / jid).exists()


def test_loopback_and_whitelist_guards(tmp_path: Path):
    with pytest.raises(ValueError):
        adapter._assert_loopback("http://192.168.1.10:8080")
    with pytest.raises(ValueError):
        adapter._assert_loopback("https://127.0.0.1:8080")
    assert adapter._assert_loopback("http://127.0.0.1:8080") == ("127.0.0.1", 8080)

    sample = tmp_path / "input_00.pdf"
    sample.write_bytes(b"%PDF-1.4\n%%EOF\n")
    with pytest.raises(ValueError, match="unsupported_operation"):
        adapter.build_stirling_request("url_to_pdf", {"url": "http://example.com"}, [sample])

    # 校验 Stirling-PDF v0.46.2 实际表单字段（否定式权限参数、compress 字段、pageNumbers）
    _, pwd_fields, _ = adapter.build_stirling_request(
        "add_password",
        {"can_print": True, "can_copy": False, "can_modify": False},
        [sample],
        {"password": "DummyPassword!1"},
    )
    pwd_map = dict(pwd_fields)
    assert pwd_map["preventPrinting"] == "false"
    assert pwd_map["preventExtractContent"] == "true"
    assert pwd_map["preventModify"] == "true"
    assert "canPrint" not in pwd_map

    _, img_fields, _ = adapter.build_stirling_request("pdf_to_img", {"image_format": "png"}, [sample])
    assert dict(img_fields)["pageNumbers"] == "all"

    _, comp_fields, _ = adapter.build_stirling_request("compress", {"optimize_level": 2}, [sample])
    comp_map = dict(comp_fields)
    assert comp_map["linearize"] == "false"
    assert comp_map["grayscale"] == "false"


def test_output_limit_and_cancel_marker(tmp_path: Path):
    class BigHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = b"%PDF-1.4\n" + b"A" * 4096
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = socketserver.TCPServer(("127.0.0.1", 0), BigHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        spool = tmp_path / "spool"
        for sub in ("in", "work", "ready", "ipc"):
            (spool / sub).mkdir(parents=True, exist_ok=True)

        # 1. 输出超过上限立即中止并报错
        jid = "a" * 32
        in_dir = spool / "in" / jid
        in_dir.mkdir()
        (in_dir / "input_00.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (in_dir / "job.json").write_text(
            json.dumps(
                {
                    "job_id": jid,
                    "operation": "compress",
                    "params": {"optimize_level": 2},
                    "files": [{"filename": "input_00.pdf", "bytes": 15}],
                    "has_secret": False,
                }
            ),
            encoding="utf-8",
        )
        adapter.process_job_dir(
            spool,
            jid,
            base_url=f"http://127.0.0.1:{port}",
            max_output_bytes=512,
        )
        res = json.loads((spool / "ready" / jid / "result.json").read_text(encoding="utf-8"))
        assert res["ok"] is False
        assert res["error_code"] == "output_size_exceeded"
        assert not (spool / "work" / jid).exists()

        # 输入可落盘，响应写到一半即超过临时额度，不得发布残件。
        limited = "d" * 32
        small = spool / "in" / limited
        small.mkdir()
        (small / "input.pdf").write_bytes(b"%PDF")
        (small / "job.json").write_text(json.dumps({
            "job_id": limited, "operation": "compress", "files": [{"filename": "input.pdf"}],
            "budget": {"max_temp_bytes": 2048, "max_output_bytes": 8192},
        }))
        adapter.process_job_dir(spool, limited, base_url=f"http://127.0.0.1:{port}")
        ready = spool / "ready" / limited
        assert json.loads((ready / "result.json").read_bytes())["error_code"] == "spool_full"
        assert [p.name for p in ready.iterdir()] == ["result.json"]
        assert not (spool / "work" / limited).exists()

        # 2. 存在取消标记时不处理且不写入 ready
        jid2 = "b" * 32
        in_dir2 = spool / "in" / jid2
        in_dir2.mkdir()
        (in_dir2 / "input_00.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (in_dir2 / "job.json").write_text(json.dumps({"job_id": jid2, "operation": "compress"}), encoding="utf-8")
        (spool / "in" / f"{jid2}.cancel").write_text("cancel", encoding="utf-8")
        adapter.process_job_dir(spool, jid2, base_url=f"http://127.0.0.1:{port}")
        assert not (spool / "ready" / jid2).exists()
        assert not in_dir2.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_secret_broker_unix_socket_one_time_fetch(tmp_path: Path):
    from toolbox.api.spool_client import SecretBroker

    sock_path = tmp_path / "secret.sock"
    broker = SecretBroker(sock_path)
    broker.start()
    try:
        nonce = broker.put("c" * 32, {"password": "OneTimePassword#123"})
        # 第一次通过真实 Unix Domain Socket 取出成功
        got = adapter.fetch_job_secrets(sock_path, "c" * 32, nonce)
        assert got == {"password": "OneTimePassword#123"}
        # 取走即焚，第二次不可再取
        assert adapter.fetch_job_secrets(sock_path, "c" * 32, nonce) is None
    finally:
        broker.stop()


def test_batch1_new_operations_stirling_request_mapping(tmp_path: Path):
    """TB2-01 测试先行：核对第一批新增 PDF 办公操作的白名单路径与 Stirling-PDF v0.46.2 表单映射。"""
    sample = tmp_path / "input_00.pdf"
    overlay_tpl = tmp_path / "input_01.pdf"
    sample.write_bytes(b"%PDF-1.4\n%%EOF\n")
    overlay_tpl.write_bytes(b"%PDF-1.4\n%%EOF\n")

    ep, fields, _ = adapter.build_stirling_request(
        "page_numbers",
        {"position": "bottom_right", "starting_number": 3, "page_numbers": "2-3", "margin": "medium"},
        [sample],
    )
    fmap = dict(fields)
    assert ep == "/api/v1/misc/add-page-numbers"
    assert fmap["position"] == "9"
    assert fmap["startingNumber"] == "3"
    assert fmap["pageNumbers"] == "2-3"
    assert fmap["pagesToNumber"] == "2-3"

    ep, fields, _ = adapter.build_stirling_request("n_up", {"pages_per_sheet": 4, "add_border": True}, [sample])
    assert ep == "/api/v1/general/multi-page-layout"
    assert dict(fields)["pagesPerSheet"] == "4"
    assert dict(fields)["addBorder"] == "true"

    ep, fields, _ = adapter.build_stirling_request(
        "normalize_size", {"page_size": "A4", "orientation": "auto"}, [sample]
    )
    assert ep == "/api/v1/general/scale-pages"
    assert dict(fields)["pageSize"] == "A4"

    ep, fields, _ = adapter.build_stirling_request(
        "crop", {"x": 28.0, "y": 28.0, "width": 539.0, "height": 786.0}, [sample]
    )
    assert ep == "/api/v1/general/crop"
    assert dict(fields)["width"] == "539.00"

    ep, fields, _ = adapter.build_stirling_request("remove_blank", {"page_numbers": "2"}, [sample])
    assert ep == "/api/v1/general/remove-pages"
    assert dict(fields)["pageNumbers"] == "2"

    ep, fields, _ = adapter.build_stirling_request("extract_images", {"image_format": "jpg"}, [sample])
    assert ep == "/api/v1/misc/extract-images"
    assert dict(fields)["format"] == "jpeg"

    ep, fields, files_part = adapter.build_stirling_request(
        "overlay", {"position": "background", "repeat_mode": "repeat"}, [sample, overlay_tpl]
    )
    assert ep == "/api/v1/general/overlay-pdfs"
    assert dict(fields)["overlayPosition"] == "1"
    assert dict(fields)["overlayMode"] == "SequentialOverlay"
    assert [f[0] for f in files_part] == ["fileInput", "overlayFiles"]

    ep, fields, _ = adapter.build_stirling_request("metadata", {"mode": "clear"}, [sample])
    assert ep == "/api/v1/misc/update-metadata"
    assert dict(fields)["deleteAll"] == "true"

    ep, fields, _ = adapter.build_stirling_request("flatten", {"scope": "forms"}, [sample])
    assert ep == "/api/v1/misc/flatten"
    assert dict(fields)["flattenOnlyForms"] == "true"

    ep, fields, _ = adapter.build_stirling_request("pdf_text", {"page_numbers": "all"}, [sample])
    assert ep == "/api/v1/convert/pdf/text"
    assert dict(fields)["outputFormat"] == "txt"


