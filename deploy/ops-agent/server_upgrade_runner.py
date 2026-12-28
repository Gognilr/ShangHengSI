#!/usr/bin/env python3
"""内网固定目录服务器升级执行器（纯标准库，无签名与 PVE 门禁）。

监听 /data/apps/aireview/.ops-socket/server-upgrade.sock，只消费
/data/apps/aireview/server-staging/ 中的发布包并调用包内 scripts/upgrade.sh。
"""
import grp
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

DEPLOY_DIR = Path(os.environ.get("AIREVIEW_DEPLOY_DIR", "/data/apps/aireview"))
STAGING_DIR = DEPLOY_DIR / "server-staging"
SOCKET_PATH = Path(os.environ.get("AIREVIEW_UPGRADE_SOCK", str(DEPLOY_DIR / ".ops-socket" / "server-upgrade.sock")))
WORK_ROOT = Path(os.environ.get("AIREVIEW_UPGRADE_WORK", "/data/aireview-updates"))
JOBS_FILE = WORK_ROOT / "server-upgrade-jobs.json"

_VER = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})(?:-rc[1-9][0-9]{0,5})?"
_ARCHIVE_RE = re.compile(rf"^aireview-({_VER})(?:-from-({_VER}))?\.tar\.gz$")
_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_FRAME = 64 * 1024

