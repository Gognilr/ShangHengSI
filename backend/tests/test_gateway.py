"""模型网关、设置读取、用量、set-model 命令（M2-10）。需要 TEST_DATABASE_URL。"""
import io
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app import cli
from app.admin import settings_store
from app.config import get_settings
from app.db import session as db_session_module
from app.db.models import LlmCall, LlmModel, RedactionMap, Task
from app.llm import gateway, usage
from app.llm.gateway import GatewayError
from app.security import crypto
from tests.mock_llm import build_content, mock_transport
from tests.review_dispatch_scope import scoped_call

def call_model(db, **kwargs):
    return scoped_call(db, model_id=db.scalar(select(LlmModel.id)), **kwargs)


def test_connection(db, user_id):
    return gateway.test_config(db, gateway.load_model(db, db.scalar(select(LlmModel.id))), user_id, structured=False)


test_connection.__test__ = False


def configure(db, key, value, user_id=None):
    """旧网关断言使用新配置表；个人上限仍为跨模型设置。"""
    if key in settings_store.DEFAULTS:
        return settings_store.set_setting(db, key, value, user_id)
    model = db.scalar(select(LlmModel))
    name = key.removeprefix("model.")
    if name == "name":
        name = "model_name"
    if name == "api_key_enc":
        import base64
        value = base64.b64decode(value)
    setattr(model, name, value)
    db.flush()


API_KEY = "sk-test-0123456789SECRETKEY"
BASE_URL = "https://llm.example.test/v1"
REAL_NAME = "星河虚构进出口有限公司"


@pytest.fixture
def gw(tmp_path, monkeypatch, pg_url, db_engine, db_sessionmaker):
    """主密钥、cli 用的测试库、已配置好的模型设置；重试间隔改为 0 并记录。"""
    key = tmp_path / "master_key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("APP_MASTER_KEY_FILE", str(key))
    monkeypatch.setenv("DATABASE_URL", pg_url)
    for f in (get_settings, crypto.get_master_key, db_session_module.get_engine, db_session_module.get_sessionmaker):
        f.cache_clear()
    sleeps: list[float] = []
    monkeypatch.setattr(gateway.time, "sleep", sleeps.append)
    with db_sessionmaker() as db:
        db.add(LlmModel(display_name="网关测试", base_url=BASE_URL, model_name="mock-model",
                        api_key_enc=crypto.encrypt_text(API_KEY), for_review=True, for_assist=True,
                        extra_params={"thinking": {"type": "disabled"}}))
        db.commit()
    yield sleeps
    db_session_module.get_engine().dispose()
    for f in (get_settings, crypto.get_master_key, db_session_module.get_engine, db_session_module.get_sessionmaker):
        f.cache_clear()


def use(monkeypatch, modes="normal") -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    monkeypatch.setattr(gateway, "TRANSPORT", mock_transport(modes, requests))
    return requests


def calls(db) -> list[LlmCall]:
    return list(db.scalars(select(LlmCall).order_by(LlmCall.id)))


REVIEW_MESSAGES = [
    {"role": "system", "content": "你是企业商务文件审核助手。"},
    {"role": "user", "content": "【审核要求】\n[G-01] 要求一\n[C-06] 要求二\n【待审核文件】\n<document>\n"
                                "[F1-P1] 买方：客户_A\n[F1-P2] 总价 USD [金额_1]\n</document>"},
]


def assert_no_secret(rows: list[LlmCall]) -> None:
    for row in rows:
        for value in vars(row).values():
            assert API_KEY not in str(value)


def test_send_records_call(gw, db_sessionmaker, make_user, monkeypatch):
    requests = use(monkeypatch)
    user = make_user("alice")
    with db_sessionmaker() as db:
        r = call_model(db, purpose="review", messages=REVIEW_MESSAGES, user_id=user.id, task_title="合同.docx")
        assert json.loads(r.content)["requirement_results"][0]["req_id"] == "G-01"
        assert r.content == build_content(REVIEW_MESSAGES)
        (row,) = calls(db)
    assert (row.id, row.status, row.purpose, row.model_name, row.user_id) == (r.llm_call_id, "sent", "review", "mock-model", user.id)
    assert row.tokens_in > 0 and row.tokens_out > 0 and row.duration_ms is not None
    assert row.request_text is None and row.response_text is None
    assert gateway.read_call_response_text(row) == r.content
    # 请求：地址、密钥在请求头、请求体字段与附加参数
    (req,) = requests
    assert str(req.url) == f"{BASE_URL}/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {API_KEY}"
    body = json.loads(req.content)
    assert body == {"model": "mock-model", "messages": REVIEW_MESSAGES, "temperature": 0.1, "max_tokens": 32000,
                    "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"}}
    assert json.loads(gateway.read_call_request_text(row)) == body
    assert row.request_chars == len(gateway.read_call_request_text(row))
    assert_no_secret([row])


