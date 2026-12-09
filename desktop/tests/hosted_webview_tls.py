"""Only for an explicitly selected, disposable GitHub Windows VM. No external TLS endpoints.

The application never receives a private key or adds a trust anchor. One synthetic OS-trust control
is temporarily provisioned only on the explicitly authorized disposable runner; the private-company and foreign roots are never installed.
"""
import contextlib
import datetime as dt
import http.server
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

def certificate(label, signing=None, *, hostname="localhost", expired=False):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,label if signing is None else hostname)])
    now=dt.datetime.now(dt.timezone.utc)
    start=now-dt.timedelta(days=3 if expired else 1)
    end=now+dt.timedelta(days=-1 if expired else 2)
    ca=signing is None
    builder=(x509.CertificateBuilder().subject_name(name).issuer_name(name if ca else signing[1].subject)
             .public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(start)
             .not_valid_after(end).add_extension(x509.BasicConstraints(ca=ca,path_length=0 if ca else None),critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),False)
             .add_extension(x509.KeyUsage(digital_signature=True,content_commitment=False,key_encipherment=not ca,
                 data_encipherment=False,key_agreement=False,key_cert_sign=ca,crl_sign=ca,
                 encipher_only=None,decipher_only=None),critical=True))
    if not ca:
        builder=(builder.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signing[0].public_key()),False)
                 .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]),False)
                 .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),False))
    return key,builder.sign(key if ca else signing[0],hashes.SHA256())

def windows_store(verb,arg):
    # Standard administrator provisioning only on this disposable runner. Never import a private key.
    return subprocess.run(["certutil.exe",verb,"Root",str(arg)],capture_output=True,text=True,timeout=30)

def trust_count(thumb,store="LocalMachine"):
    assert store in ("LocalMachine","CurrentUser")
    assert all(ch in "0123456789ABCDEF" for ch in thumb) and len(thumb)==40
    query=(["certutil.exe"]+(["-user"] if store=="CurrentUser" else [])+["-store","Root",thumb])
    r=subprocess.run(query,capture_output=True,text=True,timeout=20)
    if r.returncode==0:
        # Do not print or enumerate other trust anchors; query only the generated fingerprint.
        assert thumb.lower() in r.stdout.lower().replace(" ",""),"fingerprinted object not identified"
        return 1
    if r.returncode&0xffffffff in (0x80092004,0x80090011):  # CRYPT_E_NOT_FOUND / NTE_NOT_FOUND
        return 0
    raise AssertionError("Could not inspect test fingerprint: "+hex(r.returncode&0xffffffff))