_LOCK = threading.Lock()
_JOBS: list[dict] = []


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _installed_version() -> str:
    env_file = DEPLOY_DIR / ".env"
    if not env_file.is_file():
        return ""
    value = ""
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if line.startswith("APP_VERSION="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        return ""
    return value


def _load_jobs() -> None:
    global _JOBS
    if not JOBS_FILE.is_file():
        _JOBS = []
        return
    try:
        data = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            changed = False
            for item in data:
                if isinstance(item, dict) and item.get("state") == "running":
                    item["state"] = "interrupted"
                    item["message"] = "升级执行器重启，原任务状态未确认，请核对当前服务器版本"
                    item["finished_at"] = _now_iso()
                    changed = True
            _JOBS = data[:20]
            if changed:
                _save_jobs()
    except (OSError, ValueError):
        _JOBS = []


def _save_jobs() -> None:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = WORK_ROOT / f".jobs-{os.getpid()}-{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(_JOBS[:20], ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, JOBS_FILE)


def _find_job(job_id: str) -> dict | None:
    for item in _JOBS:
        if item.get("job_id") == job_id:
            return item
    return None


def _update_job(job_id: str, **fields) -> None:
    with _LOCK:
        job = _find_job(job_id)
        if job is not None:
            job.update(fields)
            _save_jobs()


def _version_key(version: str) -> tuple[int, int, int, int, int]:
    base, _, rc = version.partition("-rc")
    major, minor, patch = (int(x) for x in base.split("."))
    return (major, minor, patch, 0 if rc else 1, int(rc) if rc else 0)


def _cleanup_old_server_archives(current_version: str) -> None:
    """升级成功后自动清理 server-staging 中 <= 当前运行版本的旧升级包，避免持续堆积磁盘。"""
    if not re.fullmatch(_VER, current_version or "") or not STAGING_DIR.is_dir():
        return
    cutoff = _version_key(current_version)
    for entry in STAGING_DIR.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        matched = _ARCHIVE_RE.fullmatch(entry.name)
        if not matched:
            continue
        if _version_key(matched.group(1)) <= cutoff:
            try:
                entry.unlink()
            except OSError:
                pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _run_upgrade(job_id: str, filename: str, expected_sha: str, from_ver: str, to_ver: str) -> None:
    work_dir = WORK_ROOT / f"work-{job_id}"
    release_dir = work_dir / "release"
    archive = STAGING_DIR / filename
    try:
        _update_job(job_id, stage="正在核对发布包完整性…")
        if archive.is_symlink() or not archive.is_file():
            raise RuntimeError("发布包已不存在，请重新确认目录文件")
        actual_sha = _sha256_file(archive)
        if actual_sha != expected_sha:
            raise RuntimeError("发布包内容已变化，请刷新目录后重新升级")

        _update_job(job_id, stage="正在解包发布文件…")
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
        release_dir.mkdir(parents=True, exist_ok=True)
        unpack = subprocess.run(
            ["tar", "-xzf", str(archive), "-C", str(release_dir), "--strip-components=1", "--no-same-owner"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=600,
        )
        if unpack.returncode != 0:
            err = (unpack.stdout or "").strip().splitlines()[-1:] or ["解包失败"]
            raise RuntimeError(f"解包失败：{err[0][:200]}")

        script = release_dir / "scripts" / "upgrade.sh"
        if not script.is_file():
            raise RuntimeError("发布包缺少 scripts/upgrade.sh")

        _update_job(job_id, stage="正在执行升级前备份、导入镜像并切换版本…")
        env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/root",
            "LANG": "C.UTF-8",
        }
        proc = subprocess.Popen(
            ["/bin/bash", str(script), "--target", str(DEPLOY_DIR), "--yes"],
            cwd=str(release_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        tail: list[str] = []
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            tail.append(line)
            if len(tail) > 20:
                tail.pop(0)
            if "备份成功" in line:
                _update_job(job_id, stage=f"{line}，正在导入镜像并切换服务…")
            elif "升级完成" in line:
                _update_job(job_id, stage=line)
        rc = proc.wait(timeout=3600)
        if rc != 0:
            reason = next((x for x in reversed(tail) if "错误" in x or "失败" in x), tail[-1] if tail else f"退出码 {rc}")
            raise RuntimeError(reason[:300])

        new_ver = _installed_version() or to_ver
        _cleanup_old_server_archives(new_ver)
        _update_job(
            job_id,
            state="succeeded",
            stage="升级完成",
            to_version=new_ver,
            message=f"升级完成：V{from_ver} → V{new_ver}（旧镜像与升级前备份均已保留）",
            finished_at=_now_iso(),
        )
        shutil.rmtree(work_dir, ignore_errors=True)
    except Exception as exc:
        _update_job(
            job_id,
            state="failed",
            stage="升级失败",
            message=str(exc)[:300] or "升级执行失败，请检查服务器日志",
            finished_at=_now_iso(),
        )


def _handle(req: dict) -> dict:
    action = req.get("action")
    if action == "ping":
        return {"ok": True, "installed_version": _installed_version()}

    if action == "status":
        job_id = req.get("job_id")
        with _LOCK:
            if job_id:
                job = _find_job(str(job_id))
                if job is None:
                    return {"ok": False, "code": "NOT_FOUND", "message": "未找到该升级任务"}
                return {"ok": True, "job": dict(job)}
            active = next((dict(j) for j in _JOBS if j.get("state") == "running"), None)
            return {
                "ok": True,
                "installed_version": _installed_version(),
                "active_job": active,
                "items": [dict(j) for j in _JOBS[:10]],
            }

    if action == "start":
        job_id = str(req.get("job_id") or "")
        filename = str(req.get("filename") or "")
        sha256 = str(req.get("sha256") or "")
        matched = _ARCHIVE_RE.fullmatch(filename)
        if not (_JOB_ID_RE.fullmatch(job_id) and matched and _SHA_RE.fullmatch(sha256)):
            return {"ok": False, "code": "INVALID", "message": "升级参数格式不正确"}
        archive = STAGING_DIR / filename
        if archive.is_symlink() or not archive.is_file():
            return {"ok": False, "code": "NOT_FOUND", "message": "升级目录中未找到该发布包"}
        to_ver = matched.group(1)
        from_ver = _installed_version()
        with _LOCK:
            if any(j.get("state") == "running" for j in _JOBS):
                return {"ok": False, "code": "BUSY", "message": "已有服务器升级任务正在执行，请等待完成"}
            job = {
                "job_id": job_id,
                "filename": filename,
                "from_version": from_ver,
                "to_version": to_ver,
                "sha256": sha256,
                "state": "running",
                "stage": "已接收升级指令，准备核对发布包…",
                "message": "",
                "started_at": _now_iso(),
                "finished_at": None,
            }
            _JOBS.insert(0, job)
            del _JOBS[20:]
            _save_jobs()
        t = threading.Thread(
            target=_run_upgrade,
            args=(job_id, filename, sha256, from_ver, to_ver),
            daemon=True,
        )
        t.start()
        return {"ok": True, "job": dict(job)}

    return {"ok": False, "code": "INVALID", "message": "不支持的操作"}


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("short read")
        buf.extend(chunk)
    return bytes(buf)


def _serve_client(conn: socket.socket) -> None:
    try:
        conn.settimeout(10.0)
        header = _recv_exact(conn, 4)
        (length,) = struct.unpack("!I", header)
        if length == 0 or length > _MAX_FRAME:
            return
        payload = json.loads(_recv_exact(conn, length).decode("utf-8"))
        resp = _handle(payload if isinstance(payload, dict) else {})
        raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        conn.sendall(struct.pack("!I", len(raw)) + raw)
    except Exception:
        pass
    finally:
        conn.close()


def main() -> None:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
    _load_jobs()
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o117)
    try:
        srv.bind(str(SOCKET_PATH))
    finally:
        os.umask(old_umask)
    try:
        gid = grp.getgrnam("aireview").gr_gid
        os.chown(SOCKET_PATH, 0, gid)
    except (KeyError, PermissionError):
        pass
    os.chmod(SOCKET_PATH, 0o660)
    srv.listen(8)
    print(f"aireview server upgrade runner listening on {SOCKET_PATH}", flush=True)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_serve_client, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
