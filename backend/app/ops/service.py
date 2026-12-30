"""只看本进程/容器可见的证据。不扫描主机进程，不连 Docker socket，不发网络探测。"""
import base64
import json
import os
import uuid
import re
import time
from datetime import timedelta
from pathlib import Path
from threading import Lock

from sqlalchemy import func, select, text

from app.admin.data import _disk_usage
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import AuditLog, Job, User
from app.db.models import Session as UserSession
from app.ops import agent_client
from app.security import crypto
from app.security.errors import AppError
from app.security.sessions import ONLINE_WINDOW
from app.audit import service as audit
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


def _online_summary(db, now):
    """按近 2 分钟在线心跳汇总活跃用户数与终端分布（同一人同时登录双端各计 1，总人数去重）。"""
    cutoff = now - ONLINE_WINDOW
    total_active = db.scalar(select(func.count()).select_from(User).where(User.status == "active")) or 0
    rows = db.execute(
        select(UserSession.user_id, UserSession.device_session_id)
        .join(User, User.id == UserSession.user_id)
        .where(
            User.status == "active",
            UserSession.expires_at > now,
            UserSession.last_heartbeat_at.is_not(None),
            UserSession.last_heartbeat_at >= cutoff,
        )
    ).all()
    online_ids, web_ids, win_ids = set(), set(), set()
    for uid, dev_id in rows:
        online_ids.add(uid)
        if dev_id is not None:
            win_ids.add(uid)
        else:
            web_ids.add(uid)
    return {
        "online_users": len(online_ids),
        "web_users": len(web_ids),
        "windows_users": len(win_ids),
        "total_active_users": total_active,
    }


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
    try:
        snapshot = agent_client.call("status")
        host = {"state":"available", **snapshot["host"]}
        host_services = snapshot["services"]
        diagnostics = {"state":"available","reason":"AGENT_SUMMARY"}
    except AppError:
        host, host_services, diagnostics = {"state":"unavailable"}, [], {"state":"unavailable","reason":"NO_EXECUTOR"}
    return {"version": s.app_version, "observed_at": now, "uptime_seconds": _uptime(), "process": _process(),
            "memory": _memory(), "disks": [_disk("files", s.files_dir), _disk("temp_files", s.temp_files_dir),
                                         _disk("backup", s.backup_dir)],
            "queue": {k: counts.get(k, 0) for k in ("queued", "running")}, "services": services,
            "host": host, "host_services": host_services, "diagnostics": diagnostics,
            "models": models, "models_available": ok, "online_summary": _online_summary(db, now)}


# 宿主维护的请求由本应用留审计，结果由独立宿主持久保存。断线只能查询，不重发。
_PREVIEW_AAD = b"ShangHengSI/v39/ops-service-confirm/v1"
_REQUEST = "ops_service_request"
_UPDATE = "ops_service_result"
_TERMINAL = {"succeeded", "failed", "interrupted"}


def _for_action(action, target):
    if not agent_client.permitted(action, target):
        raise AppError(422, "OPS_ACTION_DENIED", "不允许对该服务执行此操作")


def _idle(db):
    if db.scalar(select(Job.id).where(Job.status.in_(("queued","running"))).limit(1)) is not None:
        raise AppError(409, "OPS_BUSY", "存在排队或运行中的任务，不能执行维护")


def _actual_target(action, target):
    data = agent_client.call("status")
    row = next((s for s in data["services"] if s["id"] == target), None)
    if not row or row["state"] in ("unknown","missing","disabled") or action not in row["actions"]:
        raise AppError(409, "OPS_NOT_DEPLOYED", "未取得允许此操作的实际部署证据")
    return [row["state"], row["health"], sorted(row["actions"])]


def service_preview(db, user, action, target):
    _for_action(action, target)
    _idle(db)
    evidence = _actual_target(action, target)
    jid, expires = uuid.uuid4().hex, utcnow() + timedelta(minutes=2)
    payload = [str(user.id),action,target,jid,int(expires.timestamp()),evidence]
    token = base64.urlsafe_b64encode(crypto.encrypt_text(json.dumps(payload),aad=_PREVIEW_AAD)).decode("ascii")
    return {"job_id":jid, "action":action,"target_id":target,"preview_token":token,
            "expires_at":expires,"disconnect_expected":target in ("app","web")}


def _decode(user, action, target, token):
    try:
        blob = base64.b64decode(token,altchars=b"-_",validate=True)
        owner, act, tid, jid, deadline, evidence = json.loads(crypto.decrypt_text(blob,aad=_PREVIEW_AAD))
        if (owner != str(user.id) or act != action or tid != target or not agent_client.valid_job_id(jid)
                or type(deadline) is not int or not utcnow().timestamp() < deadline):
            raise ValueError("expired")
        return jid, evidence
    except (ValueError, TypeError, UnicodeError, crypto.DecryptionError):
        raise AppError(409, "OPS_PREVIEW_STALE", "确认信息已变化或过期，请重新预检") from None


