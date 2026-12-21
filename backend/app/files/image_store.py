"""公共图片安全存储模块（通知附图与用户反馈截图共用）。

- 仅允许 PNG、JPEG、WebP（按文件内容由 Pillow 校验真实格式，拒绝 SVG/GIF/非图片）。
- 单张大小上限 5 MiB，单条记录最多 5 张，最大像素 25,000,000，单边超过 4096px 等比缩放。
- 经 ImageOps.exif_transpose 修正方向后重新编码为 WebP（quality=85），不残留 EXIF/元数据。
- 落盘复用 get_settings().files_dir，临时文件 + os.replace 原子写入，读取严格防路径穿越。
"""
import io
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi.responses import FileResponse
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import get_settings
from app.db.base import utcnow
from app.security.errors import AppError

OwnerType = Literal["announcements", "feedbacks"]

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_RECORD = 5
MAX_IMAGE_PIXELS = 25_000_000
MAX_SIDE_PX = 4096
DEFAULT_RETENTION_DAYS = 180

_ALLOWED_OWNER_TYPES = ("announcements", "feedbacks")
_ALLOWED_FORMATS = ("PNG", "JPEG", "WEBP")
_STORAGE_PATH_RE = re.compile(
    r"^(announcements|feedbacks)/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(webp|png)$"
)
# 注意：不得修改全局 Image.MAX_IMAGE_PIXELS，避免影响扫描件 OCR 对大图（如 8000x4000）的解析；
# 通知与反馈图片的 25,000,000 像素上限在 _encode_safe_webp 中 img.load() 之前局部校验。


@dataclass(frozen=True)
class StoredImage:
    id: uuid.UUID
    content_type: str
    size_bytes: int
    width: int
    height: int
    storage_path: str
    expires_at: datetime


def _files_root() -> Path:
    return Path(get_settings().files_dir).resolve()


def _resolve_path(storage_path: str) -> Path:
    if not _STORAGE_PATH_RE.fullmatch(storage_path):
        raise ValueError("图片存储路径格式非法")
    root = _files_root()
    target = (root / storage_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("图片存储路径超出允许范围")
    return target


def _encode_safe_webp(raw: bytes) -> tuple[bytes, int, int, str]:
    """校验真实图片格式、修正方向、限制尺寸并重编码为无 EXIF 的 WebP。"""
    if not raw:
        raise AppError(400, "IMAGE_INVALID", "图片内容为空")
    if len(raw) > MAX_IMAGE_BYTES:
        raise AppError(413, "IMAGE_TOO_LARGE", "单张图片不能超过 5 MB")

    # Pillow 的 formats 参数严格限制可解码的真实格式，可拒绝 SVG/GIF/BMP/HTML 等。
    try:
        with Image.open(io.BytesIO(raw), formats=_ALLOWED_FORMATS) as img:
            if img.format not in _ALLOWED_FORMATS:
                raise AppError(400, "IMAGE_FORMAT_UNSUPPORTED", "仅支持 PNG、JPEG、WebP 图片")
            if img.width * img.height > MAX_IMAGE_PIXELS:
                raise AppError(400, "IMAGE_TOO_MANY_PIXELS", "图片像素超过安全上限")
            img.load()
            normalized = ImageOps.exif_transpose(img)
            if max(normalized.width, normalized.height) > MAX_SIDE_PX:
                normalized.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX), Image.Resampling.LANCZOS)
            has_alpha = normalized.mode in ("RGBA", "LA") or (
                normalized.mode == "P" and "transparency" in normalized.info
            )
            converted = normalized.convert("RGBA" if has_alpha else "RGB")
            width, height = converted.size
            buf = io.BytesIO()
            # 不传 exif/icc_profile/xmp，彻底剥离元数据
            converted.save(buf, format="WEBP", quality=85, method=4)
            return buf.getvalue(), width, height, "image/webp"
    except AppError:
        raise
    except Image.DecompressionBombError as exc:
        raise AppError(400, "IMAGE_TOO_MANY_PIXELS", "图片像素超过安全上限") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise AppError(400, "IMAGE_FORMAT_UNSUPPORTED", "仅支持有效的 PNG、JPEG、WebP 图片") from exc


def save_image(
    owner_type: OwnerType,
    owner_id: uuid.UUID,
    raw: bytes,
    *,
    now: datetime | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> StoredImage:
    """校验、重编码并原子写入磁盘，返回图片元数据。"""
    if owner_type not in _ALLOWED_OWNER_TYPES:
        raise ValueError("不支持的图片归属类型")
    encoded, width, height, content_type = _encode_safe_webp(raw)
    image_id = uuid.uuid4()
    rel_path = f"{owner_type}/{owner_id}/{image_id}.webp"
    dest = _resolve_path(rel_path)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp_path = dest.parent / f".{image_id.hex}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with tmp_path.open("wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    base_time = now or utcnow()
    return StoredImage(
        id=image_id,
        content_type=content_type,
        size_bytes=len(encoded),
        width=width,
        height=height,
        storage_path=rel_path,
        expires_at=base_time + timedelta(days=retention_days),
    )


def delete_image(storage_path: str) -> None:
    """安全删除图片文件；文件已不存在不报错，若目录已空则顺带清理。"""
    target = _resolve_path(storage_path)
    target.unlink(missing_ok=True)
    try:
        parent = target.parent
        root = _files_root()
        if parent != root and parent.is_relative_to(root) and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def stream_image(storage_path: str, content_type: str) -> FileResponse:
    """返回带安全响应头的图片文件流。"""
    if content_type not in ("image/webp", "image/png"):
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    try:
        target = _resolve_path(storage_path)
    except ValueError as exc:
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期") from exc
    if not target.is_file():
        raise AppError(404, "IMAGE_MISSING", "图片不存在或已过期")
    return FileResponse(
        path=target,
        media_type=content_type,
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )
