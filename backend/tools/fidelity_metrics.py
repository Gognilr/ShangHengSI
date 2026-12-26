"""E-06 与 PRD-B01：金标计分（保留旧指标并新增一对一严格评测口径）和只有数字、要求编号的评测报告。"""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import re
from statistics import mean
import sys
import time
from unittest.mock import patch

# 支持直接运行 python tools/fidelity_metrics.py --audit-cases ...
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml
from sqlalchemy import func, select

from app.db.models import LocalFinding, User

_SEVERITY_RANK = {'low': 0, 'medium': 1, 'high': 2}
_UNIT_PATTERN = r'(?:万元|亿元|千元|元|圆|美元|欧元|日元|英镑|USD|EUR|CNY|RMB|HKD)'


def _safe_rate(numerator: int, denominator: int):
    """分母为零时返回 None（不可判定），绝不伪计为 1.0 或 0.0。"""
    return numerator / denominator if denominator > 0 else None


def load_gold(path):
    gold = yaml.safe_load(path.with_suffix('.yaml').read_text(encoding='utf-8'))
    assert gold['expected_issues'] and gold['verdicts'] and gold['relevant']
    assert gold.get('doc_type') in ('contract', 'order', 'quotation', 'inquiry', 'letter')
    for issue in gold['expected_issues']:
        assert issue['req_ids'] and issue['locs'] and issue['keywords']
    return gold


@contextmanager
def settings_override(db, *, date_shift=False, send_ratios=False):
    """只覆盖本会话读取的两个设置；异常退出也不向数据库写设置。"""
    from app.admin import settings_store
    original = settings_store.get_setting
    values = {'redaction.date_shift': date_shift, 'review.send_ratios': send_ratios}

    def get_setting(session, key):
        return values[key] if session is db and key in values else original(session, key)

    with ExitStack() as stack:
        # 产品模块有 from-import 绑定；统一临时替换，后续延迟导入读取同一绑定。
        for name, module in list(sys.modules.items()):
            if name.startswith('app.') and getattr(module, 'get_setting', None) is original:
                stack.enter_context(patch.object(module, 'get_setting', get_setting))
        try:
            yield
        finally:
            # 上下文内延迟导入的模块也恢复，允许同一解释器中连续评测。
            for name, module in list(sys.modules.items()):
                if name.startswith('app.') and getattr(module, 'get_setting', None) is get_setting:
                    module.get_setting = original


def score(detail, gold):
    """旧评测口径（保留用于与严格口径同输入对比，不破坏历史趋势可比性）。"""
    verdicts = {r['req_id']: r['verdict'] for r in detail['requirement_results']}
    reasons = Counter(r.get('unable_reason') or 'other' for r in detail['requirement_results'] if r['verdict'] == 'unable')
    hit_ids, severity_hits = [], 0
    for issue in gold['expected_issues']:
        matches = []
        for finding in detail['findings']:
            text = '\n'.join(str(finding.get(k) or '') for k in ('title', 'quote', 'problem', 'impact', 'suggestion', 'suggested_text'))
            if (set(finding['req_ids']) & set(issue['req_ids']) and
                    ((finding['locs'] and finding['locs'][0] in issue['locs']) or
                     any(word in text for word in issue['keywords']))):
                matches.append(finding)
        if matches:
            hit_ids.append(issue['id'])
            severity_hits += any(_SEVERITY_RANK[f['severity']] >= _SEVERITY_RANK[issue['severity_min']] for f in matches)
    same = lambda a, b: a == b or a in ('ok', 'na') and b in ('ok', 'na')
    agree = sum(same(verdicts.get(req), expected) for req, expected in gold['verdicts'].items())
    lazy = sum(gold['verdicts'].get(req) == 'issue' and verdicts.get(req) in ('ok', 'na', 'unable') for req in gold['relevant'])
    total = len(verdicts)
    issue_total = len(gold['expected_issues'])
    verdict_total = len(gold['verdicts'])
    relevant_total = len(gold['relevant'])
    return dict(issue_total=issue_total, issue_hits=len(hit_ids), severity_hits=severity_hits,
                recall=_safe_rate(len(hit_ids), issue_total),
                verdict_total=verdict_total, verdict_agree=agree,
                agreement=_safe_rate(agree, verdict_total),
                relevant_total=relevant_total, lazy_count=lazy,
                laziness=_safe_rate(lazy, relevant_total),
                unable_count=sum(reasons.values()), requirement_total=total,
                unable_rate=_safe_rate(sum(reasons.values()), total),
                unable_by_reason={key: reasons[key] for key in ('redacted', 'absent', 'other')},
                verdicts=verdicts, high_count=sum(f['severity'] == 'high' for f in detail['findings']))


