"""账号主归属。只供账号管理与本人回显；不参与角色、审核主体或 OA 查重。"""
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.db.models import AccountCompany as Company, AccountDepartment as Department, User
from app.db.session import get_db
from app.security.errors import AppError, NotFoundError
from app.security.permissions import require
from app.security.sessions import client_ip

_accounts = require("sys.accounts")
router = APIRouter(prefix="/organization")


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: UUID
    department_id: UUID


class Transfer(Choice):
    # 必传，首次补录时为 null。不能让过期的编辑窗口覆盖刚完成的调岗。
    previous_department_id: UUID | None


class Assignment(Choice):
    company_name: str
    department_name: str
    enabled: bool


def assignments(db: Session, ids: set[UUID]) -> dict[UUID, Assignment]:
    if not ids:
        return {}
    pairs = db.execute(select(Company, Department).join(Department, Department.company_id == Company.id)
                       .where(Department.id.in_(ids)))
    return {d.id: Assignment(company_id=c.id, company_name=c.name, department_id=d.id,
                             department_name=d.name, enabled=c.enabled and d.enabled) for c, d in pairs}


def for_user(db: Session, user: User) -> Assignment | None:
    return assignments(db, {user.department_id})[user.department_id] if user.department_id else None


def checked_department(db: Session, choice: Choice) -> UUID:
    # 与停用操作互斥；不信任客户端上下级联动。
    row = db.execute(select(Company.enabled, Department.enabled)
                     .join_from(Company, Department, Company.id == Department.company_id)
                     .where(Company.id == choice.company_id, Department.id == choice.department_id)
                     .with_for_update()).one_or_none()
    if not row:
        raise AppError(422, "ORG_MISMATCH", "部门不属于所选公司，请重新选择")
    if not all(row):
        raise AppError(409, "ORG_DISABLED", "公司或部门已停用，请刷新后重新选择")
    return choice.department_id


class NameIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def readable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("invalid name")
        return value


class SwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class Entry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    enabled: bool
    user_count: int = 0


class CompanyEntry(Entry):
    departments: list[Entry]


@router.get("", dependencies=[Depends(_accounts)])
def directory(db: Session = Depends(get_db)) -> list[CompanyEntry]:
    counts = dict(db.execute(
        select(User.department_id, func.count(User.id))
        .where(User.department_id.is_not(None))
        .group_by(User.department_id)
    ).all())
    groups = {c.id: CompanyEntry(id=c.id, name=c.name, enabled=c.enabled, user_count=0, departments=[])
              for c in db.scalars(select(Company).order_by(Company.name))}
    for d in db.scalars(select(Department).order_by(Department.name)):
        if d.company_id in groups:
            n = int(counts.get(d.id, 0))
            groups[d.company_id].departments.append(Entry(id=d.id, name=d.name, enabled=d.enabled, user_count=n))
            groups[d.company_id].user_count += n
    return list(groups.values())


def _lock(db: Session, model, key: UUID):
    row = db.get(model, key, with_for_update=True)
    if row is None:
        raise NotFoundError("ORG_NOT_FOUND", "公司或部门不存在，请刷新后重试")
    return row


def _save(db: Session, request: Request, admin: User, row: Company | Department,
          edit: NameIn | SwitchIn | None = None) -> Entry:
    kind = "company" if isinstance(row, Company) else "department"
    detail = {}
    if edit is None:
        db.add(row)
        action = "org_create"
        if isinstance(row, Department):
            detail["company_id"] = str(row.company_id)
    elif isinstance(edit, NameIn):
        if row.name == edit.name:
            return Entry.model_validate(row)
        row.name = edit.name
        action = "org_rename"
    else:
        if row.enabled == edit.enabled:
            return Entry.model_validate(row)
        row.enabled = edit.enabled
        action = "org_status"
        detail["enabled"] = edit.enabled
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        message = "公司名称已存在" if kind == "company" else "本公司已有同名部门"
        raise AppError(409, "ORG_NAME_EXISTS", message + "，请检查已停用的条目") from None
    audit.record(db, action, user_id=admin.id, target_type=kind, target_id=str(row.id),
                 detail=detail, ip=client_ip(request))
    result = Entry.model_validate(row)
    db.commit()
    return result


@router.post("/companies", status_code=201)
def add_company(body: NameIn, request: Request, admin: User = Depends(_accounts), db: Session = Depends(get_db)) -> Entry:
    return _save(db, request, admin, Company(name=body.name))


@router.post("/companies/{company_id}/departments", status_code=201)
def add_department(company_id: UUID, body: NameIn, request: Request, admin: User = Depends(_accounts),
                   db: Session = Depends(get_db)) -> Entry:
    if not _lock(db, Company, company_id).enabled:
        raise AppError(409, "ORG_DISABLED", "公司已停用，请先启用公司")
    return _save(db, request, admin, Department(company_id=company_id, name=body.name))


@router.patch("/companies/{company_id}")
def edit_company(company_id: UUID, body: NameIn | SwitchIn, request: Request, admin: User = Depends(_accounts),
                 db: Session = Depends(get_db)) -> Entry:
    return _save(db, request, admin, _lock(db, Company, company_id), body)


@router.patch("/departments/{department_id}")
def edit_department(department_id: UUID, body: NameIn | SwitchIn, request: Request, admin: User = Depends(_accounts),
                    db: Session = Depends(get_db)) -> Entry:
    return _save(db, request, admin, _lock(db, Department, department_id), body)


@router.delete("/departments/{department_id}", status_code=204)
def delete_department(department_id: UUID, request: Request, admin: User = Depends(_accounts),
                      db: Session = Depends(get_db)) -> None:
    row = _lock(db, Department, department_id)
    in_use = db.scalar(select(func.count(User.id)).where(User.department_id == row.id)) or 0
    if in_use:
        raise AppError(409, "ORG_IN_USE", f"该部门下仍有 {in_use} 个账号，请先调岗后再删除")
    company_id = str(row.company_id)
    db.delete(row)
    db.flush()
    audit.record(db, "org_delete", user_id=admin.id, target_type="department", target_id=str(department_id),
                 detail={"company_id": company_id}, ip=client_ip(request))
    db.commit()


@router.delete("/companies/{company_id}", status_code=204)
def delete_company(company_id: UUID, request: Request, admin: User = Depends(_accounts),
                   db: Session = Depends(get_db)) -> None:
    row = _lock(db, Company, company_id)
    depts = list(db.scalars(select(Department).where(Department.company_id == row.id).with_for_update()))
    dept_ids = [d.id for d in depts]
    if dept_ids:
        in_use = db.scalar(select(func.count(User.id)).where(User.department_id.in_(dept_ids))) or 0
        if in_use:
            raise AppError(409, "ORG_IN_USE", f"该公司下仍有 {in_use} 个账号，请先调岗后再删除")
        db.execute(delete(Department).where(Department.id.in_(dept_ids)))
    db.delete(row)
    db.flush()
    audit.record(db, "org_delete", user_id=admin.id, target_type="company", target_id=str(company_id),
                 detail={"deleted_departments": len(dept_ids)}, ip=client_ip(request))
    db.commit()
