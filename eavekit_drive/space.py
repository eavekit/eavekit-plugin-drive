"""服务器上还放得下多少：总容量上限和磁盘剩余空间，上传和在线保存之前看。"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from eavekit import i18n
from fastapi import HTTPException
from sqlalchemy import func, select, union_all
from sqlalchemy.orm import Session

from .models import FileItem, FileVersion, PurgeHold
from .ports import rt, setting
from .text import T

MB = 1024 * 1024
GB = 1024 * MB


def used(db: Session) -> int:
    """原文件一共多大。内容相同的只算一份，历史版本、回收站里的和永久删除后还留着的都算，缩略图不算。"""
    both = union_all(*(select(m.storage_path.label("path"), m.size.label("size")) for m in (FileItem, FileVersion))).subquery()
    each = select(func.max(both.c.size).label("size")).group_by(both.c.path).subquery()
    total = int(db.scalar(select(func.coalesce(func.sum(each.c.size), 0))) or 0)
    held = select(PurgeHold.storage_path).distinct().where(~select(FileItem.id).where(FileItem.storage_path == PurgeHold.storage_path).exists(),
                                                           ~select(FileVersion.id).where(FileVersion.storage_path == PurgeHold.storage_path).exists())
    for path in db.scalars(held):
        if p := rt.site.local_path(path):
            total += p.stat().st_size
    return total


def _full(text: object) -> HTTPException:
    return HTTPException(507, i18n.local(text))


def check_disk(size: int, spooled: bool = False) -> None:
    """再放 size 字节，磁盘还剩得下要留的吗。spooled 是内容还没收：表单先写进系统的临时目录，再抄到存放位置，同一块盘要两份。"""
    free = rt.site.disk_free()
    keep = setting("keep_free_mb") * MB
    need = size
    if spooled and size > MB:  # 1 MB 以内的留在内存里
        temp = Path(tempfile.gettempdir())
        if _same_disk(temp, rt.site.files_dir()):
            need *= 2
        elif shutil.disk_usage(temp).free < size:
            raise _full(T("space.temp"))
    if free is not None and keep and free - need < keep:
        raise _full(T("space.disk"))


def check_quota(db: Session, size: int) -> None:
    """总容量上限。0 是不限。"""
    most = setting("quota_gb") * GB
    if most and used(db) + size > most:
        raise _full(T("space.quota", gb=setting("quota_gb")))


def _same_disk(a: Path, b: Path) -> bool:
    while not b.exists() and b != b.parent:
        b = b.parent
    return os.stat(a).st_dev == os.stat(b).st_dev
