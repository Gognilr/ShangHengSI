"""V39-F3 离线金额格盲测。只用于评测，不接 API、不写数据库、不拉模型。"""
import argparse
import hashlib
import json
import math
import os
import platform
import re
import sys
import time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONEY = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
LOC = re.compile(r"T[1-9][0-9]*-R[1-9][0-9]*-C[1-9][0-9]*")
# 绝不把“万元”、币种缺失或识别残片推断成人民币元。
CURRENCY = re.compile(r"货币单位[：:]\s*(人民币万元|人民币元|美元|欧元)(?![\u4e00-\u9fff])")


def require(ok):
    if not ok:
        raise ValueError("输入不完整或格式不符")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def unique(rows, field):
    require(isinstance(rows, list))
    indexed = {r[field]: r for r in rows}
    require(len(indexed) == len(rows))
    return indexed


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


def amount(s):
    if not isinstance(s, str) or not MONEY.fullmatch(s):
        return None
    return Decimal(s.replace(",", ""))


def box(b, size):
    return (isinstance(b, list) and len(b) == 4 and all(number(x) for x in b)
            and 0 <= b[0] < b[2] <= size[0] and 0 <= b[1] < b[3] <= size[1])


def lands(b, target, size):
    if not box(b, size):
        return False
    a, y, c, z = target
    x0, y0, x1, y1 = b
    overlap = max(0, min(c, x1) - max(a, x0)) * max(0, min(z, y1) - max(y, y0))
    return (a <= (x0+x1)/2 <= c and y <= (y0+y1)/2 <= z
            and overlap >= .80 * (x1-x0) * (y1-y0))


def inputs(manifest):
    require(manifest["version"] == 1 and manifest["kind"] in {"synthetic", "field"})
    pages = unique(manifest["pages"], "id")
    require(bool(pages))
    groups, samples = {}, set()
    for p in pages.values():
        require(isinstance(p["group"], str) and p["group"] and p["split"] in {"dev", "holdout"})
        require(groups.setdefault(p["group"], p["split"]) == p["split"])
        require(re.fullmatch("[a-f0-9]{64}", p["sha256"]) and p["sha256"] not in samples)
        samples.add(p["sha256"])
        require(len(p["size"]) == 2 and all(type(x) is int and x > 0 for x in p["size"]))
    require("holdout" in groups.values())
    return pages


def preflight(manifest, gold, arm):
    pages = inputs(manifest)
    require(arm["manifest"] == gold["manifest"] == digest(manifest))
    require(manifest["frozen_labels_sha256"] == digest(gold["pages"]))
    require(arm["mode"] in {"offline_run", "fixture_replay"})
    truth, run = unique(gold["pages"], "id"), unique(arm["pages"], "id")
    require(truth.keys() == run.keys() == pages.keys())
    for key, p in pages.items():
        g, pred = truth[key], run[key]
        require(g["category"] in ("control", "complex"))
        cells = unique(g["cells"], "loc")
        require(bool(cells) == (g["category"] == "complex"))
        for loc, cell in cells.items():
            require(LOC.fullmatch(loc) and amount(cell["value"]) is not None and bool(cell["unit"]) and bool(cell["heading"]))
            require(box(cell["bbox"], p["size"]) and box(cell["unit_bbox"], p["size"]))
        require(pred["sha256"] == p["sha256"] and type(pred["triggered"]) is bool)
        require(type(pred["fallback"]) is bool and number(pred["elapsed_ms"]) and pred["elapsed_ms"] >= 0)
        require(isinstance(pred["cells"], list))
        for c in pred["cells"]:
            require(LOC.fullmatch(c["loc"]) and type(c["trusted"]) is bool and isinstance(c["value"], str))
            require(isinstance(c["unit"], str) and isinstance(c["heading"], str))
            for b in ("bbox", "unit_bbox"):
                require(c[b] is None or box(c[b], p["size"]))
    return pages, truth, run


