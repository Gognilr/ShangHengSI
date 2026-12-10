"""归属隔离的 Word 报告下载与最小审计。"""
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import ReviewRun, Task, TaskFile, User
from app.export.annotated_docx import build_annotated
from app.db.session import get_db
from app.export.report_docx import build_issue_list, build_local_report, build_run_report
from app.export.revised_docx import generate_revised, preview_revisions
from app.export.schemas import RevisionGenerateRequest, RevisionPreviewRequest, RevisionPreviewResponse
from app.security.permissions import require
from app.security.deps import current_user, owned_run, owned_task
from app.security.errors import AppError

_export = require("use.export")
router = APIRouter()
CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/runs/{rid}/annotated", dependencies=[Depends(_export)])
def annotated(file_seq: int = Query(..., ge=1), include_changes: bool = True, run: ReviewRun = Depends(owned_run),
              user: User = Depends(current_user), db: Session = Depends(get_db)):
    file = db.scalar(select(TaskFile).where(TaskFile.task_id == run.task_id, TaskFile.seq == file_seq))
    if file is None:
        raise AppError(404, "NOT_FOUND", "文件不存在")
    filename, content, total, unanchored = build_annotated(db, run, file, include_changes)
    audit.record(db, "export_annotated", user_id=user.id, target_type="run", target_id=str(run.id),
                 detail={"run_no": run.run_no, "file_seq": file.seq, "total": total, "unanchored": unanchored})
    db.commit()
    response = _response(filename, content)
    response.headers["X-SI-Total"] = str(total)
    response.headers["X-SI-Unanchored"] = str(unanchored)
    return response


@router.post("/runs/{rid}/revisions/preview", response_model=RevisionPreviewResponse, dependencies=[Depends(_export)])
def revisions_preview(
    body: RevisionPreviewRequest,
    run: ReviewRun = Depends(owned_run),
    db: Session = Depends(get_db),
):
    file = db.scalar(select(TaskFile).where(TaskFile.task_id == run.task_id, TaskFile.seq == body.file_seq))
    if file is None:
        raise AppError(404, "NOT_FOUND", "文件不存在")
    result = preview_revisions(db, run, file, body)
    if file.storage_mode == 'local':
        db.commit()  # 成功读取原件才持久化空闲时间
    return result


@router.post("/runs/{rid}/revisions/generate", dependencies=[Depends(_export)])
def revisions_generate(
    body: RevisionGenerateRequest,
    run: ReviewRun = Depends(owned_run),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    file = db.scalar(select(TaskFile).where(TaskFile.task_id == run.task_id, TaskFile.seq == body.file_seq))
    if file is None:
        raise AppError(404, "NOT_FOUND", "文件不存在")
    filename, content, applied, skipped, skip_reasons = generate_revised(db, run, file, body)
    audit.record(
        db,
        "export_revised",
        user_id=user.id,
        target_type="run",
        target_id=str(run.id),
        detail={
            "run_no": run.run_no,
            "file_seq": file.seq,
            "applied": applied,
            **({"mode": body.draft_mode} if body.draft_mode else {}),
            "skipped": skipped,
            "skip_reasons": skip_reasons,
        },
    )
    db.commit()
    response = _response(filename, content)
    response.headers["X-SI-Applied"] = str(applied)
    response.headers["X-SI-Skipped"] = str(skipped)
    return response


def _response(filename, content):
    return Response(content, media_type=CONTENT_TYPE,
                    headers={"Content-Disposition": f"attachment; filename=\"report.docx\"; filename*=UTF-8''{quote(filename, safe='')}"})


@router.get("/runs/{rid}/report", dependencies=[Depends(_export)])
def run_report(run: ReviewRun = Depends(owned_run), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if run.status in ("queued", "running", "blocked"):
        raise AppError(409, "REPORT_UNAVAILABLE", "该轮次尚未完成，无法导出")
    filename, content = build_run_report(db, run, user)
    audit.record(db, "report_export", user_id=user.id, target_type="run", target_id=str(run.id), detail={"run_no": run.run_no})
    db.commit()
    return _response(filename, content)


@router.get("/runs/{rid}/issue-list", dependencies=[Depends(_export)])
def issue_list(run: ReviewRun = Depends(owned_run), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if run.status not in ("completed", "partial"):
        raise AppError(409, "ISSUE_LIST_UNAVAILABLE", "该轮次没有可导出的审核结果")
    filename, content = build_issue_list(db, run)
    audit.record(db, "report_export", user_id=user.id, target_type="run", target_id=str(run.id),
                 detail={"run_no": run.run_no, "format": "issue_list"})
    db.commit()
    return _response(filename, content)


@router.get("/tasks/{id}/report", dependencies=[Depends(_export)])
def local_report(task: Task = Depends(owned_task), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if task.status != "completed_local":
        raise AppError(409, "REPORT_UNAVAILABLE", "该任务尚未完成本地校验，无法导出")
    filename, content = build_local_report(db, task, user)
    # Q-96：本地任务没有轮次，不虚构 run_no；审计 detail 留空。
    audit.record(db, "report_export", user_id=user.id, target_type="task", target_id=str(task.id))
    db.commit()
    return _response(filename, content)
