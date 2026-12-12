#!/usr/bin/env python3
"""由独立控制的发布工作站使用：一次签发并提交经过独立审批的构建，只暂存、不安装。"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def workstation():
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
    root = tk.Tk()
    root.withdraw()
    try:
        # 配置由本地保管人创建，不接受网页或发布包传入配置。
        profile = Path(os.environ["LOCALAPPDATA"])/"ShangHengSI-Release"/"workstation.json"
        try:
            cfg = json.loads(profile.read_text(encoding="utf-8-sig"))
            if set(cfg) != {"key","verify_key","server","ca","user"} or not all(isinstance(v,str) and v for v in cfg.values()):
                raise ValueError()
        except (OSError, ValueError):
            messagebox.showerror("发布工作站未配置","请让负责人按工作卡配置 workstation.json。",parent=root)
            return
        archive = filedialog.askopenfilename(parent=root,title="选择已获批的构建",filetypes=[("商衡服务器包","*.tar.gz")])
        if not archive:
            return
        digest = simpledialog.askstring("签发并提交","目标："+cfg["server"]+"（仅暂存）\n输入独立审批记录中的 SHA-256，以确认签发并提交。",parent=root)
        if digest is None:
            return
        run([archive,"--approved-sha256",digest.strip(),"--key",cfg["key"],"--verify-key",cfg["verify_key"],
             "--server",cfg["server"],"--ca",cfg["ca"],"--user",cfg["user"]])
        messagebox.showinfo("已签发并暂存","尚未部署。使用同一运维账号核对现场条件并确认升级。",parent=root)
    finally:
        root.destroy()


def run(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("--approved-sha256", required=True)
    p.add_argument("--key", type=Path, required=True, help="仅签发进程使用的本地 Ed25519 PEM 路径")
    p.add_argument("--verify-key", type=Path, required=True, help="独立可信的发布公钥")
    p.add_argument("--server", required=True)
    p.add_argument("--ca", type=Path, required=True)
    p.add_argument("--user", required=True)
    a = p.parse_args(argv)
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
        if sys.argv[1:] == ["--workstation"]:
            workstation()
        else:
            run(sys.argv[1:])
    except (OSError, subprocess.CalledProcessError):
        sys.exit("未完成签发交接；不会重新提交或执行部署。")
