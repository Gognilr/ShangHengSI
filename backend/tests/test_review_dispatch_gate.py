"""The admission contract only: fictional persisted states, no transport, URL or model."""
import uuid

import pytest

from app.db.models import ReviewRun, Task
from app.llm.gateway import GatewayError, _admit_review_dispatch
from tests.review_dispatch_scope import active_scope


@pytest.mark.parametrize(("kind", "status"), [("review", "reviewing"), ("assistant", "active"),
                                              ("assistant", "awaiting_confirm")])
def test_eligible_scope_records_each_admission_independently(db_sessionmaker, kind, status):
    with db_sessionmaker() as db:
        scope = active_scope(db)
        task = db.get(Task, scope["task_id"])
        task.kind, task.status = kind, status
        db.get(ReviewRun, scope["run_id"]).receipt = {"dispatches": 0, "calls": 0, "note": "fixture"}
        db.commit()
        for _ in range(2):
            _admit_review_dispatch(db, **scope, model_id=None)
        db.rollback()
    with db_sessionmaker() as independent:
        assert independent.get(ReviewRun, scope["run_id"]).receipt == {"dispatches": 2, "calls": 0, "note": "fixture"}


@pytest.mark.parametrize("receipt", [None, {}, {"calls": 1}])
def test_legacy_receipts_are_not_backfilled(db_sessionmaker, receipt):
    with db_sessionmaker() as db:
        scope = active_scope(db)
        db.get(ReviewRun, scope["run_id"]).receipt = receipt
        db.commit()
        _admit_review_dispatch(db, **scope, model_id=None)
    with db_sessionmaker() as independent:
        assert independent.get(ReviewRun, scope["run_id"]).receipt == receipt


@pytest.mark.parametrize("state", [
    "no-task", "no-run", "no-user", "absent-task", "absent-run", "not-owner", "not-author", "other-task",
    "superseded", "queued", "completed", "partial", "blocked", "failed", "local", "inactive-task",
    "other-session", "new-material", "invalid-counter",
])
def test_ineligible_scope_never_gets_admission(db_sessionmaker, state):
    with db_sessionmaker() as db:
        scope = active_scope(db)
        task, run = db.get(Task, scope["task_id"]), db.get(ReviewRun, scope["run_id"])
        if state in ("no-task", "no-run", "no-user"):
            scope[f"{state[3:]}_id"] = None
        elif state == "absent-task":
            scope["task_id"] = uuid.uuid4()
        elif state == "absent-run":
            scope["run_id"] = task.latest_run_id = uuid.uuid4()
        elif state == "not-owner":
            scope["user_id"] = uuid.uuid4()
        elif state == "not-author":
            run.created_by = active_scope(db)["user_id"]
        elif state == "other-task":
            other = active_scope(db)
            run.task_id, run.run_no = other["task_id"], 2
        elif state == "superseded":
            task.latest_run_id = uuid.uuid4()
        elif state == "local":
            task.policy = "local_only"
        elif state == "inactive-task":
            task.status = "reviewed"
        elif state == "other-session":
            task.kind, task.purpose, task.status = "assistant", "meeting", "active"
        elif state == "new-material":
            run.material_version, task.material_version = 1, 2
        elif state == "invalid-counter":
            run.receipt = {"dispatches": None}
        else:
            run.status = state
        rid, receipt = run.id, run.receipt
        db.commit()
        with pytest.raises(GatewayError) as refused:
            _admit_review_dispatch(db, **scope, model_id=None)
        assert refused.value.code == ("BLOCKED" if state == "local" else "REVIEW_NOT_ACTIVE")
    with db_sessionmaker() as independent:
        assert independent.get(ReviewRun, rid).receipt == receipt
