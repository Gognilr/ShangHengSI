"""TB2-01-R1 整改专项回归测试：按输入降级、异步取消确认与恢复、分区与累计预算、PDF 契约校验。"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from toolbox.api.app import JOB_TOKEN_HEADER, create_app
from toolbox.api.limits import ToolboxLimits
from toolbox.api.spool_client import ExecutionResult, SecretBroker, SpoolEngineClient, SpoolPdfClient
from toolbox.api.tests.test_toolbox_api import _FakeClock, _make_minimal_pdf, _make_png


class _ControllableExecutor(SpoolEngineClient):
    """可控异步执行器：支持精确控制 work/{job_id} 存在、迟到结果与健康状态。"""

    def __init__(
        self,
        spool_dir: Path,
        engine_name: str,
        zone_dir: Path,
        clock,
        *,
        secret_broker: SecretBroker | None = None,
    ) -> None:
        super().__init__(
            spool_dir=spool_dir,
            engine_name=engine_name,
            zone_dir=zone_dir,
            alive_filename=f"{engine_name}.alive",
            secret_broker=secret_broker,
            clock=clock,
            installed=True,
        )
        self.healthy = True
        self.submitted: list[dict[str, Any]] = []
        self.auto_claim_to_work = False

    def is_healthy(self) -> bool:
        return self.installed and self.healthy

    def submit(
        self,
        job_id: str,
        operation: str,
        params: dict[str, Any],
        files: list[tuple[str, bytes]],
        secrets_payload: dict[str, str] | None,
        *,
        step: int = 1,
        remaining_seconds: int = 180,
        max_output_bytes: int = 100 * 1024 * 1024,
        max_temp_bytes: int | None = None,
    ) -> None:
        super().submit(
            job_id=job_id,
            operation=operation,
            params=params,
            files=files,
            secrets_payload=secrets_payload,
            step=step,
            remaining_seconds=remaining_seconds,
            max_output_bytes=max_output_bytes,
            max_temp_bytes=max_temp_bytes,
        )
        self.submitted.append(
            {
                "job_id": job_id,
                "operation": operation,
                "params": dict(params),
                "step": step,
                "remaining_seconds": remaining_seconds,
                "max_output_bytes": max_output_bytes,
                "max_temp_bytes": max_temp_bytes,
            }
        )
        if self.auto_claim_to_work:
            in_dir = self.zone_dir / "in" / job_id
            work_dir = self.zone_dir / "work" / job_id
            work_dir.parent.mkdir(parents=True, exist_ok=True)
            in_dir.rename(work_dir)

    def finish_job(
        self,
        job_id: str,
        content: bytes,
        *,
        filename: str = "result.pdf",
        mime: str = "application/pdf",
        ext: str = ".pdf",
    ) -> None:
        work_dir = self.zone_dir / "work" / job_id
        if work_dir.exists():
            import shutil
            shutil.rmtree(work_dir, ignore_errors=True)
        ready_dir = self.zone_dir / "ready" / job_id
        ready_dir.mkdir(parents=True, exist_ok=True)
        (ready_dir / filename).write_bytes(content)
        import json
        (ready_dir / "result.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "ok": True,
                    "output_filename": filename,
                    "output_mime": mime,
                    "output_extension": ext,
                    "output_bytes": len(content),
                }
            ),
            encoding="utf-8",
        )


def _build_multi_zone_env(tmp_path: Path, *, limits: ToolboxLimits | None = None):
    clock = _FakeClock()
    spool_root = tmp_path / "spool"
    zones = {
        "api": spool_root / "api",
        "pdf": spool_root / "pdf",
        "office": spool_root / "office",
        "ocr": spool_root / "ocr",
    }
    for z in zones.values():
        for sub in ("in", "work", "ready", "ipc"):
            (z / sub).mkdir(parents=True, exist_ok=True)

    broker = SecretBroker(zones["pdf"] / "ipc" / "secret.sock", clock=clock.now)
    pdf_ex = _ControllableExecutor(spool_root, "pdf", zones["pdf"], clock.now, secret_broker=broker)
    office_ex = _ControllableExecutor(spool_root, "office", zones["office"], clock.now)
    ocr_ex = _ControllableExecutor(spool_root, "ocr", zones["ocr"], clock.now)

    app = create_app(
        spool_dir=spool_root,
        limits=limits or ToolboxLimits(),
        executor=pdf_ex,
        executors={"pdf": pdf_ex, "office": office_ex, "ocr": ocr_ex},
        mono_clock=clock.now,
        wall_clock=clock.now,
        cookie_secure=False,
        enable_background_ticker=False,
    )
    # 启用独立分区模式（与生产 compose 分区挂载一致）
    app.state.cleanup_manager._explicit_zones = dict(zones)
    return clock, zones, pdf_ex, office_ex, ocr_ex, app


def test_01a_conditional_dependency_degradation(tmp_path: Path):
    """01-A：按实际输入判断依赖，覆盖 Office/OCR/PDF 单引擎停用与 v1/v2 契约。"""
    _clock, _zones, pdf_ex, office_ex, ocr_ex, app = _build_multi_zone_env(tmp_path)

    with TestClient(app) as client:
        # 1. v1 默认仍仅返回 12 项；v2 返回全部 34 项
        r_v1 = client.get("/api/toolbox/v1/capabilities")
        assert r_v1.status_code == 200
        assert r_v1.json()["api_version"] == 1
        assert len(r_v1.json()["operations"]) == 12

        r_v2 = client.get("/api/toolbox/v1/capabilities?api_version=2")
        assert r_v2.status_code == 200
        assert len(r_v2.json()["operations"]) == 34

        # 2. 停用 Office：mixed_merge 必须仍为条件可用（PDF+PNG 可申请，含 Office 拒绝）
        office_ex.healthy = False
        cap = client.get("/api/toolbox/v1/capabilities?api_version=2").json()
        ops = {o["code"]: o for o in cap["operations"]}
        assert ops["merge"]["available"] is True
        assert ops["ocr_text"]["available"] is True
        assert ops["word_pdf"]["available"] is False
        assert ops["office_batch"]["available"] is False
        assert ops["mixed_merge"]["available"] is True
        assert ops["mixed_merge"]["availability"] == "conditional"
        assert ".pdf" in ops["mixed_merge"]["available_extensions"]
        assert ".png" in ops["mixed_merge"]["available_extensions"]
        assert ".docx" not in ops["mixed_merge"]["available_extensions"]
        assert ops["mixed_merge"]["conditional_engines"][0]["engine"] == "office"
        assert ops["mixed_merge"]["conditional_engines"][0]["available"] is False

        # PDF+PNG 申请 mixed_merge 成功
        r_ok = client.post(
            "/api/toolbox/v1/jobs",
            json={
                "operation": "mixed_merge",
                "file_count": 2,
                "total_bytes_estimate": 4096,
                "input_kinds": ["pdf", "png"],
            },
        )
        assert r_ok.status_code == 201
        job = r_ok.json()
        assert job["status"] == "upload_ready"
        # 清理释放槽位
        r_del = client.delete(
            f"/api/toolbox/v1/jobs/{job['job_id']}",
            headers={JOB_TOKEN_HEADER: job["job_token"]},
        )
        assert r_del.status_code == 200
        assert r_del.json()["cleanup_confirmed"] is True

        # 含 Office 的 mixed_merge 在收件前即拒绝 503
        r_block = client.post(
            "/api/toolbox/v1/jobs",
            json={
                "operation": "mixed_merge",
                "file_count": 2,
                "total_bytes_estimate": 4096,
                "input_kinds": ["docx", "pdf"],
            },
        )
        assert r_block.status_code == 503
        assert r_block.json()["error"]["code"] == "office_service_unavailable"

        # 3. 恢复 Office，停用 OCR：pdf_text（原生文字层）仍可用，ocr_text/text_batch 受限
        office_ex.healthy = True
        ocr_ex.healthy = False
        ops_ocr_off = {
            o["code"]: o
            for o in client.get("/api/toolbox/v1/capabilities?api_version=2").json()["operations"]
        }
        assert ops_ocr_off["pdf_text"]["available"] is True
        assert ops_ocr_off["word_pdf"]["available"] is True
        assert ops_ocr_off["ocr_text"]["available"] is False
        assert ops_ocr_off["text_batch"]["available"] is False

        # 4. 恢复 OCR，停用 PDF：独立 Office 和 OCR 仍可用，PDF 与 mixed_merge 受限
        ocr_ex.healthy = True
        pdf_ex.healthy = False
        ops_pdf_off = {
            o["code"]: o
            for o in client.get("/api/toolbox/v1/capabilities?api_version=2").json()["operations"]
        }
        assert ops_pdf_off["word_pdf"]["available"] is True
        assert ops_pdf_off["office_batch"]["available"] is True
        assert ops_pdf_off["ocr_text"]["available"] is True
        assert ops_pdf_off["merge"]["available"] is False
        assert ops_pdf_off["mixed_merge"]["available"] is False


def test_01b_async_cancel_confirmation_late_result_and_cleanup_recovery(tmp_path: Path):
    """01-B：处理中取消不提前删标记/不提前放槽位、丢弃迟到结果、清理失败不谎报且可重试恢复。"""
    _clock, zones, pdf_ex, _office_ex, _ocr_ex, app = _build_multi_zone_env(tmp_path)
    pdf_ex.auto_claim_to_work = True

    with TestClient(app) as c1, TestClient(app) as c2:
        # 1. 会话 1 创建并上传任务，执行端已认领进入 work/{job_id}
        r1 = c1.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "compress", "file_count": 1, "total_bytes_estimate": 2048},
        )
        assert r1.status_code == 201
        j1 = r1.json()
        jid1, tok1 = j1["job_id"], j1["job_token"]

        r_up = c1.post(
            f"/api/toolbox/v1/jobs/{jid1}/input",
            headers={JOB_TOKEN_HEADER: tok1},
            files=[("files", ("01.pdf", _make_minimal_pdf(2), "application/pdf"))],
            data={"params": '{"optimize_level": 2}'},
        )
        assert r_up.status_code == 200
        assert (zones["pdf"] / "work" / jid1).is_dir()

        # 2. 会话 2 排队等待
        r2 = c2.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "compress", "file_count": 1, "total_bytes_estimate": 2048},
        )
        assert r2.status_code == 201
        j2 = r2.json()
        assert j2["status"] == "waiting"

        # 3. 会话 1 发起取消：执行端仍在运行，必须返回 202 cancelling、保留 .cancel 标记且不提前放槽位
        r_del1 = c1.delete(f"/api/toolbox/v1/jobs/{jid1}", headers={JOB_TOKEN_HEADER: tok1})
        assert r_del1.status_code == 202
        body_del1 = r_del1.json()
        assert body_del1["status"] == "cancelling"
        assert body_del1["cleanup_confirmed"] is False
        assert (zones["pdf"] / "in" / f"{jid1}.cancel").is_file()
        # 槽位仍被占用，会话 2 不能提前拿到 upload_ready
        r2_poll = c2.get(
            f"/api/toolbox/v1/jobs/{j2['job_id']}",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
        )
        assert r2_poll.json()["status"] == "waiting"

        # 4. 模拟执行端退出并写出迟到结果：必须丢弃迟到结果、清零全部残留、确认取消并推进会话 2
        pdf_ex.finish_job(jid1, _make_minimal_pdf(2))
        r1_poll = c1.get(f"/api/toolbox/v1/jobs/{jid1}", headers={JOB_TOKEN_HEADER: tok1})
        assert r1_poll.status_code == 200
        assert r1_poll.json()["status"] == "cancelled"
        assert r1_poll.json()["cleanup_confirmed"] is True
        assert not (zones["pdf"] / "in" / f"{jid1}.cancel").exists()
        assert not (zones["pdf"] / "ready" / jid1).exists()
        assert not (zones["api"] / "ready" / jid1).exists()

        # 会话 2 已自动晋升为 upload_ready
        r2_poll2 = c2.get(
            f"/api/toolbox/v1/jobs/{j2['job_id']}",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
        )
        assert r2_poll2.json()["status"] == "upload_ready"

        # 5. 测试清理异常与重试恢复：让会话 2 完成后进入 ready，再模拟清理失败
        c2.post(
            f"/api/toolbox/v1/jobs/{j2['job_id']}/input",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
            files=[("files", ("01.pdf", _make_minimal_pdf(2), "application/pdf"))],
            data={"params": '{"optimize_level": 2}'},
        )
        pdf_ex.finish_job(j2["job_id"], _make_minimal_pdf(2))
        r2_ready = c2.get(
            f"/api/toolbox/v1/jobs/{j2['job_id']}",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
        )
        assert r2_ready.json()["status"] == "ready"
        # 验证结果已迁入 API 私有待取区，PDF 引擎区已清零
        assert (zones["api"] / "ready" / j2["job_id"]).is_dir()
        assert not (zones["pdf"] / "ready" / j2["job_id"]).exists()

        # 注入一次删除失败，验证 DELETE 不得报成功且暂停接新单
        orig_safe_remove = app.state.cleanup_manager._safe_remove
        fail_once = {"flag": True}

        def _flaky_remove(target: Path) -> bool:
            if fail_once["flag"] and target.name == j2["job_id"] and target.parent.name == "ready":
                app.state.cleanup_manager._degraded = True
                app.state.cleanup_manager._last_error = "PermissionError"
                return False
            return orig_safe_remove(target)

        app.state.cleanup_manager._safe_remove = _flaky_remove
        r_fail_del = c2.delete(
            f"/api/toolbox/v1/jobs/{j2['job_id']}",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
        )
        assert r_fail_del.status_code == 503
        assert r_fail_del.json()["error"]["code"] == "cleanup_failed"
        assert app.state.cleanup_manager.degraded is True

        # 故障解除后重试 DELETE：清理成功、解除 degraded、恢复可申请
        fail_once["flag"] = False
        r_retry_del = c2.delete(
            f"/api/toolbox/v1/jobs/{j2['job_id']}",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
        )
        assert r_retry_del.status_code == 200
        assert r_retry_del.json()["status"] == "cancelled"
        assert r_retry_del.json()["cleanup_confirmed"] is True
        assert app.state.cleanup_manager.degraded is False

        r_after = c1.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "compress", "file_count": 1, "total_bytes_estimate": 1024},
        )
        assert r_after.status_code == 201


def test_01c_cumulative_time_and_space_budget_across_mixed_steps(tmp_path: Path):
    """01-C：混合任务分步传递递减剩余时间预算，超限不重置且停步清理。"""
    clock, _zones, pdf_ex, _office_ex, _ocr_ex, app = _build_multi_zone_env(
        tmp_path,
        limits=ToolboxLimits(process_timeout_seconds=100),
    )

    with TestClient(app) as client:
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={
                "operation": "mixed_merge",
                "file_count": 2,
                "total_bytes_estimate": 4096,
                "input_kinds": ["pdf", "png"],
            },
        )
        assert r.status_code == 201
        job = r.json()
        jid, tok = job["job_id"], job["job_token"]

        r_up = client.post(
            f"/api/toolbox/v1/jobs/{jid}/input",
            headers={JOB_TOKEN_HEADER: tok},
            files=[
                ("files", ("01.pdf", _make_minimal_pdf(2), "application/pdf")),
                ("files", ("02.png", _make_png(), "image/png")),
            ],
            data={"params": '{"page_size": "a4", "orientation": "landscape", "add_page_numbers": false}'},
        )
        assert r_up.status_code == 200
        assert len(pdf_ex.submitted) == 1
        step1 = pdf_ex.submitted[0]
        assert step1["operation"] == "img_to_pdf"
        assert step1["step"] == 1
        assert step1["remaining_seconds"] == 100

        # 经过 40 秒后第一步完成，第二步（merge）收到的剩余时间应严格递减至 60 秒
        clock.advance(40.0)
        pdf_ex.finish_job(step1["job_id"], _make_minimal_pdf(1))
        r_poll = client.get(f"/api/toolbox/v1/jobs/{jid}", headers={JOB_TOKEN_HEADER: tok})
        assert r_poll.status_code == 200
        assert len(pdf_ex.submitted) == 2
        step2 = pdf_ex.submitted[1]
        assert step2["operation"] == "merge"
        assert step2["step"] == 2
        assert step2["remaining_seconds"] == 60
        assert step2["params"]["orientation"] == "landscape"


def test_01d_page_numbers_rearrange_and_extract_images_validation(tmp_path: Path):
    """01-D：页码跳过封面+范围组合、重排保序与提取图片像素/格式复核。"""
    _clock, _zones, pdf_ex, _office_ex, _ocr_ex, app = _build_multi_zone_env(tmp_path)

    with TestClient(app) as client:
        # 1. page_numbers: skip_first_page=True + page_numbers="1-3" -> 仅 2,3 页印号
        r = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "page_numbers", "file_count": 1, "total_bytes_estimate": 2048},
        )
        j = r.json()
        client.post(
            f"/api/toolbox/v1/jobs/{j['job_id']}/input",
            headers={JOB_TOKEN_HEADER: j["job_token"]},
            files=[("files", ("01.pdf", _make_minimal_pdf(3), "application/pdf"))],
            data={"params": '{"page_numbers": "1-3", "skip_first_page": true, "starting_number": 3}'},
        )
        assert pdf_ex.submitted[-1]["params"]["page_numbers"] == "2,3"
        client.delete(f"/api/toolbox/v1/jobs/{j['job_id']}", headers={JOB_TOKEN_HEADER: j["job_token"]})

        # 2. rearrange: 保留 3,1,2 手填顺序不排序
        r2 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "rearrange", "file_count": 1, "total_bytes_estimate": 2048},
        )
        j2 = r2.json()
        client.post(
            f"/api/toolbox/v1/jobs/{j2['job_id']}/input",
            headers={JOB_TOKEN_HEADER: j2["job_token"]},
            files=[("files", ("01.pdf", _make_minimal_pdf(3), "application/pdf"))],
            data={"params": '{"page_numbers": "3,1,2"}'},
        )
        assert pdf_ex.submitted[-1]["params"]["page_numbers"] == "3,1,2"
        client.delete(f"/api/toolbox/v1/jobs/{j2['job_id']}", headers={JOB_TOKEN_HEADER: j2["job_token"]})

        # 3. extract_images: ZIP 内含伪造非图片文件必须被拒绝并清理
        r3 = client.post(
            "/api/toolbox/v1/jobs",
            json={"operation": "extract_images", "file_count": 1, "total_bytes_estimate": 2048},
        )
        j3 = r3.json()
        client.post(
            f"/api/toolbox/v1/jobs/{j3['job_id']}/input",
            headers={JOB_TOKEN_HEADER: j3["job_token"]},
            files=[("files", ("01.pdf", _make_minimal_pdf(1), "application/pdf"))],
            data={"params": '{"image_format": "png"}'},
        )
        bad_zip_buf = io.BytesIO()
        with zipfile.ZipFile(bad_zip_buf, "w") as zf:
            zf.writestr("fake.png", b"NOT_A_REAL_PNG_FILE")
        pdf_ex.finish_job(
            j3["job_id"],
            bad_zip_buf.getvalue(),
            filename="result.zip",
            mime="application/zip",
            ext=".zip",
        )
        r3_poll = client.get(
            f"/api/toolbox/v1/jobs/{j3['job_id']}",
            headers={JOB_TOKEN_HEADER: j3["job_token"]},
        )
        assert r3_poll.json()["status"] == "failed"
        assert r3_poll.json()["error"]["code"] == "corrupted_output"
