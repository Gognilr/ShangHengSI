"""管理员主动触发的有界只读检查。无数据库写入，不返回单据、附件或远端消息。"""
from datetime import datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from app.invoice_oa import mapper
from app.invoice_oa.client import OAError


def check_archive(client, code, rules, samples, requested=None):
    """只使用服务端选取的历史单，或对一对手填参数做端到端验证。"""
    steps = []
    deadline = monotonic() + 40

    def result(reason, **extra):
        return {"steps": steps, "reason": reason, **extra}

    try:
        if requested is None:
            if not samples:
                today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                samples = list(dict.fromkeys(client.finished(code, today - timedelta(days=6), today)))[:3]
            if not samples:
                return result("no_history")
            bindings = set()
            for flow in samples[:3]:
                if monotonic() >= deadline:
                    return result("timeout")
                bindings.add(client.archive_binding(code, flow_id=flow)[1:])
            if len(bindings) != 1:
                return result("conflict")
            steps.append("history")
            folder, internal = bindings.pop()
        else:
            folder, internal = requested

        affairs, _ = client.archive(folder, 1)
        steps.append("directory")
        if not affairs:
            return result("empty")
        missing = "no_active"
        for affair in affairs:
            if monotonic() >= deadline:
                return result("timeout")
            try:
                flow, actual, template = client.archive_binding(code, affair_id=affair)
                if (actual, template) != (folder, internal):
                    return result("mismatch")
                if "template" not in steps:
                    steps.append("template")
                if requested is None:
                    return result("ok", archive_id=folder, oa_template_id=internal, samples=len(samples[:3]))
                if client.flow_state(flow) != 3:
                    continue
                detail = client.detail(flow)
                if str(detail.get("flowId")) != flow or str(detail.get("flowState")) != "3":
                    return result("mismatch")
                labels, paid, unpaid = rules
                form = mapper.map_form(detail, labels, paid_values=paid, unconfirmed_values=unpaid)
                if "form" not in steps:
                    steps.append("form")
                missing = "no_file"
                if not form.attachment_ref:
                    continue
                files = mapper.match_attachments(client.attachments(flow), flow, form.attachment_ref)
                if not files:
                    continue
            except OAError as exc:
                if exc.code not in ("http", "business", "flow_review"):
                    raise
                if missing == "no_active":
                    missing = "unavailable"
                continue
            steps.append("control")
            ref = next((f for f in files if f.extension.lower() == "pdf"), files[0])
            client.download(ref.file_id, ref.extension, expected_size=ref.size)
            steps.append("download")
            return result("ok")
        return result(missing)
    except mapper.MappingError:
        return result("mapping")
    except OAError as exc:
        if exc.code == "archive_mismatch":
            return result("mismatch")
        if exc.code in ("binding", "credentials", "unauthorized", "forbidden", "permission_2248"):
            return result("permission")
        return result("download_failed" if "control" in steps else "unavailable")
