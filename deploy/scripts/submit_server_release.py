#!/usr/bin/env python3
"""发布工作站：只向明确指定的企业内网 HTTPS 暂存已获批的包，不执行升级。
证书由独立渠道配置；HTTPS 不跟随重定向、不使用代理。密码只在终端输入。
"""
import argparse
import base64
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
import re
import ssl
import sys
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

PKG = "/api/v1/admin/ops/updates/packages"
AUTH = "/api/v1/auth/"
MAX = 12 << 30


def require(ok):
    if not ok:
        raise ValueError("发布材料、连接资料或服务端回执不符")


class Staging:
    def __init__(self, origin, ca):
        u = urlsplit(origin)
        require(u.scheme == "https" and not u.username and not u.password and
                u.path in ("", "/") and not u.query and not u.fragment)
        # 只连接操作员独立配置的私网地址，不跟随归档或网络响应提供的地址。
        ip = ipaddress.ip_address(u.hostname or "")
        networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128")
        require(any(ip in ipaddress.ip_network(n) for n in networks))
        self.host, self.port = str(ip), u.port or 443
        self.tls = ssl.create_default_context(cafile=str(ca))
        self.headers = {}

    def call(self, method, path, data=None, offset=None):
        h = self.headers.copy()
        if offset is not None:
            h.update({"Content-Type":"application/octet-stream", "X-Upload-Offset":str(offset)})
        elif data is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(data).encode()
        c = http.client.HTTPSConnection(self.host, self.port, context=self.tls, timeout=180)
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            require(200 <= r.status < 300)
            raw = r.read(65537)
            require(len(raw) <= 65536)
            body = json.loads(raw) if raw else {}
            if path == AUTH+"login":
                jar = SimpleCookie()
                for k, v in r.getheaders():
                    if k.lower() == "set-cookie":
                        jar.load(v)
                token = jar.get("aireview_session")
                require(token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token.value)
                        and re.fullmatch("[0-9a-f]{64}", body["csrf_token"]))
                self.headers = {"Cookie":"aireview_session="+token.value, "X-CSRF-Token":body["csrf_token"]}
            return body
        finally:
            c.close()


def submit(api, stream, envelope, expected, size):
    require(0 < size <= MAX and re.fullmatch("[0-9a-f]{64}", expected))
    sig = json.loads(envelope)
    require(set(sig) == {"schema","sha256","size_bytes","signature"} and
            sig["schema"] == "shanghengsi-server-release-v1" and sig["sha256"] == expected
            and type(sig["size_bytes"]) is int and sig["size_bytes"] == size
            and len(base64.b64decode(sig["signature"], validate=True)) == 64)
    # 不从签名文件回填批准摘要。注册前查验实际内容；服务端和执行器仍各自独立复核。
    require(hashlib.file_digest(stream, "sha256").hexdigest() == expected)
    limits = api.call("GET", PKG)
    chunk = limits["chunk_bytes"]
    require(type(chunk) is int and 0 < chunk <= 32 << 20 and size <= limits["max_bytes"])
    row = api.call("POST", PKG, {"signature":envelope})
    pid = row["id"]
    require(isinstance(pid,str) and re.fullmatch("[0-9a-f]{32}", pid))
    def offset(r):
        n = r["received_bytes"]
        require(r["id"] == pid and r["sha256"] == expected and r["expected_bytes"] == size
                and type(n) is int and 0 <= n <= size and r["state"] == ("staged" if n == size else "uploading"))
        return n
    n = offset(row)
    stream.seek(n)
    while n < size:
        part = stream.read(min(size-n,chunk))
        require(part)
        ack = api.call("PUT", PKG+"/"+pid+"/content", part, n)
        require(offset(ack) == n + len(part))
        n += len(part)
    return pid


def _notice(stream, human, machine):
    """交互终端使用中文；管道只写短 ASCII 行，不受 Windows 本地代码页影响。"""
    try:
        if stream.isatty():
            print(human, file=stream, flush=True)
            return True
        line = (machine+"\n").encode("ascii")
        return os.write(stream.fileno(), line) == len(line)
    except (AttributeError, OSError, ValueError):
        return False


def _stage_receipt(pid):
    # 到这里已经拿到服务端的最终暂存回执。显示故障不能把已收全变成失败或再次提交。
    human = "已暂存（未执行）："+pid+"。请用同一账号进入系统运维核对，不要重复提交。"
    machine = "STAGED "+pid+" NOT_DEPLOYED; inspect the original receipt; do not resubmit."
    if not _notice(sys.stdout, human, machine):
        _notice(sys.stderr, human, machine)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--server", required=True, help="由运维独立配置的内网 HTTPS IP 地址")
    parser.add_argument("--ca", type=Path, required=True, help="独立可信的企业 TLS 根证书")
    parser.add_argument("--user", required=True)
    args = parser.parse_args()
    require(args.archive.name.endswith(".tar.gz"))
    with Path(str(args.archive)+".sig").open("rb") as f:
        envelope = f.read(4097)
    require(len(envelope) <= 4096)
    api = Staging(args.server, args.ca)
    try:
        login=api.call("POST", AUTH+"login", {"username":args.user,"password":getpass.getpass("运维账号密码（不保存）：")})
        require("sys.ops" in login["user"]["permissions"] and login["user"]["must_change_password"] is False)
        with args.archive.open("rb") as stream:
            size=stream.seek(0,2)
            stream.seek(0)
            pid=submit(api,stream,envelope.decode("ascii"),args.approved_sha256,size)
        _stage_receipt(pid)
    finally:
        if api.headers:
            try:
                api.call("POST",AUTH+"logout")
            except (OSError, ValueError, http.client.HTTPException):
                _notice(sys.stderr, "未收到退出回执，请核对本次运维会话。",
                        "LOGOUT_UNCONFIRMED; check the operator session.")
            api.headers.clear()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        sys.exit("发布未确认。请先查看本人暂存列表；未提交部署指令。")