def test_extra_params_merge_and_json_mode(gw, db_sessionmaker, monkeypatch):
    requests = use(monkeypatch)
    with db_sessionmaker() as db:
        configure(db, "model.extra_params",
                                   {"temperature": 0.7, "messages": [{"role": "user", "content": "替换"}], "top_p": 0.9}, None)
        configure(db, "model.json_mode", False, None)
        db.commit()
        call_model(db, purpose="chat", messages=REVIEW_MESSAGES)
        call_model(db, purpose="chat", messages=REVIEW_MESSAGES, json_mode=True)
    first, second = (json.loads(r.content) for r in requests)
    assert first["temperature"] == 0.7 and first["top_p"] == 0.9  # 原样合并
    assert first["messages"] == REVIEW_MESSAGES  # 不能替换已复检的消息
    assert "response_format" not in first and second["response_format"] == {"type": "json_object"}


def test_disabled_model(gw, db_sessionmaker, monkeypatch):
    requests = use(monkeypatch)
    with db_sessionmaker() as db:
        db.scalar(select(LlmModel)).enabled = False
        db.commit()
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=REVIEW_MESSAGES)
        assert exc.value.code == "MODEL_UNAVAILABLE" and calls(db) == [] and requests == []


def test_monthly_cap_checked_first(gw, db_sessionmaker, monkeypatch):
    requests = use(monkeypatch)
    with db_sessionmaker() as db:
        configure(db, "model.monthly_call_cap", 2, None)
        db.add_all([LlmCall(model_id=1, purpose="review", model_name="m", status="sent"),
                    LlmCall(model_id=1, purpose="review", model_name="m", status="error"),
                    LlmCall(model_id=1, purpose="review", model_name="m", status="sent",
                            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))])  # 往月不计
        db.commit()
        call_model(db, purpose="review", messages=REVIEW_MESSAGES)  # 本月第 2 次
        # 达到上限：先于出口复检，消息中有未脱敏电话也不会产生 blocked 记录，更不会发送
        leaky = [{"role": "user", "content": "电话 13800138000"}]
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=leaky)
        assert exc.value.code == "CAP_REACHED" and str(exc.value) == "已达本月调用上限，请联系管理员"
        assert len(requests) == 1 and [c.status for c in calls(db)][-1] == "sent"
        configure(db, "model.monthly_call_cap", 0, None)  # 0 表示不限
        db.commit()
        call_model(db, purpose="review", messages=REVIEW_MESSAGES)
        assert len(requests) == 2


