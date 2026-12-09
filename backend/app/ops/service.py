"""只看本进程/容器可见的证据。不扫描主机进程，不连 Docker socket，不发网络探测。"""
import os
import re
import time
from datetime import timedelta
from pathlib import Path
from threading import Lock

from sqlalchemy import func, select

from app.admin.data import _disk_usage
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import Job
from app.local_models import inspect_models

_SAMPLE_LOCK = Lock()
_previous = None


def _read(path, limit=16384):
    # 固定文件，大小有界；不暴露路径、环境及命令行。
    try:
        with Path(path).open("rb") as src:
            data = src.read(limit + 1)
        return data.decode("ascii") if len(data) <= limit else ""
    except (OSError, UnicodeError):
        return ""


def _number(value):
    value = value.strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 20 else None


def _uptime():
    # /proc/self/stat 的 comm 可含空格或右括号；仅取自己的进程启动 tick。
    rest = _read("/proc/self/stat").rpartition(") ")[2].split()
    try:
        elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - int(rest[19]) / os.sysconf("SC_CLK_TCK")
        return int(elapsed) if elapsed >= 0 else None
    except (AttributeError, IndexError, OSError, ValueError, ZeroDivisionError):
        return None


def _process():
    global _previous
    cpu, now = time.process_time(), time.monotonic()
    with _SAMPLE_LOCK:
        pct = None
        if _previous:
            old_cpu, old_t, pct = _previous
            if now - old_t >= .5:
                pct = round(max(0., (cpu - old_cpu) * 100 / (now - old_t)), 2)
        if not _previous or now - _previous[1] >= .5:
            _previous = cpu, now, pct
    rss = re.search(r"^VmRSS:\s*(\d{1,20})\s+kB$", _read("/proc/self/status"), re.M)
    return {"cpu_seconds": round(cpu, 3), "cpu_percent": pct, "rss_bytes": int(rss[1])*1024 if rss else None}


def _memory():
    # 仅取本进程实际所属的 cgroup v2。无法证明挂载是隔离后的容器组时宁缺勿报宿主总量。
    empty = {"used_bytes": None, "limit_bytes": None}
    member = next((s[3:] for s in _read("/proc/self/cgroup").splitlines() if s.startswith("0::")), "")
    if not member.startswith("/") or ".." in member.split("/") or "\\" in member:
        return empty
    mount = Path("/sys/fs/cgroup")
    root = None
    for line in _read("/proc/self/mountinfo", 256*1024).splitlines():
        parts = line.split()
        if len(parts) >= 10 and parts[4] == str(mount) and " - cgroup2 " in line:
            root = parts[3]
            break
    if root is None or (root == "/" and member == "/"):
        return empty
    # 容器命名空间内路径通常为 /，或挂载整个层次但 /proc/self 指向独立叶组。
    if member == "/" or member == root:
        folder = mount
    elif root == "/":
        folder = mount / member[1:]
    elif member.startswith(root.rstrip("/") + "/"):
        folder = mount / member[len(root):].lstrip("/")
    else:
        return empty
    return {"used_bytes": _number(_read(folder / "memory.current", 64)),
            "limit_bytes": _number(_read(folder / "memory.max", 64))}


def _disk(name, path):
    u = _disk_usage(path)
    return {"key": name, "free_bytes": u.free if u else None, "total_bytes": u.total if u else None}


def _models():
    # 只读离线证据；不加载模型，不发请求。模型清单不可读不影响其他监控。
    try:
        raw = inspect_models(smoke=False, cached=True)
        rows = []
        for r in raw:
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", r["id"]):
                continue
            v = r["version"]
            # 部署清单只能展示公开版本号，不原样回显任意来源字符串/路径。
            if not re.fullmatch(r"(?:[a-zA-Z0-9_.-]+(?:==|@)[a-zA-Z0-9_.-]+|(?:github\.com|huggingface\.co)/[A-Za-z0-9._/@-]{1,210})", v):
                v = "未提供公开版本号"
            rows.append({"id": r["id"], "purpose": r["purpose"][:100], "version": v,
                         "status": r["status"] if r["status"] in ("enabled","disabled") else "unavailable",
                         "verification": r["verification"] if r["verification"] in
                         ("manifest_only","container_verified","sha256_verified") else "unavailable"})
        return rows, True
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return [], False
    except Exception:
        # YAML/部署的模型检查可失败；不得回显配置内容或路径。
        return [], False


def _service(id, state, evidence):
    return {"id": id, "state": state, "evidence": evidence}


def _marker(spool, name):
    try:
        return 0 <= time.time() - (Path(spool) / name).stat().st_mtime <= 30
    except OSError:
        return False


def _model_service(name, rows, prefix):
    group = [r for r in rows if r["id"] == prefix or r["id"].startswith(prefix+"-")]
    if group and all(r["status"] == "disabled" for r in group):
        return _service(name, "disabled", "PROFILE_DISABLED")
    if any(r["status"] == "enabled" and r["verification"] == "container_verified" for r in group):
        return _service(name, "observed", "MODEL_HEARTBEAT")
    return _service(name, "unavailable", "NO_RECENT_EVIDENCE")


def status(db):
    s, now = get_settings(), utcnow()
    counts = dict(db.execute(select(Job.status, func.count()).where(Job.status.in_(("queued", "running")))
                             .group_by(Job.status)).all())
    heartbeat = db.scalar(select(func.max(Job.heartbeat_at)).where(Job.status == "running"))
    active = heartbeat is not None and now-timedelta(minutes=3) <= heartbeat <= now
    models, ok = _models()
    converter = _marker(s.convert_spool_dir, "converter.alive")
    services = [_service("app", "running", "API_REQUEST"), _service("db", "reachable", "DB_QUERY"),
                _service("worker", "observed", "RECENT_JOB_HEARTBEAT") if active else
                _service("worker", "unavailable", "NO_RECENT_EVIDENCE"),
                _service("web", "unavailable", "NO_EXECUTOR"),
                _service("converter", "observed", "SERVICE_HEARTBEAT") if converter else
                _service("converter", "unavailable", "NO_RECENT_EVIDENCE"),
                _model_service("translator", models, "mt"), _model_service("transcriber", models, "asr")]
    return {"version": s.app_version, "observed_at": now, "uptime_seconds": _uptime(), "process": _process(),
            "memory": _memory(), "disks": [_disk("files", s.files_dir), _disk("temp_files", s.temp_files_dir),
                                         _disk("backup", s.backup_dir)],
            "queue": {k: counts.get(k, 0) for k in ("queued", "running")}, "services": services,
            "host": {"state": "unavailable"}, "diagnostics": {"state": "unavailable", "reason": "NO_EXECUTOR"},
            "models": models, "models_available": ok}

