"""Committed, purely fictional review scope for gateway component tests. No network calls here."""
import uuid

from sqlalchemy.orm import Session

from app.db.models import ReviewRun, Task, User
from app.llm import gateway


def active_scope(db, *, model_id=None, user_id=None, task_id=None):
    with Session(bind=db.get_bind()) as fixtures, fixtures.begin():
        if user_id is None:
            user = User(username=f"synthetic-{uuid.uuid4().hex}", display_name="虚构测试用户", password_hash="!")
            fixtures.add(user)
            fixtures.flush()
            user_id = user.id
        task = fixtures.get(Task, task_id) if task_id is not None else None
        if task_id is not None:
            assert task is not None and task.owner_id == user_id
        if task is None:
            task = Task(owner_id=user_id, kind="review", title="虚构合同", stance="sales", source="outgoing",
                        policy="ai", status="reviewing")
            fixtures.add(task)
            fixtures.flush()
        if task.latest_run_id is None:
            run = ReviewRun(task_id=task.id, created_by=user_id, run_no=1, status="running", stance=task.stance,
                            source=task.source, main_doc_type="contract", model_id=model_id, receipt={"dispatches": 0})
            fixtures.add(run)
            fixtures.flush()
            task.latest_run_id = run.id
        return {"task_id": task.id, "user_id": user_id, "run_id": task.latest_run_id}


def scoped_call(db, **kwargs):
    if kwargs["purpose"] == "review":
        kwargs.update(active_scope(db, model_id=kwargs.get("model_id"), user_id=kwargs.get("user_id"),
                                   task_id=kwargs.get("task_id")))
    return gateway.call_model(db, **kwargs)
