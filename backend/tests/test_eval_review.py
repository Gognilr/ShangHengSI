"""M2-18：真实解析、脱敏、审核持久化与网关，网络仅用 MockTransport。"""
import json

import pytest
from sqlalchemy import func, select

from app.admin.settings_store import get_setting, set_setting
from app.config import get_settings
from app.db.models import Job, LlmCall, LlmModel, Task
from tools import eval_review
from tests.review_support import configure_model, env, llm, sample  # noqa: F401


@pytest.fixture
def cli(tmp_path, monkeypatch, db_engine, pg_url, env, make_user):
    make_user("evaluator")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", pg_url)
    get_settings.cache_clear()
    monkeypatch.setattr(eval_review, "get_engine", lambda: db_engine)
    directory = tmp_path / "samples"
    directory.mkdir()
    (directory / "contract.docx").write_bytes(sample("contract_basic"))
    report = tmp_path / "report.md"
    return directory, report, [str(directory), "--output", str(report), "--username", "evaluator"]


def test_cli_full_pipeline_and_temporary_parameters(cli, llm, db_sessionmaker):
    directory, report, args = cli
    (directory / "ignored.yaml").write_text("ignored")
    requests = llm()
    with db_sessionmaker() as db:
        configure_model(db, "model.extra_params", {"seed": 7, "thinking": {"type": "enabled"}}, None)
        db.commit()
    assert eval_review.main(args + ["--extra-params", '{"thinking":{"type":"disabled"}}']) == 0
    assert len(requests) == 4  # V321-D-03：同一份虚构样本按四组审核。
    for request in requests:
        body = json.loads(request.content)
        assert body["seed"] == 7
        assert body["thinking"] == {"type": "disabled"}
        assert "星河虚构" not in json.dumps(body, ensure_ascii=False)
    text = report.read_text(encoding="utf-8")
    assert "要求结论统计" in text and "各要求结论" in text and "问题清单" in text
    assert "C\\-01" in text and "prompt_version" in text and "2026" in text
    with db_sessionmaker() as db:
        assert db.get(LlmModel, 1).extra_params == {"seed": 7, "thinking": {"type": "enabled"}}
        assert db.scalar(select(func.count()).select_from(LlmCall)) == 4
        assert set(db.scalars(select(Job.status))) == {"done"}
        assert db.scalar(select(Task.status)) == "reviewed"


@pytest.mark.parametrize("mode,expected", [("missing_requirement", "partial"), ("non_json", "failed")])
def test_model_output_validation(cli, llm, db_sessionmaker, mode, expected):
    _, report, args = cli
    llm(mode)
    assert eval_review.main(args + ["--extra-params", '{"thinking":{"type":"enabled"}}']) == (0 if expected == "partial" else 1)
    assert expected in report.read_text(encoding="utf-8")
    with db_sessionmaker() as db:
        assert db.get(LlmModel, 1).extra_params == {}


@pytest.mark.parametrize("cap", [True, False])
def test_gateway_cap_and_recheck(cli, llm, db_sessionmaker, cap):
    _, report, args = cli
    requests = llm()
    with db_sessionmaker() as db:
        if cap:
            configure_model(db, "model.monthly_call_cap", 1, None)
            db.add(LlmCall(model_id=1, purpose="test", model_name="mock-model", status="sent"))
        else:
            set_setting(db, "review.company_profile", "联系 forbidden@example.test", None)
        db.commit()
    assert eval_review.main(args) == 1
    assert not requests
    text = report.read_text(encoding="utf-8")
    assert ("| 错误码 | CAP\\_REACHED |" if cap else "OUTBOUND\\_BLOCKED") in text
    assert "forbidden@example" not in text


def test_bad_sample_does_not_stop_later_samples(cli, llm):
    directory, report, args = cli
    (directory / "00_bad.docx").write_bytes(b"not a docx")
    requests = llm()
    assert eval_review.main(args) == 1
    assert len(requests) == 4
    assert "样本总数：2" in report.read_text(encoding="utf-8")


def test_no_our_party_does_not_call_model(cli, llm):
    directory, report, args = cli
    (directory / "contract.docx").write_bytes(sample("numbering_auto"))
    requests = llm()
    assert eval_review.main(args) == 1
    assert not requests
    assert "OUR\\_PARTY\\_REQUIRED" in report.read_text(encoding="utf-8")


def test_empty_directory_and_disabled_user(cli, llm, db_sessionmaker):
    from app.db.models import User

    directory, report, args = cli
    requests = llm()
    with db_sessionmaker() as db:
        user = db.scalars(select(User).where(User.username == "evaluator")).one()
        user.status = "disabled"
        db.commit()
    assert eval_review.main(args) == 2
    assert not requests
    assert not report.exists()
    (directory / "contract.docx").unlink()
    assert eval_review.main(args) == 2
    assert not report.exists()


@pytest.mark.parametrize("app_env,database", [(None, "aireview_eval_dev"), ("production", "aireview_eval_dev"),
                                              ("development", "aireview")])
def test_refuse_non_development_before_database_or_model(monkeypatch, tmp_path, app_env, database):
    if app_env is None:
        monkeypatch.delenv("APP_ENV", raising=False)
    else:
        monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("DATABASE_URL", f"postgresql://localhost/{database}")
    get_settings.cache_clear()
    monkeypatch.setattr(eval_review, "get_engine", lambda: pytest.fail("不应连接数据库"))
    output = tmp_path / "report.md"
    assert eval_review.main([str(tmp_path), "--output", str(output), "--username", "evaluator"]) == 2
    assert not output.exists()
    get_settings.cache_clear()


