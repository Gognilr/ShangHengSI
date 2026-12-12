"""Actual old/new desktop binaries, a throwaway NSIS installer, isolated Windows runner only.

The installer script is fixture-only: no real release installer, registry, shortcuts, signing-key file,
production TLS trust, OA, or office computer. The product updater's own native gate starts it.
"""
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).parent.parent / "v392-signed-update"))
from accept import BASE, NEW, Feed, load_ca_helper

DRIVER = Path(__file__).with_name("driver.js").read_bytes()
PAGE = (b'<!doctype html><meta charset=utf-8><title>Synthetic update fixture</title>'
        b'<div id=app><p>Synthetic signed desktop update</p><img src="/fixture/parser"></div>'
        b'<script>window.addEventListener("DOMContentLoaded",()=>{\n' + DRIVER + b'\n});</script>')
EXE = "shangheng-si-desktop.exe"


def attach_page(feed, events):
    class Handler(feed.server.RequestHandlerClass):
        def do_GET(handler):
            req = urlsplit(handler.path)
            if req.path in ("/", "/fixture/parser", "/fixture/report"):
                feed.calls.append(req.path)
                if req.path == "/fixture/report":
                    raw = parse_qs(req.query).get("event", [""])[0]
                    if not raw or len(raw) >= 1024:
                        return handler.send_error(400)
                    events.append(json.loads(raw))
                content = PAGE if req.path == "/" else b""
                handler.send_response(200 if content else 204)
                handler.send_header("Content-Type", "text/html" if content else "image/png")
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers()
                if content:
                    handler.wfile.write(content)
                return
            return super().do_GET()
    feed.server.RequestHandlerClass = Handler


def build_clients(product, temp, fixture_identifier, origin, ca_path, pub_path):
    native = product / "desktop/src-tauri"
    target = temp.parent / "signed-v392-native-target"
    cfg_file, manifest, lock = native / "tauri.conf.json", native / "Cargo.toml", native / "Cargo.lock"
    originals = {p: p.read_bytes() for p in (cfg_file, manifest, lock)}
    assert not target.exists(), "target must be fresh"
    env = os.environ.copy()
    for key in ("SHANGHENG_DEFAULT_SERVER_URL", "SHANGHENG_SITE_CA_PATH", "SHANGHENG_UPDATER_PUBKEY_PEM",
                "SHANGHENG_UPDATER_PUBKEY_PATH", "CARGO_BUILD_TARGET"):
        env.pop(key, None)
    env.update(CARGO_TARGET_DIR=str(target), SHANGHENG_DEFAULT_SERVER_URL=origin, SHANGHENG_SITE_CA_PATH=str(ca_path),
               SHANGHENG_UPDATER_PUBKEY_PATH=str(pub_path))
    parts = []
    try:
        # Adjust test packaging metadata, not client control flow. Both builds keep the exact locked dependency set.
        for ver in (BASE, NEW):
            cfg = json.loads(originals[cfg_file])
            assert cfg["version"] == BASE
            cfg.update(version=ver, identifier=fixture_identifier, productName="ShangHeng Signed Fixture")
            cfg_file.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            for p in (manifest, lock):
                raw = originals[p].decode()
                fixed, count = re.subn(r'(name = "shangheng-si-desktop"\r?\nversion = ")3\.9\.1(")',
                                       lambda m: m.group(1) + ver + m.group(2), raw)
                assert count == 1, (p, count)
                p.write_bytes(fixed.encode())
            subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(manifest), "--bins"],
                           cwd=product, env=env, check=True, timeout=2200)
            built = temp / ("client-" + ver + ".exe")
            shutil.copyfile(target / "debug" / EXE, built)
            parts.append(built)
            print(f"PASS built product native client {ver} (fixture identifier and dependency lock)")
    finally:
        for p, raw in originals.items():
            p.write_bytes(raw)
    return parts


def installer(temp, installed, new):
    possible = (shutil.which("makensis.exe"), r"C:\Program Files (x86)\NSIS\makensis.exe", r"C:\Program Files\NSIS\makensis.exe")
    compiler = next((p for p in possible if p and Path(p).is_file()), None)
    assert compiler, "NSIS compiler absent on hosted runner"
    output = temp / "synthetic-only-setup.exe"
    src = temp / "fixture.nsi"
    assert all(not set(str(p)) & {'$', '"'} for p in (output, installed, new))
    nsi = r'''Unicode true
SilentInstall silent
RequestExecutionLevel user
SetCompressor zlib
Name "ShangHeng signed fixture only"
OutFile "OUTPUT_PATH"
InstallDir "INSTALL_PATH"
Section
  ; Wait only for the old fixture process, and fail closed on a timeout.
  FileOpen $2 "$INSTDIR\fixture-pid.txt" r
  IfErrors failed
  FileRead $2 $3
  FileClose $2
  System::Call 'kernel32::OpenProcess(i 0x00100000, i 0, i r3) p.r4'
  StrCmp $4 0 swap_client
  System::Call 'kernel32::WaitForSingleObject(p r4, i 25000) i.r5'
  System::Call 'kernel32::CloseHandle(p r4)'
  StrCmp $5 0 swap_client failed
 swap_client:
  SetOutPath "$INSTDIR"
  File /oname=next-signed-client.exe "NEW_CLIENT"
  ClearErrors
  Rename "$INSTDIR\shangheng-si-desktop.exe" "$INSTDIR\old-signed-client.exe"
  IfErrors failed
  Rename "$INSTDIR\next-signed-client.exe" "$INSTDIR\shangheng-si-desktop.exe"
  IfErrors restore_old
  Exec '"$INSTDIR\shangheng-si-desktop.exe"'
  IfErrors failed
  SetErrorLevel 0
  Quit
 restore_old:
  Rename "$INSTDIR\old-signed-client.exe" "$INSTDIR\shangheng-si-desktop.exe"
 failed:
  SetErrorLevel 1
SectionEnd
'''
    src.write_text(nsi.replace("OUTPUT_PATH", str(output)).replace("INSTALL_PATH", str(installed))
                   .replace("NEW_CLIENT", str(new)), encoding="utf-8")
    subprocess.run([compiler, "/V2", str(src)], cwd=temp, check=True, timeout=120)
    data = output.read_bytes()
    assert data.startswith(b"MZ") and len(data) < 256 * 1024 * 1024
    return data


