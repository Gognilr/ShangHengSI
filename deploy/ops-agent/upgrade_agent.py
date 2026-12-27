#!/usr/bin/python3
"""可选的宿主受控升级服务。只消费固定应用卷中过签的工件；请求没有可选命令、路径或环境。"""
import base64
import difflib
import tempfile
import contextlib
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time

# 使用安装人独立校验并固定的本机模块。不信当前目录、环境或上传的 Python。
LIB = Path("/usr/lib/aireview-upgrade")
sys.path.insert(0, str(LIB))
import ops_agent as ops
import release_package as package

ROOT = Path("/data/aireview-updates")
SOCK = Path("/run/aireview-upgrade/agent.sock")
PIN = Path("/etc/aireview/release-trust/release-signing.pub")
ACTIVE = {"queued", "running", "manual_caddy"}
GIB = 1 << 30
ID = ops.ID
HEX = re.compile(r"[0-9a-f]{64}")
VER = re.compile(package.V)
FIELDS = ("job_id", "package_id", "sha256", "from_version", "to_version", "state", "code")
LOCK = threading.Lock()
SAFE = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
ENV = {**ops.ENV, "DOCKER_HOST":"unix:///var/run/docker.sock","DOCKER_CONFIG":str(LIB)}

class Stop(Exception):
    def __init__(self, code): self.code = code

def check(ok, code="EVIDENCE_CHANGED"):
    if not ok: raise Stop(code)

def trusted(p):
    ops._trusted_directory(p)

def secure_open(path, uid=0, *, private=False, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | SAFE, dir_fd=dir_fd)
    try:
        s=os.fstat(fd)
        check(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==uid and not s.st_mode & (0o077 if private else 0o022))
        return os.fdopen(fd,"rb")
    except BaseException:
        os.close(fd)
        raise

def small(p, cap, **kw):
    with secure_open(p, **kw) as f:
        b=f.read(cap+1)
    check(len(b)<=cap)
    return b

def pin():
    trusted(PIN.parent)
    key=small(PIN,4096)
    check(isinstance(package.load_pem_public_key(key),package.Ed25519PublicKey),"UNAVAILABLE")
    return key

def enabled():
    # 宿主管理员撤回授权后，后续新动作立即拒绝。
    flag=PIN.parent.parent/"upgrade-enabled"
    trusted(flag.parent)
    with secure_open(flag,private=True) as f:
        check(os.fstat(f.fileno()).st_size==0,"UNAVAILABLE")

def syncdir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|SAFE)
    try: os.fsync(fd)
    finally: os.close(fd)

