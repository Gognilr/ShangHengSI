"""脱敏稿导出（供外部智能体）与外部回复本机还原接口测试。"""
import pytest
from sqlalchemy import select

from app.db.models import AuditLog, DocNode, Task
from app.main import API_PREFIX
from app.redaction.agent_export import format_outbound_for_agent
from tests.review_support import REAL_BUYER_NAME, REAL_OUR_NAME, env, llm, ready_task  # noqa: F401

pytestmark = pytest.mark.usefixtures("env")


@pytest.fixture
def alice(make_user, login):
    user = make_user("alice_export")
    client, csrf = login("alice_export")
    return user, client, {"X-CSRF-Token": csrf}


def _url(task, suffix):
    return f"{API_PREFIX}/tasks/{task.id}/{suffix}"


def test_format_outbound_md_and_txt():
    raw = (
        "【主体说明】[我方]=卖方；[客户_A]：阿联酋，贸易商\n"
        "文中日期已整体平移，间隔、先后与星期不变；判断期限请用日期间的关系。\n"
        "[F1-P001] 卖方：[我方]\n"
        "[F1-T1R1C1] 【报价明细表：共 3 行】\n"
        "[F2-P001] 补充协议由 [客户_A] 签署。"
    )
    md = format_outbound_for_agent(raw, fmt="md", include_locs=False, include_header=True)
    assert md.startswith("# 脱敏文档")
    assert "**脱敏说明**" in md
    assert "**主体说明**：[我方]=卖方" in md
    assert "**日期提示**" in md
    assert "## 文件 1" in md and "## 文件 2" in md
    assert "[F1-P001]" not in md
    assert "> 【报价明细表：共 3 行】" in md

    md_with_locs = format_outbound_for_agent(raw, fmt="md", include_locs=True, include_header=False)
    assert "**脱敏说明**" not in md_with_locs
    assert "`[F1-P001]`" in md_with_locs

    txt = format_outbound_for_agent(raw, fmt="txt", include_locs=False, include_header=True)
    assert "【脱敏说明】" in txt
    assert "--- 文件 1 ---" in txt and "--- 文件 2 ---" in txt
    assert "[F1-P001]" not in txt


def test_export_and_restore_happy_path_and_audit(alice, db_sessionmaker, ready_task):
    user, client, headers = alice
    task = ready_task(user)

    # 预览不记审计日志
    r_preview = client.post(
        _url(task, "redaction/export"),
        json={"format": "md", "include_locs": False, "include_header": True, "action": "preview"},
        headers=headers,
    )
    assert r_preview.status_code == 200, r_preview.text
    data = r_preview.json()
    assert data["blocked"] is False
    assert data["leak_count"] == 0
    assert data["filename"].endswith("-脱敏稿.md")
    assert REAL_OUR_NAME not in data["text"]
    assert REAL_BUYER_NAME not in data["text"]
    assert "[我方]" in data["text"] or "[客户_A]" in data["text"]

    with db_sessionmaker() as db:
        logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "redaction_export")))
        assert len(logs) == 0

    # 下载/复制记审计日志，且不含正文或文件名
    r_dl = client.post(
        _url(task, "redaction/export"),
        json={"format": "txt", "include_locs": True, "include_header": False, "action": "download"},
        headers=headers,
    )
    assert r_dl.status_code == 200, r_dl.text
    assert r_dl.json()["filename"].endswith("-脱敏稿.txt")
    with db_sessionmaker() as db:
        logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "redaction_export")))
        assert len(logs) == 1
        assert logs[0].detail["format"] == "txt"
        assert logs[0].detail["action"] == "download"
        assert "text" not in logs[0].detail and "filename" not in logs[0].detail

    # 外部智能体回复在本机还原
    external_reply = "建议 [我方] 核对与 [客户_A] 的付款条款，另外 [客户_Z] 未在文中出现。"
    r_restore = client.post(
        _url(task, "redaction/restore"),
        json={"text": external_reply},
        headers=headers,
    )
    assert r_restore.status_code == 200, r_restore.text
    restored = r_restore.json()
    assert REAL_OUR_NAME in restored["text"]
    assert REAL_BUYER_NAME in restored["text"]
    assert restored["restored_count"] >= 2
    assert "[客户_Z]" in restored["unresolved_codes"]


def test_export_blocks_when_leak_present(alice, db_sessionmaker, ready_task):
    user, client, headers = alice
    task = ready_task(user)
    with db_sessionmaker() as db:
        node = db.scalar(select(DocNode).where(DocNode.task_id == task.id, DocNode.part == "body"))
        node.redacted_text = f"{node.redacted_text or ''} 联系邮箱 leak_test@example.com"
        db.commit()

    r = client.post(
        _url(task, "redaction/export"),
        json={"format": "md", "action": "copy"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["blocked"] is True
    assert body["text"] == ""
    assert body["leak_count"] >= 1
    assert len(body["leaks"]) >= 1


def test_export_and_restore_owner_isolation_and_completed_status(alice, make_user, login, db_sessionmaker, ready_task):
    user, client, headers = alice
    task = ready_task(user)
    # 已完成状态也允许导出和还原
    with db_sessionmaker() as db:
        db.get(Task, task.id).status = "reviewed"
        db.commit()

    assert client.post(_url(task, "redaction/export"), json={"format": "md"}, headers=headers).status_code == 200
    assert client.post(_url(task, "redaction/restore"), json={"text": "[我方]"}, headers=headers).status_code == 200

    # 他人访问一律 404
    make_user("bob_export")
    bob_client, bob_csrf = login("bob_export")
    bob_headers = {"X-CSRF-Token": bob_csrf}
    assert bob_client.post(_url(task, "redaction/export"), json={"format": "md"}, headers=bob_headers).status_code == 404
    assert bob_client.post(_url(task, "redaction/restore"), json={"text": "[我方]"}, headers=bob_headers).status_code == 404
