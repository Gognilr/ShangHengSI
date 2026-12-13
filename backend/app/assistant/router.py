"""全部会话接口校验本人及 assistant kind，复用既有预览与删除。"""
import io
import json
from urllib.parse import quote
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.assistant import service
from app.assistant.schemas import ReturnCheckIn, ReturnDraftIn
from app.assistant.schemas import AssistantPreviewNode, AssistantPreviewNodes, HistoryPage, MessageIn, PendingSummary, QueueFilter, SessionCreate, SessionDetail, SessionPage, SessionPatch
from app.db.models import Task, TaskFile, User
from app.db.session import get_db
from app.security.deps import _parse_id, current_user, load_owned_task
from app.assistant.service import _files as task_files
from app.security.errors import AppError, NotFoundError
from app.security.permissions import require
from app.security.sessions import client_ip
from app.tasks import service as tasks
from app.tasks.schemas import OcrCorrection
from pydantic import BaseModel, Field


class ParticipantsIn(BaseModel):
    names: list[str] = Field(max_length=30)


class UtteranceIn(BaseModel):
    text: str | None = Field(None, min_length=1, max_length=2000)
    speaker: int | None = Field(None, ge=1, le=255)


class SpeakerIn(BaseModel):
    locs: list[str] = Field(min_length=1, max_length=500)
    speaker: int = Field(ge=1, le=255)


class SuggestionIn(BaseModel):
    loc: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    to: str


class ApplyIn(BaseModel):
    items: list[SuggestionIn] = Field(max_length=10000)

router = APIRouter(prefix="/assistant/sessions")