def write_new(p, data):
    with p.open("xb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    syncdir(p.parent)

@contextlib.contextmanager
def database():
    db=sqlite3.connect(ROOT/"receipts.sqlite3", timeout=3)
    db.row_factory=sqlite3.Row
    try:
        with db: yield db
    finally: db.close()

def receipt(jid):
    with database() as db:
        r=db.execute("SELECT * FROM jobs WHERE job_id=?",(jid,)).fetchone()
    return {k:r[k] for k in FIELDS} if r else None

def mark(jid,state,code):
    with database() as db: db.execute("UPDATE jobs SET state=?,code=? WHERE job_id=?",(state,code,jid))

def frozen(job):
    """按固定项目卷标签定位；不接受来自 socket 的目录或 Docker 参数。固定 FD，读取普通、单链接文件。"""
    work=ROOT/job["job_id"]
    enabled()
    if work.exists():
        trusted(work)
        return work
    name="aireview_update_staging"
    raw,_=ops._run(["volume","inspect","--format","{{json .}}",name],limit=8192)
    v=json.loads(raw)
    check(v.get("Name")==name and v.get("Driver")=="local" and not v.get("Options") and v.get("Scope")=="local"
          and (v.get("Labels") or {}).get("com.docker.compose.project")=="aireview"
          and (v.get("Labels") or {}).get("com.docker.compose.volume")=="update_staging")
    raw,_=ops._run(["info","--format","{{json .DockerRootDir}}"],limit=4096)
    base=Path(json.loads(raw))
    check(base.is_absolute() and ".." not in base.parts)
    src=base/"volumes"/name/"_data"
    check(str(src)==v.get("Mountpoint"))
    trusted(src.parent)
    fd=os.open(src,os.O_RDONLY|os.O_DIRECTORY|SAFE)
    try:
        s=os.fstat(fd); check(s.st_uid==10001 and stat.S_IMODE(s.st_mode)==0o700)
        m=json.loads(small(job["package_id"]+".json",8192,uid=10001,private=True,dir_fd=fd),object_pairs_hook=ops.pairs)
        sig=m["signature"].encode()
        digest,size=package.verify_signature(sig, public_key_pem=pin())
        check(digest==job["sha256"]==m["sha256"] and size==m["expected_bytes"]
              and type(m["created"]) is int and 0<=time.time()-m["created"]<=86400)
        check(shutil.disk_usage(ROOT).free >= size+GIB)
        work.mkdir(mode=0o700)
        with secure_open(job["package_id"]+".pkg",10001,private=True,dir_fd=fd) as f, (work/"archive").open("xb") as out:
            check(os.fstat(f.fileno()).st_size==size)
            h=hashlib.sha256(); n=0
            while block:=f.read(min(1<<20,size-n+1)):
                n+=len(block);check(n<=size);h.update(block);out.write(block)
            check(n==size and h.hexdigest()==digest)
            out.flush(); os.fsync(out.fileno())
        write_new(work/"signature",sig)
        syncdir(work.parent)
    finally: os.close(fd)
    return work

def inspect_frozen(job, work):
    key=pin()
    with secure_open(work/"archive",private=True) as f:
        return package.verify_archive(f,small(work/"signature",4096),public_key_pem=key,
                                      expected_digest=job["sha256"],expected_size=os.fstat(f.fileno()).st_size)

def extract(work,info):
    # 使用与预检完全相同的逐项、有界、拒链接解码器；绝不交给解压工具解释路径和权限。
    dest=work/"release"
    if dest.exists(): return dest
    tmp=work/"preparing"
    tmp.mkdir(mode=0o700)
    expected="aireview-"+info.version+("-from-"+info.base_version if info.base_version else "")
    def member(name,is_dir,body):
        top, _, rel=name.partition("/")
        check(top==expected)
        path=tmp/rel
        if is_dir:
            path.mkdir(parents=True,exist_ok=True)
        else:
            check(rel)
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as out:
                while body.left: out.write(body.read(1<<20))
                out.flush(); os.fsync(out.fileno())
            # 发布内容仅供所有者修改；复制到部署目录后容器仍可读公共配置。
            os.chmod(path,0o755 if rel.startswith("scripts/") and rel.endswith(".sh") or rel=="caddy/start.sh" else 0o644)
    with secure_open(work/"archive",private=True) as f, gzip.GzipFile(fileobj=f) as stream:
        package._scan(stream,member,cap=package.MAX_EXPANDED,max_entries=2048)
    for parent,dirs,files in os.walk(tmp,topdown=False):
        os.chmod(parent,0o755);syncdir(parent)
    # 核对记录来源于已经独立验签的密封包；不能用人工审阅目录中的清单自证。
    write_new(work/"manifest.digest",hashlib.sha256(small(tmp/"SHA256SUMS",1<<20)).hexdigest().encode())
    write_new(work/"evidence.json",json.dumps(vars(info),sort_keys=True).encode())
    os.rename(tmp,dest);syncdir(work)
    return dest

def context_check(job,info,*,before_extract=False):
    enabled()
    ctx=ops.Docker().release_context()
    check(ctx["installed_version"]==job["from_version"] and info.version==job["to_version"]
          and package._version_key(info.version)>package._version_key(job["from_version"])
          and (not info.base_version or info.base_version==job["from_version"]))
    check(all(img in ctx["images"].get(name,[]) for name,(_,img) in info.reused_images.items()))
    # 数据盘、展开目录及 Docker 数据根必须有可证明的空间；存储布局不明则不猜测。
    stage_free,stage_dev=ops._free(ROOT)
    target_free,target_dev=ops._free(ops.DEPLOY)
    check(stage_dev==target_dev)
    deploy,docker,same=ctx["deploy_free_bytes"],ctx["docker_free_bytes"],ctx["same_filesystem"]
    need=(info.unpacked_bytes if before_extract else 0)+GIB
    image_need=(2*info.unpacked_bytes if info.built_images else 0)+GIB
    check(type(deploy) is int and type(docker) is int and type(same) is bool and
          (min(deploy,stage_free,docker)>=need+image_need if same else min(deploy,stage_free)>=need and docker>=image_need))

def caddy(job):
    hashes,pending,complete=ops._caddy_context()
    check(complete and pending is not None)
    candidate={n:hashlib.sha256(small(ROOT/job["job_id"]/"release"/n,1<<20)).hexdigest() for n in sorted(package.CADDY)}
    material=[job["job_id"],job["sha256"],sorted(hashes.items()),sorted(candidate.items())]
    fp=hashlib.sha256(json.dumps(material,separators=(",",":")).encode()).hexdigest()
    return fp,pending,hashes,candidate

# 首次采用时仅承认已知发行模板；升级成功后由受信宿主保留新的模板摘要。
TEMPLATE_BASE = {'Caddyfile': 'dfa10a5d25212ef6ce302446d08b2713badf1a93f417c311ccaf33bf89b9ec38', 'caddy/cert.html.template': 'bbaa9ced6a1b2d8a37c714fcf05281f0bbc83e4da3a0b74a584fdd78e9ddb42e', 'caddy/custom.global': '87b10d5df36309aa5c0280f534fa1efa965aa52027b1e9fbc6917c7da53af61e', 'caddy/custom.tls': '8376647013942ebd974d7580ca6b83c4e2f22e4e0cfaf76343d4a968632a22a8', 'caddy/development.global': '66dc96c052244f3cfbafa20b5f372c25dc6c813b955d70b7f54775ece7b6bc24', 'caddy/development.tls': 'a6e0e2a407eb49d4f60f4af4a192c62fd15e6239b2f71339115252aaf50c15a4', 'caddy/start.sh': '83fa40ed6d1d524297624370306dd8cd00e08094dc230bf0e763782f58b7597b'}
def template_baseline():
    p=ROOT/"managed-caddy.json"
    if not p.exists(): return TEMPLATE_BASE
    d=json.loads(small(p,2048,private=True))
    check(type(d) is dict and set(d)==package.CADDY and all(HEX.fullmatch(v) for v in d.values()))
    return d

def config_snapshot(job,current,expected):
    # 固定七项、只读现场配置；差异和备份仅放在宿主私有目录，不进业务日志。
    folder=ROOT/("config-"+job["job_id"]+"-"+hashlib.sha256(json.dumps(current,sort_keys=True).encode()).hexdigest()[:16])
    if folder.exists():
        trusted(folder)
        return
    work=Path(tempfile.mkdtemp(prefix=".config-",dir=ROOT))
    try:
        for name in sorted(expected):
            src=ops.DEPLOY/name; trusted(src.parent)
            with secure_open(src) as f:
                data=f.read((1<<20)+1); st=os.fstat(f.fileno())
            check(hashlib.sha256(data).hexdigest()==current[name])
            for section in ("before","candidate"):
                (work/section/name).parent.mkdir(parents=True,exist_ok=True)
            backup=work/"before"/name; write_new(backup,data)
            os.chown(backup,st.st_uid,st.st_gid);os.chmod(backup,stat.S_IMODE(st.st_mode))
            new=small(ROOT/job["job_id"]/"release"/name,1<<20)
            check(hashlib.sha256(new).hexdigest()==expected[name])
            write_new(work/"candidate"/name,new)
            if current[name]!=expected[name]:
                delta=difflib.diff_bytes(difflib.unified_diff,data.splitlines(True),new.splitlines(True),b"current",b"candidate")
                write_new(work/"candidate"/(name+".diff"),b"".join(delta))
        write_new(work/"hashes.json",json.dumps(current,sort_keys=True).encode())
        os.rename(work,folder);syncdir(ROOT)
    finally:
        if work.exists(): shutil.rmtree(work)

def config_plan(job):
    fp,pending,current,expected=caddy(job)
    check(not pending and set(current)==set(expected),"MANUAL_CADDY")
    config_snapshot(job,current,expected)
    baseline=template_baseline()
    managed={n for n in expected if current[n]==baseline[n] and current[n]!=expected[n]}
    unknown={n for n in expected if current[n]!=expected[n] and n not in managed}
    ack=ROOT/job["job_id"]/"review.json"
    reviewed=ack.is_file() and small(ack,128).decode()==fp
    if (unknown or (ack.parent/"paused").exists()) and not reviewed: raise Stop("MANUAL_CADDY")
    return managed

def apply_config(job):
    gate(job)
    # 完成预检和配置语法验证后才切换；没有确认的定制文件不被写回。
    managed=config_plan(job)
    for name in sorted(managed):
        src=ROOT/job["job_id"]/"release"/name; dst=ops.DEPLOY/name
        with secure_open(dst) as f: st=os.fstat(f.fileno())
        fd,tmp=tempfile.mkstemp(prefix=".managed-",dir=dst.parent)
        try:
            with os.fdopen(fd,"wb") as f:
                f.write(small(src,1<<20)); os.fchown(f.fileno(),st.st_uid,st.st_gid)
                os.fchmod(f.fileno(),stat.S_IMODE(st.st_mode));f.flush();os.fsync(f.fileno())
            os.replace(tmp,dst);syncdir(dst.parent)
        finally: Path(tmp).unlink(missing_ok=True)

def gate(job):
    enabled()
    work=ROOT/job["job_id"]
    digest,size=package.verify_signature(small(work/"signature",4096),public_key_pem=pin())
    check(digest==job["sha256"] and (work/"archive").stat().st_size==size)
    manifest=small(work/"release"/"SHA256SUMS",1<<20)
    check(hashlib.sha256(manifest).hexdigest().encode()==small(work/"manifest.digest",64))
    listed={line.split("  ./",1)[1] for line in manifest.decode().splitlines()}
    actual=set()
    for f in (work/"release").rglob("*"):
        st=f.lstat()
        check(st.st_uid==0 and not st.st_mode & 0o022 and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode) and st.st_nlink==1))
        if stat.S_ISREG(st.st_mode): actual.add(f.relative_to(work/"release").as_posix())
    check(actual==listed|{"SHA256SUMS"})
    config_plan(job)

