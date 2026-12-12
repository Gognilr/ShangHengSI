"""Synthetic-only Windows test using the released WinHTTP/CNG updater; no installation."""
import base64
import contextlib
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

BASE = "3.9.1"
NEW = "3.9.901"
CHANNEL = "/downloads/desktop/"
VERSION = "/api/v1/client/version"
MANIFEST = CHANNEL + "latest.json"
SIGNATURE = MANIFEST + ".sig"


def load_ca_helper(product):
    spec = importlib.util.spec_from_file_location("tls_fixture", product / "desktop/tests/hosted_webview_tls.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.certificate


def json_bytes(data):
    return json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def sig(key, data):
    return base64.b64encode(key.sign(data, ec.ECDSA(hashes.SHA256()))).decode("ascii")


class Feed:
    """Only serves a test API, signed bytes, and package bytes on localhost. No credentials."""
    def __init__(self, work, certificate, root, signer, *, hostname="localhost"):
        self.calls = []
        self.routes = {}
        key, leaf = certificate("Synthetic desktop fixture", signer, hostname=hostname)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        k, c = work / "tls-transient.key", work / "tls-leaf-public.pem"
        try:
            k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            c.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
            tls.load_cert_chain(c, k)
        finally:
            k.unlink(missing_ok=True)
            c.unlink(missing_ok=True)

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(handler):
                self.calls.append(handler.path)
                code, content = self.routes.get(handler.path, (404, b""))
                handler.send_response(code)
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers()
                handler.wfile.write(content)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def seed(self, key, *, version=NEW, min_server=BASE, min_client=BASE, blob=b"Synthetic test contents; this is not executable.",
             wire=None, manifest_key=None, payload_key=None, manifest_mutator=None, unsigned=False):
        name = f"ShanghengSI-{version}-x64-setup.exe"
        route = CHANNEL + name
        manifest = {
            "version": version, "arch": "windows-x86_64", "min_server_version": min_server,
            "notes": "Synthetic signed-channel acceptance only",
            "package": {"filename": name, "url": route, "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
                        "signature": sig(payload_key or key, blob)},
        }
        m = json_bytes(manifest)
        signature = sig(manifest_key or key, m).encode("ascii")
        if manifest_mutator:
            m = manifest_mutator(m)
        self.calls.clear()
        self.routes = {
            VERSION: (200, json_bytes({"server_version": BASE, "min_client_version": min_client,
                                       "desktop_channel_path": MANIFEST, "desktop_download_prefix": CHANNEL})),
            MANIFEST: (200, m), SIGNATURE: (404, b"") if unsigned else (200, signature),
            route: (200, blob if wire is None else wire),
        }
        return name, route, blob


def rust_build(product, env):
    cargo = product / "desktop/src-tauri/Cargo.toml"
    observer = Path(__file__).with_name("observer.rs")
    sibling = cargo.parent / "examples/v392_signed_update_observer.rs"
    assert not sibling.exists()
    shutil.copyfile(observer, sibling)  # Test observer only; product module compilation is unchanged.
    try:
        subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(cargo), "--lib", "update"],
                       cwd=product, env=env, check=True, timeout=2200)
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(cargo), "--example", sibling.stem],
                       cwd=product, env=env, check=True, timeout=400)
    finally:
        sibling.unlink(missing_ok=True)
    return Path(env["CARGO_TARGET_DIR"]) / "debug" / "examples" / (sibling.stem + ".exe")


def run_observer(probe, work, port, cmd):
    p = subprocess.run([str(probe), str(port), str(work), cmd], capture_output=True, check=True, timeout=30)
    return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])


