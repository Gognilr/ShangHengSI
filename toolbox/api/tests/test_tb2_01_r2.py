"""TB2-01-R2：跨端取消、实际派发顺序与断流后的回收。"""
from __future__ import annotations

import asyncio
import errno
import json
import shutil
from pathlib import Path

import pytest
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


def test_stop_retries_lost_acks_without_releasing_or_accumulating(tmp_path, monkeypatch):
    from toolbox.pdf.adapter import _pick_next_job, process_job_dir

    clock, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    zone = zones["pdf"]
    manager, cleanup = app.state.job_manager, app.state.cleanup_manager
    with TestClient(app) as a, TestClient(app) as b:
        jid, path, headers = _submit(a)
        job = manager._jobs[jid]
        real_rename, real_write = Path.rename, Path.write_text
        faults = 0

        def cancel_on_claim(self, dst):
            result = real_rename(self, dst)
            if self == zone / "in" / jid and dst == zone / "work" / jid:
                assert a.delete(path, headers=headers).status_code == 202
            return result

        def lose_ack(self, *args, **kwargs):
            nonlocal faults
            result = real_write(self, *args, **kwargs)
            if self.parent == zone / "ready" and self.name.endswith(".cancelled.tmp"):
                faults += 1
                raise OSError(errno.EIO, "保留未发布的临时回执")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(Path, "rename", cancel_on_claim)
            patch.setattr(Path, "write_text", lose_ack)
            process_job_dir(zone, jid)
            assert faults == 1 and not (zone / "work" / jid).exists()
            pdf.healthy = False
            clock.advance(901)
            manager.tick()
            assert _pick_next_job(zone) is None and manager._active_job_id == jid
            pdf.healthy = True
            waiting = b.post(f"{API_PREFIX}/jobs", json=dict(
                operation="compress", file_count=1, total_bytes_estimate=4096)).json()
            assert waiting["status"] == "waiting"
            other = manager._jobs[waiting["job_id"]]
            manager.tick()
            for count in range(1, 7):
                probe = _pick_next_job(zone)
                assert probe and probe != jid and not list((zone / "in" / probe).iterdir())
                assert (zone / "in" / f"{probe}.cancel").is_file()
                process_job_dir(zone, probe)
                assert faults == count + 1
                # 高频轮询不触发重发，临时回执、健康和空工作区均不放槽。
                for _ in range(3):
                    manager.tick()
                assert _pick_next_job(zone) is None
                assert manager._active_job_id == jid and not job.cleanup_confirmed
                assert other.status == "waiting" and not other.input_bytes
                assert (zone / "in" / f"{jid}.cancel").is_file()
                assert len(job.sub_job_ids) <= 2
                assert len(list((zone / "in").glob("*.cancel"))) <= 3
                assert len(list((zone / "ready").iterdir())) <= 3
                clock.advance(5)
                assert a.delete(path, headers=headers).status_code == 202

        probe = _pick_next_job(zone)
        assert probe
        process_job_dir(zone, probe)
        ack = zone / "ready" / f"{probe}.cancelled"
        assert ack.is_file()
        with monkeypatch.context() as patch:
            remove = cleanup._safe_remove
            patch.setattr(cleanup, "_safe_remove", lambda p: False if p == ack else remove(p))
            assert a.delete(path, headers=headers).status_code == 503
            assert cleanup.degraded and ack.exists() and not job.cleanup_confirmed
            assert manager._active_job_id == jid and other.status == "waiting"
        state = a.get(path, headers=headers).json()
        assert state["status"] == "cancelled" and state["cleanup_confirmed"]
        assert not cleanup.degraded and not job.sub_job_ids
        assert manager._active_job_id == other.job_id and other.status == "upload_ready"
        assert not any(p for root in zones.values() for name in ("in", "work", "ready")
                       for p in (root / name).iterdir())
        assert b.delete(f"{API_PREFIX}/jobs/{other.job_id}", headers={
            JOB_TOKEN_HEADER: waiting["job_token"]}).json()["cleanup_confirmed"]


def test_stop_probe_request_write_failure_is_bounded_and_recoverable(tmp_path, monkeypatch):
    from toolbox.pdf.adapter import _pick_next_job, process_job_dir

    clock, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    zone = zones["pdf"]
    manager = app.state.job_manager
    pdf.auto_claim_to_work = True
    with TestClient(app) as client:
        jid, path, headers = _submit(client)
        assert client.delete(path, headers=headers).status_code == 202
        attempts = 0
        mkdir = Path.mkdir

        def fail_after_marker(self, *args, **kwargs):
            nonlocal attempts
            if self.parent == zone / "in":
                attempts += 1
                raise OSError(errno.EIO, "探针目录暂不可写")
            return mkdir(self, *args, **kwargs)

        clock.advance(31)
        with monkeypatch.context() as patch:
            patch.setattr(Path, "mkdir", fail_after_marker)
            for count in range(1, 5):
                assert client.delete(path, headers=headers).status_code == 503
                for _ in range(3):
                    manager.tick()
                assert attempts == count and app.state.cleanup_manager.degraded
                assert len(manager._jobs[jid].sub_job_ids) == 1
                assert len(list((zone / "in").glob("*.cancel"))) == 2
                assert manager._active_job_id == jid and not manager._jobs[jid].cleanup_confirmed
                clock.advance(5)
        manager.tick()
        probe = _pick_next_job(zone)
        assert probe
        process_job_dir(zone, probe)
        assert client.get(path, headers=headers).json()["cleanup_confirmed"]
        assert not app.state.cleanup_manager.degraded and manager._active_job_id is None
        assert not list((zone / "in").iterdir())


@pytest.mark.parametrize("claimed", [False, True])
def test_late_stop_ack_must_not_race_replacement_claim(tmp_path, monkeypatch, claimed):
    from toolbox.pdf.adapter import _pick_next_job

    clock, zones, pdf, _, _, app = _build_multi_zone_env(tmp_path)
    pdf.auto_claim_to_work = True
    manager, zone = app.state.job_manager, zones["pdf"]
    with TestClient(app) as client:
        jid, path, headers = _submit(client)
        assert client.delete(path, headers=headers).status_code == 202
        clock.advance(31)
        manager.tick()
        first = _pick_next_job(zone)
        assert first
        # 模拟先清 work、再发应答的执行器，暂停在两步之间。
        (zone / "in" / first).rename(zone / "work" / first)
        (zone / "work" / first).rmdir()
        clock.advance(5)
        manager.tick()
        retry = _pick_next_job(zone)
        assert retry and retry != first
        clock.advance(901)
        manager.tick()
        assert len([p for p in (zone / "in").iterdir() if p.is_dir()]) == 1
        assert manager._active_job_id == jid
        (zone / "ready" / f"{first}.cancelled").touch()
        if claimed:
            # 在 API 尝试撤回重试探针的一瞬让执行器先领取。
            rename = Path.rename
            work = zone / "work" / retry

            def claim_first(self, dst):
                if self == zone / "in" / retry:
                    rename(self, work)
                return rename(self, dst)

            monkeypatch.setattr(Path, "rename", claim_first)
            assert client.delete(path, headers=headers).status_code == 202
            assert work.is_dir() and manager._active_job_id == jid
            (zone / "ready" / f"{retry}.cancelled").touch()
            assert client.delete(path, headers=headers).status_code == 202
            work.rmdir()
        assert client.delete(path, headers=headers).json()["cleanup_confirmed"]
        assert manager._active_job_id is None
        assert not any(app.state.cleanup_manager.has_any_job_artifacts(p) for p in (jid, first, retry))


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
