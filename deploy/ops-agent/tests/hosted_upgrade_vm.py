"""Disposable GitHub-hosted VM only: real signed-upgrade unit against an inert synthetic deployment."""
import grp
import hashlib
import io
import json
import os
import re
import subprocess as sp
import tarfile
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from hosted_vm_probe import PROJECT, HERE, COMPOSE, raw, ok, stamp, sql, wait, run

FROM, TO = "3.9.0", "3.9.1"
UNIT = "aireview-upgrade.service"
CONTROL = "/usr/lib/aireview-upgrade/upgrade_agent.py"
SCRIPT = HERE.parent / "scripts"
CADDY = ["Caddyfile", *("caddy/"+s for s in ["development.global","development.tls","custom.global","custom.tls",
                                                "start.sh","cert.html.template"])]


def require_vm():
    if not (os.environ.get("SHSI_SYNTHETIC_VM")=="1" and os.environ.get("GITHUB_ACTIONS")=="true" and
            os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("RUNNER_OS")=="Linux" and
            Path("/proc/1/comm").read_text().strip()=="systemd"):
        raise SystemExit("Disposable GitHub-hosted Ubuntu VM only")
    assert not run(["docker","ps","-aq"]), "Refuse a host that already has containers"
    for p in ("/data/apps/aireview","/var/lib/aireview-ops","/run/aireview-ops","/run/aireview-upgrade",
              "/etc/aireview","/data/aireview-updates","/etc/systemd/system/aireview-upgrade.service",
              "/etc/systemd/system/aireview-ops.service","/usr/lib/aireview-upgrade"):
        assert not os.path.lexists(p),"Nonempty pre-existing deployment"
    data=Path("/data")
    assert not data.is_mount() and (not data.exists() or (data.is_dir() and not any(data.iterdir())))


def disk(tmp):
    # Fresh sparse image and dedicated container data. Never delete or move pre-existing runner image data.
    image=tmp/"synthetic-data.img"
    with image.open("xb") as f: f.truncate(10<<30)
    run(["mkfs.ext4","-q","-F",str(image)])
    run(["sudo","mkdir","-p","/data"])
    run(["sudo","mount","-o","loop",str(image),"/data"])
    run(["sudo","install","-d","-m","0755","/data/docker","/data/containerd"])
    run(["sudo","systemctl","stop","docker.socket","docker.service","containerd.service"])
    # The real install script requires containerd and Docker to use non-root filesystems.
    run(["sudo","mkdir","-p","/var/lib/containerd"])
    run(["sudo","mount","--bind","/data/containerd","/var/lib/containerd"])
    defaults=Path("/etc/docker/daemon.json")
    config=json.loads(run(["sudo","cat",str(defaults)])) if defaults.exists() else {}
    config["data-root"]="/data/docker"
    src=tmp/"runner-docker.json";src.write_text(json.dumps(config))
    run(["sudo","install","-d","/etc/docker"])
    run(["sudo","install","-m","0644",str(src),str(defaults)])
    run(["sudo","systemctl","start","containerd.service","docker.socket","docker.service"])
    assert run(["docker","info","--format","{{.DockerRootDir}}"])=="/data/docker"


def write(tmp, dest, data, mode="0644", owner=None):
    p=tmp/uuid4().hex;p.write_bytes(data if isinstance(data,bytes) else data.encode())
    cmd=["sudo","install","-D","-m",mode]
    if owner:cmd+=["-o",owner,"-g",owner]
    run(cmd+[str(p),str(dest)])
    p.unlink()


