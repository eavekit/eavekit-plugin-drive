"""files：在线编辑、新建文件、复制、历史版本的下载和查看。

- 能在线编辑的是文本类文件（EDITABLE）：读出来按 UTF-8（带 BOM 也行）或 GB18030 解码，保存一律存成 UTF-8。
- 每次保存都是新版本，旧内容进历史版本（file_versions）。同一个人在 MERGE_WINDOW 内连着保存的，
  只算一个版本（不然按一次 Ctrl+S 出一版，历史版本里全是碎片）；编辑开始前的那一版一定留着。
- 保存时带上打开时的版本号（base_version），期间有别人保存过就报 409，前端提示对方是谁、要不要覆盖。
  合并保存不升版本号，所以还要带打开时内容的 base_sha256，对不上同样报 409。
- 复制文件不复制磁盘内容：新记录和原文件共用同一份存储（网盘本来就按内容去重），缩略图、文字直接带过去。
  历史版本、公开、图集里的人脸不带过去。
"""

import io
import re
from datetime import datetime, timedelta
from pathlib import Path

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import ports, storage, trashcare
from .. import service as drive
from ..copying import copy_item
from ..models import FileItem, FileVersion, Folder
from ..ports import can, extensions, require_admin, rt, username
from ..processing import content_changed, save_text
from ..schemas import FileOut
from ..text import T
from ._common import Guards, alive, download_name, file_out
from .versions import archive_current, lock

# 文本类：可以新建、在线编辑。上传是否允许另看系统设置里的「允许上传的扩展名」
EDITABLE = {"txt", "md", "csv", "json", "yaml", "yml", "toml", "ini", "log", "py", "js", "ts", "sh", "c", "cpp",
            "h", "java", "tex", "css", "sql", "r", "m"}
MAX_EDIT = 2 * 1024 * 1024  # 在线编辑的上限：再大的文本浏览器里编辑也卡
MERGE_WINDOW = timedelta(minutes=10)
MAX_COPY = 2000


def _decode(data: bytes) -> tuple[str, str]:
    if b"\x00" in data[:8192]:
        raise HTTPException(400, i18n.local(T("edit.binary")))
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030"), "gb18030"  # Windows 记事本存的中文
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace"), "utf-8"