@pytest.mark.parametrize("scenario,blocked", [("today", True), ("yesterday", False), ("test", False), ("unlimited", False)])
def test_v2c04_personal_cap_gateway(gw, db_sessionmaker, make_user, monkeypatch, scenario, blocked):
    from datetime import timedelta
    now = datetime(2026, 10, 26, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(usage, "utcnow", lambda: now)
    owner = make_user("daily")
    requests = use(monkeypatch)
    with db_sessionmaker() as db:
        configure(db, "model.user_daily_cap", 0 if scenario == "unlimited" else 2, None)
        for _ in range(5 if scenario == "yesterday" else 2):
            db.add(LlmCall(model_id=1, user_id=owner.id, purpose="review", status="sent", model_name="mock",
                           created_at=now-timedelta(days=1) if scenario == "yesterday" else now))
        db.commit()
        before = len(calls(db))
        if blocked:
            with pytest.raises(GatewayError) as exc:
                call_model(db, purpose="review", user_id=owner.id, messages=REVIEW_MESSAGES)
            assert exc.value.code == "USER_CAP_REACHED" and len(calls(db)) == before
            assert requests == []
        else:
            call_model(db, purpose="test" if scenario == "test" else "review", user_id=owner.id, messages=REVIEW_MESSAGES)
            assert len(calls(db)) == before+1 and len(requests) == 1


def test_v2c04_shanghai_day_boundary_and_zero_cap(gw, db_sessionmaker, make_user, monkeypatch):
    from datetime import timedelta
    now = datetime(2026, 10, 26, 16, 1, tzinfo=timezone.utc)  # 上海 27 日 00:01
    midnight = now.replace(hour=16, minute=0)
    monkeypatch.setattr(usage, "utcnow", lambda: now)
    user = make_user("boundary")
    with db_sessionmaker() as db:
        configure(db, "model.user_daily_cap", 1, None)
        db.add(LlmCall(model_id=1, user_id=user.id, purpose="review", status="sent", model_name="mock", created_at=midnight-timedelta(seconds=1)))
        db.commit()
        assert usage.cap_reached(db, user.id, "review", 1) is None
        db.add(LlmCall(model_id=1, user_id=user.id, purpose="review", status="sent", model_name="mock", created_at=midnight))
        db.commit()
        assert usage.cap_reached(db, user.id, "review", 1) == "USER_CAP_REACHED"
        configure(db, "model.user_daily_cap", 0)
        db.commit()
        assert usage.cap_reached(db, user.id, "review", 1) is None



def test_t07_blocked_not_sent_and_record_has_no_real_value(gw, db_sessionmaker, make_user, monkeypatch, caplog):
    requests = use(monkeypatch)
    user = make_user("alice")
    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title="合同.docx", stance="sales", source="outgoing", policy="ai",
                    status="reviewing")
        db.add(task)
        db.flush()
        mapping = {"我方": REAL_NAME, "客户_A": "Fictional Metals Trading FZE"}
        db.add(RedactionMap(task_id=task.id, map_enc=crypto.encrypt_text(json.dumps(mapping, ensure_ascii=False))))
        db.commit()
        leaked = [REVIEW_MESSAGES[0], {"role": "user", "content": REVIEW_MESSAGES[1]["content"].replace("客户_A", REAL_NAME)}]
        with caplog.at_level(logging.INFO), pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=leaked, user_id=user.id, task_id=task.id)
        assert exc.value.code == "BLOCKED" and {r.category for r in exc.value.reasons} == {"MAP"}
        (row,) = calls(db)
    assert requests == []  # 未发送
    assert (row.status, row.request_text, row.response_text, row.task_id) == ("blocked", None, None, task.id)
    assert row.id == exc.value.llm_call_id
    # 位置是在全部 messages 的 content 用换行拼接后的文本中
    assert row.block_reason == f"MAP@{'\n'.join(m['content'] for m in leaked).index(REAL_NAME)}"
    for value in vars(row).values():
        assert REAL_NAME not in str(value)
    assert REAL_NAME not in caplog.text and REAL_NAME not in str(exc.value)


def test_placeholder_text_is_not_a_real_value(gw, db_sessionmaker, make_user, monkeypatch):
    """B-04、Q-134 ②：对照表真实值恰好是代号的一部分（“电话”与“[电话]”）时，代号本身不拦截，正文中出现仍拦截。"""
    requests = use(monkeypatch)
    user = make_user("bob")
    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title="合同.docx", stance="sales", source="outgoing", policy="ai",
                    status="reviewing")
        db.add(task)
        db.flush()
        mapping = {"人员_1": "电话", "[电话]#1": "0531-6612345"}
        db.add(RedactionMap(task_id=task.id, map_enc=crypto.encrypt_text(json.dumps(mapping, ensure_ascii=False))))
        db.commit()
        ok = [{"role": "user", "content": "[F1-P1] 联系人员_1：【[电话]】"}]
        call_model(db, purpose="review", messages=ok, user_id=user.id, task_id=task.id)
        assert len(requests) == 1
        leaked = [{"role": "user", "content": "[F1-P1] 联系电话：【[电话]】"}]
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=leaked, user_id=user.id, task_id=task.id)
        assert exc.value.code == "BLOCKED" and [(r.category, r.position) for r in exc.value.reasons] == [("MAP", 10)]
    assert len(requests) == 1


def test_rescan_blocks_unreplaced_phone_without_task(gw, db_sessionmaker, monkeypatch):
    use(monkeypatch)
    with db_sessionmaker() as db, pytest.raises(GatewayError) as exc:
        call_model(db, purpose="chat", messages=[{"role": "user", "content": "请联系 13800138000"}])
    assert [r.category for r in exc.value.reasons] == ["PHONE"]