def install(tmp):
    for dest in (PROJECT,PROJECT/"backup",PROJECT/"caddy"):
        run(["sudo","install","-d","-m","0755",str(dest)])
    light={"network_mode":"none","read_only":True,"pull_policy":"never",
           "command":["python","-u","-c","import signal,sys,time;signal.signal(signal.SIGTERM,lambda *_:sys.exit(0));time.sleep(3600)"]}
    health={"test":["CMD","python","-c","pass"],"interval":"1s","timeout":"2s","retries":4}
    app={**light,"image":"aireview-backend:${APP_VERSION}","user":"10001:10001","healthcheck":health,
         "environment":{"COMPOSE_PROFILES":""},"volumes":["./.ops-socket:/run/aireview-ops:ro","update_staging:/data/update-staging"]}
    config={"name":"aireview","volumes":{"update_staging":{},"db_data":{}},"services":{
        "app":app,"worker":{**light,"image":"aireview-backend:${APP_VERSION}"},
        "web":{**light,"image":"aireview-web:${APP_VERSION}"},
        "converter":{**light,"image":"aireview-converter:${APP_VERSION}"},
        "db":{"image":"aireview-db:${APP_VERSION}","pull_policy":"never","network_mode":"none",
              "volumes":["db_data:/var/lib/postgresql/data"],"environment":{
              "POSTGRES_DB":"aireview","POSTGRES_USER":"aireview","POSTGRES_PASSWORD":"synthetic-only"}}}}
    common={"docker-compose.yml":json.dumps(config).encode(),"models.yaml":b"{}\n",".env.example":b"# synthetic\n"}
    for name in CADDY:common[name]=b"# synthetic fixed config\n"
    for name in ("lib","upgrade","install","restore","rotate_key"):
        common[f"scripts/{name}.sh"]=(SCRIPT/(name+".sh")).read_bytes()
    # Exact --wait boundary, with a real dump of this dummy jobs table instead of the enterprise backup pipeline.
    common["scripts/backup_now.sh"]=b'''#!/bin/bash
set -euo pipefail
[[ "$#" == 1 && "$1" == --wait ]]
cd /data/apps/aireview
docker compose exec -T db pg_dump -U aireview -d aireview --table=jobs > backup/synthetic-preupgrade.sql
test -s backup/synthetic-preupgrade.sql
'''
    for name, data in common.items(): write(tmp,PROJECT/name,data,"0755" if name.endswith(".sh") else "0644")
    write(tmp,PROJECT/"VERSION",FROM+"\n")
    write(tmp,PROJECT/".env",f"APP_VERSION={FROM}\nBACKUP_HOST_DIR=/data/apps/aireview/backup\nCOMPOSE_PROFILES=\n","0600")
    write(tmp,PROJECT/"secrets/master_key",b"synthetic placeholder - only existence tested","0600")
    for name in ("ops_agent.py","upgrade_agent.py","install_ops_agent.sh","install_upgrade_agent.sh","aireview-ops.service","aireview-upgrade.service"):
        write(tmp,PROJECT/"ops-agent"/name,(HERE/name).read_bytes())
    write(tmp,PROJECT/"ops-agent/release_package.py",(HERE.parents[1]/"backend/app/ops/release_package.py").read_bytes())
    try: assert grp.getgrgid(10001).gr_name=="aireview"
    except KeyError:run(["sudo","groupadd","-g","10001","aireview"])
    run(["sudo","bash",str(PROJECT/"ops-agent/install_ops_agent.sh"),"--install"])
    run(["sudo","systemctl","start","aireview-ops.service"])
    for image in ("python:3.12-slim","postgres:16.15"):run(["docker","pull",image])
    for name in ("web","backend","converter","db"):
        run(["docker","tag","postgres:16.15" if name=="db" else "python:3.12-slim",f"aireview-{name}:{FROM}"])
    run(COMPOSE+["up","--no-build","--pull","never","-d"])
    wait(lambda:sql("SELECT 1")=="1")
    sql("CREATE TABLE jobs(status text NOT NULL)")
    wait(lambda: ok({"action":"release_context"})["installed_version"]==FROM)
    assert raw({"action":"upgrade_ready"})["ok"] is False
    key,pub=tmp/"fixture-key",tmp/"fixture.pub"
    run(["openssl","genpkey","-algorithm","ED25519","-out",str(key)])
    run(["openssl","pkey","-in",str(key),"-pubout","-out",str(pub)])
    write(tmp,Path("/etc/aireview/release-trust/release-signing.pub"),pub.read_bytes())
    run(["sudo","bash",str(PROJECT/"ops-agent/install_upgrade_agent.sh"),"--check"])
    run(["sudo","bash",str(PROJECT/"ops-agent/install_upgrade_agent.sh"),"--install"])
    assert not Path("/etc/aireview/upgrade-enabled").exists()
    write(tmp,Path("/etc/aireview/upgrade-enabled"),b"","0600")
    run(["sudo","systemctl","start",UNIT])
    wait(lambda:raw({"action":"upgrade_ready"}).get("data")=={"ready":True})
    staging=Path(run(["docker","volume","inspect","--format","{{.Mountpoint}}","aireview_update_staging"]))
    assert staging==Path("/data/docker/volumes/aireview_update_staging/_data")
    run(["sudo","chown","10001:10001",str(staging)]);run(["sudo","chmod","0700",str(staging)])
    return common,key,staging


