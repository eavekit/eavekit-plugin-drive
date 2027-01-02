"""各小节共用的：谁能调，和找文件、存文件的工具。"""

import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, BinaryIO

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import media, opened, space, storage
from .. import service as drive
from ..models import FileItem
from ..ports import extensions, rt, setting
from ..schemas import FileOut
from ..text import T
from .gate import gate


class Guards:
    """接口参数的类型：要哪种权限的人、数据库会话。"""

    def __init__(self, host: Any) -> None:
        self.DB = Annotated[Session, host.db()]
        self.AnyUser = Annotated[Any, host.user()]  # 登录了就行，接口里再用 require_admin 核对
        self.Viewer = Annotated[Any, host.user("files:view")]
        self.Downloader = Annotated[Any, host.user("files:view", "files:download")]
        self.Uploader = Annotated[Any, host.user("files:view", "files:upload")]
        self.Editor = Annotated[Any, host.user("files:view", "files:edit")]
        self.Publisher = Annotated[Any, host.user("files:view", "files:publish")]
        self.Deleter = Annotated[Any, host.user("files:view", "files:delete")]


def upload_most() -> int:
    return setting("max_upload_mb") * 1024 * 1024


def takes(router: APIRouter, path: str, who: Any, most: Callable[[], int] = upload_most, **more: Any) -> Callable[[Any], Any]:
    """代替 @router.post，给收文件的接口用：先认人、再收内容，见 gate.py。"""
    def add(call: Any) -> Any:
        router.add_api_route(path, call, methods=["POST"], route_class_override=gate(who, most), **more)
        return call

    return add


def parse_ids(ids: str) -> list[int]:
    try:
        out = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, i18n.local(T("ids.bad"))) from None
    if not out:
        raise HTTPException(400, i18n.local(T("ids.none")))
    if len(out) > 500:
        raise HTTPException(400, i18n.local(T("ids.many", n=500)))
    return out


def alive(db, ids: list[int], tree: drive.Tree | None = None) -> list[FileItem]:
    rows = db.scalars(select(FileItem).where(FileItem.id.in_(ids), FileItem.deleted_at.is_(None))).all()
    by_id = {r.id: r for r in rows if tree is None or tree.visible(r.folder_id)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise HTTPException(404, i18n.local(T("files.gone", ids=missing)))
    return [by_id[i] for i in ids]  # 保持请求顺序


def download_name(item: FileItem) -> str:
    if item.ext and not item.name.lower().endswith("." + item.ext):
        return f"{item.name}.{item.ext}"
    return item.name


def log_download(db, user, request: Request, kind: str, items: list[FileItem]) -> None:
    """记下载并判断异常。原文件都备齐了再调用，还在等节点传回的那次不算。"""
    rt.site.downloaded(db, user, request, kind, [(str(i.id), i.size, download_name(i)) for i in items])


def existing_path(db, item: FileItem) -> Path:
    """原文件路径。不在服务器上时去取，并报 409（前端稍后重试或改走内网直连）。"""
    return rt.site.ensure_local(db, item)


def all_local(db, items: list[FileItem]) -> list[Path]:
    """多个文件：缺的一次性全部去取，再报一个 409，而不是一个一个地报。"""
    missing = [i for i in items if rt.site.local_path(i.storage_path) is None]
    if len(missing) > 1:
        rt.site.prefetch(db, missing[1:])
        db.commit()
    return [existing_path(db, i) for i in items]


def temp_zip() -> Path:
    fd, name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    return Path(name)


def path_str(tree: drive.Tree, folder_id: int | None) -> str:
    return "/" + "/".join(f.name for f in tree.path(folder_id))


def file_out(item: FileItem, tree: drive.Tree, **extra) -> FileOut:
    if tree.open is None:  # 一次列几百个，公开的文件夹只算一遍
        tree.open = opened.folders(tree) if opened.on() else set()
    o = FileOut.model_validate(item)
    o.tags = item.tags or []
    o.public = bool(item.public)
    o.preview_key = drive.sign(item.id)
    o.raw_key = drive.sign(item.id, "raw") if tree.can_download else None
    o.path = path_str(tree, item.folder_id)
    o.lqip = (item.meta or {}).get("lqip")
    o.motion = bool((item.meta or {}).get("motion")) or None
    o.poster = media.has_poster(item) or None
    o.duration = (item.meta or {}).get("duration")
    o.opened = item.folder_id in tree.open and item.deleted_at is None
    if o.opened and item.link_key and opened.shows(item.ext):
        o.open_path = opened.path(item)
        o.open_url = opened.url(o.open_path)
    for k, v in extra.items():
        setattr(o, k, v)
    return o


def check_ext(filename: str) -> str:
    ext = storage.ext_of(filename)
    if ext not in extensions():
        raise HTTPException(400, i18n.local(T("ext.bad", ext=ext, all=setting("allowed_extensions")) if ext else T("ext.none", all=setting("allowed_extensions"))))
    return ext


def store(db, upload: UploadFile, ext: str) -> tuple[str, int, str]:
    """保存上传的内容；和已有文件内容相同时共用那一份，删掉刚写的。"""
    return keep(db, upload.file, ext, upload_most(), upload.size or 0)


def keep(db, src: BinaryIO, ext: str, most: int, size: int) -> tuple[str, int, str]:
    """存下来。放不下时抛 507，不留半截。"""
    space.check_disk(size)
    rel, size, sha = storage.save_stream(src, ext, most)
    same = drive.find_same_content(db, sha, size)
    if same and same != rel:
        storage.remove(rel)
        return same, size, sha
    try:
        space.check_quota(db, size)
    except HTTPException:
        storage.remove(rel)
        raise
    return rel, size, sha


def clean_tags(tags: list[str] | None) -> list[str]:
    return list(dict.fromkeys(t.strip()[:30] for t in (tags or []) if t and t.strip()))[:50]


def pick(file: UploadFile | None, upload_id: str | None, user: Any) -> UploadFile:
    """表单里有 upload_id 就取分块上传的那份，没有就用 file。"""
    if upload_id:
        return rt.site.take_upload(upload_id, user)
    if file is None:
        raise HTTPException(422, i18n.local(T("form.file")))
    return file