@pytest.mark.parametrize("stream", [False, True])
def test_retries_then_success(gw, db_sessionmaker, monkeypatch, stream):
    # 明确未建立连接及明确 HTTP 拒收仍允许有限重试。未发的一次不冒充模型实际接收。
    attempts, delivered = [], []
    normal = mock_transport("normal", delivered)
    def handle(req):
        attempts.append(req)
        if len(attempts) == 1:
            raise httpx.ConnectTimeout("fictional connect timeout", request=req)
        if len(attempts) == 2:
            return httpx.Response(429, json={"error": {"message": "fictional rejection"}})
        return normal.handle_request(req)
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    with db_sessionmaker() as db:
        r = call_model(db, purpose="review", messages=REVIEW_MESSAGES,
                       on_delta=(lambda _: None) if stream else None)
        rows = calls(db)
        assert usage.monthly_sent_calls(db) == 1  # 明确未发/拒收不是有效完成
    assert gw == [10, 30]
    assert len(attempts) == 3 and len(delivered) == 1
    assert all(json.loads(req.content)["messages"] == REVIEW_MESSAGES for req in attempts)
    assert [c.status for c in rows] == ["error", "error", "sent"]
    assert [c.error_code for c in rows] == ["NOT_SENT", "HTTP_ERROR", None]
    assert r.llm_call_id == rows[2].id


def test_retries_exhausted(gw, db_sessionmaker, monkeypatch):
    requests = []
    def handle(req):
        requests.append(req)
        raise httpx.ConnectError("fictional connect error", request=req)
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    with db_sessionmaker() as db:
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=REVIEW_MESSAGES)
        assert exc.value.code == "NOT_SENT" and len(requests) == 3 and gw == [10, 30]
        assert [c.status for c in calls(db)] == ["error"] * 3
        assert exc.value.llm_call_id == calls(db)[-1].id
        assert usage.monthly_sent_calls(db) == 0


@pytest.mark.parametrize("mode", ["http_500", "timeout"])
def test_unknown_delivery_stops_before_automatic_retry_and_holds_quota(gw, db_sessionmaker, monkeypatch, make_user, mode):
    # 用原 500/ReadTimeout/正常响应序列与原审核消息。若代码有误重发，替身会回复合法 JSON。
    requests = use(monkeypatch, ["http_500", "timeout", "normal"] if mode == "http_500" else ["timeout", "normal"])
    user = make_user("uncertain")
    with db_sessionmaker() as db:
        configure(db, "model.monthly_call_cap", 1)
        configure(db, "model.user_daily_cap", 1)
        db.commit()
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="review", messages=REVIEW_MESSAGES, user_id=user.id)
        assert exc.value.code == "DELIVERY_UNKNOWN" and gw == []
        (row,) = calls(db)
        assert row.id == exc.value.llm_call_id and row.status == "error"
        assert row.error_code == "DELIVERY_UNKNOWN" and row.cost is None
        assert row.tokens_in == row.tokens_out == 0  # 未取得用量，不能补记成功或推断费用
        assert row.request_text_enc is row.response_text_enc is None
        assert row.request_text is row.response_text is None
        assert usage.monthly_usage(db)["calls"] == 0
        assert usage.remaining_calls(db, user.id, 1) == {"monthly": 0, "daily": 0}
        with pytest.raises(GatewayError) as capped:
            call_model(db, purpose="review", messages=REVIEW_MESSAGES, user_id=user.id)
        assert capped.value.code == "CAP_REACHED"
        assert len(calls(db)) == 1
    assert len(requests) == 1 and json.loads(requests[0].content)["messages"] == REVIEW_MESSAGES


