"""files：版本"""

from pathlib import Path
from typing import Annotated

from eavekit import i18n
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from sqlalchemy import select

from .. import ports
from .. import service as drive
from ..models import FileItem, FileVersion
from ..ports import rt, username
from ..processing import content_changed
from ..schemas import FileOut, VersionOut
from ..text import T
from . import instant
from ._common import Guards, alive, check_ext, download_name, file_out, pick, store, takes

# ---------------- 版本 ----------------


def archive_current(db, item: FileItem) -> None:
    db.add(FileVersion(file_id=item.id, version=item.version or 1, storage_path=item.storage_path, sha256=item.sha256,
                       size=item.size, ext=item.ext, original_name=download_name(item),
                       created_by=item.updated_by or item.created_by, created_at=item.updated_at or item.created_at))


def lock(db, item: FileItem) -> None:
    """改内容之前锁住这一行并重新读：存文件可能要好几秒，这期间别人可能已经传了新版本，照旧值归档会把那份弄丢。"""
    db.refresh(item, with_for_update=True)
    if item.deleted_at is not None:
        raise HTTPException(404, i18n.local(T("file.gone")))


def put_version(db, item: FileItem, user, rel: str, size: int, sha: str, ext: str) -> None:
    """已存好的内容设为 item 的新版本，旧的进历史版本，不提交。"""
    lock(db, item)
    archive_current(db, item)
    item.storage_path, item.size, item.sha256, item.version = rel, size, sha, (item.version or 1) + 1
    if ext != item.ext:
        stem = item.name[: -len(item.ext) - 1] if item.ext and item.name.lower().endswith("." + item.ext) else None
        item.ext = ext
        if stem:
            item.name = drive.unique_file_name(db, item.folder_id, f"{stem}.{ext}", exclude=item.id)
    item.updated_by = username(user)
    content_changed(db, item)


def add(router: APIRouter, g: Guards) -> None:
    Viewer, Editor, DB = g.Viewer, g.Editor, g.DB

    @router.get("/{file_id}/versions", response_model=list[VersionOut])
    def versions(file_id: int, user: Viewer, db: DB):
        item = alive(db, [file_id], drive.load_tree(db, user))[0]
        return db.scalars(select(FileVersion).where(FileVersion.file_id == item.id).order_by(FileVersion.version.desc())).all()

    @takes(router, "/{file_id}/versions", Editor, response_model=FileOut, status_code=201)
    def new_version(file_id: int, user: Editor, db: DB, file: Annotated[UploadFile | None, File()] = None,
                    upload_id: Annotated[str | None, Form()] = None,
                    sha256: Annotated[str | None, Form(max_length=64, description="秒传，同 POST /files")] = None,  # i18n: 接口文档里用
                    size: Annotated[int | None, Form(ge=0)] = None,
                    filename: Annotated[str | None, Form(max_length=255)] = None):
        """上传新版本：旧的进历史版本，名称、标签、公开与否不变；缩略图和文字自动重做。"""
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        ports.guard_files([item])
        if file is None and not upload_id and sha256:
            ext = check_ext(Path(filename or "").name)
            rel, size, sha = instant.take(db, sha256, size)
        else:
            file = pick(file, upload_id, user)
            ext = check_ext(Path(file.filename or "").name)
            rel, size, sha = store(db, file, ext)
        put_version(db, item, user, rel, size, sha, ext)
        db.commit()
        rt.queue.kick()
        db.refresh(item)
        return file_out(item, tree)

    @router.post("/{file_id}/versions/{version_id}/restore", response_model=FileOut)
    def restore_version(file_id: int, version_id: int, user: Editor, db: DB):
        """把某个历史版本设为当前版本（当前版本也会进历史，不会丢）。"""
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        ports.guard_files([item])
        v = db.get(FileVersion, version_id)
        if v is None or v.file_id != item.id:
            raise HTTPException(404, i18n.local(T("version.none")))
        put_version(db, item, user, v.storage_path, v.size, v.sha256, v.ext)
        db.commit()
        rt.queue.kick()
        db.refresh(item)
        return file_out(item, tree)

    @router.post("/{file_id}/reprocess", status_code=202)
    def reprocess(file_id: int, user: Editor, db: DB):
        item = alive(db, [file_id], drive.load_tree(db, user))[0]
        item.derive_state = "queued"
        rt.queue.add(db, item, priority=5)
        rt.site.reprocess(db, item)
        db.commit()
        rt.queue.kick()
        return {"ok": True}

    @router.post("/{file_id}/retry")
    def retry(file_id: int, user: Editor, db: DB):
        """文件详情里点「重试」：这个文件失败的、和正在等自动重试的处理任务立刻重新排队。"""
        item = alive(db, [file_id], drive.load_tree(db, user))[0]
        n = rt.queue.retry(db, item)
        db.commit()
        rt.queue.kick()
        return {"ok": True, "count": n}