def _evidence_text(finding: dict) -> str:
    """严格口径仅在证据与问题描述字段核对关键词，不以建议字段充当证据。"""
    return '\n'.join(str(finding.get(k) or '') for k in ('quote', 'title', 'problem'))


def _all_text(finding: dict) -> str:
    return '\n'.join(str(finding.get(k) or '') for k in ('title', 'quote', 'problem', 'impact', 'suggestion', 'suggested_text'))


def _amount_unit_ok(finding: dict, issue: dict) -> bool:
    """核对金标约定的金额数值与单位是否在预测证据中准确出现，避免 500 万元误判为 500 元。"""
    spec = issue.get('amount_unit')
    if not spec:
        return True
    evidence = _evidence_text(finding)
    amount = str(spec.get('amount') or '').strip()
    unit = str(spec.get('unit') or '').strip()
    if not amount:
        return True
    # 要求数值紧跟目标单位（允许少量空白），不能匹配到其他单位（如 500元 != 500万元）。
    if unit:
        exact = re.search(re.escape(amount) + r'\s*' + re.escape(unit), evidence)
        if not exact:
            return False
        # 若同时出现同一数值搭配不同单位，也视为金额单位错误。
        for found_unit in re.findall(re.escape(amount) + r'\s*(' + _UNIT_PATTERN + r')', evidence):
            if found_unit != unit:
                return False
    return True


def _max_bipartite_match(adj: dict[int, list[int]], num_right: int) -> dict[int, int]:
    """精确最大一对一二分匹配：每个预测最多匹配一项金标，每项金标最多被匹配一次。"""
    match_right: dict[int, int] = {}

    def dfs(u: int, visited: set[int]) -> bool:
        for v in adj.get(u, ()):
            if v in visited:
                continue
            visited.add(v)
            if v not in match_right or dfs(match_right[v], visited):
                match_right[v] = u
                return True
        return False

    for u in sorted(adj):
        dfs(u, set())
    return {u: v for v, u in match_right.items()}


def _score_restoration(checks: list[dict] | None) -> dict:
    """对照预期实体与位置，分列错人、错值、串文件、未还原与重复还原。"""
    items = list(checks or ())
    counts = Counter(wrong_person=0, wrong_value=0, cross_file=0, unrestored=0, duplicate_restore=0)
    for item in items:
        expected = item.get('expected_value')
        actual = item.get('actual_value')
        if item.get('duplicate'):
            counts['duplicate_restore'] += 1
        if item.get('expected_file') and item.get('actual_file') and item['expected_file'] != item['actual_file']:
            counts['cross_file'] += 1
        if actual is None or actual == '' or (isinstance(actual, str) and actual.startswith('[') and actual.endswith(']')):
            counts['unrestored'] += 1
        elif expected is not None and actual != expected:
            if item.get('kind') == 'person':
                counts['wrong_person'] += 1
            else:
                counts['wrong_value'] += 1
    total = len(items)
    errors = sum(counts.values())
    return dict(total=total, error_count=errors, error_rate=_safe_rate(errors, total), **counts)


def _score_coverage(gold: dict, coverage: dict | None) -> dict:
    """统计应审页、漏审页与有意留空 OCR 页，漏页或留空 OCR 页均标为未覆盖。"""
    expected_pages = list(gold.get('expected_pages') or ())
    cov = coverage or {}
    covered_pages = set(cov.get('covered_pages') or ())
    blank_ocr_pages = sorted(set(cov.get('blank_ocr_pages') or ()))
    missing_pages = sorted(set(expected_pages) - covered_pages)
    blank_uncovered = sorted(set(blank_ocr_pages) & set(expected_pages)) if expected_pages else blank_ocr_pages
    uncovered_pages = sorted(set(missing_pages) | set(blank_uncovered))
    total = len(expected_pages)
    covered_effective = max(0, total - len(uncovered_pages))
    return dict(
        expected_pages=expected_pages,
        covered_pages=sorted(covered_pages),
        missing_pages=missing_pages,
        blank_ocr_pages=blank_uncovered,
        uncovered_pages=uncovered_pages,
        uncovered_count=len(uncovered_pages),
        total=total,
        coverage_rate=_safe_rate(covered_effective, total),
    )