@pytest.mark.parametrize("retry", [False, True])
def test_local_only_uses_latest_policy_before_send(gw, db_sessionmaker, make_user, monkeypatch, retry):
    """策略切换早于流式发送或自动重试时，旧会话缓存不能放行。"""
    user = make_user("alice")
    requests = []
    def handle(req):
        requests.append(req)
        raise httpx.ConnectTimeout("fictional connect timeout", request=req)
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    with db_sessionmaker() as db:
        task = Task(owner_id=user.id, title="虚构测试", stance="sales", source="outgoing",
                    policy="ai", status="reviewing")
        db.add(task)
        db.commit()

        def switch_policy():
            with db_sessionmaker() as other:
                other.get(Task, task.id).policy = "local_only"
                other.commit()
            assert task.policy == "ai"  # 长寿命 worker 的 ORM 对象仍缓存旧值

        with pytest.raises(GatewayError) as exc:
            if retry:
                monkeypatch.setattr(gateway.time, "sleep", lambda _seconds: switch_policy())
                call_model(db, purpose="review", messages=REVIEW_MESSAGES, user_id=user.id, task_id=task.id)
            else:
                original_recheck = gateway.recheck

                def recheck_then_switch(*args, **kwargs):
                    reasons = original_recheck(*args, **kwargs)
                    switch_policy()
                    return reasons

                monkeypatch.setattr(gateway, "recheck", recheck_then_switch)
                gateway.stream_model(db, model_id=db.scalar(select(LlmModel.id)), purpose="assist",
                                     messages=REVIEW_MESSAGES, on_delta=lambda _text: True,
                                     user_id=user.id, task_id=task.id)
        assert exc.value.code == "BLOCKED"
        assert len(requests) == int(retry)
        assert [c.status for c in calls(db)] == (["error"] if retry else [])


def test_retry_false_sends_once(gw, db_sessionmaker, monkeypatch):
    """追问（M6-07）：retry=False 时失败不重试，只有一次请求和一条 error 记录。"""
    requests = use(monkeypatch, "http_500")
    with db_sessionmaker() as db:
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="chat", messages=REVIEW_MESSAGES, retry=False)
        assert exc.value.code == "DELIVERY_UNKNOWN" and len(requests) == 1 and gw == []
        assert [c.status for c in calls(db)] == ["error"]


def test_timeout_override(gw, db_sessionmaker, monkeypatch):
    """timeout_s 覆盖设置中的超时；不传时仍用设置值（默认 180 秒）。"""
    seen: list[float] = []
    original = gateway._send_once

    def spy(cfg, *args):
        seen.append(cfg.timeout_s)
        return original(cfg, *args)

    monkeypatch.setattr(gateway, "_send_once", spy)
    use(monkeypatch)
    with db_sessionmaker() as db:
        call_model(db, purpose="chat", messages=REVIEW_MESSAGES, timeout_s=120)
        call_model(db, purpose="review", messages=REVIEW_MESSAGES)
    assert seen == [120.0, 180.0]


def test_client_error_not_retried_and_key_masked(gw, db_sessionmaker, monkeypatch, caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {API_KEY}"}})

    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handler))
    with caplog.at_level(logging.INFO), db_sessionmaker() as db:
        with pytest.raises(GatewayError) as exc:
            call_model(db, purpose="test", messages=[{"role": "user", "content": "ping"}])
        rows = calls(db)
    assert exc.value.code == "HTTP_ERROR" and str(exc.value) == "模型服务调用失败（HTTP 401）"
    assert len(rows) == 1 and gw == []  # 4xx 不重试
    # PRD-A03：失败记录不留存上游原始回显正文与请求正文，仅保留规范化错误码与脱敏 detail。
    assert rows[0].request_text is None and rows[0].response_text is None
    assert rows[0].request_text_enc is None and rows[0].response_text_enc is None
    assert rows[0].error_code == "HTTP_ERROR" and "***" in (exc.value.detail or "")
    assert_no_secret(rows)
    assert API_KEY not in caplog.text and "ping" not in caplog.text


def test_prd_a03_migrate_legacy_outbound_bodies_and_retry(gw, db_sessionmaker):
    """验收 2：分批加密迁移遗留明文、校验后清空旧列、支持中断重试，错误与拦截记录零正文。"""
    with db_sessionmaker() as db:
        rows = [
            LlmCall(purpose="review", model_name="m", status="sent", request_text="LEGACY_REQ_1", response_text="LEGACY_RESP_1"),
            LlmCall(purpose="review", model_name="m", status="sent", request_text="LEGACY_REQ_2", response_text="LEGACY_RESP_2"),
            LlmCall(purpose="review", model_name="m", status="error", request_text="LEGACY_ERR_REQ", response_text="UPSTREAM_ECHO_SECRET",
                    error_message="模型服务调用失败（HTTP 502）"),
            LlmCall(purpose="review", model_name="m", status="blocked", request_text="SHOULD_NOT_EXIST", block_reason="PHONE@1"),
        ]
        db.add_all(rows)
        db.commit()
        # 以 batch_size=2 模拟多批次迁移，并再次幂等重跑
        first = gateway.migrate_legacy_outbound_bodies(db, batch_size=2)
        second = gateway.migrate_legacy_outbound_bodies(db, batch_size=2)
        assert first == {"encrypted": 2, "stripped": 2, "batches": 2}
        assert second == {"encrypted": 0, "stripped": 0, "batches": 0}
        migrated = calls(db)
        assert all(r.request_text is None and r.response_text is None for r in migrated)
        sent = [r for r in migrated if r.status == "sent"]
        assert [gateway.read_call_request_text(r) for r in sent] == ["LEGACY_REQ_1", "LEGACY_REQ_2"]
        assert [gateway.read_call_response_text(r) for r in sent] == ["LEGACY_RESP_1", "LEGACY_RESP_2"]
        err = next(r for r in migrated if r.status == "error")
        assert err.request_text_enc is None and err.response_text_enc is None and err.error_code == "HTTP_ERROR"
        assert err.request_chars == len("LEGACY_ERR_REQ")
        blk = next(r for r in migrated if r.status == "blocked")
        assert blk.request_text_enc is None and blk.response_text_enc is None and blk.request_chars == 0