def _editable(item: FileItem) -> None:
    if item.ext not in EDITABLE:
        raise HTTPException(400, i18n.local(T("edit.ext", ext=item.ext) if item.ext else T("edit.noext")))
    if item.size > MAX_EDIT:
        raise HTTPException(400, i18n.local(T("edit.large", mb=MAX_EDIT // 1024 // 1024)))


def _store_bytes(db, data: bytes, ext: str) -> tuple[str, int, str]:
    rel, size, sha = storage.save_stream(io.BytesIO(data), ext, max(MAX_EDIT, len(data)) + 1)
    same = drive.find_same_content(db, sha, size)
    if same and same != rel:
        storage.remove(rel)
        rel = same
    return rel, size, sha


# ---------------- 读写内容 ----------------


class ContentIn(BaseModel):
    content: str = Field(max_length=MAX_EDIT)
    base_version: int | None = Field(None, description="打开时的版本号；期间别人保存过时报 409。不传 = 直接覆盖")  # i18n: 接口文档里用
    base_sha256: str | None = Field(None, max_length=64, description="打开时内容的 SHA-256：合并保存不升版本号，只有它能看出内容换过")  # i18n: 接口文档里用


def _check_base(item: FileItem, body: ContentIn) -> None:
    cur, who = item.version or 1, item.updated_by or item.created_by
    if body.base_version is not None and body.base_version != cur:
        raise HTTPException(409, i18n.local(T("edit.version", who=who, now=cur, opened=body.base_version)))
    if body.base_sha256 and body.base_sha256 != item.sha256:
        raise HTTPException(409, i18n.local(T("edit.changed", who=who)))


# ---------------- 新建 ----------------

class NewFileIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    folder_id: int | None = None
    content: str = Field("", max_length=MAX_EDIT)


# ---------------- 复制 ----------------

class CopyIn(BaseModel):
    file_ids: list[int] = Field(default_factory=list, max_length=500)
    folder_ids: list[int] = Field(default_factory=list, max_length=200)
    target_id: int | None = None


# ---------------- 历史版本：下载、查看、删除 ----------------

def _version(db, user, file_id: int, version_id: int) -> tuple[FileItem, FileVersion]:
    item = alive(db, [file_id], drive.load_tree(db, user))[0]
    v = db.get(FileVersion, version_id)
    if v is None or v.file_id != item.id:
        raise HTTPException(404, i18n.local(T("version.none")))
    return item, v


def add(router: APIRouter, g: Guards) -> None:
    Downloader, Uploader, Editor, AnyUser, DB = g.Downloader, g.Uploader, g.Editor, g.AnyUser, g.DB

    @router.get("/{file_id}/content")
    def get_content(file_id: int, user: Downloader, db: DB):
        """在线编辑用：文件的全部文字（原样，不是检索用的抽取文字）。"""
        item = alive(db, [file_id], drive.load_tree(db, user))[0]
        _editable(item)
        text, enc = _decode(rt.site.wait_local(db, item).read_bytes())
        return {"content": text, "encoding": enc, "version": item.version or 1, "sha256": item.sha256,
                "editable": can(user, "files:edit") and not rt.site.file_lock(item)}

    @router.put("/{file_id}/content", response_model=FileOut)
    def save_content(file_id: int, body: ContentIn, user: Editor, db: DB):
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        ports.guard_files([item])
        if item.ext not in EDITABLE:
            raise HTTPException(400, i18n.local(T("edit.not")))
        _check_base(item, body)
        data = body.content.encode("utf-8")
        if len(data) > MAX_EDIT:
            raise HTTPException(413, i18n.local(T("edit.long", mb=MAX_EDIT // 1024 // 1024)))
        rel, size, sha = _store_bytes(db, data, item.ext)
        try:
            lock(db, item)
            _check_base(item, body)
        except HTTPException:  # 存文件时别人先保存了：刚写的这份没人用
            trashcare.discard(db, rel, sha, item.name, username(user))
            db.commit()
            raise
        cur = item.version or 1
        if sha == item.sha256:
            return file_out(item, tree)  # 没改动：不出新版本
        meta = dict(item.meta or {})
        last = meta.get("edited") or {}
        now = drive.utcnow()
        merge = False
        # 不带打开时的版本就是覆盖保存，不合并：前端答应了对方的内容会留在历史版本里
        if body.base_version is not None and last.get("by") == username(user) and last.get("version") == cur and cur > 1:
            try:
                merge = now - datetime.fromisoformat(last["at"]) < MERGE_WINDOW
            except (KeyError, ValueError, TypeError):
                merge = False
        old_path, old_sha = item.storage_path, item.sha256
        if merge:
            # 同一个人刚在线保存过：替换掉那次保存，不再多出一版（编辑前的那一版已经在历史里）
            item.storage_path, item.size, item.sha256 = rel, size, sha
        else:
            archive_current(db, item)
            item.storage_path, item.size, item.sha256, item.version = rel, size, sha, cur + 1
        meta["edited"] = {"by": username(user), "at": now.isoformat(), "version": item.version}
        item.meta = meta
        item.updated_by, item.updated_at = username(user), now
        content_changed(db, item)
        if merge and old_path != rel:
            trashcare.discard(db, old_path, old_sha, item.name, username(user))
        db.commit()
        rt.queue.kick()
        db.refresh(item)
        return file_out(item, tree)

    @router.post("/new", response_model=FileOut, status_code=201)
    def new_file(body: NewFileIn, user: Uploader, db: DB):
        """新建文本文件（Markdown、txt、表格 csv、代码）。没写扩展名时按 Markdown 建。"""
        tree = drive.load_tree(db, user)
        drive.get_folder(tree, body.folder_id)
        ports.guard_folder(tree, body.folder_id)
        name = drive.clean_name(body.name)
        ext = storage.ext_of(name)
        if ext not in EDITABLE:
            if re.fullmatch(r"[a-z]{1,5}", ext or ""):  # 写了别的扩展名（如 .docx）
                raise HTTPException(400, i18n.local(T("new.ext", all=sorted(EDITABLE))))
            name, ext = name + ".md", "md"
        if ext not in extensions():
            raise HTTPException(400, i18n.local(T("new.allow", ext=ext)))
        rel, size, sha = _store_bytes(db, body.content.encode("utf-8"), ext)
        item = FileItem(name=drive.unique_file_name(db, body.folder_id, name), file_type="", status="0", size=size,
                        ext=ext, storage_path=rel, created_by=username(user), folder_id=body.folder_id, sha256=sha,
                        version=1, tags=[], public=False, derive_state="queued", mime=None, meta={})
        db.add(item)
        db.flush()
        save_text(db, item, body.content, "plain")
        rt.queue.add(db, item)
        db.commit()
        rt.queue.kick()
        return file_out(item, tree)

    @router.post("/copy", status_code=201)
    def copy(body: CopyIn, user: Uploader, db: DB):
        """复制文件和文件夹（含子文件夹）到目标文件夹；同名自动加 (2)。"""
        tree = drive.load_tree(db, user)
        drive.get_folder(tree, body.target_id)
        ports.guard_folder(tree, body.target_id)
        files = alive(db, body.file_ids, tree) if body.file_ids else []
        folders = [drive.get_folder(tree, fid) for fid in body.folder_ids]
        for f in folders:
            if f.restricted and not can(user, "files:restricted"):
                raise HTTPException(403, i18n.local(T("copy.closed", name=f.name)))
            if body.target_id is not None and (body.target_id == f.id or body.target_id in tree.descendants(f.id)):
                raise HTTPException(400, i18n.local(T("copy.self", name=f.name)))
        # 复制出来的副本落在目标文件夹：私有项目成员不能借「复制」把项目材料带出受限范围
        drive.guard_leave_restricted(tree, user, [i.folder_id for i in files] + [f.id for f in folders],
                                     body.target_id, T("verb.copy"))
        all_folders = set()
        for f in folders:
            all_folders |= tree.descendants(f.id) | {f.id}
        inner = db.scalars(select(FileItem).where(FileItem.folder_id.in_(all_folders), FileItem.deleted_at.is_(None))
                           .order_by(FileItem.id)).all() if all_folders else []
        if len(files) + len(inner) > MAX_COPY:
            raise HTTPException(400, i18n.local(T("copy.many", n=MAX_COPY)))
        n = 0
        for src in files:
            copy_item(db, src, body.target_id, username(user))
            n += 1
        by_folder: dict[int, list[FileItem]] = {}
        for it in inner:
            by_folder.setdefault(it.folder_id, []).append(it)

        def copy_folder(src: Folder, parent_id: int | None) -> None:
            nonlocal n
            new = Folder(name=drive.unique_folder_name(db, parent_id, src.name), parent_id=parent_id,
                         restricted=drive.closed(src), created_by=username(user), sort=src.sort)
            db.add(new)
            db.flush()
            for it in by_folder.get(src.id, []):
                copy_item(db, it, new.id, username(user))
                n += 1
            for child in sorted((c for c in tree.folders.values() if c.parent_id == src.id), key=lambda c: (c.sort, c.name)):
                copy_folder(child, new.id)

        for f in folders:
            copy_folder(f, body.target_id)
        rt.host.audit(db, user, "file.copy", T("log.copied", n=n), T("log.into", id=body.target_id) if body.target_id else T("log.root"))
        db.commit()
        rt.queue.kick()
        return {"files": n, "folders": len(folders)}

    @router.get("/{file_id}/versions/{version_id}/download")
    def download_version(file_id: int, version_id: int, user: Downloader, db: DB, request: Request):
        item, v = _version(db, user, file_id, version_id)
        stem = Path(download_name(item)).stem
        name = i18n.local(T("version.name", name=stem, n=v.version)) + (f".{v.ext}" if v.ext else "")
        path = rt.site.ensure_local(db, v)
        rt.site.downloaded(db, user, request, "version", [(f"{item.id}.v{v.id}", v.size, name)])
        return FileResponse(path, filename=name)

    @router.get("/{file_id}/versions/{version_id}/content")
    def version_content(file_id: int, version_id: int, user: Downloader, db: DB):
        """文本文件的旧版本内容（在页面上对比、查看）。"""
        _, v = _version(db, user, file_id, version_id)
        if v.ext not in EDITABLE or v.size > MAX_EDIT:
            raise HTTPException(400, i18n.local(T("version.binary")))
        text, enc = _decode(rt.site.ensure_local(db, v).read_bytes())
        return {"content": text, "encoding": enc, "version": v.version}

    @router.delete("/{file_id}/versions/{version_id}", status_code=204)
    def delete_version(file_id: int, version_id: int, user: AnyUser, db: DB, request: Request):
        """删掉一个历史版本（仅超级管理员，用来腾空间）；磁盘文件没有别的记录在用时才删。"""
        require_admin(db, request, user, T("step.version"))
        item, v = _version(db, user, file_id, version_id)
        rel = v.storage_path
        db.delete(v)
        rt.host.audit(db, user, "file.version.delete", item.name, T("log.version", n=v.version))
        trashcare.discard(db, rel, v.sha256, item.name, username(user))
        db.commit()