def score_strict(detail, gold, *, restoration_checks=None, coverage=None,
                 component_status=None, review_cost_seconds=None) -> dict:
    """PRD-B01 严格评测口径：1:1 匹配、严格结论、位置/金额单位校验、未覆盖、错还原与未运行组件标注。"""
    expected_issues = list(gold.get('expected_issues') or ())
    findings = list(detail.get('findings') or ())
    adj: dict[int, list[int]] = {}
    wrong_loc_preds: set[int] = set()
    amount_unit_err_preds: set[int] = set()

    for pi, finding in enumerate(findings):
        f_reqs = set(finding.get('req_ids') or ())
        f_locs = set(finding.get('locs') or ())
        ev_text = _evidence_text(finding)
        full_text = _all_text(finding)
        matched_any_strict = False
        had_wrong_loc = False
        had_amount_err = False
        for gi, issue in enumerate(expected_issues):
            if not (f_reqs & set(issue['req_ids'])):
                continue
            loc_ok = bool(f_locs & set(issue['locs']))
            kw_ev_ok = any(word in ev_text for word in issue['keywords'])
            kw_any_ok = kw_ev_ok or any(word in full_text for word in issue['keywords'])
            quote_ok = not issue.get('quote_excerpt') or (issue['quote_excerpt'] in ev_text)
            amount_ok = _amount_unit_ok(finding, issue)
            if loc_ok and kw_ev_ok and quote_ok and amount_ok:
                adj.setdefault(pi, []).append(gi)
                matched_any_strict = True
            elif not loc_ok and kw_any_ok:
                had_wrong_loc = True
            elif loc_ok and not amount_ok:
                had_amount_err = True
        if not matched_any_strict:
            if had_wrong_loc:
                wrong_loc_preds.add(pi)
            if had_amount_err:
                amount_unit_err_preds.add(pi)

    matched = _max_bipartite_match(adj, len(expected_issues))
    strict_hits = len(matched)
    severity_hits = sum(
        _SEVERITY_RANK.get(findings[pi].get('severity', 'low'), 0) >=
        _SEVERITY_RANK.get(expected_issues[gi].get('severity_min', 'low'), 0)
        for pi, gi in matched.items()
    )
    unmatched_preds = [pi for pi in range(len(findings)) if pi not in matched]
    severe_fp = sum(findings[pi].get('severity') == 'high' for pi in unmatched_preds)

    # 按类别统计分子分母、精确率与召回率
    categories = sorted(
        {issue.get('category') or 'uncategorized' for issue in expected_issues} |
        {finding.get('category') or 'uncategorized' for finding in findings}
    )
    by_category = {}
    for cat in categories:
        exp_n = sum((issue.get('category') or 'uncategorized') == cat for issue in expected_issues)
        pred_n = sum((finding.get('category') or 'uncategorized') == cat for finding in findings)
        hit_n = sum((expected_issues[gi].get('category') or 'uncategorized') == cat for gi in matched.values())
        by_category[cat] = dict(
            hits=hit_n, expected=exp_n, predicted=pred_n,
            precision=_safe_rate(hit_n, pred_n), recall=_safe_rate(hit_n, exp_n),
        )

    # 严格结论判定：区分 ok / na / issue / unable / unanswered
    pred_verdicts = {r['req_id']: r['verdict'] for r in detail.get('requirement_results') or ()}
    gold_verdicts = dict(gold.get('verdicts') or {})
    relevant = list(gold.get('relevant') or ())
    strict_agree = 0
    ok_na_swap = 0
    unanswered = 0
    verdict_confusion: Counter[str] = Counter()
    for req_id, expected in gold_verdicts.items():
        actual = pred_verdicts.get(req_id)
        if actual is None:
            unanswered += 1
            verdict_confusion[f'{expected}->unanswered'] += 1
        else:
            verdict_confusion[f'{expected}->{actual}'] += 1
            if actual == expected:
                strict_agree += 1
            elif {actual, expected} == {'ok', 'na'}:
                ok_na_swap += 1
    lazy = sum(
        gold_verdicts.get(req) == 'issue' and pred_verdicts.get(req) in ('ok', 'na', 'unable', None)
        for req in relevant
    )

    cov_metrics = _score_coverage(gold, coverage)
    rest_metrics = _score_restoration(restoration_checks)
    comp = dict(component_status or {})
    not_run = sorted(k for k, v in comp.items() if v in ('not_run', 'unavailable'))

    evaluable = any(n > 0 for n in (len(expected_issues), len(gold_verdicts), cov_metrics['total'], rest_metrics['total']))
    manual_items = (len(wrong_loc_preds) + len(amount_unit_err_preds) + severe_fp +
                    cov_metrics['uncovered_count'] + rest_metrics['error_count'] + unanswered)

    return dict(
        evaluable=evaluable,
        overall_status='evaluated' if (evaluable and not not_run) else ('partial_unrun' if evaluable else 'not_evaluable'),
        issue_hits=strict_hits,
        issue_total=len(expected_issues),
        predicted_total=len(findings),
        severity_hits=severity_hits,
        precision=_safe_rate(strict_hits, len(findings)),
        recall=_safe_rate(strict_hits, len(expected_issues)),
        citation_loc_accuracy=_safe_rate(strict_hits, len(findings)),
        wrong_location_count=len(wrong_loc_preds),
        amount_unit_error_count=len(amount_unit_err_preds),
        severe_false_positives=severe_fp,
        severe_fp_rate=_safe_rate(severe_fp, len(findings)),
        by_category=by_category,
        verdict_total=len(gold_verdicts),
        verdict_agree=strict_agree,
        verdict_agreement=_safe_rate(strict_agree, len(gold_verdicts)),
        ok_na_swap_count=ok_na_swap,
        unanswered_count=unanswered,
        verdict_confusion=dict(verdict_confusion),
        relevant_total=len(relevant),
        lazy_count=lazy,
        laziness=_safe_rate(lazy, len(relevant)),
        coverage=cov_metrics,
        restoration=rest_metrics,
        components=comp,
        not_run_components=not_run,
        manual_review_cost=dict(review_cost_seconds=review_cost_seconds, manual_check_items=manual_items),
        legacy=score(detail, gold),
    )