def score(manifest, gold, arm):
    pages, truth, run = preflight(manifest, gold, arm)
    total = {"heldout_pages": 0, "controls": 0, "complex": 0, "expected": 0, "matched": 0,
             "trusted_correct": 0, "trusted_wrong": 0, "extra_predictions": 0, "false_triggers": 0,
             "control_tables": 0, "fallback_pages": 0}
    elapsed, triggered_elapsed, groups = [], [], set()
    for k, p in pages.items():
        if p["split"] != "holdout":
            continue
        g, pred = truth[k], run[k]
        groups.add(p["group"])
        total["heldout_pages"] += 1
        elapsed.append(pred["elapsed_ms"])
        if pred["triggered"]:
            triggered_elapsed.append(pred["elapsed_ms"])
        total["fallback_pages"] += pred["fallback"] and g["category"] == "complex"
        if g["category"] == "control":
            total["controls"] += 1
            total["false_triggers"] += pred["triggered"]
            total["control_tables"] += bool(pred["cells"])
        else:
            total["complex"] += 1
        cells = unique(g["cells"], "loc")
        total["expected"] += len(cells)
        multiplicity = {}
        for c in pred["cells"]:
            multiplicity[c["loc"]] = multiplicity.get(c["loc"], 0) + 1
        for c in pred["cells"]:
            match = cells.get(c["loc"])
            ok = bool(match and multiplicity[c["loc"]] == 1 and amount(c["value"]) == amount(match["value"])
                      and c["unit"] == match["unit"] and c["heading"] == match["heading"] and lands(c["bbox"], match["bbox"], p["size"])
                      and lands(c["unit_bbox"], match["unit_bbox"], p["size"]))
            total["matched"] += ok
            total["trusted_correct"] += ok and c["trusted"]
            total["trusted_wrong"] += not ok and c["trusted"]
            total["extra_predictions"] += (match is None or multiplicity[c["loc"]] != 1)
    total["heldout_groups"] = len(groups)
    total["p95_ms"] = sorted(elapsed)[math.ceil(.95*len(elapsed))-1]
    total["triggered_p95_ms"] = (sorted(triggered_elapsed)[math.ceil(.95*len(triggered_elapsed))-1]
                                 if triggered_elapsed else None)
    return total


def cpu_conditions(profile, manifest):
    if not isinstance(profile, dict):
        return False
    threads, cpus, affinity = profile.get("threads"), profile.get("logical_cpus"), profile.get("affinity")
    return (profile.get("device") == "cpu" and profile.get("providers") == ["CPUExecutionProvider"]
            and profile.get("scope") == "decode+ocr+structure/warm/200dpi"
            and profile.get("warmup") in {p["sha256"] for p in manifest["pages"] if p["split"] == "dev"}
            and isinstance(affinity, list) and bool(affinity) and all(type(n) is int and n >= 0 for n in affinity)
            and affinity == sorted(set(affinity)) and type(cpus) is int and cpus > max(affinity)
            and type(threads) is int and 0 < threads <= len(affinity)
            and all(isinstance(profile.get(k), str) and profile[k].strip()
                    for k in ("machine", "cpu_model", "rapidocr", "opencv", "onnxruntime", "pillow", "python"))
            and isinstance(profile.get("ocr_sha256"), list) and len(profile["ocr_sha256"]) == 3
            and all(isinstance(h, str) and re.fullmatch("[a-f0-9]{64}", h) for h in profile["ocr_sha256"]))


def compare(manifest, gold, base, trial):
    require(base["mode"] == trial["mode"])
    a, b = (score(manifest, gold, x) for x in (base, trial))
    blockers = []
    if b["trusted_wrong"]:
        blockers.append("WRONG_TRUSTED_CELL")
    if b["control_tables"]:
        blockers.append("SPURIOUS_CONTROL_MONEY")
    if b["matched"] <= a["matched"] or b["trusted_correct"] < a["trusted_correct"]:
        blockers.append("NO_NET_GAIN")
    timed = (base["mode"] == "offline_run" and cpu_conditions(base.get("profile"), manifest)
             and base["profile"] == trial.get("profile")
             and all(number(r.get("peak_rss_mib")) and r["peak_rss_mib"] > 0 for r in (base, trial)))
    if not timed:
        # 质量红线仍有用；不同机器/算力或合成回放不得报速度与内存对比。
        a["p95_ms"] = b["p95_ms"] = a["triggered_p95_ms"] = b["triggered_p95_ms"] = None
        blockers.append("CPU_MEASUREMENT_NOT_COMPARABLE")
    else:
        a["peak_rss_mib"] = base["peak_rss_mib"]
        b["peak_rss_mib"] = trial["peak_rss_mib"]
    if timed and max(b["p95_ms"], b["triggered_p95_ms"] or 0) > 5000:
        blockers.append("LATENCY")
    if not b["controls"] or b["false_triggers"] * 10 >= b["controls"]:
        blockers.append("FALSE_TRIGGER")
    if b["complex"] < 20 or b["controls"] < 20 or b["heldout_groups"] < 3:
        blockers.append("INSUFFICIENT_HOLDOUT")
    if manifest["kind"] != "field" or trial["mode"] != "offline_run":
        blockers.append("SMOKE_ONLY")
    return {"baseline": a, "candidate": b, "blockers": blockers,
            "decision": "NO_GO" if blockers else "ELIGIBLE_FOR_MANUAL_REVIEW"}