def test_bad_response_shape(gw, db_sessionmaker, monkeypatch):
    requests = []
    def handle(req):
        requests.append(req)
        return httpx.Response(200, text="<html>gateway</html>")
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(handle))
    with db_sessionmaker() as db, pytest.raises(GatewayError) as exc:
        call_model(db, purpose="review", messages=REVIEW_MESSAGES)
    assert exc.value.code == "DELIVERY_UNKNOWN" and len(requests) == 1 and gw == []


def test_non_json_content_is_returned_for_validation(gw, db_sessionmaker, monkeypatch):
    # 内容不是 JSON 属于输出校验（M2-11）的事，网关照常返回并记为 sent
    use(monkeypatch, "non_json")
    with db_sessionmaker() as db:
        r = call_model(db, purpose="review", messages=REVIEW_MESSAGES)
    assert r.content == build_content(REVIEW_MESSAGES, "non_json")


def test_connection_sends_fixed_message(gw, db_sessionmaker, make_user, monkeypatch):
    requests = use(monkeypatch)
    user = make_user("admin1", role="admin")
    with db_sessionmaker() as db:
        r = test_connection(db, user.id)
        (row,) = calls(db)
    body = json.loads(requests[0].content)
    assert body["messages"] == [{"role": "user", "content": gateway.TEST_MESSAGE}] and "response_format" not in body
    assert (row.purpose, row.user_id, row.task_id) == ("test", user.id, None) and r.llm_call_id == row.id


# ---------------------------------------------------------------- 设置与用量


def test_settings_defaults_and_unknown_keys(gw, db_sessionmaker):
    with db_sessionmaker() as db:
        assert settings_store.get_setting(db, "model.default_review_id") is None
        assert settings_store.get_setting(db, "review.company_profile") == ""
        assert gateway.load_model(db, 1).chunk_chars == 60000
        with pytest.raises(KeyError):
            settings_store.get_setting(db, "model.max_tokens")
        with pytest.raises(KeyError):
            settings_store.set_setting(db, "nope", 1, None)


def test_monthly_usage_shanghai_month_and_cost(gw, db_sessionmaker):
    now = datetime(2026, 10, 15, 4, 0, tzinfo=timezone.utc)
    with db_sessionmaker() as db:
        db.add_all([
            # 9 月 30 日 17:00 UTC = 上海 10 月 1 日 01:00，计入 10 月；费用为网关记账时算好的值（V351Q-21）
            LlmCall(model_id=1, purpose="review", model_name="m", status="sent", tokens_in=1_000_000, tokens_out=125_001,
                    tokens_cached=1000, cost=Decimal("3.000008"), created_at=datetime(2026, 9, 30, 17, 0, tzinfo=timezone.utc)),
            # 未收录价格：只计次数与 token
            LlmCall(model_id=1, purpose="review", model_name="m", status="sent", tokens_in=10, tokens_out=10,
                    created_at=datetime(2026, 10, 3, tzinfo=timezone.utc)),
            # 9 月 30 日 15:00 UTC = 上海 9 月 30 日 23:00，不计
            LlmCall(model_id=1, purpose="review", model_name="m", status="sent", tokens_in=5, tokens_out=5,
                    created_at=datetime(2026, 9, 30, 15, 0, tzinfo=timezone.utc)),
            LlmCall(model_id=1, purpose="review", model_name="m", status="error", tokens_in=7, tokens_out=7,
                    created_at=datetime(2026, 10, 2, tzinfo=timezone.utc)),
            LlmCall(model_id=1, purpose="review", model_name="m", status="blocked",
                    created_at=datetime(2026, 10, 2, tzinfo=timezone.utc)),
        ])
        db.commit()
        u = usage.monthly_usage(db, now=now)
    assert u == {"calls": 2, "tokens_in": 1_000_010, "tokens_out": 125_011, "tokens_cached": 1000,
                 "cost": Decimal("3.00"), "unpriced": 1}
    assert usage.month_start(now).isoformat() == "2026-10-01T00:00:00+08:00"