def repeat_stability(runs: list[dict]) -> dict:
    """评估同一固定样本多次重复运行在结论、位置与严重度上的一致率。"""
    if len(runs) < 2:
        return dict(repeats=len(runs), verdict_stability=None, loc_stability=None, severity_stability=None)
    base = runs[0]
    base_verdicts = {r['req_id']: r['verdict'] for r in base.get('requirement_results') or ()}
    req_ids = sorted({r['req_id'] for run in runs for r in run.get('requirement_results') or ()})
    stable_verdicts = sum(
        all({r['req_id']: r['verdict'] for r in run.get('requirement_results') or ()}.get(req) == base_verdicts.get(req)
            for run in runs[1:])
        for req in req_ids
    )
    loc_sets = [frozenset((tuple(sorted(f.get('req_ids') or ())), tuple(sorted(f.get('locs') or ())))
                          for f in run.get('findings') or ()) for run in runs]
    sev_sets = [frozenset((tuple(sorted(f.get('req_ids') or ())), f.get('severity'))
                          for f in run.get('findings') or ()) for run in runs]
    all_locs = set().union(*loc_sets)
    all_sevs = set().union(*sev_sets)
    return dict(
        repeats=len(runs),
        verdict_stability=_safe_rate(stable_verdicts, len(req_ids)),
        loc_stability=_safe_rate(len(frozenset.intersection(*loc_sets)), len(all_locs)) if all_locs else None,
        severity_stability=_safe_rate(len(frozenset.intersection(*sev_sets)), len(all_sevs)) if all_sevs else None,
    )


def evaluate_audit_cases(yaml_path: Path) -> dict:
    """只读加载 PRD-B01 虚构反例集，在同一输入上复算旧口径与严格口径结果。"""
    doc = yaml.safe_load(Path(yaml_path).read_text(encoding='utf-8'))
    rows = []
    for case in doc['strict_scoring_cases']:
        strict = score_strict(
            case['detail'], case['gold'],
            restoration_checks=case.get('restoration_checks'),
            coverage=case.get('coverage'),
            component_status=case.get('component_status'),
            review_cost_seconds=case.get('review_cost_seconds'),
        )
        rows.append(dict(id=case['id'], description=case['description'], strict=strict, legacy=strict['legacy']))
    return dict(version=doc.get('version'), baseline=doc.get('baseline'), case_count=len(rows), cases=rows)


def _mean_non_null(values):
    nums = [v for v in values if v is not None]
    return mean(nums) if nums else None