def deployed_paths(job):
    # 归档不写部署区链接；部署侧被替换为链接或由业务用户可写时拒绝覆盖。
    trusted(ops.DEPLOY)
    release=ROOT/job["job_id"]/"release"
    for p in [".env","VERSION","docker-compose.yml",".env.example","models.yaml","scripts/lib.sh","scripts/backup_now.sh"]:
        x=ops.DEPLOY/p; trusted(x.parent)
        with secure_open(x): pass
    for folder in ("scripts","docs","model-manifests","licenses"):
        for src in (release/folder).rglob("*"):
            dst=ops.DEPLOY/src.relative_to(release)
            for parent in reversed(dst.parents):
                if parent==ops.DEPLOY or ops.DEPLOY in parent.parents:
                    if parent.exists() or parent.is_symlink(): trusted(parent)
            if dst.exists() or dst.is_symlink():
                if src.is_dir(): trusted(dst)
                else:
                    with secure_open(dst): pass

def pre_key_probe(job, app_id):
    # 随作业固定的虚构标记；前后用产品接口验证同一把密钥，不读取历史业务文件。
    marker="SHSI-A04-"+job["job_id"]
    raw,_=ops._run(["exec",app_id,"python","-c",
        "import sys;from app.security.crypto import encrypt;print(encrypt(sys.argv[1].encode()).hex())",marker],
        limit=512,timeout=30)
    cipher=raw.strip()
    check(re.fullmatch(rb"[0-9a-f]{80,480}",cipher),"FAILED")
    dest=ROOT/job["job_id"]/"synthetic.cipher"
    write_new(dest,cipher)