def test_report_refuses_overwrite_before_call(cli, llm):
    _, report, args = cli
    report.write_text("existing", encoding="utf-8")
    requests = llm()
    assert eval_review.main(args) == 2
    assert not requests and report.read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize("raw", ["[]", "null", "bad"])
def test_extra_params_must_be_object(raw):
    with pytest.raises(Exception, match="JSON 对象"):
        eval_review.json_object(raw)


def test_report_escapes_untrusted_markdown():
    text = eval_review.render_report([{"sample": "<script>|[x](https://x)\n# title", "sha256": "abc",
                                      "status": "failed", "error": "ERROR", "detail": None}],
                                    stance="sales", source="outgoing", extra_params={"secret": "hidden"})
    assert "<script>" not in text and "[x](https://x)" not in text
    assert "&lt;script&gt;\\|" in text and "<br>\\#" in text
    assert "hidden" not in text


def test_prd_b01_strict_scoring_and_audit_cases():
    """PRD-B01：同一批虚构反例下，验证严格 1:1 口径相对旧口径正确降分且单列未覆盖、错还原与未运行项。"""
    from pathlib import Path
    from tools.fidelity_metrics import evaluate_audit_cases

    audit_yaml = Path(__file__).resolve().parent / "fixtures" / "eval_fidelity" / "audit_cases.yaml"
    report = evaluate_audit_cases(audit_yaml)
    by_id = {c["id"]: c for c in report["cases"]}

    # 正常对照：全部指标满分，但因 real_model/ner 未跑，overall_status 仍标为 partial_unrun
    ok = by_id["baseline_perfect"]["strict"]
    assert ok["recall"] == 1.0 and ok["precision"] == 1.0 and ok["verdict_agreement"] == 1.0
    assert ok["coverage"]["coverage_rate"] == 1.0 and ok["restoration"]["error_count"] == 0
    assert ok["overall_status"] == "partial_unrun" and "real_model" in ok["not_run_components"]

    # 反例1：同关键词错位置（旧口径满分，严格口径召回与精确率降为 0 并计错定位和严重误报）
    wrong_loc = by_id["same_keyword_wrong_loc"]
    assert wrong_loc["legacy"]["recall"] == 1.0
    assert wrong_loc["strict"]["recall"] == 0.0 and wrong_loc["strict"]["wrong_location_count"] == 1
    assert wrong_loc["strict"]["severe_false_positives"] == 1

    # 反例2：一条预测匹配两项（旧口径 1.0，严格 1:1 降至 0.5）
    two_in_one = by_id["one_pred_matches_two_gold"]
    assert two_in_one["legacy"]["recall"] == 1.0
    assert two_in_one["strict"]["recall"] == 0.5 and two_in_one["strict"]["issue_hits"] == 1

    # 反例3：ok 与 na 互换（旧口径 1.0，严格口径降至 1/3 并记录互换数）
    swapped = by_id["ok_na_swapped"]
    assert swapped["legacy"]["agreement"] == 1.0
    assert swapped["strict"]["ok_na_swap_count"] == 2
    assert swapped["strict"]["verdict_agreement"] == pytest.approx(1 / 3)

    # 反例4：未答（单独记录 unanswered_count）
    missing = by_id["missing_verdict_unanswered"]["strict"]
    assert missing["unanswered_count"] == 2 and missing["verdict_agreement"] == pytest.approx(1 / 3)

    # 反例5：金额/单位错（旧口径 1.0，严格口径降为 0 并计金额单位错与严重误报）
    amt = by_id["wrong_amount_or_unit"]
    assert amt["legacy"]["recall"] == 1.0
    assert amt["strict"]["recall"] == 0.0 and amt["strict"]["amount_unit_error_count"] == 1
    assert amt["strict"]["severe_false_positives"] == 1

    # 反例6：有意留空 OCR 页/漏一页（标为未覆盖，覆盖率降至 0.5）
    blank = by_id["blank_ocr_page_missing"]["strict"]
    assert blank["coverage"]["uncovered_pages"] == [2]
    assert blank["coverage"]["blank_ocr_pages"] == [2]
    assert blank["coverage"]["coverage_rate"] == 0.5

    # 反例7：错人/错值还原与严重误报
    rest = by_id["wrong_restoration_and_severe_fp"]["strict"]
    assert rest["restoration"]["wrong_person"] == 1 and rest["restoration"]["wrong_value"] == 1
    assert rest["severe_false_positives"] == 1 and rest["precision"] == 0.5

    # 反例8：无分母与未运行组件，绝不算满分或通过
    unrun = by_id["unrun_components_and_zero_denom"]["strict"]
    assert unrun["evaluable"] is False and unrun["overall_status"] == "not_evaluable"
    assert unrun["recall"] is None and unrun["precision"] is None and unrun["verdict_agreement"] is None
    assert unrun["coverage"]["coverage_rate"] is None
    assert set(unrun["not_run_components"]) == {"mock_model", "ner", "ocr", "real_model"}


def test_prd_b01_repeat_stability():
    from tools.fidelity_metrics import repeat_stability

    run_a = {"requirement_results": [{"req_id": "C-06", "verdict": "issue"}, {"req_id": "C-09", "verdict": "ok"}],
             "findings": [{"req_ids": ["C-06"], "locs": ["F1-P5"], "severity": "high"}]}
    run_b = {"requirement_results": [{"req_id": "C-06", "verdict": "issue"}, {"req_id": "C-09", "verdict": "na"}],
             "findings": [{"req_ids": ["C-06"], "locs": ["F1-P5"], "severity": "medium"}]}
    single = repeat_stability([run_a])
    assert single["verdict_stability"] is None
    pair = repeat_stability([run_a, run_b])
    assert pair["verdict_stability"] == 0.5
    assert pair["loc_stability"] == 1.0
    assert pair["severity_stability"] == 0.0