# ---------------------------------------------------------------- set-model 命令


def test_set_model_command(gw, db_sessionmaker, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-new-key-ABCD9876\n"))
    assert cli.main(["set-model", "--base-url", "http://mock-llm:9000/v1", "--model", "mock-v2",
                     "--extra-params", '{"thinking": {"type": "enabled"}}', "--api-key-stdin"]) == 0
    out = capsys.readouterr().out
    assert "sk-new-key" not in out and "9876" in out
    with db_sessionmaker() as db:
        row = db.scalar(select(LlmModel).where(LlmModel.model_name == "mock-v2"))
        model_id = row.id
        assert (row.base_url, row.model_name, row.extra_params) == (
            "http://mock-llm:9000/v1", "mock-v2", {"thinking": {"type": "enabled"}})
        assert b"sk-new-key" not in row.api_key_enc
        assert crypto.decrypt_text(row.api_key_enc) == "sk-new-key-ABCD9876"
        assert row.for_review and row.for_assist
        assert settings_store.get_setting(db, "model.default_review_id") == model_id
        assert settings_store.get_setting(db, "model.default_assist_id") == model_id
    # 同名更新保留原密钥与未传的附加参数；新增但不带密钥时拒绝。
    assert cli.main(["set-model", "--base-url", "https://x.test/v1", "--model", "mock-v2"]) == 0
    assert cli.main(["set-model", "--base-url", "https://x.test/v1", "--model", "m3"]) == 1
    with db_sessionmaker() as db:
        row = db.get(LlmModel, model_id)
        assert row.base_url == "https://x.test/v1"
        assert crypto.decrypt_text(row.api_key_enc) == "sk-new-key-ABCD9876"
        assert row.extra_params == {"thinking": {"type": "enabled"}}
        assert db.scalar(select(LlmModel.id).where(LlmModel.model_name == "m3")) is None
    # 新建另一模型不改变已有默认。
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-another-key-5678\n"))
    assert cli.main(["set-model", "--base-url", "https://x.test/v1", "--model", "m3", "--api-key-stdin"]) == 0
    with db_sessionmaker() as db:
        assert settings_store.get_setting(db, "model.default_review_id") == model_id
        assert settings_store.get_setting(db, "model.default_assist_id") == model_id
    assert cli.main(["set-model", "--base-url", "ftp://x", "--model", "m"]) == 1
    assert cli.main(["set-model", "--base-url", "https://x", "--model", "m", "--extra-params", "[1]"]) == 1


def test_set_model_strips_bom_and_rejects_non_ascii_key(gw, db_sessionmaker, monkeypatch):
    # PowerShell 管道传入的密钥开头带 BOM：去掉后保存
    monkeypatch.setattr("sys.stdin", io.StringIO("﻿sk-bom-key-1234\r\n"))
    assert cli.main(["set-model", "--base-url", "http://mock-llm:9000/v1", "--model", "m", "--api-key-stdin"]) == 0
    with db_sessionmaker() as db:
        assert crypto.decrypt_text(db.scalar(select(LlmModel.api_key_enc).where(LlmModel.model_name == "m"))) == "sk-bom-key-1234"
    # 其他非 ASCII 或空白字符无法放进 HTTP 头：拒绝，原密钥不变
    for bad in ("sk-全角-1234\n", "sk bad key 12\n"):
        monkeypatch.setattr("sys.stdin", io.StringIO(bad))
        assert cli.main(["set-model", "--base-url", "http://mock-llm:9000/v1", "--model", "m", "--api-key-stdin"]) == 1
    with db_sessionmaker() as db:
        assert crypto.decrypt_text(db.scalar(select(LlmModel.api_key_enc).where(LlmModel.model_name == "m"))) == "sk-bom-key-1234"
