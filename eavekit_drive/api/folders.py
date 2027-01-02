"""文件夹"""

from eavekit import i18n
from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select

from .. import opened, ports, trashcare
from .. import service as drive
from ..models import FileItem, Folder
from ..ports import can, rt, username
from ..schemas import FolderIn, FolderOut, FolderUpdate
from ..text import T
from ._common import Guards

# ---------------- 文件夹 ----------------


def folder_out(f: Folder, open_ids: set[int]) -> FolderOut:
    o = FolderOut.model_validate(f)
    o.open = f.open_at is not None
    o.opened = f.id in open_ids and opened.on()
    return o


def add(router: APIRouter, g: Guards) -> None:
    Viewer, Uploader, Editor, Deleter, DB = g.Viewer, g.Uploader, g.Editor, g.Deleter, g.DB

    @router.get("/folders", response_model=list[FolderOut])
    def folder_tree(user: Viewer, db: DB):
        """当前账号能看到的全部文件夹（前端自己拼成树）。"""
        tree = drive.load_tree(db, user)
        counts = dict(db.execute(select(FileItem.folder_id, func.count()).where(FileItem.deleted_at.is_(None), FileItem.folder_id.is_not(None))
                                 .group_by(FileItem.folder_id)).all())
        out, now = [], opened.folders(tree)
        for f in sorted(tree.folders.values(), key=lambda f: (f.sort, f.name)):
            o = folder_out(f, now)
            o.files = counts.get(f.id, 0)
            out.append(o)
        return out

    @router.post("/folders", response_model=FolderOut, status_code=201)
    def create_folder(body: FolderIn, user: Uploader, db: DB):
        tree = drive.load_tree(db, user)
        drive.get_folder(tree, body.parent_id)
        ports.guard_folder(tree, body.parent_id)
        if body.restricted and not can(user, "files:restricted"):
            raise HTTPException(403, i18n.local(T("folder.create")))
        name = drive.unique_folder_name(db, body.parent_id, drive.clean_name(body.name))
        f = Folder(name=name, parent_id=body.parent_id, restricted=body.restricted, created_by=username(user))
        db.add(f)
        db.commit()
        tree.folders[f.id] = f
        return folder_out(f, opened.folders(tree))

    @router.put("/folders/{folder_id}", response_model=FolderOut)
    def update_folder(folder_id: int, body: FolderUpdate, user: Editor, db: DB):
        tree = drive.load_tree(db, user)
        f = drive.get_folder(tree, folder_id)
        if body.name is not None or body.restricted is not None:
            ports.guard_folder(tree, f.id)
        if body.name is not None:
            f.name = drive.unique_folder_name(db, f.parent_id, drive.clean_name(body.name), exclude=f.id)
        if body.restricted is not None and body.restricted != f.restricted:
            if not can(user, "files:restricted"):
                raise HTTPException(403, i18n.local(T("folder.restrict")))
            guard = opened.Guard(db, user)
            f.restricted = body.restricted
            db.flush()
            opened.unmark_inside(db, f.id)
            guard.check()
        if body.storage:
            if not rt.site.is_admin(user):
                raise HTTPException(403, i18n.local(T("folder.storage")))
            f.replicas = body.replicas or None
            f.server_copy = body.server_copy
            rt.host.audit(db, user, "folder.storage", f.name, f"replicas={f.replicas} server_copy={f.server_copy}")
        db.commit()
        return folder_out(f, opened.folders(tree))

    @router.delete("/folders/{folder_id}", status_code=204)
    def delete_folder(folder_id: int, user: Deleter, db: DB):
        """放进回收站：文件夹下的内容跟着一起看不见，恢复文件夹就都回来。"""
        tree = drive.load_tree(db, user)
        f = drive.get_folder(tree, folder_id)
        ports.guard_folder(tree, f.id)
        trashcare.check_folder(db, user, tree, f)
        f.deleted_at = drive.utcnow()
        rt.host.audit(db, user, "folder.trash", f.name)
        db.commit()
