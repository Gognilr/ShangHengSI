"""回环 TLS + 临时 Ed25519 签发与上传。不会接触真实服务或使用企业密钥。"""
import contextlib
import hashlib
import json
import os
import runpy
import ssl
import subprocess as sp
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG="/api/v1/admin/ops/updates/packages"
ID="1"*32
CSRF="a"*64
COOKIE="b"*43
DATA=b"synthetic staging fixture"
SHA=hashlib.sha256(DATA).hexdigest()


def receipt_sinks():
    # 已经确认暂存后，即便 stdout 管道断开也能向 stderr 交付同一编号；双端均不可写不改结果。
    report=runpy.run_path(str(ROOT/"scripts/submit_server_release.py"))["_stage_receipt"]
    read,write=os.pipe();os.close(read)
    with os.fdopen(write,"w",encoding="cp1252") as broken, tempfile.TemporaryFile("w+",encoding="cp1252") as backup:
        with contextlib.redirect_stdout(broken),contextlib.redirect_stderr(backup): report(ID)
        backup.seek(0); assert backup.read().startswith("STAGED "+ID+" NOT_DEPLOYED")
        with contextlib.redirect_stdout(broken),contextlib.redirect_stderr(broken): report(ID)


def main():
    receipt_sinks()
    received=bytearray()
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def handle_req(self):
            path=self.path
            raw=self.rfile.read(int(self.headers.get("Content-Length",0)))
            calls.append((self.command,path))
            def row():
                return dict(id=ID,sha256=SHA,expected_bytes=len(DATA),received_bytes=len(received),
                            state="staged" if len(received)==len(DATA) else "uploading")
            login=path=="/api/v1/auth/login"
            if login:
                assert json.loads(raw)=={"username":"fixture","password":"sample"}
                body={"csrf_token":CSRF,"user":{"permissions":["sys.ops"],"must_change_password":False}}
            else:
                assert self.headers["Cookie"]=="aireview_session="+COOKIE and self.headers["X-CSRF-Token"]==CSRF
                if path==PKG and self.command=="GET":
                    body={"items":[],"max_bytes":1000,"chunk_bytes":7}
                elif path==PKG and self.command=="POST":
                    j=json.loads(raw);assert set(j)=={"signature"} and json.loads(j["signature"])["sha256"]==SHA
                    body=row()
                elif path==PKG+"/"+ID+"/content":
                    assert self.command=="PUT" and self.headers["X-Upload-Offset"]==str(len(received))
                    received.extend(raw);assert DATA.startswith(bytes(received));body=row()
                else:
                    assert path=="/api/v1/auth/logout" and self.command=="POST";body={}
            wire=json.dumps(body).encode()
            self.send_response(200)
            if login:self.send_header("Set-Cookie","aireview_session="+COOKIE+"; Secure; HttpOnly")
            self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
        do_GET=do_POST=do_PUT=handle_req
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        def openssl(*args):
            sp.run(["openssl",*args],cwd=d,check=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        openssl("genpkey","-algorithm","ED25519","-out","test.key")
        openssl("pkey","-in","test.key","-pubout","-out","test.pub")
        openssl("req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=loopback",
                "-addext","subjectAltName=IP:127.0.0.1","-keyout","tls.key","-out","tls.crt")
        srv=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        sslctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);sslctx.load_cert_chain(d/"tls.crt",d/"tls.key")
        srv.socket=sslctx.wrap_socket(srv.socket,server_side=True)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            archive=d/"fixture.tar.gz";archive.write_bytes(DATA)
            cmd=[sys.executable,str(ROOT/"scripts/publish_approved_release.py"),str(archive),"--key","test.key",
                 "--verify-key","test.pub","--ca","tls.crt","--server",f"https://127.0.0.1:{srv.server_port}",
                 "--user","fixture","--approved-sha256"]
            def invoke(sha):
                return sp.run([*cmd,sha],cwd=d,input=b"sample\n",capture_output=True,timeout=25)
            assert invoke("0"*64).returncode!=0 and not calls
            p=invoke(SHA);assert p.returncode==0 and bytes(received)==DATA,p.stderr[-250:]
            assert ("STAGED "+ID+" NOT_DEPLOYED").encode() in p.stdout
            parts=calls.count(("PUT",PKG+"/"+ID+"/content"))
            p=invoke(SHA);assert p.returncode==0 and calls.count(("PUT",PKG+"/"+ID+"/content"))==parts
            assert calls.count(("POST","/api/v1/auth/logout"))==2
        finally:
            srv.shutdown();srv.server_close()
    print("PASS independent approved digest; ephemeral Ed25519; loopback TLS/CSRF; staged once; no deployment")

if __name__=="__main__":
    main()
