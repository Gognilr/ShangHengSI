"""Signed fictional packages only; never build/load an image or run an upgrade here."""
import hashlib
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app.db.models import AuditLog
from app.ops import agent_client, update
from tests.test_ops import ops_user  # noqa: F401

URL = "/api/v1/admin/ops/updates/packages"
IMAGE = "sha256:" + "3" * 64
NAMES = ("backend", "web", "db", "converter")
CADDY = ("Caddyfile", *(f"caddy/{n}" for n in (
    "development.global", "development.tls", "custom.global", "custom.tls", "start.sh", "cert.html.template")))
DUMMY = b"synthetic release fixture\n"
ROOT = Path(__file__).resolve().parents[2]


def package(version="3.9.1", docker_image=None):
    prefix = f"aireview-{version}-from-3.9.0"
    files = {p: DUMMY for p in (*CADDY, ".env.example", "docker-compose.yml", "models.yaml",
              "model-manifests/asr.sha256", "model-manifests/mt.sha256", *(f"scripts/{s}.sh" for s in
              ("lib", "install", "upgrade", "backup_now", "restore", "rotate_key")))}
    import json
    files["docs/运维说明.md"]=b"<!-- shsi-release-note-v1 "+json.dumps({"version":version,"text":"本版合成公告"}).encode()+b" -->\nmanual"
    files["VERSION"] = (version + "\n").encode("ascii")
    files["images/images.txt"] = b""
    reuse=NAMES
    if docker_image:
        image_id, content=docker_image
        files[f"images/aireview-images-{version}.tar"]=content
        files["images/images.txt"]=f"aireview-web:{version} {image_id}\n".encode("ascii")
        reuse=tuple(n for n in NAMES if n!="web")
    files["images/reuse.txt"] = "".join(f"{name} 3.9.0 {IMAGE}\n" for name in reuse).encode("ascii")
    files["SHA256SUMS"] = "".join(f"{hashlib.sha256(data).hexdigest()}  ./{k}\n"
                                  for k, data in sorted(files.items())).encode("utf8")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        for k, data in files.items():
            member = tarfile.TarInfo(prefix + "/" + k)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def staging(monkeypatch, tmp_path):
    from app.config import get_settings
    backup=tmp_path / 'backups'; backup.mkdir()
    monkeypatch.setenv('BACKUP_DIR',str(backup)); get_settings.cache_clear()
    disk, trust = tmp_path / "staging", tmp_path / "trust"
    disk.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setattr(update, "STAGING_DIR", disk)
    monkeypatch.setattr(update, "TRUST_DIR", trust)
    ctx = {"installed_version":"3.9.0", "images":{n:([IMAGE] if n in NAMES else []) for n in (*NAMES,"transcriber","translator")},
           "deploy_free_bytes":30 * 1024**3,"docker_free_bytes":30 * 1024**3,"same_filesystem":True,
           "caddy_hashes":{n:hashlib.sha256(DUMMY).hexdigest() for n in CADDY}, "pending_caddy":False, "caddy_complete":True}
    calls=[]
    def host(action, **kwargs):
        assert action=="release_context" and not kwargs, (action, kwargs)
        calls.append(action)
        return ctx
    monkeypatch.setattr(agent_client, "call", host)
    key = Ed25519PrivateKey.generate()
    pin = trust / "release-signing.pub"
    pin.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    pin.chmod(0o444)
    def sign(data, other=False):
        private = Ed25519PrivateKey.generate() if other else key
        sample = tmp_path / (uuid4().hex + ".tar.gz")
        sample.write_bytes(data)
        ephemeral = tmp_path / (uuid4().hex + ".pem")
        ephemeral.write_bytes(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
        ephemeral.chmod(0o600)
        try:
            subprocess.run([sys.executable,str(ROOT/"deploy/scripts/sign_server_release.py"),str(sample),
                            "--key",str(ephemeral)],check=True,capture_output=True,timeout=15)
            return Path(str(sample)+".sig").read_text()
        finally:
            ephemeral.unlink(missing_ok=True)
            sample.unlink(missing_ok=True)
    yield sign, ctx, calls, disk, pin
    get_settings.cache_clear()


def create(client, token, signature):
    return client.post(URL, headers={"X-CSRF-Token":token},json={"signature":signature})


def put(client, token, receipt, offset, data):
    return client.put(f"{URL}/{receipt['id']}/content",content=data,
                      headers={"X-CSRF-Token":token,"Content-Type":"application/octet-stream","X-Upload-Offset":str(offset)})


def checked(client, token, receipt):
    res = client.post(f"{URL}/{receipt['id']}/preflight",headers={"X-CSRF-Token":token})
    assert res.is_success, (res.status_code, res.text)
    body=res.json()
    assert body["remote_execution"] is False
    return body, {r["id"]:r for r in body["checks"]}


def test_real_offline_signer_chunk_resume_and_read_only_prerequisites(ops_user,staging,db_sessionmaker):
    op,csrf=ops_user
    sign,ctx,calls,_,_=staging
    data=package()
    res=create(op,csrf,sign(data))
    assert res.is_success, res.text
    receipt=res.json()
    assert receipt["received_bytes"]==0 and receipt["state"]=="uploading"
    half=len(data)//2
    part=put(op,csrf,receipt,0,data[:half])
    assert part.is_success and part.json()["received_bytes"]==half
    assert put(op,csrf,receipt,0,data[:half]).status_code==409
    saved=op.get(URL).json()["items"]
    assert any(r["id"]==receipt["id"] and r["received_bytes"]==half for r in saved)
    done=put(op,csrf,receipt,half,data[half:])
    assert done.is_success and done.json()["state"]=="staged", done.text
    report,checks=checked(op,csrf,receipt)
    assert report["version"]=="3.9.1" and report["sha256"]==hashlib.sha256(data).hexdigest()
    assert report["announcement"]=="本版合成公告" and report["installed_version"]=="3.9.0"
    for name in ("signature","archive","version","base_images","disk"):assert checks[name]["state"]=="pass", checks[name]
    for name in ("pve_snapshot","maintenance_window","recovery"):assert checks[name]["state"]=="manual"
    assert {"backup","caddy"}<=checks.keys()
    assert checks["backup"]["state"]!="pass"
    from app.config import get_settings
    from app.db.base import utcnow
    from app.db.models import BackupRecord
    bname=utcnow().strftime("aireview_%Y%m%d_%H%M.bak"); fake_backup=Path(get_settings().backup_dir)/bname
    fake_backup.write_bytes(DUMMY)
    digest=hashlib.sha256(DUMMY).hexdigest()
    fake_backup.with_suffix(".bak.sha256").write_text(f"{digest}  {bname}\n")
    with db_sessionmaker.begin() as db:
        db.add(BackupRecord(trigger="manual",status="success",file_name=bname,size_bytes=len(DUMMY),
                            sha256=digest,finished_at=utcnow()))
    report,checks=checked(op,csrf,receipt)
    assert report["state"]=="manual_review" and checks["backup"]["state"]=="pass",checks
    fake_backup.write_bytes(b"z"*len(DUMMY))
    _,checks=checked(op,csrf,receipt);assert checks["backup"]["state"]=="blocked"
    ctx["images"]["backend"]=[]
    _,checks=checked(op,csrf,receipt);assert checks["base_images"]["state"]=="blocked"
    ctx["images"]["backend"]=[IMAGE];ctx["docker_free_bytes"]=1;ctx["deploy_free_bytes"]=1
    report,checks=checked(op,csrf,receipt);assert report["state"]=="blocked" and checks["disk"]["state"]=="blocked"
    ctx["installed_version"]="3.9.1"
    _,checks=checked(op,csrf,receipt);assert checks["version"]["state"]=="blocked"
    ctx["pending_caddy"]=True
    _,checks=checked(op,csrf,receipt);assert checks["caddy"]["state"]!="pass"
    assert calls and set(calls)=={"release_context"}
    with db_sessionmaker() as db:
        actions=db.scalars(select(AuditLog.action)).all()
        assert not any("execute" in a or "upgrade_start" in a for a in actions)
    removed=op.request("DELETE",URL+"/"+receipt["id"],json={"confirm":True},headers={"X-CSRF-Token":csrf})
    assert removed.status_code==204 and op.get(URL).json()["items"]==[]


def test_signed_staging_denies_untrusted_source_wrong_bytes_and_other_accounts(
        ops_user,staging,make_user,login,db_sessionmaker):
    from app.db.models import UserRole,Role
    op,csrf=ops_user
    sign,_,calls,_,pin=staging
    data=package()
    sig=sign(data)
    for unsigned in ("", "{}", sign(data, other=True)):
        assert create(op,csrf,unsigned).status_code==422
    make_user("ordinary_reader")
    reader,key=login("ordinary_reader")
    assert reader.get(URL).status_code==403 and create(reader,key,sig).status_code==403
    assert op.post(URL,json={"signature":sig}).status_code==403
    other=make_user("second_operator")
    with db_sessionmaker.begin() as db:
        role=db.scalar(select(Role).where(Role.name=="synthetic-ops"))
        db.add(UserRole(user_id=other.id,role_id=role.id))
    c2,k2=login("second_operator")
    res=create(op,csrf,sig)
    assert res.is_success,res.text
    rid=res.json()
    assert c2.get(URL).json()["items"]==[]
    assert put(c2,k2,rid,0,data).status_code==404
    assert c2.post(URL+"/"+rid["id"]+"/preflight",headers={"X-CSRF-Token":k2}).status_code==404
    assert c2.request("DELETE",URL+"/"+rid["id"],headers={"X-CSRF-Token":k2},json={"confirm":True}).status_code==404
    damaged=bytearray(data);damaged[-1]^=1
    rejected=put(op,csrf,rid,0,bytes(damaged))
    # Receiving all bytes is not verification. A corrupt body may be staged, never pass preflight.
    if rejected.is_success:
        rejected=op.post(URL+"/"+rid["id"]+"/preflight",headers={"X-CSRF-Token":csrf})
    assert rejected.status_code==422 and not calls
    pin.unlink()
    assert create(op,csrf,sig).status_code==503

def test_real_docker_save_if_supplied(ops_user,staging):
    """Hosted gate supplies the real output of docker save for an inert one-file Linux image."""
    saved=os.environ.get("SHSI_FIXTURE_DOCKER_SAVE")
    if not saved:
        pytest.skip("Disposable docker-save artifact not provided")
    path=Path(saved)
    assert path.stat().st_size<12*1024*1024
    op,csrf=ops_user
    signed,*_=staging
    data=package(docker_image=(os.environ["SHSI_FIXTURE_IMAGE_ID"],path.read_bytes()))
    created=create(op,csrf,signed(data));assert created.is_success,created.text
    rid=created.json()
    assert put(op,csrf,rid,0,data).is_success
    report,checks=checked(op,csrf,rid)
    assert checks["archive"]["state"]=="pass" and checks["base_images"]["state"]=="pass"