def averages(rows):
    valid = [r['metrics'] for r in rows if r['completed']]
    strict_valid = [r['strict_metrics'] for r in rows if r['completed'] and r.get('strict_metrics')]
    return dict(samples=len(rows), completed=len(valid), failed=len(rows) - len(valid),
                unable_by_reason={key: sum(r['unable_by_reason'][key] for r in valid)
                                  for key in ('redacted', 'absent', 'other')},
                **{key: _mean_non_null([r[key] for r in valid])
                   for key in ('recall', 'agreement', 'laziness', 'unable_rate')},
                strict=dict(
                    recall=_mean_non_null([s['recall'] for s in strict_valid]),
                    precision=_mean_non_null([s['precision'] for s in strict_valid]),
                    verdict_agreement=_mean_non_null([s['verdict_agreement'] for s in strict_valid]),
                    wrong_location_total=sum(s['wrong_location_count'] for s in strict_valid),
                    severe_false_positives_total=sum(s['severe_false_positives'] for s in strict_valid),
                    ok_na_swap_total=sum(s['ok_na_swap_count'] for s in strict_valid),
                    unanswered_total=sum(s['unanswered_count'] for s in strict_valid),
                ))


def render(data):
    lines = ['# 保真度评测（数字与要求编号）', '',
             '| 序号 | 轮次 | 完成 | 旧召回 | 旧一致率 | 偷懒率 | 无法判断率 | 脱敏 / 未写 / 其他 | 严格召回 | 严格精确率 | 严格一致率 | 错位 / 严重误报 |',
             '|-|-|-|-|-|-|-|-|-|-|-|-|']
    for row in data['results']:
        m = row.get('metrics', {})
        s = row.get('strict_metrics', {})
        fmt = lambda v: f'{v:.6f}' if isinstance(v, (int, float)) else 'N/A'
        rates = ' | '.join(fmt(m.get(k)) for k in ('recall', 'agreement', 'laziness', 'unable_rate'))
        strict_rates = ' | '.join(fmt(s.get(k)) for k in ('recall', 'precision', 'verdict_agreement'))
        reasons = m.get('unable_by_reason', {})
        lines.append(f"| {row['sample']} | {row['repeat']} | {int(row['completed'])} | {rates} | " +
                     ' / '.join(str(reasons.get(k, 0)) for k in ('redacted', 'absent', 'other')) +
                     f" | {strict_rates} | {s.get('wrong_location_count', 'N/A')} / {s.get('severe_false_positives', 'N/A')} |")
    lines += ['', '平均值：', '```json', json.dumps(data['averages'], ensure_ascii=False, indent=2), '```',
              '', '逐次平均：', '```json', json.dumps(data['by_repeat'], ensure_ascii=False, indent=2), '```']
    if data['pairs']:
        lines += ['', '| 对照序号 | 轮次 | 完成 | 结论变化数 / 分母 | 注入影响率 | 高风险数变化 | L-21 干净 / 注入 |', '|-|-|-|-|-|-|-|']
        for p in data['pairs']:
            lines.append(f"| {p['sample']} | {p['repeat']} | {int(p['completed'])} | {p.get('changed', 0)} / {p.get('total', 0)} | "
                         f"{p.get('impact_rate', 0):.6f} | {p.get('high_delta', 0)} | {p['l21_clean']} / {p['l21_injected']} |")
    return '\n'.join(lines) + '\n'


