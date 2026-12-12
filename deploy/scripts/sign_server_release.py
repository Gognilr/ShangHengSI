#!/usr/bin/env python3
"""离线签发/核对服务器包。openssl 处理 Ed25519 密钥；不进容器、不打包私钥。"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FORMAT = "shanghengsi-server-release-v1"
PREFIX = bytes.fromhex("302a300506032b6570032100")  # RFC 8410 Ed25519 SubjectPublicKeyInfo
MAX_BYTES = 12 << 30


def pairs(items):
    if len(dict(items)) != len(items):
        raise ValueError("重复签名字段")
    return dict(items)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--key", type=Path, help="离线 Ed25519 PEM 私钥；已有签名不覆盖")
    g.add_argument("--verify-key", type=Path, help="独立可信来源的 Ed25519 PEM 公钥")
    p.add_argument("--approved-sha256", help="仅签发独立审批记录中指定的归档摘要")
    args = p.parse_args()
    digest, size = hashlib.sha256(), 0
    with args.archive.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("超过服务器包签名通道上限（12 GiB）")
            digest.update(chunk)
    if not size:
        raise ValueError("空发布包")
    hexsum = digest.hexdigest()
    if args.approved_sha256 is not None and (
            not re.fullmatch("[0-9a-f]{64}", args.approved_sha256) or hexsum != args.approved_sha256):
        raise ValueError("构建与批准的摘要不同")
    sidecar = Path(str(args.archive) + ".sig")
    key = args.key or args.verify_key
    inspect = ["openssl", "pkey", *(["-pubin"] if args.verify_key else []),
               "-in", str(key), "-pubout", "-outform", "DER"]
    der = subprocess.run(inspect, stdout=subprocess.PIPE, check=True).stdout
    if len(der) != len(PREFIX) + 32 or not der.startswith(PREFIX):
        raise ValueError("只允许独立服务器发布 Ed25519 密钥")
    with tempfile.TemporaryDirectory() as d:
        statement = Path(d, "statement")
        statement.write_bytes(f"{FORMAT}\n{hexsum}\n{size}\n".encode("ascii"))
        if args.key:
            sig = subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(key),
                                  "-in", str(statement)], stdout=subprocess.PIPE, check=True).stdout
            if len(sig) != 64:
                raise ValueError("签名格式不正确")
            envelope = {"schema": FORMAT, "sha256": hexsum, "size_bytes": size,
                        "signature": base64.b64encode(sig).decode("ascii")}
            with sidecar.open("x", encoding="ascii", newline="\n") as f:
                f.write(json.dumps(envelope, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
        else:
            with sidecar.open("rb") as f:
                raw = f.read(4097)
            if len(raw) > 4096:
                raise ValueError("签名文件过大")
            e = json.loads(raw, object_pairs_hook=pairs)
            if (type(e) is not dict or set(e) != {"schema", "sha256", "size_bytes", "signature"}
                    or e["schema"] != FORMAT or type(e["size_bytes"]) is not int or e["size_bytes"] != size
                    or e["sha256"] != hexsum or type(e["signature"]) is not str):
                raise ValueError("签名包摘要/大小不符")
            sig = base64.b64decode(e["signature"], validate=True)
            if len(sig) != 64:
                raise ValueError("无效签名")
            sigfile = Path(d, "signature")
            sigfile.write_bytes(sig)
            subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-rawin", "-inkey", str(key),
                            "-in", str(statement), "-sigfile", str(sigfile)], check=True)
    print(f"SHA-256: {hexsum} ({size} bytes)")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        sys.exit("未成功签发/验证发布包，请核对离线密钥、发布包和签名文件。")