def main():
    assert sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    product = Path(sys.argv[1]).resolve(strict=True)
    parent = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="signed-channel-", dir=parent) as t:
        work = Path(t)
        certificate = load_ca_helper(product)
        root = certificate("Synthetic signing-channel TLS trust only")
        foreign_root = certificate("Synthetic unrelated TLS trust")
        ca = work / "root.pub.pem"
        ca.write_bytes(root[1].public_bytes(serialization.Encoding.PEM))
        key, wrong = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        public = work / "update.pub.pem"
        public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        env = os.environ.copy()
        env["CARGO_TARGET_DIR"] = str(parent / "signed-v392-rust-target")
        for var in ("SHANGHENG_DEFAULT_SERVER_URL", "SHANGHENG_SITE_CA_PATH", "SHANGHENG_UPDATER_PUBKEY_PEM",
                    "SHANGHENG_UPDATER_PUBKEY_PATH", "CARGO_BUILD_TARGET"):
            env.pop(var, None)
        env["SHANGHENG_UPDATER_PUBKEY_PATH"] = str(public)
        probe = rust_build(product, env)
        for label, signer, host in (("foreign-root", foreign_root, "localhost"), ("wrong-host", root, "wrong.invalid")):
            with Feed(work, certificate, root, signer, hostname=host) as feed:
                feed.seed(key)
                status = run_observer(probe, work, feed.port, "check")
                assert status["status"] == "error" and not feed.calls, (label, status, feed.calls)
                print(f"PASS TLS {label} rejected before application request")
        # A refused connection is tested with a bound but non-listening IPv4 socket. No other listener may take the port.
        with contextlib.closing(socket.socket()) as closed:
            closed.bind(("127.0.0.1", 0))
            assert run_observer(probe, work, closed.getsockname()[1], "check")["status"] == "error"
        print("PASS offline check fails closed")
        with Feed(work, certificate, root, root) as feed:
            for label, expected, opts in (
                ("equal-version", "up_to_date", {"version": BASE}),
                ("downgrade", "up_to_date", {"version": "3.9.0", "min_client": "3.9.0"}),
                ("unsupported-server", "incompatible", {"min_server": "3.9.2"}),
                ("bad-manifest-signature", "error", {"manifest_key": wrong}),
                ("unsigned-manifest", "error", {"unsigned": True}),
                ("tampered-manifest", "error", {"manifest_mutator": lambda b: b.replace(b"acceptance", b"fabricated")}),
            ):
                _, route, _ = feed.seed(key, **opts)
                result = run_observer(probe, work, feed.port, "check")
                assert result["status"] == expected, (label, result)
                result = run_observer(probe, work, feed.port, "download")
                assert not result["ok"] and route not in feed.calls and not (work / "updates").exists(), (label, result, feed.calls)
                print(f"PASS {label}: {expected}, no download")
            for label, opts, error in (
                ("tampered-payload", {"wire": b"Xynthetic test contents; this is not executable."}, "SHA-256"),
                ("wrong-payload-signature", {"payload_key": wrong}, "\u7b7e\u540d\u6821\u9a8c\u5931\u8d25"),
            ):
                name, route, _ = feed.seed(key, **opts)
                result = run_observer(probe, work, feed.port, "download")
                assert not result["ok"] and error in result["error"] and route in feed.calls, (label, result, feed.calls)
                assert not list((work / "updates").rglob("*" + name + "*")), label
                assert not (work / "updates/pending-install.json").exists(), label
                print(f"PASS {label}: no accepted package or state")
            name, route, expected_bytes = feed.seed(key)
            status = run_observer(probe, work, feed.port, "check")
            assert status["status"] == "available" and status["currentVersion"] == BASE and status["latestVersion"] == NEW, status
            result = run_observer(probe, work, feed.port, "download")
            assert result == {"ok": True, "file": name, "version": NEW}, result
            pending = work / "updates/pending"
            assert (pending / name).read_bytes() == expected_bytes and route in feed.calls, feed.calls
            assert not (pending / (name + ".part")).exists() and not (work / "updates/pending-install.json").exists()
            print("PASS actual Windows WinHTTP + CNG: trusted TLS, exact manifest and payload, no install implied")
    print("SYNTHETIC_SIGNED_CHANNEL_VERIFIED_NO_RELEASE_NO_INSTALL")


if __name__ == "__main__":
    main()
