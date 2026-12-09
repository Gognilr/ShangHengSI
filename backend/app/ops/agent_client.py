"""唯一的受控宿主通道：固定本地 Unix socket、固定动作、定长帧。不接受地址或命令字符串。"""
import json
import math
import socket
import stat
import struct
import time
import uuid
from pathlib import Path

from app.security.errors import AppError

SOCKET_PATH = Path("/run/aireview-ops/agent.sock")
SERVICES = frozenset(("app", "worker", "web", "converter", "transcriber", "translator", "db"))
MUTATIONS = frozenset(("restart", "start", "stop"))
OPTIONAL = frozenset(("transcriber", "translator"))
_MAX_REPLY = 32 * 1024
_ERRORS = {
    "INVALID": (422, "OPS_ACTION_DENIED"), "FORBIDDEN": (403, "OPS_AGENT_FORBIDDEN"),
    "NOT_FOUND": (404, "OPS_JOB_NOT_FOUND"), "CONFLICT": (409, "OPS_JOB_CONFLICT"),
    "BUSY": (409, "OPS_BUSY"), "UNAVAILABLE": (503, "OPS_AGENT_UNAVAILABLE"),
    "NOT_DEPLOYED": (409, "OPS_NOT_DEPLOYED"),
}
_CODES = {"succeeded": {"OK"}, "queued": {"QUEUED"}, "running": {"RUNNING"},
          "failed": {"BUSY", "NOT_DEPLOYED", "FAILED", "UNAVAILABLE", "INTERRUPTED"},
          "interrupted": {"INTERRUPTED"}}


def valid_job_id(value):
    try:
        return type(value) is str and uuid.UUID(value).hex == value and uuid.UUID(value).version == 4
    except (ValueError, AttributeError):
        return False


def permitted(action, target):
    return (target in SERVICES and target != "db" and
            (action == "restart" or (target in OPTIONAL and action in ("start", "stop"))))


def _exact(obj, *fields):
    if not isinstance(obj, dict) or set(obj) != set(fields):
        raise ValueError("schema")
    return obj


def _int(n, maxval=(1 << 63)-1):
    if type(n) is not int or not 0 <= n <= maxval:
        raise ValueError("number")
    return n


def _validated(action, target, jid, data):
    if action == "status":
        _exact(data, "host", "services")
        h = _exact(data["host"], "cpu_percent", "memory_used_bytes", "memory_total_bytes",
                   "disk_free_bytes", "disk_total_bytes")
        for k,v in h.items():
            if v is None:
                continue
            if k != "cpu_percent":
                _int(v)
            elif type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 100:
                raise ValueError("cpu")
        if not isinstance(data["services"], list) or len(data["services"]) > len(SERVICES):
            raise ValueError("services")
        seen = set()
        for s in data["services"]:
            _exact(s, "id", "state", "health", "actions")
            sid = s["id"]
            if (sid not in SERVICES or sid in seen or s["state"] not in ("running","stopped","missing","disabled","unknown")
                    or s["health"] not in ("healthy","unhealthy","starting","unknown")
                    or not isinstance(s["actions"], list) or len(s["actions"]) > 3
                    or len(set(s["actions"])) != len(s["actions"])
                    or any(not permitted(a,sid) for a in s["actions"])
                    or (s["state"] in ("disabled","unknown","missing") and s["actions"])):
                raise ValueError("service")
            seen.add(sid)
    elif action == "logs":
        _exact(data, "target_id","sampled_lines","errors","warnings","other","truncated")
        if data["target_id"] != target or type(data["truncated"]) is not bool:
            raise ValueError("logs")
        for k in ("sampled_lines","errors","warnings","other"):
            _int(data[k], 1000)
        if sum(data[k] for k in ("errors","warnings","other")) != data["sampled_lines"]:
            raise ValueError("count")
    else:
        _exact(data,"job_id","target_id","action","state","code")
        if (data["job_id"] != jid or not permitted(data["action"],data["target_id"])
                or data["code"] not in _CODES.get(data["state"], ())
                or (action != "job" and (action != data["action"] or target != data["target_id"]))):
            raise ValueError("job")
    return data


def _pairs(items):
    out = {}
    for k,v in items:
        if k in out:
            raise ValueError("duplicate")
        out[k] = v
    return out


def _exchange(payload, wait):
    path = SOCKET_PATH
    meta, directory = path.lstat(), path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o750
            or not stat.S_ISSOCK(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o660
            or directory.st_uid != meta.st_uid or directory.st_gid != 10001 or meta.st_gid != 10001
            or meta.st_uid in (0,10001)):
        raise OSError("socket")
    deadline = time.monotonic() + wait
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(wait)
        sock.connect(str(path))
        # 凭据由内核提供；即使容器使用私有 UID 映射，也必须与受控 socket 的所有者相同。
        _, uid, gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        if uid != meta.st_uid or gid != meta.st_gid:
            raise OSError("peer")
        sock.sendall(payload)
        buf = bytearray()
        while b"\n" not in buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or len(buf) >= _MAX_REPLY:
                raise OSError("frame")
            sock.settimeout(remaining)
            block = sock.recv(min(_MAX_REPLY - len(buf), 4096))
            if not block:
                raise OSError("end")
            buf.extend(block)
        if buf.count(b"\n") != 1 or not buf.endswith(b"\n"):
            raise OSError("framing")
        return bytes(buf)


def call(action, *, target_id=None, job_id=None):
    if action == "status" and target_id is None and job_id is None:
        req = {"action":action}
    elif action == "logs" and target_id in SERVICES and job_id is None:
        req = {"action":action, "target_id":target_id}
    elif action == "job" and target_id is None and valid_job_id(job_id):
        req = {"action":action, "job_id":job_id}
    elif action in MUTATIONS and permitted(action,target_id) and valid_job_id(job_id):
        req = {"action":action,"target_id":target_id,"job_id":job_id}
    else:
        raise AppError(422, "OPS_ACTION_DENIED", "此操作不在允许范围")
    try:
        wire = json.dumps(req, separators=(",",":")).encode("ascii") + b"\n"
        raw = _exchange(wire, 3 if action in MUTATIONS else 7)
        res = json.loads(raw, object_pairs_hook=_pairs)
        if type(res) is not dict or type(res.get("ok")) is not bool:
            raise ValueError("envelope")
        if not res["ok"]:
            _exact(res, "ok","code")
            http, code = _ERRORS[res["code"]]
            raise AppError(http, code, "宿主执行器未接受此次操作")
        _exact(res, "ok","data")
        return _validated(action,target_id,job_id,res["data"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError, struct.error):
        raise AppError(503, "OPS_AGENT_UNAVAILABLE", "未取得可信的宿主执行器响应") from None

