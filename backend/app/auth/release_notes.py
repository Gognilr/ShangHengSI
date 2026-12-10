"""随发布包维护的纯文本更新说明；版本只读取当前公司服务器，不访问外部服务。"""
import re
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter


class ReleaseChange(BaseModel):
    title: str
    detail: str
    surface: Literal["all", "windows"] = "all"


class ReleaseEntry(BaseModel):
    version: str
    title: str
    # 小修默认只记历史；只有与实际服务器版本精确匹配且显式开启才主动提醒。
    announce: bool = False
    changes: list[ReleaseChange]


class ReleaseNotesOut(BaseModel):
    user_id: uuid.UUID
    server_version: str
    items: list[ReleaseEntry]
    pending_version: str | None


CATALOG = TypeAdapter(list[ReleaseEntry]).validate_json(Path(__file__).with_suffix(".json").read_bytes())


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", version):
        return ()
    return tuple(map(int, version.split(".")))


def history(server_version: str) -> list[ReleaseEntry]:
    current = version_key(server_version)
    return sorted((n for n in CATALOG if () < version_key(n.version) <= current),
                  key=lambda n: version_key(n.version), reverse=True)


def announced(server_version: str) -> bool:
    return any(n.version == server_version and n.announce for n in CATALOG)
