"""致远已验证的五个只读端点。外部只能传结构化参数，不能指定请求路径。"""
import http.client
import ipaddress
import json
import re
import socket
import ssl
from contextlib import closing
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

import httpx

from app.invoice import intake


class OAError(Exception):
    """固定错误类别；不携带 URL、OA 返回消息、凭据或原始异常。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_PRIVATE_SUFFIXES = (".internal", ".lan", ".corp", ".local", ".home.arpa")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ID = re.compile(r"-?[0-9]{1,32}")
_TEMPLATE = re.compile(r"[A-Za-z0-9_]{1,20}")
_JSON_LIMIT = 4 * 1024 * 1024


def _private(address):
    return any(address in subnet for subnet in _NETWORKS)


def validate_base_url(base_url: str, *, allow_http=False) -> str:
    """只允许明确配置的内网 IP/内部名称及固定应用上下文；不解析或连接目标。"""
    try:
        if (not isinstance(base_url, str) or not base_url.isascii() or len(base_url) > 512
                or any(ord(c) <= 32 or ord(c) == 127 for c in base_url)
                or any(c in base_url for c in "\\?#@%")):
            raise ValueError
        u = urlsplit(base_url)
        host, port = u.hostname, u.port
        if (u.scheme not in (("https", "http") if allow_http else ("https",))
                or not host or port == 0 or u.netloc.endswith(":")
                or u.path not in ("", "/", "/seeyon", "/seeyon/")):
            raise ValueError
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if (len(host) > 253 or not all(_LABEL.fullmatch(s) for s in host.split("."))
                    or not re.search("[a-z]", host) or host == "localhost"
                    or ("." in host and not host.endswith(_PRIVATE_SUFFIXES))):
                raise ValueError from None
        else:
            if not _private(ip):
                raise ValueError
            host = f"[{ip}]" if ip.version == 6 else str(ip)
        default = 443 if u.scheme == "https" else 80
        return f"{u.scheme}://{host}{':' + str(port) if port and port != default else ''}/seeyon"
    except (ValueError, TypeError):
        raise OAError("origin") from None


def _id(value):
    if type(value) not in (int, str) or not _ID.fullmatch(str(value)):
        raise OAError("format")
    return str(value)


def _day(value):
    try:
        if isinstance(value, str):
            value = date.fromisoformat(value) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) else None
        if type(value) is not date:
            raise ValueError
        return value.isoformat()
    except ValueError:
        raise OAError("format") from None


def _json(data):
    try:
        obj = json.loads(data, parse_float=Decimal)
    except (ValueError, RecursionError, UnicodeError):
        raise OAError("format") from None
    if isinstance(obj, dict):
        code = str(obj.get("code", "0"))
        # 仅识别明确的错误编号；绝不把可能包含凭据或财务信息的 OA 文案向外传递。
        message = obj.get("message")
        if code == "2248" or (obj.get("success") is False and isinstance(message, str)
                              and re.search(r"\b2248\b", message)):
            raise OAError("permission_2248")
        if code == "401":
            raise OAError("unauthorized")
        if obj.get("success", True) is not True or code not in ("0", "200"):
            raise OAError("business")
    return obj


class OAClient:
    """短期诊断/同步会话。认证标记仅存服务端内存；下载必须使用通过人员绑定的标记。"""

    def __init__(self, base_url, *, allow_http=False, timeout=15, transport=None):
        self._base = validate_base_url(base_url, allow_http=allow_http)
        self._origin = urlsplit(self._base)
        if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
            raise OAError("timeout")
        self._timeout = timeout
        # 合成测试只可注入不联网的传输，不能用此参数替换生产出口。
        if transport is not None and not isinstance(transport, httpx.MockTransport):
            raise OAError("transport")
        self._mock = transport
        self._tokens = {}

    def close(self):
        self._tokens.clear()

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.close()

    def _socket(self):
        host = self._origin.hostname
        https = self._origin.scheme == "https"
        port = self._origin.port or (443 if https else 80)
        try:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not answers or any(not _private(ipaddress.ip_address(a[4][0])) for a in answers):
                raise OAError("origin")
            # 连接已验证的数字 sockaddr，不再次解析名称；TLS 仍用配置的域名验签。
            for family, socktype, proto, _name, addr in answers:
                sock = socket.socket(family, socktype, proto)
                try:
                    sock.settimeout(self._timeout)
                    sock.connect(addr)
                    if https:
                        return ssl.create_default_context().wrap_socket(sock, server_hostname=host)
                    return sock
                except ssl.SSLError:
                    sock.close()
                    raise OAError("tls") from None
                except OSError:
                    sock.close()
            raise OAError("network")
        except (OSError, ValueError):
            raise OAError("network") from None

    def probe(self):
        if self._mock is None:
            with closing(self._socket()):
                pass

    def _request(self, method, path, *, query=None, body=None, limit=_JSON_LIMIT):
        target = self._origin.path + path + ("?" + urlencode(query) if query else "")
        headers = {"Host": self._origin.netloc, "Accept-Encoding": "identity"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            if self._mock is not None:
                # 直接调用传输，不经过会把完整请求 URL 记入 INFO 日志的 httpx.Client。
                req = httpx.Request(method, self._base + target[len(self._origin.path):], headers=headers, content=data)
                with closing(self._mock.handle_request(req)) as reply:
                    _status(reply.status_code)
                    return _bounded(reply.headers, reply.iter_bytes(), limit)
            # http.client 不记录请求；禁止代理、重定向、重连及 OA 返回的任意下载地址。
            with closing(http.client.HTTPConnection(self._origin.hostname, self._origin.port)) as connection:
                connection.set_debuglevel(0)
                connection.auto_open = False
                connection.sock = self._socket()
                connection.request(method, target, body=data, headers=headers)
                with closing(connection.getresponse()) as reply:
                    _status(reply.status)
                    return _bounded(reply.headers, iter(lambda: reply.read(65536), b""), limit)
        except (http.client.HTTPException, httpx.HTTPError, OSError, UnicodeError):
            raise OAError("network") from None

    def login(self, username, password, *, login_name=None):
        bound = login_name is not None
        self._tokens.pop(bound, None)
        values = [username, password] + ([login_name] if bound else [])
        if any(not isinstance(v, str) or not v or len(v) > 2048 for v in values):
            raise OAError("credentials")
        body = {"userName": username, "password": password}
        if bound:
            body["loginName"] = login_name
        result = _json(self._request("POST", "/rest/token", body=body))
        token = result.get("id") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token.strip() or token == "-1" or len(token) > 2048:
            raise OAError("unauthorized")
        if bound:
            person = result.get("bindingUser")
            if not isinstance(person, dict) or not person or person.get("loginName", login_name) != login_name:
                raise OAError("binding")
        self._tokens[bound] = token

    def _get(self, path, *, query=None, bound=False, limit=_JSON_LIMIT):
        if bound not in self._tokens:
            raise OAError("binding" if bound else "unauthorized")
        return self._request("GET", path, query={**(query or {}), "token": self._tokens[bound]}, limit=limit)

    def archive(self, archive_id, page, size=10):
        """文档查询使用绑定人员的只读凭据，不采集文档标题。"""
        if True not in self._tokens:
            raise OAError("binding")
        if type(page) is not int or page < 1 or type(size) is not int or size not in (10, 100):
            raise OAError("format")
        result = _json(self._request("POST", "/rest/docs/search", query={"token": self._tokens[True]},
                                     body={"archiveID": _id(archive_id), "pageNo": page, "pageSize": size}))
        if (not isinstance(result, dict) or str(result.get("pageNo")) != str(page)
                or not isinstance(result.get("data"), list) or len(result["data"]) > size
                or not re.fullmatch(r"[0-9]{1,10}", str(result.get("total")))):
            raise OAError("format")
        affairs = []
        for row in result["data"]:
            if not isinstance(row, dict):
                raise OAError("format")
            folder = str(row.get("is_folder")).lower()
            if folder in ("1", "true"):
                continue
            if folder not in ("0", "false"):
                raise OAError("format")
            affairs.append(_id(row.get("source_id")))
        total = int(result["total"])
        if size == 100 and len(result["data"]) != min(size, max(0, total - (page - 1) * size)):
            # 服务端静默限制页大小或返回残页时，不允许前推扫描边界。
            raise OAError("archive_page")
        return tuple(dict.fromkeys(affairs)), page * size < total

    def archive_binding(self, template_code, *, flow_id=None, affair_id=None):
        """历史单与目录条目只使用固定的两种入口，返回经交叉核对的三个文本 ID。"""
        if (flow_id is None) == (affair_id is None):
            raise OAError("format")
        key = {"summaryId": _id(flow_id)} if flow_id is not None else {"affairId": _id(affair_id)}
        data = _json(self._get("/rest/collaboration/v1/web/new/baseInfo", bound=True,
                               query={"method": "summary", **key}))
        try:
            info = data["data"]["businessData"]
            summary, template = info["summary"], info["template"]
            flow, folder, internal = _id(summary["id"]), _id(summary["archiveId"]), _id(template["id"])
            if (folder in ("0", "-1") or internal in ("0", "-1")
                    or str(template["templeteNumber"]) != template_code
                    or _id(summary["templateId"]) != internal
                    or (flow_id is not None and flow != key["summaryId"])
                    or (affair_id is not None and _id(info["urlParam"]["affairId"]) != key["affairId"])):
                raise OAError("archive_mismatch")
            return flow, folder, internal
        except (TypeError, KeyError):
            raise OAError("format") from None

    def summary_id(self, affair_id, template_id):
        key = _id(affair_id)
        result = _json(self._get("/rest/collaboration/v1/web/new/baseInfo", bound=True,
                                 query={"method": "summary", "affairId": key}))
        try:
            business = result["data"]["businessData"]
            summary = business["summary"]
            flow = _id(summary["id"])
            actual = _id(summary["templateId"])
            if (_id(business["urlParam"]["affairId"]) != key or actual in ("0", "-1")
                    or actual != _id(business["template"]["id"])):
                raise OAError("archive_mismatch")
            if actual != _id(template_id):
                raise OAError("archive_mismatch_template")
            return flow
        except (KeyError, TypeError):
            raise OAError("format") from None

    def flow_state(self, flow_id):
        value = _json(self._get(f"/rest/flow/state/{_id(flow_id)}"))
        if type(value) not in (int, str) or str(value) not in ("0", "3", "5"):
            raise OAError("flow_review")
        return int(value)

    def finished(self, template, start, end):
        first, last = _day(start), _day(end)
        if not isinstance(template, str) or not _TEMPLATE.fullmatch(template) or first > last:
            raise OAError("format")
        rows = _json(self._get(f"/rest/flow/FromFinish/{template}/{first}/{last}"))
        if not isinstance(rows, list):
            raise OAError("format")
        return [_id(v) for v in rows]

    def detail(self, flow_id):
        row = _json(self._get(f"/rest/flow/data/{_id(flow_id)}", query={"exportType": "0", "exportFormat": "json"}))
        if not isinstance(row, dict) or not isinstance(row.get("formContent"), dict):
            raise OAError("format")
        return row

    def attachments(self, flow_id):
        rows = _json(self._get(f"/rest/coll/attachments/{_id(flow_id)}/0"))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise OAError("format")
        return rows

    def download(self, file_id, extension, *, expected_size=None):
        ext = intake.EXTS.get(extension.lower()) if isinstance(extension, str) else None
        if not ext:
            raise OAError("format")
        max_bytes = 32 * 1024 * 1024 if ext in ("zip", "rar", "7z") else intake.MAX_FILE_BYTES
        if expected_size is not None and (type(expected_size) is not int or not 0 < expected_size <= max_bytes):
            raise OAError("length")
        data = self._get(f"/rest/attachment/file/{_id(file_id)}", query={"fileName": f"invoice.{ext}"},
                         bound=True, limit=expected_size or max_bytes)
        if data.lstrip().startswith(b"{"):
            _json(data)  # 即使 HTTP 200，也要识别 JSON 业务拒绝。
        if expected_size is not None and len(data) != expected_size:
            raise OAError("length")
        head = data[:1024].lstrip(b"\xef\xbb\xbf \r\n\t").lower()
        if not intake._sniff(ext, data) or (ext == "xml" and (b"<html" in head or b"<!doctype html" in head)):
            raise OAError("format")
        return data


def _status(code):
    if 300 <= code < 400:
        raise OAError("redirect")
    if code == 401:
        raise OAError("unauthorized")
    if code == 403:
        raise OAError("forbidden")
    if code != 200:
        raise OAError("http")


def _bounded(headers, chunks, limit):
    if headers.get("Content-Encoding", "identity").lower() != "identity":
        raise OAError("format")
    length = headers.get("Content-Length")
    if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > limit):
        raise OAError("length")
    buf = bytearray()
    for chunk in chunks:
        if len(buf) + len(chunk) > limit:
            raise OAError("length")
        buf.extend(chunk)
    if length is not None and len(buf) != int(length):
        raise OAError("length")
    return bytes(buf)