def stage(tmp,common,key,staging,*,changed=False,bad=False):
    files={**common,"VERSION":(TO+"\n").encode(),"model-manifests/asr.sha256":b"# fixture\n",
           "model-manifests/mt.sha256":b"# fixture\n","images/images.txt":b""}
    if changed:files["Caddyfile"]=b"# synthetic candidate, retain installed config after human review\n"
    ids={name:run(["docker","image","inspect","--format","{{.Id}}",f"aireview-{name}:{FROM}"])
         for name in ("web","backend","converter","db")}
    files["images/reuse.txt"]="".join(f"{n} {FROM} {v}\n" for n,v in ids.items()).encode()
    files["SHA256SUMS"]="".join(f"{hashlib.sha256(d).hexdigest()}  ./{n}\n" for n,d in sorted(files.items())).encode()
    pkg=uuid4().hex; blob=tmp/(pkg+".gz")
    with tarfile.open(blob,"w:gz",format=tarfile.GNU_FORMAT) as tar:
        for n,data in files.items():
            member=tarfile.TarInfo(f"aireview-{TO}-from-{FROM}/"+n);member.size=len(data);member.mode=0o644
            tar.addfile(member,io.BytesIO(data))
    run(["python3",str(SCRIPT/"sign_server_release.py"),str(blob),"--key",str(key)])
    signature=Path(str(blob)+".sig").read_text()
    digest=hashlib.sha256(blob.read_bytes()).hexdigest()
    meta={"created":int(time.time()),"sha256":digest,"expected_bytes":blob.stat().st_size,"signature":signature}
    data=blob.read_bytes()
    if bad:data=data[:-1]+bytes([data[-1]^1])
    write(tmp,staging/(pkg+".pkg"),data,"0600","10001")
    write(tmp,staging/(pkg+".json"),json.dumps(meta),"0600","10001")
    return {"action":"upgrade_submit","job_id":uuid4().hex,"package_id":pkg,"sha256":digest,"from_version":FROM,"to_version":TO}


def read_job(jid):
    msg=raw({"action":"upgrade_job","job_id":jid})
    return msg.get("data",{})


def until(jid,state):
    def probe():
        info=read_job(jid)
        if info.get("state") in ("succeeded","failed","interrupted") and info["state"]!=state:
            raise AssertionError("expected "+state+", received "+info["state"]+"/"+info["code"])
        return info if info.get("state")==state else None
    return wait(probe,120)


def cli(*args):
    return run(["sudo","/usr/bin/python3","-I","-B",CONTROL,*args])


def evidence():
    return ((PROJECT/"VERSION").read_text().strip(),{s:stamp(s) for s in ("db","app","worker","web","converter")})