def _request(db, jid):
    return db.scalar(select(AuditLog).where(AuditLog.action == _REQUEST, AuditLog.target_type == "ops_job",
                                            AuditLog.target_id == jid).order_by(AuditLog.id).limit(1))


def _job(row):
    return {"job_id":row.target_id, "target_id":row.detail["target_id"], "action":row.detail["action"],
            "state":"unconfirmed", "code":"PENDING_CONFIRMATION"}


def _last(db, row):
    base = _job(row)
    last = db.scalar(select(AuditLog).where(AuditLog.action == _UPDATE, AuditLog.target_type == "ops_job",
                                            AuditLog.target_id == row.target_id).order_by(AuditLog.id.desc()).limit(1))
    if last:
        # 通用 code 会被审计过滤。旧记录只沿用与状态匹配的业务码，缺失时不推断。
        state = last.detail.get("state")
        if isinstance(state, str) and state in agent_client._CODES:
            code = last.detail.get("result_code", last.detail.get("code"))
            valid = isinstance(code, str) and code in agent_client._CODES[state]
            base.update(state=state, code=code if valid else None)
    return base


def _observe(db, row, reply):
    expected = _job(row)
    if any(reply[k] != expected[k] for k in ("job_id","target_id","action")):
        raise AppError(503, "OPS_AGENT_UNAVAILABLE", "宿主返回的任务与确认操作不一致")
    state, code = reply["state"], reply["code"]
    if not isinstance(state, str) or not isinstance(code, str) or code not in agent_client._CODES.get(state, ()):
        raise AppError(503, "OPS_AGENT_UNAVAILABLE", "宿主返回的任务状态或结果码无效")
    # 多个窗口可以同时回读，既不重复写审计，也不让滞后到达的状态覆盖终态。
    db.execute(text("SELECT pg_advisory_xact_lock(1936289910, hashtext(:jid))"), {"jid":row.target_id})
    last = _last(db,row)
    if last["state"] in _TERMINAL or (last["state"] == "running" and state == "queued"):
        db.commit()
        return last
    if (last["state"], last["code"]) != (state, code):
        audit.record(db,_UPDATE,user_id=row.user_id,target_type="ops_job",target_id=row.target_id,
                     detail={"state":state,"result_code":code})
    db.commit()
    return reply


def execute(db, user, action, target, token, ip):
    _for_action(action,target)
    jid, evidence = _decode(user,action,target,token)
    prior = _request(db,jid)
    if prior:
        return _last(db, prior)  # 相同确认不再提交给执行器
    _idle(db)
    if _actual_target(action,target) != evidence:
        raise AppError(409,"OPS_PREVIEW_STALE","服务状态已变化，请重新预检")
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(1936289908, 3900)")):
        raise AppError(409,"OPS_BUSY","已有维护操作正在运行，请稍后再试")
    prior = _request(db,jid)
    if prior:
        return _last(db, prior)
    _idle(db)
    audit.record(db,_REQUEST,user_id=user.id,target_type="ops_job",target_id=jid,ip=ip,
                 detail={"target_id":target,"action":action})
    db.commit()  # app 即使在发送之后立刻断开，仍有凭证查询；不持全局锁发执行指令。
    row = _request(db,jid)
    try:
        reply = agent_client.call(action,target_id=target,job_id=jid)
    except AppError as exc:
        if exc.code in ("OPS_BUSY","OPS_NOT_DEPLOYED","OPS_AGENT_FORBIDDEN","OPS_ACTION_DENIED"):
            code = {"OPS_BUSY":"BUSY","OPS_NOT_DEPLOYED":"NOT_DEPLOYED"}.get(exc.code,"FAILED")
            _observe(db,row,{**_job(row),"state":"failed","code":code})
            raise
        return _job(row)  # 不知道宿主是否已受理，不重发，不报成功。
    return _observe(db,row,reply)


def job_status(db,jid):
    if not agent_client.valid_job_id(jid) or not (row := _request(db,jid)):
        raise AppError(404,"OPS_JOB_NOT_FOUND","未找到此维护任务")
    last = _last(db,row)
    if last["state"] in _TERMINAL:
        return last  # 此前已从执行器取得的终态可离线回读
    try:
        reply = agent_client.call("job",job_id=jid)
    except AppError as exc:
        if exc.code not in ("OPS_JOB_NOT_FOUND","OPS_AGENT_UNAVAILABLE"):
            raise
        return last  # 暂时查不到新回执时，仍保留最近一次已知状态。
    return _observe(db,row,reply)


def recent_jobs(db):
    rows = db.scalars(select(AuditLog).where(AuditLog.action == _REQUEST,AuditLog.target_type == "ops_job")
                      .order_by(AuditLog.id.desc()).limit(20)).all()
    return {"items":[_last(db,row) for row in rows]}  # 这里不调用执行器，不因刷新重做维护

