"""F4/E5 离线虚构实验：只试已知公版对句级线索队列的影响，不接入线上流程。"""
import json
from pathlib import Path

from app.bid.similar import find


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "bid" / "e5_trial.json"


def _places(row, side):
    return row.get(side, {}).get("places", [])


def _source_key(place):
    if not place.get("file_id") or not place.get("loc") or not place.get("page"):
        return None
    return (place["file_id"], place["loc"], place["page"])


def _is_public(row, sources, refs):
    # 不从截断的展示摘录判断；丢失定位、OCR 不确定、行内含其余自填内容都保留。
    if row.get("label") != "相似段落" or not row.get("exact") or not row.get("sentences"):
        return False
    for side in ("left", "right"):
        places = _places(row, side)
        if len(places) != row["sentences"]:
            return False
        for p in places:
            key = _source_key(p)
            if p.get("low_ocr") or key is None or sources.get(key) not in refs:
                return False
    return True


def _run_case(case, texts):
    # 公共附件独立于招标原文；只在此虚构项目内采信有原页的人工标定范本。
    ref_nodes = [("public-appendix", f"r{i}", i, texts[name]) for i, name in enumerate(case["public"], 1)]
    refs = {text for file_id, loc, page, text in ref_nodes if file_id and loc and page}
    nodes, sources = {}, {}
    for owner, names in case["nodes"].items():
        nodes[owner] = []
        for i, name in enumerate(names, 1):
            loc = f"{owner}:{i}"
            page = None if loc in case.get("missing", []) else i
            node = (f"{owner}-fiction", loc, page, texts[name], "paragraph")
            nodes[owner].append(node)
            sources[node[:3]] = node[3]
    # 控制臂调用真实句级算法；不推断“别家也有”、不把跨项目资料拿来当已知公版。
    items, _ = find(list(nodes), nodes, [])
    baseline, kept, located = set(), set(), set()
    for item in items:
        pair = "".join(item["ids"])
        baseline.add(pair)
        residual = [r for r in item["rows"] if not _is_public(r, sources, refs)]
        if residual or not item["rows"] or item.get("more", 0):
            kept.add(pair)
        # 评分器只接受标注的有价值片段；仅找到同对两份原件中的公共片段并不算保留。
        gold_text = texts.get(case["useful"].get(pair))
        if gold_text and any(all(any(sources.get(_source_key(p)) == gold_text for p in _places(r, side))
                                 for side in ("left", "right")) for r in residual):
            located.add(pair)
    expected = set(case["useful"])
    if baseline != set(case["baseline"]) or kept != set(case["keep"]) or expected - located:
        raise ValueError(f'{case["id"]} 的候选对或双侧定位与虚构标注不符')
    return {
        "项目": case["id"], "基线待核对数": len(baseline), "试验待核对数": len(kept),
        "基线误报": len(baseline - expected), "试验误报": len(kept - expected),
        "应保留的可定位线索": len(expected), "保留且双侧可定位": len(expected & located),
    }


def main():
    corpus = json.loads(FIXTURE.read_text(encoding="utf-8"))
    text_results = [_run_case(case, corpus["texts"]) for case in corpus["projects"]]
    # E5 对照完成后才运行隔离的 E2；即使出现误报也如实输出，不据此调整生产配置。
    from tools.bid_image_trial import image_trial
    print(json.dumps({"E5": text_results, "E2": image_trial(corpus["images"])}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