def business_probe(job,inv):
    # 所有输入固定或为本次作业的虚构标记；不读取用户任务和报告，不调用模型。
    marker="SHSI-A04-"+job["job_id"]
    cipher=small(ROOT/job["job_id"]/"synthetic.cipher",512,private=True).decode()
    app_check="""import sys,http.client,json
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.runtime.migration import MigrationContext
from app.db.session import get_engine
from app.security.crypto import decrypt
with get_engine().connect() as db:
    heads=set(MigrationContext.configure(db).get_current_heads())
wanted=set(ScriptDirectory.from_config(Config('/srv/backend/alembic.ini')).get_heads())
if not wanted or heads!=wanted: raise SystemExit(1)
if decrypt(bytes.fromhex(sys.argv[1])) != sys.argv[2].encode(): raise SystemExit(1)
conn=http.client.HTTPConnection('127.0.0.1',8000,timeout=7)
conn.request('GET','/api/v1/auth/me'); response=conn.getresponse()
if response.status!=401 or not isinstance(json.loads(response.read(8192)),dict): raise SystemExit(1)
"""
    ops._run(["exec",inv["app"][0],"python","-c",app_check,cipher,marker],limit=512,timeout=45)
    convert_check=r"""import sys,io
from app.parsing.legacy import convert
from docx import Document
mark=sys.argv[1]
doc=Document(io.BytesIO(convert(("{\\rtf1\\ansi "+mark+"}").encode(),"rtf")))
if mark not in [p.text.strip() for p in doc.paragraphs]: raise SystemExit(1)
"""
    ops._run(["exec",inv["worker"][0],"python","-c",convert_check,marker],limit=512,timeout=330)
    # 不能仅凭进程存在认定 worker 正常：排入实际离线备份队列，等待本次 job 完成。
    queue_check="""import time
from sqlalchemy import select,func
from app.backup.job import enqueue_backup
from app.db.models import BackupRecord,Job
from app.db.session import get_sessionmaker
sm=get_sessionmaker()
with sm() as db:
    job=enqueue_backup(db,trigger='manual',user_id=None)
    if job is None: raise SystemExit(1)
    db.flush(); jid=job.id
    last=db.scalar(select(func.max(BackupRecord.id))) or 0
    db.commit()
deadline=time.monotonic()+3600
while time.monotonic()<deadline:
    with sm() as db:
        item=db.get(Job,jid)
        if item is None or item.status=='failed': raise SystemExit(1)
        if item.status=='done':
            results=db.scalars(select(BackupRecord).where(BackupRecord.id>last,BackupRecord.trigger=='manual')).all()
            if len(results)!=1 or results[0].status!='success' or not results[0].size_bytes: raise SystemExit(1)
            break
    time.sleep(2)
else: raise SystemExit(1)
"""
    ops._run(["exec",inv["app"][0],"python","-c",queue_check],limit=512,timeout=3650)

