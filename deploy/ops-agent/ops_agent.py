#!/usr/bin/python3
"""商衡 SI 宿主执行器。只读固定部署和结构化服务动作，不接受命令、路径或环境变量。"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import selectors
import shutil
import socket
import socketserver
import sqlite3
import stat
import struct
import subprocess
import threading
import time
from pathlib import Path

DEPLOY = Path("/data/apps/aireview")
STATE = Path("/var/lib/aireview-ops")
SOCKET = Path("/run/aireview-ops/agent.sock")
CLIENT_UID = 10001
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent"}
SERVICES = ("app", "worker", "web", "converter", "transcriber", "translator", "db")
OPTIONAL = {"transcriber": "asr", "translator": "mt"}
ACTIONS = ("start", "stop", "restart")
ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
CID = re.compile(r"[0-9a-f]{64}")
PS = '{{.ID}}|{{.Label "com.docker.compose.service"}}|{{.Label "com.docker.compose.oneoff"}}'
# inspect 的原始 JSON 对无 HEALTHCHECK 的容器省略 Health；缺省安全取值，
# 只取公开状态，不输出 State（其中可能含健康探针原始输出）。
INFO = '{{.Id}}|{{.State.Status}}|{{with index .State "Health"}}{{.Status}}{{end}}|{{.HostConfig.NetworkMode}}'
# 只请求活动 app 内的公开 profile 开关，不读部署 .env、其他配置变量或密钥。
PROFILES = '{{range .Config.Env}}{{if eq (index (split . "=") 0) "COMPOSE_PROFILES"}}{{println .}}{{end}}{{end}}'
MAX_REQUEST = 1024
UPGRADE_SOCKET = Path("/run/aireview-upgrade/agent.sock")
RELEASE_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,7})\.(?:0|[1-9][0-9]{0,7})\.(?:0|[1-9][0-9]{0,7})(?:-rc[1-9][0-9]{0,7})?")
UPGRADE_KEYS = {"upgrade_ready":{"action"}, "upgrade_job":{"action","job_id"},
                "upgrade_resume":{"action","job_id"},
                "upgrade_submit":{"action","job_id","package_id","sha256","from_version","to_version"}}


class Refused(Exception):
    def __init__(self, code):
        self.code = code


def pairs(items):
    result = {}
    for k, v in items:
        if k in result:
            raise Refused("INVALID")
        result[k] = v
    return result


def request(data):
    if type(data) is not dict or not all(type(v) is str for v in data.values()):
        raise Refused("INVALID")
    action = data.get("action")
    keys = {"status": {"action"}, "release_context": {"action"}, "logs": {"action", "target_id"}, "job": {"action", "job_id"}}
    keys.update(UPGRADE_KEYS)
    needed = keys.get(action, {"action", "target_id", "job_id"} if action in ACTIONS else None)
    if set(data) != needed or ("job_id" in data and not ID.fullmatch(data["job_id"])):
        raise Refused("INVALID")
    if action == "upgrade_submit" and (
            not ID.fullmatch(data["package_id"]) or not CID.fullmatch(data["sha256"])
            or not all(RELEASE_VERSION.fullmatch(data[k]) for k in ("from_version","to_version"))):
        raise Refused("INVALID")
    target = data.get("target_id")
    if target is not None and target not in SERVICES:
        raise Refused("INVALID")
    if action in ACTIONS and (target == "db" or action != "restart" and target not in OPTIONAL):
        raise Refused("FORBIDDEN")
    return action, target, data.get("job_id")


def _popen(args, *, stdin=subprocess.DEVNULL, logs=False):
    return subprocess.Popen([*DOCKER, *args], cwd="/", env=ENV, stdin=stdin, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT if logs else subprocess.DEVNULL, close_fds=True)


def _run(args, *, limit=32768, timeout=4, logs=False):
    # 不用 capture_output：单条容器日志也可能极长，达到字节上限即关闭读取。
    with _popen(args, logs=logs) as proc:
        out = bytearray()
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not sel.select(left):
                        raise Refused("UNAVAILABLE")
                    part = os.read(proc.stdout.fileno(), min(limit + 1 - len(out), 8192))
                    if not part:
                        break
                    out.extend(part)
                    if len(out) > limit:
                        if not logs:
                            raise Refused("UNAVAILABLE")
                        return bytes(out[:limit]), True
            if proc.wait(timeout=max(0.05, deadline - time.monotonic())) != 0:
                raise Refused("UNAVAILABLE")
            return bytes(out), False
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise Refused("UNAVAILABLE") from exc
        finally:
            if proc.poll() is None:
                proc.kill()


def _public_row(service, state="unknown", health="unknown", actions=()):
    return {"id": service, "state": state, "health": health, "actions": list(actions)}



IMAGE_NAMES = ("backend", "web", "db", "converter", "transcriber", "translator")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
RELEASE_TAG = re.compile(r"aireview-backend:([0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-rc[1-9][0-9]{0,7})?)")
CADDY_FILES = ("Caddyfile", *("caddy/" + n for n in
               ("development.global", "development.tls", "custom.global", "custom.tls", "start.sh", "cert.html.template")))


def _trusted_directory(path):
    # 安装时与读取时都只信 root 持有、不可由组/其他用户写入的目录；不跟随链接。
    for directory in (*reversed(path.parents), path):
        s = directory.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise ValueError("directory")


def _caddy_context():
    digests, pending, complete = {}, None, False
    try:
        _trusted_directory(DEPLOY / "caddy")
        # 只看直接子项的文件名，不进入 public/、证书目录，不返回现场文件名或内容。
        pending = (DEPLOY / "Caddyfile.new").is_symlink() or (DEPLOY / "Caddyfile.new").exists()
        with os.scandir(DEPLOY / "caddy") as entries:
            for i, item in enumerate(entries):
                if i >= 256:
                    raise ValueError("too many entries")
                if item.name.endswith(".new"):
                    pending = True
        for name in CADDY_FILES:
            try:
                fd = os.open(DEPLOY / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                if name == "Caddyfile":
                    raise
                continue
            with os.fdopen(fd, "rb") as f:
                s = os.fstat(f.fileno())
                if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022 or s.st_size > 1024*1024:
                    raise ValueError("file")
                raw = f.read(1024*1024 + 1)
                if len(raw) != s.st_size or s.st_ctime_ns != os.fstat(f.fileno()).st_ctime_ns:
                    raise ValueError("unstable")
                digests[name] = hashlib.sha256(raw).hexdigest()
        complete = True
    except (OSError, ValueError):
        return {}, True if pending else None, False
    return digests, pending, complete


def _host_mount(root):
    # systemd 的 InaccessiblePaths 将 DockerRootDir 遮成另一个文件系统。
    # 用宿主 PID 1 挂载表定位真实设备，绝不把遮罩 tmpfs 或 app 容器的空间当成宿主空间。
    with open("/proc/1/mountinfo", "rb") as f:
        rows = f.read(4*1024*1024 + 1)
    if len(rows) > 4*1024*1024:
        raise ValueError("mountinfo")
    best = None
    for line in rows.splitlines():
        left, sep, right = line.partition(b" - ")
        fields, fs = left.split(), right.split()
        if not sep or len(fields) < 6 or len(fs) < 3:
            raise ValueError("mountinfo")
        point = Path(os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), fields[4])))
        if point != root and point not in root.parents:
            continue
        if best is None or len(point.parts) >= len(best[0].parts):
            major, minor = map(int, fields[2].split(b":"))
            best = point, os.makedev(major, minor), fs[0], (fields[5] + b"," + fs[2]).split(b",")
    if best is None:
        raise ValueError("mountpoint")
    return best


def _free(path, wanted=None):
    # fstat 与 fstatvfs 使用同一目录句柄；O_PATH 无需浏览 Docker 数据目录。
    fd = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        dev = os.fstat(fd).st_dev
        if wanted is not None and dev != wanted:
            raise ValueError("masked filesystem")
        s = os.fstatvfs(fd)
        return s.f_bavail * s.f_frsize, dev
    finally:
        os.close(fd)


def _release_space():
    deploy_free = docker_free = same = deploy_dev = None
    try:
        deploy_free, deploy_dev = _free(DEPLOY)
    except (ValueError, OSError):
        pass
    try:
        raw, _ = _run(["info", "--format", "{{json .DockerRootDir}}"], limit=4096)
        value = json.loads(raw)
        if type(value) is not str or not value.startswith("/") or any(c in value for c in ("\0", "\n", "\r")):
            raise ValueError("docker root")
        root = Path(value)
        if ".." in root.parts:
            raise ValueError("docker root")
        mount, dev, fstype, opts = _host_mount(root)
        try:
            docker_free, _ = _free(root, dev)
        except (ValueError, OSError):
            # 仅在确知是同一 ext 文件系统或 XFS、且没有每目录配额时用挂载点；
            # 专用且完全被遮蔽的 Docker 分区、子卷或无法证实的布局一律未知。
            if (fstype not in (b"ext2", b"ext3", b"ext4", b"xfs") or
                    any(b"quota" in opt and opt != b"noquota" or opt in (b"uqnoenforce", b"pqnoenforce", b"gqnoenforce") for opt in opts)):
                raise ValueError("filesystem")
            docker_free, _ = _free(mount, dev)
        same = dev == deploy_dev if deploy_dev is not None else None
    except (ValueError, OSError, Refused):
        pass
    return deploy_free, docker_free, same


class Docker:

    def release_context(self):
        # 只接受既有本机项目唯一运行的 app，版本由实际容器镜像名和不可变 ID 双重证明。
        # 不读 .env，不从上传包或请求接受镜像、路径或任何 Docker 参数。
        version, images = None, {n: [] for n in IMAGE_NAMES}
        try:
            app, info = self.inventory()["app"]
            if app and info["state"] == "running":
                raw, _ = _run(["inspect", "--type", "container", "--format",
                               "{{.State.Running}}|{{.Config.Image}}|{{.Image}}", app], limit=512)
                running, tag, image = raw.decode("ascii").strip().split("|")
                m = RELEASE_TAG.fullmatch(tag)
                if running == "true" and m and IMAGE_ID.fullmatch(image):
                    ver = m[1]
                    rows, _ = _run(["image", "ls", "--no-trunc", "--filter", "reference=aireview-*:" + ver,
                                    "--format", "{{.Repository}}|{{.Tag}}|{{.ID}}"], limit=8192)
                    for line in rows.decode("ascii").splitlines():
                        repo, name_tag, img = line.split("|")
                        logical = repo.removeprefix("aireview-")
                        if repo != "aireview-" + logical or logical not in images or name_tag != ver:
                            continue
                        if images[logical] or not IMAGE_ID.fullmatch(img):
                            raise ValueError("image")
                        images[logical].append(img)
                    if images["backend"] == [image]:
                        version = ver
        except (ValueError, OSError, Refused):
            pass
        if version is None:
            images = {n: [] for n in IMAGE_NAMES}
        deploy, docker, same = _release_space()
        hashes, pending, complete = _caddy_context()
        return {"installed_version": version, "images": images, "deploy_free_bytes": deploy,
                "docker_free_bytes": docker, "same_filesystem": same, "caddy_hashes": hashes,
                "pending_caddy": pending, "caddy_complete": complete}

    def inventory(self):
        out, _ = _run(["ps", "-a", "--no-trunc", "--filter", "label=com.docker.compose.project=aireview",
                        "--filter", f"label=com.docker.compose.project.working_dir={DEPLOY}", "--format", PS])
        seen = {}
        for line in out.decode("ascii", errors="replace").splitlines():
            fields = line.split("|")
            if len(fields) != 3:
                continue
            cid, name, one_off = fields
            if name in SERVICES and one_off in ("False", "false", "", "<no value>") and CID.fullmatch(cid):
                seen[name] = cid if name not in seen else None  # 重复实例不猜测目标。
        ids = [cid for cid in seen.values() if cid]
        detail = {}
        if ids:
            data, _ = _run(["inspect", "--type", "container", "--format", INFO, *ids])
            for line in data.decode("ascii", errors="replace").splitlines():
                parts = line.split("|")
                if len(parts) == 4 and parts[0] in ids:
                    detail[parts[0]] = parts[1:]
        profiles = None
        app = seen.get("app")
        if app and detail.get(app, [None])[0] == "running":
            raw, _ = _run(["inspect", "--type", "container", "--format", PROFILES, app], limit=512)
            value = raw.decode("ascii", errors="replace").strip()
            if not value:
                profiles = set()
            elif re.fullmatch(r"COMPOSE_PROFILES=[a-zA-Z0-9_., -]{0,128}", value):
                profiles = {p.strip() for p in value.partition("=")[2].split(",")}
        result = {}
        for name in SERVICES:
            cid = seen.get(name)
            info = detail.get(cid)
            state = "missing" if name not in seen else "unknown"
            health = "unknown"
            if info:
                state = {"running": "running", "exited": "stopped", "created": "stopped"}.get(info[0], "unknown")
                if info[1] in ("healthy", "unhealthy", "starting"):
                    health = info[1]
            if name in OPTIONAL:
                if profiles is None or (info and info[2] != "none"):
                    state = "unknown"
                elif OPTIONAL[name] not in profiles:
                    state = "disabled"
            actions = ()
            if name != "db" and state == "running":
                actions = ("restart", "stop") if name in OPTIONAL else ("restart",)
            elif name in OPTIONAL and state == "stopped":
                actions = ("start",)
            result[name] = (cid, _public_row(name, state, health, actions))
        return result

    def logs(self, inv, target):
        cid, row = inv[target]
        if not cid or row["state"] in ("missing", "unknown", "disabled"):
            raise Refused("NOT_DEPLOYED")
        out, truncated = _run(["logs", "--tail", "100", cid], logs=True, limit=32768)
        lines = out.splitlines()[:100]
        # 输出始终只有类别计数。无法列举所有敏感词，故不返回任何“替换过”的原始消息。
        errors = warnings = 0
        for line in lines:
            if re.search(rb"\b(ERROR|FATAL|CRITICAL)\b", line, re.I):
                errors += 1
            elif re.search(rb"\b(WARN|WARNING)\b", line, re.I):
                warnings += 1
        return {"target_id": target, "sampled_lines": len(lines), "errors": errors, "warnings": warnings,
                "other": len(lines) - errors - warnings, "truncated": truncated or len(lines) == 100}

    def change(self, action, cid):
        # action 和容器 ID 都由本进程复核。只作用已存在的唯一服务实例，不创建、不重配。
        argv = {"start": ["start"], "stop": ["stop", "--timeout", "40"],
                "restart": ["restart", "--timeout", "40"]}[action]
        _run([*argv, cid], timeout=52)

    def verify(self, action, cid):
        deadline = time.monotonic() + 60
        while True:
            raw, _ = _run(["inspect", "--type", "container", "--format", INFO, cid])
            fields = raw.decode("ascii", errors="replace").strip().split("|")
            if len(fields) != 4 or fields[0] != cid:
                raise Refused("FAILED")
            if action == "stop" and fields[1] == "exited":
                return
            if action != "stop" and fields[1] == "running" and fields[2] in ("", "healthy"):
                return
            if fields[2] == "unhealthy" or time.monotonic() >= deadline:
                raise Refused("FAILED")
            time.sleep(0.5)

    @contextlib.contextmanager
    def idle(self, db_id):
        if not db_id:
            raise Refused("UNAVAILABLE")
        # 在 db 容器里使用固定本地角色及 Unix socket；不取数据库密码。SHARE 允许只读，
        # 与入队、认领、更新 jobs 的写事务互斥；锁跨越控制命令，避免“空闲检查完又入队”。
        args = ["exec", "-i", db_id, "psql", "-X", "-q", "-A", "-t", "-w", "-v", "ON_ERROR_STOP=1",
                "-h", "/var/run/postgresql", "-U", "aireview", "-d", "aireview"]
        with _popen(args, stdin=subprocess.PIPE) as proc:
            def answer(sql):
                proc.stdin.write(sql + b"\n")
                proc.stdin.flush()
                with selectors.DefaultSelector() as sel:
                    sel.register(proc.stdout, selectors.EVENT_READ)
                    if not sel.select(4):
                        raise Refused("UNAVAILABLE")
                    reply = os.read(proc.stdout.fileno(), 48).strip()
                if reply == b"BUSY":
                    raise Refused("BUSY")
                if reply != b"READY":
                    raise Refused("UNAVAILABLE")
            try:
                answer(b"BEGIN; SET LOCAL statement_timeout='3s'; SET LOCAL lock_timeout='1s';"
                       b" SET LOCAL idle_in_transaction_session_timeout='70s';"
                       b" SELECT CASE WHEN pg_try_advisory_xact_lock(1936289908,3900)"
                       b" THEN 'READY' ELSE 'BUSY' END;")
                answer(b"LOCK TABLE public.jobs IN SHARE MODE NOWAIT;"
                       b" SELECT CASE WHEN EXISTS (SELECT 1 FROM public.jobs WHERE status IN ('queued','running'))"
                       b" THEN 'BUSY' ELSE 'READY' END;")
                yield
            finally:
                try:
                    proc.stdin.write(b"ROLLBACK;\n\\q\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    if proc.poll() is None:
                        proc.kill()


def host_metrics():
    result = dict.fromkeys(("cpu_percent", "memory_used_bytes", "memory_total_bytes", "disk_free_bytes", "disk_total_bytes"))
    def ticks():
        with open("/proc/stat", "rb") as f:
            fields = f.readline(512).split()
        if not fields or fields[0] != b"cpu":
            raise ValueError
        nums = [int(x) for x in fields[1:9]]
        return sum(nums), sum(nums[3:5])
    try:
        first, idle = ticks()
        time.sleep(0.08)
        last, idle2 = ticks()
        if last > first:
            result["cpu_percent"] = round(max(0, min(100, 100 * (1 - (idle2-idle)/(last-first)))), 1)
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/meminfo", "rb") as f:
            pairs = dict(re.findall(rb"^(MemTotal|MemAvailable):\s+(\d+) kB$", f.read(8192), re.M))
        total, avail = int(pairs[b"MemTotal"])*1024, int(pairs[b"MemAvailable"])*1024
        if 0 <= avail <= total:
            result.update(memory_total_bytes=total, memory_used_bytes=total-avail)
    except (OSError, ValueError, KeyError):
        pass
    try:
        usage = shutil.disk_usage(DEPLOY)
        result.update(disk_free_bytes=usage.free, disk_total_bytes=usage.total)
    except OSError:
        pass
    return result


def _upgrade_relay(data):
    # 不读发布卷、不运行脚本。仅与单独由主机管理员启用的 root 服务对话。
    path = UPGRADE_SOCKET
    try:
        parent, entry = path.parent.lstat(), path.lstat()
        if (parent.st_uid != 0 or entry.st_uid != 0 or parent.st_gid != 10001 or entry.st_gid != 10001
                or not stat.S_ISDIR(parent.st_mode) or stat.S_IMODE(parent.st_mode) != 0o750
                or not stat.S_ISSOCK(entry.st_mode) or stat.S_IMODE(entry.st_mode) != 0o660):
            raise Refused("UNAVAILABLE")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(4)
            sock.connect(str(path))
            if struct.unpack("3i",sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1] != 0:
                raise Refused("FORBIDDEN")
            sock.sendall(json.dumps(data,separators=(",",":")).encode("ascii")+b"\n")
            raw = bytearray()
            deadline = time.monotonic()+4
            while len(raw) < 2048 and b"\n" not in raw:
                left = deadline-time.monotonic()
                if left<=0: raise ValueError()
                sock.settimeout(left)
                block = sock.recv(2048-len(raw))
                if not block: raise ValueError()
                raw.extend(block)
        if raw.count(b"\n")!=1 or not raw.endswith(b"\n"): raise ValueError()
        res = json.loads(raw,object_pairs_hook=pairs)
        if res.get("ok") is not True or set(res) != {"ok","data"}:
            code = res.get("code")
            if res.get("ok") is False and code in ("INVALID","FORBIDDEN","NOT_FOUND","CONFLICT","BUSY","NOT_DEPLOYED"):
                raise Refused(code)
            raise Refused("UNAVAILABLE")
        out = res["data"]
        if data["action"] == "upgrade_ready":
            if out != {"ready":True} or type(out["ready"]) is not bool: raise ValueError()
        else:
            if (set(out) != {"job_id","package_id","sha256","from_version","to_version","state","code"}
                    or out["job_id"]!=data["job_id"] or not ID.fullmatch(out["package_id"])
                    or not CID.fullmatch(out["sha256"]) or not all(RELEASE_VERSION.fullmatch(out[k]) for k in ("from_version","to_version"))
                    or out["code"] not in {"queued":{"QUEUED"},"running":{"RUNNING"},"manual_caddy":{"MANUAL_CADDY"},
                        "succeeded":{"OK"},"failed":{"BUSY","FAILED","UNAVAILABLE","EVIDENCE_CHANGED"},
                        "interrupted":{"INTERRUPTED"}}.get(out["state"],())
                    or any(out[k]!=v for k,v in data.items() if k != "action")):
                raise ValueError()
        return out
    except (OSError,ValueError,KeyError,TypeError,AttributeError,struct.error):
        raise Refused("UNAVAILABLE") from None


def _maintenance_lock(state):
    fd=os.open(state / "maintenance.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,0o600)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=0o600:
            raise Refused("UNAVAILABLE")
        return os.fdopen(fd,"r+b")
    except BaseException:
        os.close(fd)
        raise


class Agent:
    def __init__(self, state, docker=None):
        self.state = state
        with _maintenance_lock(state):
            pass  # 与独立受控升级服务共享同一锁 inode。
        self.docker = docker or Docker()
        self.mutex = threading.Lock()
        with self.database() as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, target TEXT NOT NULL,"
                       " action TEXT NOT NULL, state TEXT NOT NULL, code TEXT NOT NULL)")
            # 服务被终止时，控制命令可能已生效。只标记“中断、需核实”，绝不自动再发一次。
            db.execute("UPDATE receipts SET state='interrupted', code='INTERRUPTED' WHERE state IN ('queued','running')")

    @contextlib.contextmanager
    def database(self):
        db = sqlite3.connect(self.state / "receipts.db", timeout=2)
        try:
            with db:
                yield db
        finally:
            db.close()

    def receipt(self, job_id):
        with self.database() as db:
            row = db.execute("SELECT id,target,action,state,code FROM receipts WHERE id=?", (job_id,)).fetchone()
        return dict(zip(("job_id", "target_id", "action", "state", "code"), row)) if row else None

    def transition(self, job_id, state, code):
        with self.database() as db:
            db.execute("UPDATE receipts SET state=?,code=? WHERE id=?", (state, code, job_id))

    def operate(self, job_id, action, target, lock):
        try:
            self.transition(job_id, "running", "RUNNING")
            inventory = self.docker.inventory()
            cid, row = inventory[target]
            if action not in row["actions"] or not cid:
                raise Refused("NOT_DEPLOYED")
            db_id, db_info = inventory["db"]
            if db_info["state"] != "running":
                raise Refused("UNAVAILABLE")
            with self.docker.idle(db_id):
                self.docker.change(action, cid)
            # app 可能在启动时读写数据库，健康检查阶段不用 jobs 表锁，宿主维护锁仍持有。
            self.docker.verify(action, cid)
            self.transition(job_id, "succeeded", "OK")
        except Refused as err:
            self.transition(job_id, "failed", err.code)
        except Exception:
            self.transition(job_id, "failed", "FAILED")
        finally:
            lock.close()

    def submit(self, job_id, action, target):
        with self.mutex:
            previous = self.receipt(job_id)
            if previous:
                if previous["target_id"] != target or previous["action"] != action:
                    raise Refused("CONFLICT")
                return previous
            lock = _maintenance_lock(self.state)
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Refused("BUSY") from None
                with self.database() as db:
                    db.execute("INSERT INTO receipts VALUES(?,?,?,'queued','QUEUED')", (job_id, target, action))
                # 作业先落盘，回执与连接生命周期无关。进程重启后可按同一 id 查状态。
                row = self.receipt(job_id)
                thread = threading.Thread(target=self.operate, args=(job_id, action, target, lock), daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    self.transition(job_id, "failed", "FAILED")
                    raise Refused("UNAVAILABLE") from None
                return row
            except BaseException:
                lock.close()
                raise

    def handle(self, data):
        action, target, job_id = request(data)
        if action in UPGRADE_KEYS:
            return _upgrade_relay(data)
        if action == "release_context":
            return self.docker.release_context()
        if action == "job":
            row = self.receipt(job_id)
            if row is None:
                raise Refused("NOT_FOUND")
            return row
        if action in ACTIONS:
            return self.submit(job_id, action, target)
        inventory = self.docker.inventory()
        if action == "logs":
            return self.docker.logs(inventory, target)
        return {"host": host_metrics(), "services": [row for _, row in inventory.values()]}


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        conn = self.request
        conn.settimeout(2)
        try:
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != CLIENT_UID:
                raise Refused("FORBIDDEN")
            raw = bytearray()
            deadline = time.monotonic() + 2
            while len(raw) < MAX_REQUEST and b"\n" not in raw:
                left = deadline-time.monotonic()
                if left <= 0:
                    raise Refused("INVALID")
                conn.settimeout(left)
                chunk = conn.recv(MAX_REQUEST - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            if raw.count(b"\n") != 1 or not raw.endswith(b"\n"):
                raise Refused("INVALID")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
            out = {"ok": True, "data": self.server.agent.handle(data)}
        except Refused as err:
            out = {"ok": False, "code": err.code}
        except (ValueError, UnicodeError, RecursionError):
            out = {"ok": False, "code": "INVALID"}
        except Exception:
            out = {"ok": False, "code": "UNAVAILABLE"}
        try:
            conn.settimeout(1)
            conn.sendall(json.dumps(out, separators=(",", ":")).encode("ascii") + b"\n")
        except OSError:
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 8

    def process_request(self, conn, addr):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(conn)
            return
        try:
            super().process_request(conn, addr)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, conn, addr):
        try:
            super().process_request_thread(conn, addr)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # 不把载荷、异常参数或调用者身份送进 journal。


def main():
    os.umask(0o077)
    # systemd 预建隔离目录，app 组只能连接 socket、不能替换 socket 或修改回执库。
    for path, mode in ((STATE, 0o700), (SOCKET.parent, 0o750)):
        s = path.lstat()
        if (not stat.S_ISDIR(s.st_mode) or path.resolve() != path or s.st_uid != os.geteuid()
                or stat.S_IMODE(s.st_mode) != mode):
            raise RuntimeError("unsafe service directory")
    if SOCKET.parent.stat().st_gid != 10001:
        raise RuntimeError("unexpected socket group")
    with (STATE / "executor.lock").open("a+b") as singleton:
        fcntl.flock(singleton, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(SOCKET):
            s = SOCKET.lstat()
            if not stat.S_ISSOCK(s.st_mode) or s.st_uid != os.geteuid():
                raise RuntimeError("unexpected socket entry")
            SOCKET.unlink()
        agent = Agent(STATE)
        with Server(str(SOCKET), Handler) as server:
            server.agent = agent
            server.slots = threading.BoundedSemaphore(8)
            os.chmod(SOCKET, 0o660)
            server.serve_forever()


if __name__ == "__main__":
    main()
