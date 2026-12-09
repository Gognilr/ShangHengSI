"""运维不是超级管理员兜底权限；全部端点均须显式 sys.ops。"""
from typing import Literal
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.ops import service
from app.security.errors import AppError
from app.security.permissions import require
from app.security.sessions import client_ip

_ops = require("sys.ops")
def _fixed_params(request: Request):
    if request.query_params:
        raise AppError(422, "OPS_INVALID_PARAMETERS", "运维接口不接受额外查询参数")


router = APIRouter(prefix="/admin/ops", dependencies=[Depends(_ops), Depends(_fixed_params)])
Category = Literal["invoice_mem", "temp_originals", "temp_residue"]


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categories: list[Category] = Field(min_length=1, max_length=3)
    confirm: StrictBool
    preview_tokens: dict[Category, str]

    @model_validator(mode="after")
    def validate_selection(self):
        cats = set(self.categories)
        if (not self.confirm or len(cats) != len(self.categories) or set(self.preview_tokens) != cats
                or any(not 0 < len(token) <= 512 for token in self.preview_tokens.values())):
            raise ValueError("必须确认本次实际预览的缓存分类")
        return self


@router.get("/status")
def status(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.status(db)


@router.get("/cache/preview")
def preview(response: Response, user: User = Depends(_ops), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    from app.ops import cache
    return cache.preview(db, user_id=user.id)


@router.post("/cache/cleanup")
def cleanup(body: Confirm, request: Request, response: Response, user: User = Depends(_ops),
            db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    from app.ops import cache
    return cache.cleanup(db, body.categories, user_id=user.id, ip=client_ip(request), preview_tokens=body.preview_tokens)


Target = Literal["app", "worker", "web", "converter", "db", "transcriber", "translator"]
Action = Literal["restart", "start", "stop"]


class ServiceAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Action
    target_id: Target


class ServiceConfirm(ServiceAction):
    confirm: StrictBool
    preview_token: str = Field(min_length=1,max_length=1024)

    @model_validator(mode="after")
    def must_confirm(self):
        if not self.confirm:
            raise ValueError("执行前请再次确认")
        return self


@router.post("/services/preview")
def service_preview(body: ServiceAction, response: Response, user: User = Depends(_ops), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.service_preview(db,user,body.action,body.target_id)


@router.post("/services/execute", status_code=202)
def service_execute(body: ServiceConfirm, request: Request, response: Response, user: User = Depends(_ops),
                    db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.execute(db,user,body.action,body.target_id,body.preview_token,client_ip(request))


@router.get("/jobs")
def jobs(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.recent_jobs(db)


@router.get("/jobs/{job_id}")
def job(job_id: str, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return service.job_status(db,job_id)


@router.get("/logs/{target_id}")
def logs(target_id: Target, response: Response):
    response.headers["Cache-Control"] = "no-store"
    from app.ops import agent_client
    return agent_client.call("logs",target_id=target_id)


# 发布预检不接受任意路径、命令或执行标志。分块收件绕开 multipart 明文临时文件。
async def _small_json(request,limit):
    import json
    data=bytearray()
    async for part in request.stream():
        if len(data)+len(part)>limit:
            raise AppError(413,"OPS_UPDATE_BODY_LIMIT","请求超过限制")
        data.extend(part)
    try:
        body=json.loads(data)
    except (ValueError,TypeError):
        raise AppError(422,"OPS_UPDATE_BODY_INVALID","请求格式错误") from None
    if not isinstance(body,dict):
        raise AppError(422,"OPS_UPDATE_BODY_INVALID","请求格式错误")
    return body


@router.get("/updates/packages")
def update_packages(response: Response,user: User=Depends(_ops)):
    from app.ops import update
    response.headers["Cache-Control"]="no-store"
    return update.list_packages(user.id)


@router.post("/updates/packages",status_code=201)
async def register_update(request: Request,response: Response,user: User=Depends(_ops),db: Session=Depends(get_db)):
    from app.ops import update
    from app.audit import service as audit
    from starlette.concurrency import run_in_threadpool
    response.headers["Cache-Control"]="no-store"
    body=await _small_json(request,8192)
    if set(body)!={"signature"} or type(body["signature"]) is not str:
        raise AppError(422,"SIGNATURE_INVALID","仅接受离线签名声明")
    result=await run_in_threadpool(update.register,body["signature"],user.id)
    audit.record(db,"ops_release_stage",user_id=user.id,target_type="release",target_id=result["id"],ip=client_ip(request))
    db.commit()
    return result


@router.put("/updates/packages/{pid}/content")
async def upload_update(pid:str,request:Request,response:Response,user:User=Depends(_ops)):
    import re
    import anyio
    from app.ops import update
    from starlette.concurrency import run_in_threadpool
    response.headers["Cache-Control"]="no-store"
    if request.headers.get("content-type","").partition(";")[0].strip().lower()!="application/octet-stream":
        raise AppError(415,"OPS_UPDATE_CHUNK_TYPE","请使用原始分块字节")
    offset=request.headers.get("x-upload-offset","")
    if not re.fullmatch(r"0|[1-9][0-9]{0,10}",offset):
        raise AppError(422,"OPS_UPDATE_OFFSET","缺少有效的续传位置")
    length=request.headers.get("content-length")
    if length is not None and (not re.fullmatch(r"[0-9]{1,12}",length) or int(length)>update.CHUNK_BYTES):
        raise AppError(413,"OPS_UPDATE_CHUNK_LIMIT","分块超过限制")
    import time
    source=request.stream()
    deadline=time.monotonic()+300
    async def next_block():
        # 读慢的客户端不能无限占住全局暂存锁；失败回滚本块，保留此前已确认位置。
        try:
            left=deadline-time.monotonic()
            if left<=0:
                raise TimeoutError
            with anyio.fail_after(min(45.,left)):
                return await anext(source)
        except TimeoutError:
            raise AppError(408,"OPS_UPDATE_TIMEOUT","此分块接收超时，请查询进度后续传") from None
    def chunks():
        while True:
            try:
                yield anyio.from_thread.run(next_block)
            except StopAsyncIteration:
                return
    return await run_in_threadpool(update.append,pid,user.id,int(offset),chunks())


@router.delete("/updates/packages/{pid}",status_code=204)
async def discard_update(pid:str,request:Request,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import update
    from app.audit import service as audit
    from starlette.concurrency import run_in_threadpool
    body=await _small_json(request,64)
    if set(body)!={"confirm"} or body["confirm"] is not True:
        raise AppError(422,"OPS_UPDATE_CONFIRM","请确认仅删除此暂存包")
    await run_in_threadpool(update.discard,pid,user.id)
    audit.record(db,"ops_release_discard",user_id=user.id,target_type="release",target_id=pid,ip=client_ip(request))
    db.commit()
    return Response(status_code=204,headers={"Cache-Control":"no-store"})


@router.post("/updates/packages/{pid}/preflight")
async def update_preflight(pid:str,request:Request,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import update
    from app.audit import service as audit
    from starlette.concurrency import run_in_threadpool
    # 空对象兼容 fetch/axios；绝不接受远程执行或“已做快照”之类额外字段。
    buf=bytearray()
    async for part in request.stream():
        if len(buf)+len(part)>32:
            raise AppError(422,"OPS_UPDATE_BODY_INVALID","预检不接受执行参数")
        buf.extend(part)
    if bytes(buf).strip() not in (b"",b"{}"):
        raise AppError(422,"OPS_UPDATE_BODY_INVALID","预检不接受执行参数")
    response.headers["Cache-Control"]="no-store"
    result=await run_in_threadpool(update.preflight,db,pid,user.id)
    audit.record(db,"ops_release_preflight",user_id=user.id,target_type="release",target_id=pid,ip=client_ip(request),
                 detail={"version":result["version"],"state":result["state"]})
    db.commit()
    return result


# 二期另立端点；只读预检不会启动升级。凭据、现场地址、命令和路径均不能传入。
class UpgradeAttest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_confirmed: StrictBool
    window_confirmed: StrictBool
    backup_confirmed: StrictBool
    recovery_confirmed: StrictBool

    @model_validator(mode="after")
    def attest(self):
        if not all(self.model_dump().values()):
            raise ValueError("必须逐项确认真实现场条件")
        return self


class CaddyAttest(UpgradeAttest):
    caddy_reviewed: StrictBool


class UpgradeConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_token: str = Field(min_length=1,max_length=12288)
    confirm: StrictBool
    version: str = Field(min_length=5,max_length=44,pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(?:-rc[0-9]+)?$")

    @model_validator(mode="after")
    def attest(self):
        if not self.confirm: raise ValueError("请二次确认目标版本")
        return self


@router.get("/updates/capability")
def upgrade_capability(response:Response):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.capability()


@router.post("/updates/packages/{pid}/prepare")
def prepare_upgrade(pid:str,body:UpgradeAttest,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.prepare(db,user,pid)


@router.post("/updates/packages/{pid}/execute",status_code=202)
def execute_upgrade(pid:str,body:UpgradeConfirm,request:Request,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.execute(db,user,"submit",pid,body.preview_token,body.version,client_ip(request))


@router.get("/updates/jobs")
def release_jobs(response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.recent(db,user)


@router.get("/updates/jobs/{jid}")
def release_job(jid:str,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.status(db,user,jid)


@router.post("/updates/jobs/{jid}/resume/prepare")
def prepare_caddy_resume(jid:str,body:CaddyAttest,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.resume_prepare(db,user,jid)


@router.post("/updates/jobs/{jid}/resume",status_code=202)
def resume_upgrade(jid:str,body:UpgradeConfirm,request:Request,response:Response,user:User=Depends(_ops),db:Session=Depends(get_db)):
    from app.ops import upgrade
    response.headers["Cache-Control"]="no-store"
    return upgrade.execute(db,user,"resume",jid,body.preview_token,body.version,client_ip(request))