def quiesce(job):
    # 在途备份可能耗时；停机前重读宿主磁盘/版本/镜像证据及当前信任锚。
    info=package.ReleaseInfo(**json.loads(small(ROOT/job["job_id"]/"evidence.json",16384)))
    context_check(job,info);gate(job);deployed_paths(job)
    docker=ops.Docker()
    inv=docker.inventory()
    check(all(inv[n][0] and inv[n][1]["state"]=="running" for n in ("db","worker","app")))
    pre_key_probe(job,inv["app"][0])
    with docker.idle(inv["db"][0]):
        gate(job)
        # 竞态边界：db/jobs 写锁跨越 app + worker 停止；只停本部署已验证的两个实例。
        ops._run(["stop","--timeout","12",inv["app"][0],inv["worker"][0]],timeout=40)
        for k in ("app","worker"):
            raw,_=ops._run(["inspect","--format","{{.State.Running}}",inv[k][0]],limit=32)
            check(raw.strip()==b"false")

def run(job,lock):
    jid=job["job_id"]; work=ROOT/jid
    try:
        mark(jid,"running","RUNNING")
        work=frozen(job)
        info=inspect_frozen(job,work)
        context_check(job,info,before_extract=not (work/"release").exists())
        release=extract(work,info)
        gate(job);deployed_paths(job)
        inv=ops.Docker().inventory()
        check(inv["db"][0] and inv["db"][1]["state"]=="running")
        with ops.Docker().idle(inv["db"][0]): pass
        # 不把进程组放在客户端连接下。由 unit 管整个服务 cgroup，中断不自动再次应用。
        status=subprocess.run(["/bin/bash",str(LIB/"upgrade.sh"),"--controlled"],cwd=release,env=ENV,
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=7200)
        if status.returncode==78: raise Stop("MANUAL_CADDY")
        if status.returncode==75: raise Stop("BUSY")
        check(status.returncode==0,"FAILED")
        target=ops.Docker().release_context()
        inv=ops.Docker().inventory()
        check(target["installed_version"]==job["to_version"]
              and all(inv[k][0] and inv[k][1]["state"]=="running" for k in ("app","worker","web","db","converter"))
              and inv["app"][1]["health"]=="healthy"
              and all(v in target["images"].get(n,[]) for n,v in {
                **info.built_images, **{n:x[1] for n,x in info.reused_images.items()}}.items()),"FAILED")
        business_probe(job,inv)
        baseline=ROOT/"managed-caddy.json"
        fd,tmp=tempfile.mkstemp(prefix=".baseline-",dir=ROOT)
        with os.fdopen(fd,"w") as f:
            json.dump(info.caddy_hashes,f); f.flush();os.fsync(f.fileno())
        os.replace(tmp,baseline);syncdir(ROOT)
        mark(jid,"succeeded","OK")
        # 成功回执不可因事后暂存清理失败而改判。
        shutil.rmtree(work,ignore_errors=True)
    except Exception as exc:
        code=exc.code if isinstance(exc,(Stop,ops.Refused)) else "FAILED"
        if code=="MANUAL_CADDY":
            (work/"paused").touch(mode=0o600);syncdir(work);mark(jid,"manual_caddy",code)
        else:
            mark(jid,"failed",code if code in {"FAILED","BUSY","EVIDENCE_CHANGED","UNAVAILABLE"} else "FAILED")
    finally: os.close(lock)