def owned_session(id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> Task:
    return load_owned_task(db, user, id, "assistant")


def owned_file(fid: str, task: Task = Depends(owned_session), db: Session = Depends(get_db)) -> TaskFile:
    file_id = _parse_id(fid)
    file = db.get(TaskFile, file_id) if file_id is not None else None
    if file is None or file.task_id != task.id:
        raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
    return file


@router.post("", response_model=SessionDetail, status_code=201)
def create(request: Request, body: SessionCreate | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    body = body or SessionCreate()
    return service.create(db, user, client_ip(request), body.purpose, review_intent=body.review_intent,
                          translation_engine=body.translation_engine)


@router.get("", response_model=SessionPage)
def list_sessions(q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1, le=100000),
                  purpose: Literal['chat', 'meeting', 'translate'] | None = Query(None),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    return service.list_sessions(db, user, q, page, purpose)


@router.get("/history", response_model=HistoryPage)
def history(q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1, le=100000),
            date_from: date | None = Query(None, alias="from"), date_to: date | None = Query(None, alias="to"),
            kind: Literal['review', 'chat', 'bid', 'meeting', 'translate'] | None = Query(None, alias="type"),
            queue: QueueFilter | None = Query(None),
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    """历史记录合并列表（V32-B-01）：须声明在 /{id} 之前；type 按类型筛选：文件审核、对话、标书初审（V34-B-07）。"""
    return service.history(db, user, q, date_from, date_to, page, kind, queue)


@router.get("/pending", response_model=PendingSummary)
def pending(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """本人可处理的待确认、异常分项数及最近五项；用相同 queue 条件继续查历史。"""
    return service.pending_summary(db, user)


@router.get("/waiting")
def waiting(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, int]:
    """侧栏各菜单等本人处理的数量（V35-F-02）；须声明在 /{id} 之前。"""
    return service.waiting(db, user)


@router.get("/stats")
def stats(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, int]:
    """工作台信任条的本人本月数字（V35-F-03）；须声明在 /{id} 之前。"""
    return service.my_stats(db, user)


@router.get("/{id}", response_model=SessionDetail)
def detail(task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.detail(db, task)


@router.get("/{id}/outbound")
def outbound(response: Response, mode: Literal['assist', 'review'] = 'assist',
             stance: Literal['sales', 'purchase', 'other'] | None = None,
             file_ids: list[str] | None = Query(None, max_length=10), include_pending: bool = False,
             scope: Literal['full', 'delta'] = 'full', main_file_id: str | None = Query(None, max_length=64),
             task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    """mode=review：会话发起审核时的外发正文（含【主体说明】、报价汇总，V32-A-02），供审核确认页查看。
    include_pending：确认页在确认前预览，同时包含已解析、尚未确认的文件（V321-E-06）。
    stance、file_ids 为确认页当前所选（V32-B-01 评审），使预览与实际发送一致；file_ids 只认本会话已确认的文件。
    scope=delta（V35-D-03）：主文件 main_file_id 的增量复审预览，另返回 delta（能否只审变化、条款与问题数）；chars 为正文字数。"""
    from app.redaction import engine
    response.headers['Cache-Control'] = 'no-store'
    ids = None
    if mode == 'review':  # 只含已确认的文件，与发起审核时默认的文件范围一致
        ids = [str(f.id) for f in task_files(db, task) if (f.confirmed_at is not None or (include_pending and f.parser_version)) and not f.media]
        if file_ids:
            ids = [fid for fid in ids if fid in set(file_ids)]
    if mode == 'review' and scope == 'delta':
        from app.review import delta
        main = next((f for f in task_files(db, task) if str(f.id) == (main_file_id or (ids or [''])[0]) and str(f.id) in (ids or [])), None)
        if main is None:
            return {'text': '', 'note': task.user_note_redacted, 'material_version': task.material_version, 'chars': 0,
                    'delta': {'available': False, 'reason': '请先选择主文件'}}
        plan = delta.plan(db, task, main, stance=stance)
        text = plan.text() if plan.available else ''
        return {'text': text, 'note': task.user_note_redacted, 'material_version': task.material_version,
                'chars': len(plan.preview_body()) if plan.available else 0, 'delta': plan.info()}
    text = engine.build_outbound(db, task, mode, file_ids=ids, stance=stance).text
    from app.review.prompt import split_outbound
    return {'text': text, 'note': task.user_note_redacted, 'material_version': task.material_version,
            'chars': len(split_outbound(text)[1])}


@router.get("/{id}/local-findings")
def local_findings(task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    from app.checks.service import list_findings
    return {'items': list_findings(db, task)}


@router.patch("/{id}", response_model=SessionDetail)
def patch(body: SessionPatch, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.patch(db, task, body)


@router.delete("/{id}", status_code=204)
def delete(request: Request, task: Task = Depends(owned_session), user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    task = service.lock(db, task)
    tasks.delete_task(db, task, user, client_ip(request))
    return Response(status_code=204)


@router.post("/{id}/files", response_model=SessionDetail)
def add_files(files: list[UploadFile] | None = File(None), marks: str | None = Form(None, max_length=4000),
              draft_of: str | None = Form(None, max_length=64),
              task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    raw = [(f.filename, f.file) for f in files or [] if f.filename]
    return service.add_files(db, task, raw, _marks(marks), draft_of)


class DraftIn(BaseModel):
    prev_file_id: str | None = None


@router.put("/{id}/files/{fid}/draft", response_model=SessionDetail)
def set_draft(body: DraftIn, file: TaskFile = Depends(owned_file), task: Task = Depends(owned_session),
              db: Session = Depends(get_db)):
    """改稿次关系（V35-D-02）：对照哪一稿，或 null 作为独立文件。只影响对比与审核范围，不改脱敏结果。"""
    from app.review import drafts
    task = service.lock(db, task)
    service._not_reviewing(db, task)
    prev = None
    if body.prev_file_id is not None:
        prev = _parse_id(body.prev_file_id)
        if prev is None:
            raise AppError(422, "VALIDATION_ERROR", "所选上一稿不正确")
    drafts.set_prev(db, task, file, prev)
    result = service.detail(db, task)
    db.commit()
    return result


def _diff_file(task: Task, db: Session, file_id: str) -> TaskFile:
    fid = _parse_id(file_id)
    file = db.get(TaskFile, fid) if fid is not None else None
    if file is None or file.task_id != task.id or task.purpose != 'chat':
        raise NotFoundError("FILE_NOT_FOUND", "文件不存在")
    return file


@router.get("/{id}/diff")
def diff(response: Response, file_id: str = Query(..., max_length=64), task: Task = Depends(owned_session),
         db: Session = Depends(get_db)):
    """本稿与上一稿的变化（V35-D-02）：现算不存；含原文，只给本人界面，不写日志。"""
    from app.review import drafts
    response.headers['Cache-Control'] = 'no-store'
    return drafts.diff(db, task, _diff_file(task, db, file_id))


def _return_drafts(db: Session, task: Task, body: ReturnDraftIn):
    from app.review import drafts
    task = service.lock(db, task)
    reference = _diff_file(task, db, str(body.reference_id))
    current = _diff_file(task, db, str(body.file_id))
    old, new = drafts.return_pair(db, task, reference, current, body.expected_material_version)
    return reference, old, new


@router.post("/{id}/diff/return-options", dependencies=[Depends(require("use.review"))])
def return_options(body: ReturnDraftIn, response: Response, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    from app.review import delta
    response.headers["Cache-Control"] = "no-store"
    reference, old, _ = _return_drafts(db, task, body)
    result = delta.return_options(db, task, reference, old)
    db.commit()  # 仅沿用临时副本使用期限；不保存参考选项、明文或核对结果。
    return result


@router.post("/{id}/diff/return-check", dependencies=[Depends(require("use.review"))])
def return_check(body: ReturnCheckIn, response: Response, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    from app.review import drafts
    response.headers["Cache-Control"] = "no-store"
    _, old, new = _return_drafts(db, task, body)
    requests = {item.loc: item.text for item in body.items}
    if len(requests) != len(body.items):
        raise AppError(422, "RETURN_SELECTION_INVALID", "每个位置只能选择一种改法")
    result = drafts.compare_return(old, new, requests)
    db.commit()
    return result


@router.get("/{id}/diff/export", dependencies=[Depends(require("use.export"))])
def diff_export(request: Request, file_id: str = Query(..., max_length=64), task: Task = Depends(owned_session),
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    """变化对照表 Word（V35-D-02），内存生成，服务器不留文件。"""
    from app.audit import service as audit
    from app.export.diff_docx import build_diff_table
    file = _diff_file(task, db, file_id)
    filename, content = build_diff_table(db, task, file)
    audit.record(db, "export_diff", user_id=user.id, target_type="file", target_id=str(file.id), ip=client_ip(request))
    db.commit()
    return Response(content=content, media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
                             'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def _marks(value):
    # 现场录音的打点（毫秒偏移），随录音文件的 media 保存；格式不对时按没有处理，不挡上传
    if not value:
        return None
    try:
        values = json.loads(value)
    except ValueError:
        return None
    if not isinstance(values, list) or len(values) > 200 or any(type(v) is not int or not 0 <= v <= 10800000 for v in values):
        return None
    return sorted(set(values))


class PastedText(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@router.post("/{id}/text", response_model=SessionDetail)
def add_pasted_text(body: PastedText, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    """翻译页粘贴文字（V321Q-36）：在内存里生成 docx 当作原件，之后与上传文件走同一流程。"""
    if task.purpose != "translate":
        raise AppError(422, "TEXT_TRANSLATE_ONLY", "粘贴文字只用于翻译")
    paragraphs = [line.strip() for line in body.text.splitlines() if line.strip()]
    if not paragraphs:
        raise AppError(422, "NO_TEXT", "请输入要翻译的文字")
    from docx import Document
    doc = Document()
    for line in paragraphs:
        doc.add_paragraph(line)
    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return service.add_files(db, task, [(f"粘贴的文字（{sum(len(x) for x in paragraphs)} 字）.docx", buffer)])


@router.delete("/{id}/files/{fid}", response_model=SessionDetail)
def remove_file(file: TaskFile = Depends(owned_file), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.remove_file(db, task, file)


@router.get("/{id}/files/{fid}/nodes", response_model=AssistantPreviewNodes)
def nodes(file: TaskFile = Depends(owned_file), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    from app.assistant.meeting import speaker_code
    preview = tasks.preview_nodes(db, task, file)
    memo = {}

    def code(node):
        # 改名后尚未重算出代号时只显示不出代号，不让整份逐字稿读不出来（外发时仍会拦截）
        try:
            return speaker_code(db, task, file, node, memo)
        except AppError:
            return None
    return AssistantPreviewNodes(text_available=preview.text_available, items=[
        AssistantPreviewNode(**node.model_dump(), speaker_code=code(node)
                             if node.kind == 'utterance' and preview.text_available else None)
        for node in preview.items])


@router.post('/{id}/files/{fid}/retranscribe', response_model=SessionDetail)
def retranscribe(file: TaskFile = Depends(owned_file), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.retranscribe(db, task, file)


@router.put('/{id}/participants')
def participants(body: ParticipantsIn, request: Request, task: Task = Depends(owned_session),
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.participants(db, task, body.names, user, client_ip(request))


@router.put('/{id}/files/{fid}/speakers')
def speakers(body: dict[str, str | None], request: Request, file: TaskFile = Depends(owned_file),
             task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.speakers(db, task, file, body, user, client_ip(request))


@router.patch('/{id}/files/{fid}/utterances/{loc}')
def utterance(loc: str, body: UtteranceIn, request: Request, file: TaskFile = Depends(owned_file),
              task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.edit(db, task, file, loc, body.text, body.speaker, user, client_ip(request))


@router.post('/{id}/files/{fid}/utterances-speaker')
def utterances_speaker(body: SpeakerIn, request: Request, file: TaskFile = Depends(owned_file),
                       task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.set_speaker(db, task, file, body.locs, body.speaker, user, client_ip(request))


@router.get('/{id}/files/{fid}/suggestions')
def suggestions(file: TaskFile = Depends(owned_file), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.suggestions(db, task, file)


@router.post('/{id}/files/{fid}/suggestions/apply')
def apply_suggestions(body: ApplyIn, request: Request, file: TaskFile = Depends(owned_file),
                      task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant import meeting
    return meeting.apply(db, task, file, body.items, user, client_ip(request))


@router.get('/{id}/files/{fid}/audio')
def audio(request: Request, file: TaskFile = Depends(owned_file), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.audit import service as audit
    from app.security import crypto
    from app.tasks import storage
    from app.security.errors import AppError
    if not file.media_storage_key or file.original_deleted_at is not None:
        raise AppError(404, 'MEDIA_UNAVAILABLE', '回放副本不可用')
    try:
        data = storage.load_original(file.media_storage_key)
    except FileNotFoundError:
        raise AppError(404, 'MEDIA_UNAVAILABLE', '回放副本不可用') from None
    audit.record(db, 'audio_play', user_id=user.id, target_type='file', target_id=str(file.id), ip=client_ip(request))
    db.commit()
    return Response(content=data, media_type='audio/ogg', headers={'Cache-Control':'no-store'})


@router.get('/{id}/files/{fid}/transcript')
def transcript(request: Request, format: Literal['docx'] = 'docx', file: TaskFile = Depends(owned_file),
               task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant.export import transcript as generate_transcript
    data = generate_transcript(db, task, file, user, client_ip(request))
    return Response(content=data, media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    headers={'Content-Disposition':f"attachment; filename*=UTF-8''{quote('逐字稿.docx')}",
                             'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'})


@router.patch("/{id}/files/{fid}/ocr/{loc}", dependencies=[Depends(require("use.review"))])
def correct_ocr(loc: str, body: OcrCorrection, request: Request, file: TaskFile = Depends(owned_file),
                task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    return tasks.correct_ocr(db, task, file.id, loc, body, user, client_ip(request))


@router.get("/{id}/files/{fid}/raw")
def raw(file: TaskFile = Depends(owned_file), db: Session = Depends(get_db)):
    data, media_type = tasks.load_raw(file, db)
    return Response(content=data, media_type=media_type, headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(file.original_name, safe='')}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox"})


@router.post("/{id}/confirm", response_model=SessionDetail)
def confirm(request: Request, task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    return service.confirm(db, task, user, client_ip(request))


@router.post("/{id}/preview")
def preview(body: MessageIn, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.preview(db, task, body)


@router.post("/{id}/messages", status_code=201)
def send(body: MessageIn, task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    return service.send(db, task, user, body)


@router.get("/{id}/messages")
def messages(after_id: int = Query(0, ge=0), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.list_messages(db, task, after_id)


@router.get("/{id}/messages/{mid}")
def delta(mid: int, offset: int = Query(0, ge=0), task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.get_delta(db, task, mid, offset)


@router.get("/{id}/messages/{mid}/sources/{ref}")
def source(mid: int, ref: str, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    """回复依据原文（V321-E-13）：只放行该回复登记过的依据。"""
    from app.assistant.sources import detail
    return detail(db, task, service.owned_message(db, task, mid), ref)


@router.post("/{id}/messages/{mid}/stop")
def stop(mid: int, task: Task = Depends(owned_session), db: Session = Depends(get_db)):
    return service.stop(db, task, mid)


@router.post("/{id}/messages/{mid}/retry", status_code=201)
def retry(mid: int, task: Task = Depends(owned_session), user: User = Depends(current_user), db: Session = Depends(get_db)):
    return service.retry(db, task, user, mid)


@router.get("/{id}/messages/{mid}/export")
def export(mid: int, request: Request, format: Literal['docx', 'xlsx'] = 'docx',
           variant: Literal['translation', 'bilingual'] = 'translation', task: Task = Depends(owned_session),
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    from app.assistant.export import generate
    data, media, filename = generate(db, task, mid, format, variant, user, client_ip(request))
    return Response(content=data, media_type=media, headers={
        'Content-Disposition': f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
