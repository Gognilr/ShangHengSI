"""V39-I-03：合成时间线；不访问 OA，不使用真实发票。"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.db.models import InvoiceRiskEvent, InvoiceSyncState
from app.invoice_folder.matcher import LocalFact, OrderFact, evaluate
from app.invoice_folder.service import coverage, refresh_oa_order
from tests.test_invoice_folder import _attach, _order, templates  # noqa: F401
from tests.test_tasks_api import files_dir  # noqa: F401

SH = ZoneInfo("Asia/Shanghai")


def test_date_precision_and_late_receipt_do_not_manufacture_prior_payment():
    midnight = datetime(2026, 1, 10, tzinfo=SH)
    observed = midnight + timedelta(hours=12)
    local = LocalFact("local", observed, received_at=observed)

    def late(order, source=local, covered=True):
        return evaluate(trigger="oa", locals=[source], orders=[order], coverage_ok=covered)

    day = OrderFact("order", "甲", True, midnight, midnight, True, True)
    assert (late(day).status, late(day).reason, late(day).notices) == ("pending", "OA_CHRONOLOGY_UNKNOWN", ())
    # 只在支付日期早于观察业务日，或记录的是已证实的精确时刻时，才升级为历史已支付。
    exact = OrderFact("order", "甲", True, midnight, midnight)
    assert [(n.kind, n.late) for n in late(exact).notices] == [("oa_paid", True)]
    tomorrow = observed + timedelta(days=1)
    assert late(day, LocalFact("next_day", tomorrow)).notices[0].kind == "oa_paid"
    earlier = OrderFact("order", "甲", True, midnight - timedelta(days=1), midnight, True, True)
    assert late(earlier).notices[0].kind == "oa_closed"
    baseline = LocalFact("base", observed, baseline=True)
    assert late(earlier, baseline).notices == ()
    assert late(earlier, baseline, covered=False).status == "pending"


def test_payment_escalation_after_verification_preserves_historical_event(templates, db_sessionmaker):
    when = datetime(2026, 1, 10, tzinfo=SH)
    with db_sessionmaker.begin() as db:
        a = _order(db, templates[0], "001", when, paid=False)
        b = _order(db, templates[1], "-002", when, paid=False)
        _attach(db, a, "003")
        _attach(db, b, "-004")
        original = db.scalars(select(InvoiceRiskEvent)).one()
        assert (original.risk_type, original.severity) == ("cross_order", "medium")
        original.status = "verified"
        b.payment_status, b.paid_at = "paid", when
        refresh_oa_order(db, b)
        refresh_oa_order(db, b)
        events = db.scalars(select(InvoiceRiskEvent)).all()
        assert sorted((e.severity, e.status) for e in events) == [("high", "open"), ("medium", "verified")]


def test_pause_and_runtime_gate_never_promote_saved_intervals(templates, db_sessionmaker, monkeypatch):
    with db_sessionmaker.begin() as db:
        assert coverage(db)["complete"]
        db.get(InvoiceSyncState, templates[0]).paused = True
        assert not coverage(db)["complete"]
        db.get(InvoiceSyncState, templates[0]).paused = False
        assert coverage(db)["complete"]
        monkeypatch.setattr("app.invoice_oa.state.live_allowed", lambda db: False)
        assert coverage(db) == {"complete": False, "covered_from": None, "covered_to": None}
