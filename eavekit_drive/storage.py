"""本地磁盘存储。路径一律相对 files_dir，读写前都检查不越界。"""

import hashlib
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from eavekit import i18n

from .text import T
from .work import conf


def _http_error(status: int, msg: str) -> Exception:
    # 用到时才引入：缩略图、页面图的子进程也要引入本模块，带上整个 fastapi 每次启动要多花一半时间
    from fastapi import HTTPException

    return HTTPException(status, i18n.local(msg))


def resolve(rel_path: str) -> Path:
    root = conf().files_dir.resolve()
    p = (root / rel_path).resolve()
    if root not in p.parents:
        raise _http_error(400, T("path.bad"))
    return p


def ext_of(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def save_stream(src: BinaryIO, ext: str, max_bytes: int) -> tuple[str, int, str]:
    """把上传流写到 files/YYYY/MM/<uuid>.<ext>，返回 (相对路径, 字节数, SHA-256)。超限时删除半成品并报错。"""
    now = datetime.now()
    rel = f"{now:%Y/%m}/{uuid.uuid4().hex}.{ext}" if ext else f"{now:%Y/%m}/{uuid.uuid4().hex}"
    dest = resolve(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    h = hashlib.sha256()
    try:
        with dest.open("wb") as out:
            while chunk := src.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise _http_error(413, T("large", mb=max_bytes // 1024 // 1024))
                h.update(chunk)
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return rel, size, h.hexdigest()


def remove(rel_path: str) -> None:
    resolve(rel_path).unlink(missing_ok=True)


def import_file(src: Path, ext: str, when: datetime | None = None) -> tuple[str, int]:
    """从别处搬文件进来用：复制已有文件进存储目录。"""
    when = when or datetime.now()
    rel = f"{when:%Y/%m}/{uuid.uuid4().hex}.{ext}" if ext else f"{when:%Y/%m}/{uuid.uuid4().hex}"
    dest = resolve(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return rel, dest.stat().st_size
