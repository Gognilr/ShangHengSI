#!/usr/bin/env python3
"""由独立控制的发布工作站使用：一次签发并提交经过独立审批的构建，只暂存、不安装。"""
import argparse
import re
import subprocess
import sys
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("--approved-sha256", required=True)
    p.add_argument("--key", type=Path, required=True, help="仅签发进程使用的本地 Ed25519 PEM 路径")
    p.add_argument("--verify-key", type=Path, required=True, help="独立可信的发布公钥")
    p.add_argument("--server", required=True)
    p.add_argument("--ca", type=Path, required=True)
    p.add_argument("--user", required=True)
    a = p.parse_args()
    if not a.archive.name.endswith(".tar.gz") or not re.fullmatch("[0-9a-f]{64}",a.approved_sha256):
        p.error("请选择已批准的服务器包及独立审批记录中的完整 SHA-256")
    root = Path(__file__).resolve().parent
    sign = [sys.executable, "-I", str(root/"sign_server_release.py"), str(a.archive),
            "--approved-sha256", a.approved_sha256]
    if not Path(str(a.archive)+".sig").exists():
        subprocess.run([*sign, "--key", str(a.key)], check=True)
    subprocess.run([*sign, "--verify-key", str(a.verify_key)], check=True)
    # 交接给只支持暂存的客户端；不传私钥、私钥路径或私钥口令。
    subprocess.run([sys.executable, "-I", str(root/"submit_server_release.py"), str(a.archive),
                    "--approved-sha256", a.approved_sha256, "--server", a.server,
                    "--ca", str(a.ca), "--user", a.user], check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("未完成签发交接；不会重新提交或执行部署。")