def submit(job,resume):
    jid=job["job_id"]
    with LOCK:
        old=receipt(jid)
        if old and not resume:
            check(all(old[k]==v for k,v in job.items()),"CONFLICT")
            return old
        if resume:
            check(old is not None,"NOT_FOUND")
            if old["state"]!="manual_caddy": return old
            job={k:old[k] for k in FIELDS[:5]}
        with database() as db:
            check(not db.execute("SELECT 1 FROM jobs WHERE job_id<>? AND (state IN ('queued','running','manual_caddy') OR (state IN ('failed','interrupted') AND cleared=0))",(jid,)).fetchone(),"BUSY")
        owner=pwd.getpwnam("aireview-ops").pw_uid
        lockfile=secure_open(ops.STATE/"maintenance.lock",owner,private=True)
        with lockfile:
            lock=os.dup(lockfile.fileno())
        try:
            try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise Stop("BUSY") from None
            if not resume:
                with database() as db:
                    db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,'queued','QUEUED',0)",[job[k] for k in FIELDS[:5]])
            else:
                with database() as db:
                    check(db.execute("UPDATE jobs SET state='queued',code='QUEUED' WHERE job_id=? AND state='manual_caddy'",(jid,)).rowcount==1,"CONFLICT")
            reply=receipt(jid)
            threading.Thread(target=run,args=(job,lock),daemon=True).start()
            return reply
        except BaseException:
            os.close(lock); raise

def call(msg):
    check(type(msg) is dict and all(type(x) is str for x in msg.values()),"INVALID")
    action=msg.get("action")
    if action=="upgrade_ready" and set(msg)=={"action"}:
        enabled();pin();return {"ready":True}
    jid=msg.get("job_id","")
    check(ID.fullmatch(jid),"INVALID")
    if action=="upgrade_submit":
        check(set(msg)=={"action",*FIELDS[:5]} and ID.fullmatch(msg["package_id"]) and HEX.fullmatch(msg["sha256"])
              and VER.fullmatch(msg["from_version"]) and VER.fullmatch(msg["to_version"]),"INVALID")
        enabled();return submit({k:msg[k] for k in FIELDS[:5]},False)
    check(set(msg)=={"action","job_id"} and action in ("upgrade_job","upgrade_resume"),"INVALID")
    if action=="upgrade_resume":
        enabled();return submit({"job_id":jid},True)
    result=receipt(jid);check(result is not None,"NOT_FOUND");return result