def main():
    require_vm()
    # Compose reads the installed root:0600 .env, including for exec/ps. Escalate only
    # this disposable test driver; raw() still pins the app peer to uid/gid 10001.
    COMPOSE.insert(0,"sudo")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as td:
        tmp=Path(td);disk(tmp);common,key,staging=install(tmp)
        before=evidence()
        # First confirm neither wrong payload nor a busy deployment can touch a live service.
        fail=stage(tmp,common,key,staging,bad=True)
        ok(fail);f=until(fail["job_id"],"failed")
        assert f["code"]=="EVIDENCE_CHANGED" and evidence()==before,f
        cli("close-recovery",fail["job_id"])
        sql("INSERT INTO jobs(status) VALUES('running')")
        busy=stage(tmp,common,key,staging)
        ok(busy);b=until(busy["job_id"],"failed")
        assert b["code"]=="BUSY" and evidence()==before,b
        assert not (PROJECT/"backup/synthetic-preupgrade.sql").exists()
        cli("close-recovery",busy["job_id"]);sql("UPDATE jobs SET status='done'")
        print("PASS root rejected altered signed bytes; busy deployment untouched; failed receipts retained",flush=True)
        request=stage(tmp,common,key,staging,changed=True);jid=request["job_id"]
        write(tmp,PROJECT/"Caddyfile.new",b"# deliberate synthetic pending change\n")
        ok(request)  # one-shot application socket closes, detached supervisor continues
        until(jid,"manual_caddy")
        assert evidence()==before and not (PROJECT/"backup/synthetic-preupgrade.sql").exists()
        assert not run(["docker","image","ls","-q",f"aireview-backend:{TO}"])
        assert sp.run(["sudo","/usr/bin/python3","-I","-B",CONTROL,"review",jid],capture_output=True).returncode!=0
        run(["sudo","unlink",str(PROJECT/"Caddyfile.new")])  # only our explicitly created synthetic marker
        ok({"action":"upgrade_resume","job_id":jid});until(jid,"manual_caddy")
        assert evidence()==before
        proof=cli("review",jid).splitlines()[-1];assert re.fullmatch(r"[0-9a-f]{64}",proof)
        cli("acknowledge",jid,proof)
        assert read_job(jid)["state"]=="manual_caddy" and evidence()==before
        print("PASS Caddy review paused before backup/image retag/deployment; host acknowledgement alone did not resume",flush=True)
        ok({"action":"upgrade_resume","job_id":jid})
        done=until(jid,"succeeded");assert done["code"]=="OK" and done["job_id"]==jid
        after=evidence();assert after[0]==TO and after[1]["app"]!=before[1]["app"]
        assert (PROJECT/"Caddyfile").read_bytes()==b"# synthetic fixed config\n"
        assert int(run(["sudo","stat","-c","%s",str(PROJECT/"backup/synthetic-preupgrade.sql")]))>0
        assert sql("SELECT count(*) FROM jobs WHERE status='done'")=="1"
        # 只在本次临时 VM 新建独立空库，以同一份变更前样本实测恢复，不覆盖演练服务库。
        sql("CREATE DATABASE fixture_restore")
        dump=run(["sudo","cat",str(PROJECT/"backup/synthetic-preupgrade.sql")])
        restored=COMPOSE+["exec","-T","db","psql","-X","-qAt","-v","ON_ERROR_STOP=1","-U","aireview","-d","fixture_restore"]
        run(restored,stdin=dump+"\n")
        assert run(restored+["-c","SELECT status FROM jobs"])=="done"
        print("PASS identified synthetic pre-upgrade dump restored into a separate empty fixture database; sampled row verified",flush=True)
        assert ok(request)["state"]=="succeeded" and evidence()==after
        run(["sudo","systemctl","restart",UNIT])
        until(jid,"succeeded");assert evidence()==after
        print("PASS real fixed upgrade.sh + mandatory synthetic pg_dump + real Compose switch + healthy replacement app; original receipt survives reconnect/daemon restart, no replay",flush=True)
    # The isolated VM and all its volumes are discarded by the hosted runner. No application cleanup target exists.


if __name__=="__main__":
    try:main()
    except sp.CalledProcessError as e:
        # Avoid emitting captured envs, package bytes, Docker logs or fixture keys.
        reason=(e.stderr or "").lower()
        hints=[h for h in ("permission denied","no such file","invalid","not found","read-only","unknown","not permitted","not running","conflict","no space left","already exists","unable","missing","network","mount","failed") if h in reason]
        print("synthetic VM command failed:", Path(str(e.cmd[0])).name,"exit",e.returncode,"fixed diagnostics",hints,flush=True)
        raise
