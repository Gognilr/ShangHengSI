"""标书初审人工处理的加密记录 / 只读投影；不改旧条目 ID。"""
import hashlib
import json


STATUSES = ("dismissed", "confirmed", "clarify")


def clean_record(value):
    if not isinstance(value, dict):
        value = {}
    # 旧密文只有 dismissed；万一历史记录相互冲突，优先保留既有的“已排除”。
    used = set()
    out = {**value}
    for state in STATUSES:
        source = value.get(state)
        keys = {s for s in source if isinstance(s, str)} - used if isinstance(source, list) else set()
        used |= keys
        out[state] = sorted(keys)
    notes = value.get("notes")
    out["notes"] = {k: v[:200] for k, v in notes.items() if isinstance(v, str) and v} if isinstance(notes, dict) else {}
    case_evidence = value.get("case_evidence")
    out["case_evidence"] = {key: [fingerprint for fingerprint in fingerprints if isinstance(fingerprint, str)]
                            for key, fingerprints in case_evidence.items()
                            if isinstance(key, str) and isinstance(fingerprints, list)} if isinstance(case_evidence, dict) else {}
    return out


def bind_case(record, conclusion, key):
    case = next((c for c in conclusion.get("cases", []) if c["id"] == key), None)
    if case:
        record.setdefault("case_evidence", {})[key] = sorted({r["fingerprint"] for r in case["evidence"]})
        record.setdefault("case_history", {})[key] = {"title": case["title"], "facts": [r["fact"] for r in case["evidence"]]}


def action_key(a):
    """仅哈希结构字段；业务文案、姓名、备注、文件名不进入键。"""
    identity = [a.get(k) for k in ("type", "check", "bidder_id", "file_id", "page", "image", "loc", "requirement_id")]
    return "manual:" + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def project_review(conclusion, record):
    states = {key: state for state in STATUSES for key in record[state]}
    notes = record["notes"]
    known = set()

    def apply(row, key):
        row["review_state"] = states.get(key, "pending")
        row["note"] = notes.get(key)
        known.add(key)

    for row in conclusion["findings"]:
        apply(row, row["id"])
    findings = set(known)
    project = conclusion["project_summary"]
    for summary in [project, *conclusion["bidder_summaries"].values()]:
        for row in summary["manual_actions"]:
            alias = f"cell:{row.get('requirement_id')}:{row.get('bidder_id')}" if row["type"] == "clause" else None
            row["key"] = alias if alias in findings else action_key(row)
            apply(row, row["key"])
    project["review_progress"] = {
        "done": sum(key in states for key in known), "total": len(known),
        "pending": sum(key not in states for key in known),
        "confirmed": sum(states.get(key) == "confirmed" for key in known),
        "dismissed": sum(states.get(key) == "dismissed" for key in known),
        "clarify": sum(states.get(key) == "clarify" for key in known),
        "raw_clue_rows": sum(len(e.get("evidence", [])) for e in conclusion["findings"] if e.get("kind") == "clue"),
    }
    # 旧键无法确认对应的证据，不将其处置应用于新证据；历史仍留原键、状态与备注。
    snapshots = record.get("case_history", {}) if isinstance(record.get("case_history"), dict) else {}
    project["historical_review"] = [{"key": key, "status": status, "note": notes.get(key),
                                     "snapshot": snapshots.get(key)}
                                    for key, status in states.items() if key not in known]


def update(record, key, *, status=None, note=None, writes_note=False):
    if status is not None:
        for state in STATUSES:
            keys = set(record[state])
            keys.discard(key)
            if state == status:
                keys.add(key)
            record[state] = sorted(keys)
    if writes_note:
        clean = note.strip() if note is not None else ""
        if clean:
            record["notes"][key] = clean
        else:
            record["notes"].pop(key, None)