def one(name,root,signer,dir,runner):
    wrong,expired=name=="wrong-host",name=="expired"
    key,leaf=certificate(name,signer,hostname="different.invalid" if wrong else "localhost",expired=expired)
    keyfile,certfile=dir/("key-"+name+".pem"),dir/("leaf-"+name+".pem")
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    certfile.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(certfile,keyfile)
    served,rendered,handshake=threading.Event(),threading.Event(),threading.Event()
    token=secrets.token_hex(16)
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=="/fixture":
                served.set()
                data=('<!doctype html><meta charset=utf-8><title>isolated synthetic page</title><img src="/rendered-'+token+'">').encode()
            elif self.path in ("/native","/native-os"):
                data=b"synthetic-native-response"
            elif self.path=="/rendered-"+token:
                rendered.set();data=b""
            else:
                self.send_error(404);return
            self.send_response(200);self.send_header("Content-Type","text/html");self.send_header("Content-Length",str(len(data)))
            self.end_headers();self.wfile.write(data)
    class Server(http.server.ThreadingHTTPServer):
        daemon_threads=True
        def get_request(self):
            sock,addr=super().get_request();handshake.set();sock.settimeout(5)
            try:return tls.wrap_socket(sock,server_side=True),addr
            except Exception:sock.close();raise
    with Server(("127.0.0.1",0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        with subprocess.Popen([str(runner),str(server.server_port),str(dir),name],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace") as proc:
            lines=[];err=threading.Event()
            def observe():
                for line in proc.stdout:
                    lines.append(line.strip())
                    if line.startswith("fixture-cert-event "):err.set()
            listener=threading.Thread(target=observe,daemon=True);listener.start()
            positive=name in ("system","company")
            deadline=time.monotonic()+38
            try:
                while time.monotonic()<deadline and proc.poll() is None and not (rendered.is_set() if positive else err.is_set()):
                    time.sleep(.05)
                # An error event alone isn't a rejected navigation: WebView2 can retry after the event.
                if not positive and err.is_set():time.sleep(3)
                (dir/("finish-"+name)).touch()
                try:code=proc.wait(10)
                except subprocess.TimeoutExpired:proc.kill();raise
                listener.join(3)
                print("fixture",name,"exit",code,"readiness","fixture-ready true" in lines,"tls arrived",handshake.is_set(),
                      "cert errors",[s.split()[-1] for s in lines if s.startswith("fixture-cert-event ")],
                      "rendered",rendered.is_set(),flush=True)
                if code!=0:
                    print("probe failure summary:",[s[:190] for s in lines if "panick" in s or "WebView2 probe" in s][:3],flush=True)
                assert code==0 and "fixture-ready true" in lines and handshake.is_set(),name
                assert ("native-company-check "+str(name=="company").lower()) in lines,(name,"native configured CA")
                if name=="system": assert "native-default-check true" in lines,"native default OS trust"
                assert err.is_set()==(name!="system"),name
                assert served.is_set()==positive and rendered.is_set()==positive,name
            finally:
                if proc.poll() is None:proc.kill()
                server.shutdown()
                thread.join(5)
                keyfile.unlink(missing_ok=True)

def main():
    assert (os.name=="nt" and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("RUNNER_OS")=="Windows" and os.environ.get("SHSI_TLS_FIXTURE")=="1")
    assert all(os.environ.get(k,"")=="" for k in ("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS","WEBVIEW2_PIPE_FOR_SCRIPT_DEBUGGER",
               "WEBVIEW2_WAIT_FOR_SCRIPT_DEBUGGER","WEBVIEW2_USER_DATA_FOLDER","WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"))
    runner=Path(sys.argv[1]).resolve();assert runner.is_file() and runner.name=="hosted_webview_tls_probe.exe"
    label="SHSI-ephemeral-"+secrets.token_hex(12)
    system=certificate(label+"-os");company=certificate(label+"-company");other=certificate(label+"-other")
    # SHA-1 only selects a cert by Windows store thumbprint, not for verifying any signature.
    thumbs=[x[1].fingerprint(hashes.SHA1()).hex().upper() for x in (system,company,other)]
    temp=Path(tempfile.mkdtemp(prefix="shsi-tls-",dir=os.environ["RUNNER_TEMP"]))
    try:
        os_pub=temp/"fixture-os.cer";os_pub.write_bytes(system[1].public_bytes(serialization.Encoding.DER))
        (temp/"company.pub.pem").write_bytes(company[1].public_bytes(serialization.Encoding.PEM))
        failures=[]
        def try_case(name,signer):
            try: one(name,company,signer,temp,runner)
            except (AssertionError,subprocess.SubprocessError,OSError) as exc:
                failures.append(name+":"+str(exc)[:120]);print("FAIL case",name,type(exc).__name__,flush=True)
        # Do not let OS trust provisioning obscure the four independent private-CA cases.
        for name,signer in (("company",company),("untrusted",other),("wrong-host",company),("expired",company)):
            try_case(name,signer)
        assert all(trust_count(t,store)==0 for t in thumbs for store in ("CurrentUser","LocalMachine"))
        added=windows_store("-addstore",os_pub)
        print("test root provisioning exit",added.returncode,flush=True)
        assert added.returncode==0 and trust_count(thumbs[0])==1
        try_case("system",system)
        assert not failures,failures
    finally:
        # Always attempt removal by the generated thumbprint, even when a prior readback failed.
        windows_store("-delstore",thumbs[0])
        assert all(trust_count(t,store)==0 for t in thumbs for store in ("CurrentUser","LocalMachine")),"test root cleanup"
        # Child WebView2 may still briefly hold its disposable cache while shutting down.
        for key in temp.glob("key-*.pem"): key.unlink(missing_ok=True)
        shutil.rmtree(temp,ignore_errors=True)
        print("PASS disposable VM test root removed from LocalMachine; uninstalled private/foreign roots stayed absent",flush=True)

if __name__=="__main__":main()
