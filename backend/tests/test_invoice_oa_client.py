"""V39-I-02：只使用合成传输，验证固定只读请求、内网连接边界和脱敏失败路径。"""
import io
import json
import logging

import httpx
import pytest

from app.invoice_oa import client


BASE = "https://oa.internal/seeyon"
FLOW = "-00001234567890123456"
FILE = "-9007199254740993"


def test_bound_archive_and_exact_summary_scope():
    def send(req):
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"id": "bound-test", "bindingUser": {"loginName": "mock"}})
        assert req.url.params["token"] == "bound-test"
        if req.url.path.endswith("/docs/search"):
            assert json.loads(req.content) == {"archiveID": "-123", "pageNo": 2, "pageSize": 10}
            return httpx.Response(200, json={"data": [{"is_folder": 1}, {"is_folder": "0", "source_id": FILE}],
                                             "total": 12, "pageNo": 2})
        assert req.url.params["method"] == "summary"
        return httpx.Response(200, json={"data": {"businessData": {
            "urlParam": {"affairId": FILE}, "summary": {"id": FLOW, "templateId": "21"},
            "template": {"id": "21"}}}})

    with client.OAClient(BASE, transport=httpx.MockTransport(send)) as oa:
        with pytest.raises(client.OAError, match="binding"):
            oa.archive("-123", 2)
        oa.login("reader", "mock-only", login_name="mock")
        assert oa.archive("-123", 2) == ((FILE,), False)
        assert oa.summary_id(FILE, "21") == FLOW
        with pytest.raises(client.OAError, match="archive_mismatch"):
            oa.summary_id(FILE, "22")
        with pytest.raises(client.OAError, match="archive_mismatch"):
            oa.summary_id("999", "21")


def test_five_endpoints_and_token_separation(caplog):
    caplog.set_level(logging.DEBUG)
    seen = []
    pdf = b"%PDF-1.7\nfictional"
    token, bound = "fake-token/#&", "fake-bound:?/%"
    def send(req):
        path = req.url.path.removeprefix("/seeyon/rest/")
        seen.append((req.method, path))
        assert req.url.host == "oa.internal" and req.url.scheme == "https"
        if path == "token":
            body = json.loads(req.content)
            assert body["password"] == "fictional-secret" and body["userName"] == "reader"
            if "loginName" in body:
                return httpx.Response(200, json={"id": bound, "bindingUser": {"loginName": "bound.reader"}})
            return httpx.Response(200, json={"id": token, "bindingUser": None})
        if path.startswith("attachment/file/"):
            assert dict(req.url.params) == {"fileName": "invoice.pdf", "token": bound}
            return httpx.Response(200, content=pdf)
        assert req.url.params["token"] == token
        if "FromFinish" in path:
            return httpx.Response(200, json=[FLOW, -9007199254740993])
        if "flow/data" in path:
            assert dict(req.url.params) == {"token": token, "exportType": "0", "exportFormat": "json"}
            return httpx.Response(200, json={"formContent": {"values": []}})
        assert path == f"coll/attachments/{FLOW}/0"
        return httpx.Response(200, json=[{"fileUrl": FILE}])

    with client.OAClient(BASE, transport=httpx.MockTransport(send)) as oa:
        oa.probe()
        oa.login("reader", "fictional-secret")
        assert oa.finished("MOCK_TEMPLATE", "2026-01-01", "2026-01-02") == [FLOW, FILE]
        assert oa.detail(FLOW)["formContent"] == {"values": []}
        assert oa.attachments(FLOW) == [{"fileUrl": FILE}]
        with pytest.raises(client.OAError, match="^binding$"):
            oa.download(FILE, "pdf")
        oa.login("reader", "fictional-secret", login_name="bound.reader")
        assert oa.download(FILE, "pdf", expected_size=len(pdf)) == pdf
    assert seen == [
        ("POST", "token"), ("GET", "flow/FromFinish/MOCK_TEMPLATE/2026-01-01/2026-01-02"),
        ("GET", f"flow/data/{FLOW}"), ("GET", f"coll/attachments/{FLOW}/0"),
        ("POST", "token"), ("GET", f"attachment/file/{FILE}"),
    ]
    with pytest.raises(client.OAError, match="^unauthorized$"):
        oa.detail(FLOW)
    assert not any(v in caplog.text for v in (token, bound, FLOW, FILE, "fictional-secret", "oa.internal"))