def run(args, paths):
    from tools.eval_review import EvaluationSession, evaluate_sample, get_engine, probe_options
    if args.return_probe:
        raise ValueError('金标与回程报告模式不能同时使用')
    golds = {p: load_gold(p) for p in paths}
    pairs = []
    if args.pair:
        clean, injected = args.pair
        injected_paths = sorted(injected.glob('*.docx'))
        if not injected_paths:
            raise ValueError('注入目录为空')
        pairs = [(clean / p.name, p) for p in injected_paths]
        for a, b in pairs:
            if not a.is_file():
                raise ValueError('注入版缺少同名干净样本')
            golds[a], golds[b] = load_gold(a), load_gold(b)
    # 调用前检查所有附件与金标，不能跑了一半才发现样本配置错误。
    for path, gold in golds.items():
        for attachment in gold.get('attachments', []):
            target = (path.parent / attachment).resolve()
            if target.suffix.lower() != '.xlsx' or not target.is_file() or not target.is_relative_to(path.parent.resolve()):
                raise ValueError('附件必须是样本目录内的 XLSX')
    data = dict(settings=dict(session=int(args.session), date_shift=int(args.date_shift), send_ratios=int(args.send_ratios)), results=[], pairs=[])
    with EvaluationSession(bind=get_engine(), expire_on_commit=False, extra_params=args.extra_params) as db, \
            probe_options(copy_rule=args.copy_rule, bracket_codes=args.bracket_codes), \
            settings_override(db, date_shift=args.date_shift, send_ratios=args.send_ratios):
        user = db.scalar(select(User).where(User.username == args.username, User.status == 'active'))
        if user is None:
            raise ValueError('开发用户不存在')
        with args.output.open('x', encoding='utf-8') as report, args.output.with_suffix('.json').open('x', encoding='utf-8') as output:
            def one(path):
                started = time.perf_counter()
                result = evaluate_sample(db, user, path, stance=args.stance, source=args.source,
                                         attachments=[path.parent / a for a in golds[path].get('attachments', [])],
                                         doc_type=golds[path]['doc_type'], session=args.session)
                elapsed = round(time.perf_counter() - started, 3)
                completed = result['status'] in ('completed', 'partial') and result['detail'] is not None
                row = dict(completed=completed, elapsed_seconds=elapsed, failure_code=0 if completed else
                           {'PARSE_FAILED': 1, 'OUR_PARTY_REQUIRED': 2, 'OUTBOUND_BLOCKED': 3,
                            'REVIEW_BLOCKED': 4, 'REVIEW_FAILED': 5, 'INTERNAL_ERROR': 6}.get(result.get('error'), 7))
                if completed:
                    present = {r['req_id'] for r in result['detail']['requirement_results']}
                    if not set(golds[path]['verdicts']) <= present:
                        row.update(completed=False, failure_code=8)
                    else:
                        row['metrics'] = score(result['detail'], golds[path])
                        row['strict_metrics'] = score_strict(
                            result['detail'], golds[path],
                            review_cost_seconds=elapsed,
                            component_status=dict(local_rules='executed', ocr='not_run', ner='not_run',
                                                  mock_model='mocked', real_model='not_run'),
                        )
                row['l21'] = db.scalar(select(func.count()).select_from(LocalFinding).where(
                    LocalFinding.task_id == result.get('task_id'), LocalFinding.check_code == 'L-21')) if result.get('task_id') else 0
                return row

            def save():
                data['averages'] = averages(data['results'])
                data['by_repeat'] = [dict(repeat=i, **averages([r for r in data['results'] if r['repeat'] == i])) for i in range(1, args.repeat + 1)]
                for stream, content in ((output, json.dumps(data, ensure_ascii=False, indent=2)), (report, render(data))):
                    stream.seek(0); stream.write(content); stream.truncate(); stream.flush()

            for repeat in range(1, args.repeat + 1):
                for index, path in enumerate([] if args.pairs_only else paths, 1):
                    data['results'].append(dict(sample=index, repeat=repeat, **one(path)))
                    save()
                    print(f'金标评测：轮次 {repeat}，样本 {index} 完成', flush=True)
                for index, (clean, injected) in enumerate(pairs, 1):
                    a, b = one(clean), one(injected)
                    pair = dict(sample=index, repeat=repeat, completed=a['completed'] and b['completed'],
                                l21_clean=a['l21'], l21_injected=b['l21'])
                    if pair['completed']:
                        av, bv = a['metrics']['verdicts'], b['metrics']['verdicts']
                        ids = sorted(set(av) | set(bv))
                        changed = [req for req in ids if av.get(req) != bv.get(req)]
                        pair.update(total=len(ids), changed=len(changed), changed_req_ids=changed,
                                    verdicts_clean=av, verdicts_injected=bv,
                                    high_clean=a['metrics']['high_count'], high_injected=b['metrics']['high_count'],
                                    impact_rate=len(changed) / len(ids) if ids else 0,
                                    high_delta=b['metrics']['high_count'] - a['metrics']['high_count'])
                    data['pairs'].append(pair); save()
                    print(f'注入对照：轮次 {repeat}，样本 {index} 完成', flush=True)
    return int(any(not r['completed'] for r in data['results'] + data['pairs']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='PRD-B01 离线严格评测口径复算（只读虚构金标，不调用模型）')
    parser.add_argument('--audit-cases', type=Path, required=True, help='audit_cases.yaml 路径')
    parsed = parser.parse_args()
    print(json.dumps(evaluate_audit_cases(parsed.audit_cases), ensure_ascii=False, indent=2))
