"""秒传：浏览器先算好 SHA-256，网盘里已有相同内容时不传文件，只建一条新记录共用那份内容。

全网盘任何文件都算，含回收站里的和历史版本，所以知道哈希就能借秒传拿到文件，哈希不要外露给没权限的人。
内容还拿得到就算有，不一定在这台服务器上，见 DriveHost.stored。
"""

import re

from eavekit import i18n
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FileItem, FileVersion
from ..ports import rt
from ..text import T

SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def find(db: Session, sha: str, size: int) -> str | None:
    """网盘里有这份内容时返回它的存储路径，没有返回 None。"""
    for model in (FileItem, FileVersion):
        for path in db.scalars(select(model.storage_path).where(model.sha256 == sha, model.size == size).limit(20)):
            if rt.site.stored(db, path, sha):
                return path
    return None


def take(db: Session, sha256: str, size: int | None) -> tuple[str, int, str]:
    """上传接口用：按哈希取已有内容，返回和存文件一样的 (存储路径, 字节数, SHA-256)；没有就抛 DriveHost.need_upload。"""
    sha = (sha256 or "").strip().lower()
    if not SHA_RE.match(sha) or size is None or size < 0:
        raise HTTPException(422, i18n.local(T("hash.bad")))
    path = find(db, sha, size)
    if path is None:
        raise rt.site.need_upload()
    return path, size, sha