HEADERS = ["序号", "货物名称", "规格型号", "数量", "单价", "合价"]


def wireless_shadow(lines, units):
    """仅离线影子候选：清晰的六列表头、连续逐行、每格独立框；不猜币种、不拆粘连格。"""
    if len(units) != 1:
        return False, []
    rows = []
    for ln in sorted(lines, key=lambda v: (v.bbox[1]+v.bbox[3], v.bbox[0])):
        # 组行需有实在的纵向相交；行内两框不得重叠。
        if not rows or min(ln.bbox[3], min(v.bbox[3] for v in rows[-1])) <= max(ln.bbox[1], max(v.bbox[1] for v in rows[-1])):
            rows.append([])
        rows[-1].append(ln)
    rows = [sorted(row, key=lambda v: v.bbox[0]) for row in rows]
    heads = [i for i,row in enumerate(rows) if [v.text.strip() for v in row] == HEADERS]
    if not heads:
        return False, []
    if len(heads) != 1:
        return True, []
    h = heads[0]
    anchors = rows[h]
    unit, uline = units[0]
    if uline.bbox[3] >= min(v.bbox[1] for v in anchors):
        return True, []
    found = []
    ended = False
    n = 0
    for row in rows[h+1:]:
        texts = [v.text.strip() for v in row]
        indexed = re.fullmatch(r"[0-9]+", texts[0])
        if not indexed:
            ended = True
            continue
        if ended or len(row) != 6 or any(l.bbox[2] >= r.bbox[0] for l,r in zip(row,row[1:])):
            return True, []
        n += 1
        if texts[0] != str(n) or not re.fullmatch(r"[1-9][0-9]*", texts[3]):
            return True, []
        # 金额列及数量列须与其右对齐表头同列。仅坐标相近不足以证明匹配。
        if any(abs(row[i].bbox[2]-anchors[i].bbox[2]) > max(10, anchors[i].bbox[3]-anchors[i].bbox[1])
               for i in (3,4,5)):
            return True, []
        price, ext = amount(texts[4]), amount(texts[5])
        if price is None or ext is None or len(texts[3]) > 8 or max(len(texts[4]),len(texts[5])) > 16:
            return True, []
        if (Decimal(texts[3])*price).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) != ext:
            return True, []
        for i in (4,5):
            found.append(dict(loc=f"T1-R{n+1}-C{i+1}", value=texts[i], bbox=row[i].bbox, unit=unit, heading=HEADERS[i],
                              unit_bbox=uline.bbox, trusted=False))  # 新推断的无线框归属只作候选
    return True, found if n >= 3 else []


