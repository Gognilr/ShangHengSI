"""TB2-01-R2：跨端取消、实际派发顺序与断流后的回收。"""
from __future__ import annotations

import asyncio
import json
import shutil

from fastapi.testclient import TestClient

from toolbox.api.app import API_PREFIX, JOB_TOKEN_HEADER
from toolbox.api.limits import ToolboxLimits
from toolbox.api.tests.test_tb2_01_r1 import _build_multi_zone_env
from toolbox.api.tests.test_toolbox_api import _make_minimal_pdf, _make_png


def _submit(client, *, mixed=False):
    files = [("files", ("01.pdf", _make_minimal_pdf(2), "application/pdf"))]
    if mixed:
        files.append(("files", ("02.png", _make_png(), "image/png")))
    spec = dict(operation="mixed_merge" if mixed else "compress",
                file_count=len(files), total_bytes_estimate=4096)
    job = client.post(f"{API_PREFIX}/jobs", json=spec).json()
    jid = job["job_id"]
    path = f"{API_PREFIX}/jobs/{jid}"
    headers = {JOB_TOKEN_HEADER: job["job_token"]}
    assert client.post(path + "/input", headers=headers, files=files).status_code == 200
    return jid, path, headers


def test_cancel_needs_own_step_receipt_even_after_loss_and_expiry(tmp_path):
    clock, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    pdf.auto_claim_to_work = True
    with TestClient(app) as client:
        jid, path, headers = _submit(client, mixed=True)
        sub = pdf.submitted[0]["job_id"]
        marker = zones["pdf"] / "in" / f"{sub}.cancel"
        assert client.delete(path, headers=headers).status_code == 202
        pdf.healthy = False
        clock.advance(901)
        assert client.delete(path, headers=headers).status_code == 202
        assert marker.exists() and app.state.job_manager._active_job_id == jid
        # 工作目录消失、别区同名回执和不符的步骤均不证明已经停止。
        shutil.rmtree(zones["pdf"] / "work" / sub)
        (zones["ocr"] / "ready" / f"{sub}.cancelled").touch()
        pdf.finish_job(sub, _make_minimal_pdf(1))
        meta = zones["pdf"] / "ready" / sub / "result.json"
        data = json.loads(meta.read_bytes())
        meta.write_text(json.dumps(dict(data, job_id=sub, step=2)))
        assert client.get(path, headers=headers).json()["status"] == "cancelling"
        meta.write_text(json.dumps(dict(data, job_id=sub, step=1)))
        state = client.get(path, headers=headers).json()
        assert state["status"] == "cancelled" and state["cleanup_confirmed"]
        assert not marker.exists() and len(pdf.submitted) == 1


def test_delete_wins_over_pending_merge_and_unclaimed_work(tmp_path):
    _, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    with TestClient(app) as client:
        _, path, headers = _submit(client, mixed=True)
        sub = pdf.submitted[0]["job_id"]
        (zones["pdf"] / "in" / sub).rename(zones["pdf"] / "work" / sub)
        pdf.finish_job(sub, _make_minimal_pdf(1))
        # DELETE 进锁后不能先 tick 消费转换结果，继而触发合并。
        assert client.delete(path, headers=headers).json()["cleanup_confirmed"]
        assert len(pdf.submitted) == 1
        jid, path, headers = _submit(client)
        assert (zones["pdf"] / "in" / jid).is_dir()
        assert client.delete(path, headers=headers).json()["cleanup_confirmed"]
        assert not app.state.cleanup_manager.has_any_job_artifacts(jid)


def test_lost_receipt_requires_worker_to_confirm_idle(tmp_path):
    from toolbox.pdf.adapter import process_job_dir

    clock, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    pdf.auto_claim_to_work = True
    with TestClient(app) as client:
        jid, path, headers = _submit(client)
        assert client.delete(path, headers=headers).status_code == 202
        clock.advance(31)
        assert client.delete(path, headers=headers).status_code == 202
        probe = app.state.job_manager._jobs[jid].stop_probe
        assert probe and probe != jid
        assert not list((zones["pdf"] / "in" / probe).iterdir())
        process_job_dir(zones["pdf"], probe)
        assert client.get(path, headers=headers).json()["cleanup_confirmed"]
        assert not app.state.cleanup_manager.has_any_job_artifacts(jid)
        assert not app.state.cleanup_manager.has_any_job_artifacts(probe)


def test_temp_budget_includes_manifest_and_can_reapply(tmp_path):
    pdf = _make_minimal_pdf(2)
    limits = ToolboxLimits(spool_run_bytes=len(pdf) + 10)
    _, _, _, _, _, app = _build_multi_zone_env(tmp_path, limits=limits)
    with TestClient(app) as client:
        spec = dict(operation="compress", file_count=1, total_bytes_estimate=len(pdf))
        job = client.post(f"{API_PREFIX}/jobs", json=spec).json()
        jid = job["job_id"]
        r = client.post(f"{API_PREFIX}/jobs/{jid}/input", headers={JOB_TOKEN_HEADER: job["job_token"]},
                        files=[("files", ("01.pdf", pdf, "application/pdf"))])
        assert r.status_code == 503 and r.json()["error"]["code"] == "spool_full"
        assert not app.state.cleanup_manager.has_any_job_artifacts(jid)
        assert client.post(f"{API_PREFIX}/jobs", json=spec).json()["status"] == "upload_ready"


def test_stream_send_error_closes_before_cleanup_and_retries(tmp_path, monkeypatch):
    _, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    with TestClient(app) as client:
        jid, path, headers = _submit(client)
        pdf.finish_job(jid, _make_minimal_pdf(1))
        assert client.get(path, headers=headers).json()["status"] == "ready"
        manager = app.state.job_manager
        cleanup = app.state.cleanup_manager
        original = cleanup._safe_remove
        fail = True
        ready = zones["api"] / "ready" / jid

        def remove(target):
            if fail and target == ready:
                return False
            return original(target)

        monkeypatch.setattr(cleanup, "_safe_remove", remove)
        request = client.build_request("GET", path + "/result", headers=headers)

        async def receive():
            await asyncio.Event().wait()

        interrupted = []

        async def send(message):
            if message["type"] == "http.response.body":
                assert manager._jobs[jid].downloading and ready.exists()
                interrupted.append(True)
                raise BrokenPipeError()

        async def interrupt():
            try:
                await app({"type": "http", "asgi": {"spec_version": "2.4"},
                           "method": "GET", "scheme": "http", "path": request.url.path,
                           "query_string": b"", "headers": [(k.lower(), v) for k, v in request.headers.raw]},
                          receive, send)
            except Exception:
                pass  # ASGI 可上抛断流异常，后置状态必须一致。
            assert interrupted
            assert not manager._jobs[jid].downloading
            assert manager._jobs[jid].status == "cleanup_failed" and cleanup.degraded

        asyncio.run(interrupt())
        assert client.get(path + "/result", headers=headers).status_code == 409
        fail = False
        manager.tick()
        assert not ready.exists() and not manager._ready_job_ids
        assert not cleanup.degraded
        state = client.get(path, headers=headers).json()
        assert state["status"] == "cleaned" and state["cleanup_confirmed"]
