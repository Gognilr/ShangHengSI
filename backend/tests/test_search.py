"""V3-A 6：全局搜索只返回本人的任务；搜索词中的 % 与 _ 按字面匹配。"""
from app.db.models import Finding, ReviewRun, Task
from app.main import API_PREFIX

URL = API_PREFIX + "/search"


def add_task(db_sessionmaker, owner, title, kind="review", purpose="chat"):
    with db_sessionmaker() as db:
        db.add(Task(kind=kind, owner_id=owner.id, title=title, stance="sales", source="incoming",
                    policy="ai", purpose=purpose, status="reviewed" if kind == "review" else "active"))
        db.commit()


def test_search_only_own_tasks_and_groups(db_sessionmaker, make_user, login):
    alice, bob = make_user("search_alice"), make_user("search_bob")
    add_task(db_sessionmaker, alice, "虚构采购合同.docx")
    add_task(db_sessionmaker, alice, "虚构合同问答", kind="assistant")
    add_task(db_sessionmaker, alice, "无关报价单.docx")
    add_task(db_sessionmaker, bob, "别人的虚构合同.docx")
    client, csrf = login(alice.username)
    response = client.post(URL, json={"q": " 合同 "}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    data = response.json()
    assert [r["title"] for r in data["reviews"]] == ["虚构采购合同.docx"]
    assert [s["title"] for s in data["sessions"]] == ["虚构合同问答"]


def test_search_wildcards_are_literal(db_sessionmaker, make_user, login):
    user = make_user("search_wild")
    add_task(db_sessionmaker, user, "折扣100%_确认.docx")
    add_task(db_sessionmaker, user, "折扣100X确认.docx")
    client, csrf = login(user.username)
    headers = {"X-CSRF-Token": csrf}
    hit = client.post(URL, json={"q": "100%_"}, headers=headers).json()
    assert [r["title"] for r in hit["reviews"]] == ["折扣100%_确认.docx"]
    assert client.post(URL, json={"q": "%"}, headers=headers).json()["reviews"][0]["title"] == "折扣100%_确认.docx"
    assert len(client.post(URL, json={"q": "100_确"}, headers=headers).json()["reviews"]) == 0


def test_search_finds_latest_run_findings_of_own_tasks(db_sessionmaker, make_user, login):
    alice, bob = make_user("search_fa"), make_user("search_fb")
    ids = {}
    for owner in (alice, bob):
        with db_sessionmaker() as db:
            task = Task(kind="review", owner_id=owner.id, title="虚构合同.docx", stance="sales", source="incoming", policy="ai", status="reviewed")
            db.add(task)
            db.flush()
            run = ReviewRun(task_id=task.id, run_no=1, status="completed", stance="sales", source="incoming", main_doc_type="contract", created_by=owner.id)
            db.add(run)
            db.flush()
            task.latest_run_id = run.id
            db.add(Finding(task_id=task.id, run_id=run.id, seq=1, title="违约金过高", category="legal", severity="low", cite_status="missing", problem="虚构说明"))
            db.commit()
            ids[owner.id] = task.id
    client, csrf = login(alice.username)
    data = client.post(URL, json={"q": "违约金"}, headers={"X-CSRF-Token": csrf}).json()
    assert [(f["title"], f["task_id"]) for f in data["findings"]] == [("违约金过高", str(ids[alice.id]))]


def test_tool_history_and_search_follow_session_purpose(db_sessionmaker, make_user, login):
    user = make_user("search_tools")
    add_task(db_sessionmaker, user, "虚构采购会议", "assistant", "meeting")
    add_task(db_sessionmaker, user, "虚构采购翻译", "assistant", "translate")
    client, csrf = login(user.username)
    matches = client.post(URL, json={"q": "虚构采购"}, headers={"X-CSRF-Token": csrf}).json()["sessions"]
    assert {row["purpose"] for row in matches} == {"meeting", "translate"}
    for purpose in ("meeting", "translate"):
        history = client.get(API_PREFIX + "/assistant/sessions/history", params={"type": purpose}).json()["items"]
        assert len(history) == 1 and history[0]["purpose"] == purpose


def test_trip_fields_on_history_and_search(db_sessionmaker, make_user, login):
    """V36-F-01：列表行带往返线所需的外发策略与最新一轮状态；只见本人的任务。"""
    alice, bob = make_user("trip_alice"), make_user("trip_bob")
    for owner, title, policy in ((alice, "虚构往返合同.docx", "ai"), (alice, "虚构本机合同.docx", "local_only"), (bob, "虚构往返别人.docx", "ai")):
        with db_sessionmaker() as db:
            task = Task(kind="review", owner_id=owner.id, title=title, stance="sales", source="incoming", policy=policy,
                        status="completed_local" if policy == "local_only" else "awaiting_confirm")
            db.add(task)
            db.flush()
            if policy == "ai":
                run = ReviewRun(task_id=task.id, run_no=1, status="blocked", stance="sales", source="incoming",
                                main_doc_type="contract", created_by=owner.id)
                db.add(run)
                db.flush()
                task.latest_run_id = run.id
            db.commit()
    client, csrf = login(alice.username)
    rows = {r["title"]: r for r in client.get(API_PREFIX + "/assistant/sessions/history").json()["items"]}
    assert set(rows) == {"虚构往返合同.docx", "虚构本机合同.docx"}
    assert (rows["虚构往返合同.docx"]["policy"], rows["虚构往返合同.docx"]["run_status"]) == ("ai", "blocked")
    assert (rows["虚构本机合同.docx"]["policy"], rows["虚构本机合同.docx"]["run_status"]) == ("local_only", None)
    hits = client.post(URL, json={"q": "虚构往返"}, headers={"X-CSRF-Token": csrf}).json()["reviews"]
    assert [(h["title"], h["policy"], h["run_status"]) for h in hits] == [("虚构往返合同.docx", "ai", "blocked")]


SESSIONS = API_PREFIX + "/assistant/sessions"


def test_pending_filters_before_pagination(db_sessionmaker, make_user, login):
    """20 条更近的已办任务不能挤掉第 21 条；时间相同按 id 稳定排序。"""
    from datetime import timedelta
    from app.db.base import utcnow

    alice, bob = make_user("queue_a", role="admin"), make_user("queue_b")
    now = utcnow()

    def task(user, status, stamp):
        return Task(owner_id=user.id, title="虚构待办合同", stance="sales", source="incoming",
                    policy="ai", status=status, last_activity_at=stamp)

    with db_sessionmaker() as db:
        older = task(alice, "awaiting_confirm", now - timedelta(days=1))
        db.add_all([task(alice, "reviewed", now) for _ in range(20)])
        db.add_all([older, task(bob, "awaiting_confirm", now)])
        db.commit()
    c, _ = login(alice.username)
    url = SESSIONS + "/history"
    first = c.get(url).json()
    assert first["total"] == 21 and all(i["status"] == "reviewed" for i in first["items"])
    filtered = c.get(url, params={"queue": "waiting", "type": "review"}).json()
    assert filtered["total"] == 1 and filtered["items"][0]["id"] == str(older.id)
    assert c.get(url + "?queue=unknown").status_code == 422
    with db_sessionmaker() as db:
        tasks = [task(alice, "awaiting_confirm", now) for _ in range(20)]
        db.add_all(tasks)
        db.commit()
    expected = sorted((str(t.id) for t in tasks), reverse=True) + [str(older.id)]
    home = c.get(SESSIONS + "/pending").json()
    assert home["queue"] == "pending" and home["total"] == home["waiting"]["review"] == 21
    assert [i["id"] for i in home["items"]] == expected[:5]
    pages = [c.get(url, params={"queue": home["queue"], "page": n}).json() for n in (1, 2, 3)]
    assert [page["total"] for page in pages] == [21, 21, 21]
    assert [i["id"] for page in pages for i in page["items"]] == expected


def test_pending_separates_failures_and_checks_permissions(db_sessionmaker, make_user, login):
    """提取和补查共存只算一项；读取失败、当前发送受阻优先，同账号撤权后待办消失。"""
    from datetime import date
    from sqlalchemy import delete
    from app.db.models import AssistantMessage, BidProject, UserRole
    from tests.test_bid_projects import grant

    user = make_user("queue_owner")
    grant(db_sessionmaker, user)
    with db_sessionmaker() as db:
        def add(title, kind="assistant", status="awaiting_confirm", **kwargs):
            row = Task(owner_id=user.id, title=title, kind=kind, stance="sales", source="incoming",
                       policy="ai", status=status, **kwargs)
            db.add(row)
            db.flush()
            return row

        for title, extract, model, status in (("提取", True, False, "draft"), ("模型", False, True, "draft"),
                                               ("两项", True, True, "draft"), ("失败", True, True, "parse_failed")):
            bid = add(title, "bid", status)
            db.add(BidProject(task_id=bid.id, opening_date=date(2026, 1, 1),
                              extract_state="awaiting" if extract else None, model_state="awaiting" if model else None))
        add("普通对话")
        add("待审会话", review_intent=True)
        add("会议", purpose="meeting")
        add("本机", purpose="translate", translation_engine="local")
        old = add("云端", purpose="translate")
        db.add(AssistantMessage(task_id=old.id, role="assistant", template="translate",
                                status="done", params={"engine": "cloud"}))
        # 普通对话首次切到全面审核，预检即被拦截，没有审核入口标记或轮次。
        add("预检受阻", outbound_block={"material_version": 0, "status": "pending"})
        for title, states in (("已受阻", ["blocked"]), ("曾受阻", ["blocked", "completed"])):
            review = add(title, "review")
            for n, status in enumerate(states, 1):
                db.add(ReviewRun(task_id=review.id, run_no=n, status=status, stance="sales",
                                 source="incoming", main_doc_type="contract", created_by=user.id))
        db.commit()
    c, _ = login(user.username)
    summary = c.get(SESSIONS + "/pending").json()
    waiting = {"workbench": 1, "review": 2, "bid": 3, "meeting": 1, "translate": 1}
    assert summary["waiting"] == c.get(SESSIONS + "/waiting").json() == waiting
    assert summary["exceptions"] == {**dict.fromkeys(waiting, 0), "review": 2, "bid": 1}
    assert summary["total"] == 11 and len(summary["items"]) == 5
    url = SESSIONS + "/history"
    bids = c.get(url + "?queue=waiting&type=bid").json()
    assert {i["title"]: i["queue_reason"] for i in bids["items"]} == {
        "提取": "bid_extract", "模型": "bid_model", "两项": "bid_extract"}
    errors = c.get(url + "?queue=exception").json()
    assert {i["title"]: i["queue_reason"] for i in errors["items"]} == {
        "已受阻": "blocked", "预检受阻": "blocked", "失败": "parse_failed"}
    assert all(i["queue"] == "exception" for i in errors["items"])
    preflight = next(i for i in errors["items"] if i["title"] == "预检受阻")
    assert preflight["queue_module"] == "review" and preflight["is_review"]
    assert c.get(url, params={"queue": "waiting", "q": "云端"}).json()["items"][0]["queue_module"] == "translate"
    with db_sessionmaker() as db:
        db.execute(delete(UserRole).where(UserRole.user_id == user.id))
        db.commit()
    assert c.get(SESSIONS + "/pending").json()["total"] == 0
    assert c.get(SESSIONS + "/waiting").json() == dict.fromkeys(waiting, 0)
    assert c.get(url + "?queue=pending").json()["items"] == []
    assert c.get(url + "?type=translate").json()["total"] == 2  # 旧历史仍可查看本人译稿