@pytest.mark.parametrize(("status", "body", "code"), [
    (200, {"code": 2248, "message": "do-not-echo"}, "permission_2248"),
    (401, {"message": "do-not-echo"}, "unauthorized"),
    (200, {"success": False, "message": "do-not-echo"}, "business"),
    (302, "do-not-echo", "redirect"),
])
def test_fixed_errors_do_not_echo_or_follow(status, body, code):
    calls = []
    def send(req):
        calls.append(req.url.host)
        return httpx.Response(status, json=body, headers={"Location": "https://outside.invalid"})
    oa = client.OAClient(BASE, transport=httpx.MockTransport(send))
    with pytest.raises(client.OAError) as exc:
        oa.login("fixture", "do-not-echo")
    assert exc.value.code == str(exc.value) == code
    assert calls == ["oa.internal"]


def test_download_rejects_error_page_size_and_unbound_identity():
    replies = iter((
        httpx.Response(200, json={"id": "sample", "bindingUser": {}}),
        httpx.Response(200, json={"id": "sample", "bindingUser": {"loginName": "bound.reader"}}),
        httpx.Response(200, content=b"<html>fictional login page</html>"),
        httpx.Response(200, content=b"%PDF-1.7"),
        httpx.Response(200, content=b"%PDF-1.7", headers={"Content-Length": "8192"}),
    ))
    oa = client.OAClient(BASE, transport=httpx.MockTransport(lambda _req: next(replies)))
    with pytest.raises(client.OAError, match="^binding$"):
        oa.login("reader", "secret", login_name="bound.reader")
    with pytest.raises(client.OAError, match="^binding$"):
        oa.download(FILE, "pdf")
    oa.login("reader", "secret", login_name="bound.reader")
    with pytest.raises(client.OAError, match="^format$"):
        oa.download(FILE, "pdf")
    with pytest.raises(client.OAError, match="^length$"):
        oa.download(FILE, "pdf", expected_size=9)
    with pytest.raises(client.OAError, match="^length$"):
        oa.download(FILE, "pdf", expected_size=8)


def test_origin_and_pinned_socket(monkeypatch):
    for base in ("https://203.0.113.7", "http://oa.internal", "https://127.0.0.1",
                 "https://169.254.169.254", "https://name:pw@oa.internal", "https://example.com/seeyon",
                 "https://oa.internal/seeyon/rest/other", "https://oa.internal/#fake"):
        with pytest.raises(client.OAError, match="^origin$"):
            client.OAClient(base)
    assert client.validate_base_url("https://[fd00::10]:443/seeyon/") == "https://[fd00::10]/seeyon"

    # 生产分支也不接触真实网络：假 DNS 包含任一非内网地址时，不创建任何套接字。
    lookup, connects, writes = [], [], []
    answers = ["192.168.245.70", "203.0.113.7"]
    def resolve(host, port, **kwargs):
        lookup.append(host)
        return [(client.socket.AF_INET, client.socket.SOCK_STREAM, 6, "", (ip, port)) for ip in answers]
    class FakeSocket:
        def settimeout(self, unused): pass
        def connect(self, address): connects.append(address)
        def sendall(self, data): writes.append(data)
        def makefile(self, *unused):
            return io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 15\r\n\r\n{"id":"sample"}')
        def close(self): pass

    monkeypatch.setattr(client.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(client.socket, "socket", lambda *_args: FakeSocket())
    oa = client.OAClient("http://oa.internal:8088", allow_http=True)
    with pytest.raises(client.OAError, match="^origin$"):
        oa.probe()
    assert connects == []
    answers.pop()
    oa.login("reader", "test")
    assert connects == [("192.168.245.70", 8088)] and lookup == ["oa.internal", "oa.internal"]
    assert b"POST /seeyon/rest/token HTTP/1.1" in writes[0]
    assert b"Host: oa.internal:8088" in writes[0]