def baseline(manifest, asset_root, shadow=False):
    # 两侧使用相同已校验源图、DPI、CPU 配额与热身策略。仅导出现有识别/线框表结果。
    sys.path.insert(0, str(ROOT))
    import resource
    from importlib import metadata
    from unittest.mock import patch
    import inspect

    machine = os.environ.get("SI_OCR_BENCH_HOST", "").strip()  # 操作者给同一物理测试机分配的无业务信息代号
    require(machine)
    from app.parsing import ocr, ocr_table
    from app.parsing.model import LOW_OCR_CONF
    on, threads = ocr.tuning()
    affinity = sorted(os.sched_getaffinity(0))
    require(on and 0 < threads <= len(affinity))
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = str(threads)
    import cv2
    import onnxruntime as ort
    from PIL import Image
    cv2.setNumThreads(threads)

    # 仅本评测子进程强制每个 OCR 会话只绑定 CPU，并回读实际 provider 与线程数。
    original = ort.InferenceSession.__init__
    signature = inspect.signature(original)
    verified = []
    def cpu_only(*args, **kwargs):
        call = signature.bind(*args, **kwargs)
        call.arguments["providers"] = ["CPUExecutionProvider"]
        call.arguments["provider_options"] = [{}]
        original(*call.args, **call.kwargs)
        session = args[0]
        require(session.get_providers() == ["CPUExecutionProvider"]
                and session.get_session_options().intra_op_num_threads == threads)
        verified.append(True)
    pages = inputs(manifest)
    warm = next((p for p in pages.values() if p["split"] == "dev"), None)
    require(warm is not None)
    cpu_model = next((x.split(":", 1)[1].strip() for x in Path("/proc/cpuinfo").read_text().splitlines()
                      if x.startswith("model name") and ":" in x), "")
    profile = dict(device="cpu", providers=["CPUExecutionProvider"], machine=machine, cpu_model=cpu_model,
                   logical_cpus=os.cpu_count(), affinity=affinity, threads=threads,
                   scope="decode+ocr+structure/warm/200dpi", warmup=warm["sha256"], python=platform.python_version(),
                   rapidocr=metadata.version("rapidocr"), opencv=cv2.__version__, onnxruntime=ort.__version__,
                   pillow=metadata.version("pillow"),
                   ocr_sha256=[hashlib.sha256(p.read_bytes()).hexdigest() for p in ocr.model_paths().values()])
    require(cpu_conditions(profile, manifest))

    def measure(p):
        path = (asset_root / p["file"]).resolve()
        require(path.is_relative_to(asset_root) and hashlib.sha256(path.read_bytes()).hexdigest() == p["sha256"])
        start = time.perf_counter()
        with Image.open(path) as im:
            image = im.convert("RGB")
        require(list(image.size) == p["size"] and max(image.size) <= 4000)
        lines = ocr.recognize(image)
        # 与生产共用检测、网格及纠错；基准若内部异常须停止，不当成无表。
        tables, _ = ocr_table._find_tables(image, lines, 1.0)
        units = [(m[1], ln) for ln in lines for m in CURRENCY.finditer(ln.text)]
        unit, anchor = units[0] if len(units) == 1 else ("", None)
        cells = []
        for ti, table in enumerate(tables, 1):
            cols = {c.col: c.text.strip() for c in table.cells if c.row == 1 and c.text.strip() in {"单价","合价"}}
            for c in table.cells:
                if c.row == 1 or c.col not in cols or not c.text.strip():
                    continue
                cells.append(dict(loc=f"T{ti}-R{c.row}-C{c.col}", value=c.text.strip(), bbox=c.bbox, heading=cols[c.col],
                                  unit=unit, unit_bbox=anchor.bbox if anchor else None,
                                  trusted=bool(anchor and min(anchor.conf, c.conf) >= LOW_OCR_CONF)))
        triggered = False
        if shadow and not tables:
            triggered, cells = wireless_shadow(lines, units)
        return dict(id=p["id"], sha256=p["sha256"], triggered=triggered, fallback=not (tables or cells),
                            elapsed_ms=(time.perf_counter()-start)*1000, cells=cells)
    with patch.object(ort.InferenceSession, "__init__", cpu_only):
        measure(warm)  # 非留出页完整预热一次，不计入 P95
        require(len(verified) >= 3)
        results = [measure(p) for p in pages.values()]
    return {"manifest": digest(manifest), "mode": "offline_run", "profile": profile, "pages": results,
            "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("baseline", "shadow"):
        b = sub.add_parser(name)
        b.add_argument("manifest", type=Path)
        b.add_argument("assets", type=Path)
        b.add_argument("out", type=Path)
    s = sub.add_parser("score")
    for key in ("manifest", "gold", "base", "trial"):
        s.add_argument(key, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.cmd != "score":
            output = baseline(read(args.manifest), args.assets.resolve(), shadow=args.cmd == "shadow")
            with os.fdopen(os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(output, f, ensure_ascii=False)
            return 0
        report = compare(*(read(p) for p in (args.manifest,args.gold,args.base,args.trial)))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2 if report["blockers"] else 0
    except (ValueError, OSError, ImportError, TypeError, KeyError) as exc:
        # 不打印异常内容或路径，避免日志含识别结果。
        print(f"离线评测中止：{type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