def serve():
    trusted(ROOT)
    check(stat.S_IMODE(ROOT.stat().st_mode)==0o700 and os.geteuid()==0)
    trusted(SOCK.parent);check(SOCK.parent.stat().st_gid==10001)
    uid=pwd.getpwnam("aireview-ops").pw_uid;check(uid not in (0,10001))
    with database() as db:
        db.execute("CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY,package_id TEXT NOT NULL,sha256 TEXT NOT NULL,from_version TEXT NOT NULL,to_version TEXT NOT NULL,state TEXT NOT NULL,code TEXT NOT NULL,cleared INTEGER NOT NULL)")
        db.execute("UPDATE jobs SET state='interrupted',code='INTERRUPTED' WHERE state IN ('queued','running')")
    if os.path.lexists(SOCK):
        s=SOCK.lstat();check(stat.S_ISSOCK(s.st_mode) and s.st_uid==0);SOCK.unlink()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as server:
        server.bind(str(SOCK));os.chown(SOCK,0,10001);os.chmod(SOCK,0o660);server.listen(8)
        while True:
            conn,_=server.accept()
            with conn:
                try:
                    conn.settimeout(2)
                    _,peer,_=struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                    check(peer==uid,"FORBIDDEN")
                    raw=bytearray();deadline=time.monotonic()+2
                    while len(raw)<1024 and b"\n" not in raw:
                        conn.settimeout(max(.01,deadline-time.monotonic()))
                        chunk=conn.recv(1024-len(raw));check(chunk and time.monotonic()<deadline,"INVALID");raw.extend(chunk)
                    check(raw.endswith(b"\n") and raw.count(b"\n")==1,"INVALID")
                    response={"ok":True,"data":call(json.loads(raw,object_pairs_hook=ops.pairs))}
                except (Stop,ops.Refused) as exc: response={"ok":False,"code":exc.code}
                except Exception: response={"ok":False,"code":"UNAVAILABLE"}
                try: conn.sendall(json.dumps(response,separators=(",",":")).encode()+b"\n")
                except OSError: pass

def main(args):
    os.umask(0o077);check(os.geteuid()==0)
    if args==["serve"]:
        trusted(ROOT)
        # systemd 外误启的第二个进程不能改回执、替换活动 socket 或再执行升级。
        with (ROOT/"executor.lock").open("a+b") as singleton:
            fcntl.flock(singleton,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return serve()
    check(len(args) in (2,3) and ID.fullmatch(args[1]),"INVALID")
    cmd,jid=args[:2]
    job=receipt(jid);check(job is not None)
    if cmd in ("gate","quiesce","config-plan","config-apply") and len(args)==2:
        check(job["state"]=="running")
        if cmd=="gate": gate(job)
        elif cmd=="config-plan":
            for n in sorted(config_plan(job)): print(n)
        elif cmd=="config-apply": apply_config(job)
        else: quiesce(job)
    elif cmd in ("review","acknowledge"):
        check(job["state"]=="manual_caddy")
        fp,pending,current,expected=caddy(job)
        check(not pending and set(current)==set(expected))
        if cmd=="review" and len(args)==2:
            for n in sorted(expected): print(n,"unchanged" if current[n]==expected[n] else "review")
            print(fp)
        else:
            check(cmd=="acknowledge" and len(args)==3 and args[2]==fp)
            w=ROOT/jid;tmp=w/".review.pending"
            tmp.unlink(missing_ok=True);write_new(tmp,fp.encode());os.replace(tmp,w/"review.json");syncdir(w)
    elif cmd=="cancel-review" and len(args)==2:
        # 撤回一个尚未停机的审阅停点；与并发恢复抢同一数据库条件，不接收包名或路径。
        with database() as db:
            check(db.execute("UPDATE jobs SET state='interrupted',code='INTERRUPTED',cleared=1 WHERE job_id=? AND state='manual_caddy'",(jid,)).rowcount==1,"CONFLICT")
        if (ROOT/jid).exists(): shutil.rmtree(ROOT/jid)
    elif cmd=="close-recovery" and len(args)==2:
        check(job["state"] in ("failed","interrupted"))
        with database() as db: db.execute("UPDATE jobs SET cleared=1 WHERE job_id=?",(jid,))
        # 保留回执；仅宿主完成手工恢复后才回收这份独立暂存包。
        if (ROOT/jid).exists(): shutil.rmtree(ROOT/jid)
    else: raise Stop("INVALID")

if __name__=="__main__":
    try: main(sys.argv[1:])
    except (Stop,ops.Refused) as exc: sys.exit({"MANUAL_CADDY":78,"BUSY":75}.get(exc.code,1))
    except Exception: sys.exit(1)