def stop_fixture(client):
    env = os.environ | {"SHSI_TEST_EXE": str(client)}
    cmd = r'''Get-Process -Name 'shangheng-si-desktop' -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $env:SHSI_TEST_EXE } |
        Stop-Process -Force -ErrorAction SilentlyContinue'''
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", cmd], env=env, check=False, timeout=15)


def main():
    assert sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    product = Path(sys.argv[1]).resolve(strict=True)
    parent = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="signed-relaunch-", dir=parent, ignore_cleanup_errors=True) as t:
        temp = Path(t)
        cert = load_ca_helper(product)
        tls_root = cert("Synthetic signed relaunch TLS root")
        ca = temp / "root.pub.pem"
        ca.write_bytes(tls_root[1].public_bytes(serialization.Encoding.PEM))
        sign = ec.generate_private_key(ec.SECP256R1())
        pub = temp / "update.pub.pem"
        pub.write_bytes(sign.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        feed = Feed(temp, cert, tls_root, tls_root)
        events = []
        attach_page(feed, events)
        identifier = "com.shangheng.signedfixture" + secrets.token_hex(8)
        local_appdata = Path(os.environ["LOCALAPPDATA"]).resolve(strict=True)
        appdir = local_appdata / identifier
        assert not appdir.exists()
        installed = temp / "fixture-install"
        installed.mkdir()
        client = installed / EXE
        with feed:
            old, new = build_clients(product, temp, identifier, f"https://localhost:{feed.port}", ca, pub)
            payload = installer(temp, installed, new)
            name, route, _ = feed.seed(sign, blob=payload)
            shutil.copyfile(old, client)
            log = temp / "old-client.stdout"
            with log.open("wb") as fd:
                beginning = subprocess.Popen([str(client)], cwd=installed, stdout=fd, stderr=fd)
                (installed / "fixture-pid.txt").write_text(str(beginning.pid), encoding="ascii")
                try:
                    deadline = time.monotonic() + 85
                    while time.monotonic() < deadline:
                        if any(e["kind"] in ("driver-error", "install-error") for e in events):
                            raise AssertionError(events)
                        if any(e["kind"] == "client-ready" and e.get("version") == NEW for e in events):
                            break
                        time.sleep(.2)
                    assert any(e["kind"] == "client-ready" and e.get("version") == NEW for e in events), (
                        events, feed.calls[:20], beginning.poll(), log.read_bytes()[-2000:].decode("utf-8", "replace"))
                    assert beginning.wait(timeout=10) == 0
                    # An actual readback from a newly launched client at the installed path, not fake process output.
                    assert hashlib.sha256(client.read_bytes()).digest() == hashlib.sha256(new.read_bytes()).digest()
                    assert hashlib.sha256((installed / "old-signed-client.exe").read_bytes()).digest() == hashlib.sha256(old.read_bytes()).digest()
                    assert sorted(e["version"] for e in events if e["kind"] == "client-ready") == [BASE, NEW], events
                    kinds = [e["kind"] for e in events]
                    assert {"discovery", "busy-blocked", "page-denied", "accept-for-install", "resume"} <= set(kinds), events
                    assert [e["ready"] for e in events if e["kind"] == "challenge"] == [False, True], events
                    assert feed.calls.count(route) == 2, feed.calls
                    state_path = appdir / "updates/pending-install.json"
                    state = json.loads(state_path.read_bytes())
                    assert state["from_version"] == BASE and state["to_version"] == NEW and state["background_flushed"] is True
                    assert state["sha256"] == hashlib.sha256(payload).hexdigest()
                    assert Path(state["installer_path"]).name == name
                    print("PASS old client discovered signed 3.9.901; actual recording busy and negative page ACK deferred")
                    print("PASS actual updater initiated disposable NSIS; old process exited 0; new client independently reported 3.9.901")
                    print("PASS installed binary checksum and independent quiesce receipt readback")
                finally:
                    if beginning.poll() is None:
                        beginning.kill()
                        beginning.wait(timeout=10)
                    stop_fixture(client)
        shutil.rmtree(appdir, ignore_errors=True)
    print("SYNTHETIC_SIGNED_INSTALL_RELAUNCH_VERIFIED_NO_OFFICIAL_RELEASE")


if __name__ == "__main__":
    main()
