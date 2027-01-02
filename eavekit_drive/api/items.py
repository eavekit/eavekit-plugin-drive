"""files：单个文件"""

from pathlib import Path
from typing import Annotated, Literal

from eavekit import i18n
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select

from .. import opened, pdf, ports, storage, trashcare
from .. import service as drive
from ..models import FileItem, FileText, FileVersion
from ..ports import can, require_admin, rt, username
from ..processing import failure, save_text
from ..schemas import FileBrief, FileDetail, FileOut, FileUpdate, MoveIn
from ..text import T
from . import instant
from ._common import Guards, alive, check_ext, clean_tags, file_out, parse_ids, path_str, pick, store, takes
from .versions import put_version

# ---------------- 单个文件 ----------------


def _pdf_pages(item: FileItem) -> int | None:
    """后台还没处理完的 PDF 先现场数一下页数（只看服务器本地的文件，不等存储节点），
    预览就能按实际页数出图，不会去请求不存在的页。数不出来交给前端逐页试。"""
    src = rt.site.local_path(item.storage_path)
    if src is None:
        return None
    try:
        return pdf.page_count(src) or None
    except (RuntimeError, ValueError):  # PyMuPDF 打不开时抛 RuntimeError 的子类
        return None


def _source_meta(source_mtime: str | None) -> dict:
    if not source_mtime:
        return {}
    from datetime import datetime

    try:
        datetime.fromisoformat(source_mtime.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, i18n.local(T("mtime.bad"))) from None
    return {"source_mtime": source_mtime}


def _detail(db, tree, item: FileItem, **extra) -> FileDetail:
    d = FileDetail(**file_out(item, tree).model_dump(), meta={}, **extra)
    if item.sha256:
        d.duplicates = [FileBrief(id=x.id, name=x.name, folder_id=x.folder_id, path=path_str(tree, x.folder_id))
                        for x in drive.duplicates(db, tree, item.sha256, item.id)]
    return d


def _drop_unused(db, rel: str) -> None:
    """刚存下、最后没用上的文件：没有任何记录指向它时从磁盘删掉。"""
    for model in (FileItem, FileVersion):
        if db.scalar(select(model.id).where(model.storage_path == rel).limit(1)) is not None:
            return
    storage.remove(rel)


def _restore_place(tree: drive.Tree, tree_all: drive.Tree, folder_id: int | None) -> int | None:
    """原来的文件夹也被删了时恢复到哪里：一般是根目录。原来在受限文件夹、私有项目里的不能放到外面，
    放到同一个受限范围里最近的、还在的上级；整个受限范围都删了就要先恢复它。"""
    root = drive.restricted_root(tree_all, folder_id)
    if root is None:
        return None
    for f in reversed(tree_all.path(folder_id)):
        if f.id in tree.folders:
            if drive.restricted_root(tree, f.id) == root:
                return f.id
            break
    raise HTTPException(409, i18n.local(T("restore.first", name=tree_all.folders[root].name)))


def add(router: APIRouter, g: Guards) -> None:
    Viewer, Uploader, Editor, Deleter, DB = g.Viewer, g.Uploader, g.Editor, g.Deleter, g.DB

    @router.get("/{file_id}", response_model=FileDetail)
    def get_file(file_id: int, user: Viewer, db: DB):
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        base = file_out(item, tree)
        d = FileDetail(**base.model_dump(), meta=rt.site.visible_meta(item.meta, user))
        if "derive_error" in d.meta:
            d.meta = {**d.meta, "derive_error": i18n.local(failure(d.meta))}
        if item.ext == "pdf" and d.page_count is None:
            d.page_count = _pdf_pages(item)
        if item.sha256:
            d.duplicates = [FileBrief(id=x.id, name=x.name, folder_id=x.folder_id, path=path_str(tree, x.folder_id))
                            for x in drive.duplicates(db, tree, item.sha256, item.id)]
        d.used_by = rt.site.used_by(db, {item.id}).get(item.id, [])
        d.jobs = rt.queue.failed(db, item.id)
        return d

    @router.get("/{file_id}/text")
    def get_text(file_id: int, user: Viewer, db: DB):
        item = alive(db, [file_id], drive.load_tree(db, user))[0]
        row = db.get(FileText, item.id)
        return {"source": row.source if row else "", "content": row.content if row else ""}

    @takes(router, "", Uploader, response_model=FileDetail, status_code=201)
    def upload(
        user: Uploader,
        db: DB,
        file: Annotated[UploadFile | None, File()] = None,
        upload_id: Annotated[str | None, Form(description="分块上传的 id，站点有分块上传时才能用，代替 file")] = None,  # i18n: 接口文档里用
        name: Annotated[str | None, Form(max_length=255)] = None,
        file_type: Annotated[str, Form(max_length=64)] = "",
        status: Annotated[str, Form(max_length=16)] = "0",
        remark: Annotated[str | None, Form()] = None,
        folder_id: Annotated[int | None, Form()] = None,
        tags: Annotated[str | None, Form(description="逗号分隔")] = None,  # i18n: 接口文档里用
        rel_path: Annotated[str | None, Form(max_length=2000, description="批量上传（文件夹/zip）时文件所在的相对目录，"  # i18n: 接口文档里用
                                             "如「活动/照片/2023」；在 folder_id 下逐级找同名文件夹并进去，没有就新建")] = None,  # i18n: 接口文档里用
        on_conflict: Annotated[Literal["rename", "skip", "version"], Form(
            description="目标文件夹里已有同名文件时：rename 另存为「名字(2)」（默认）；skip 内容相同就跳过，不同另存；"  # i18n: 接口文档里用
                        "version 内容相同就跳过，不同存成已有文件的新版本（需要编辑权限）")] = "rename",  # i18n: 接口文档里用
        source_mtime: Annotated[str | None, Form(max_length=40, description="文件原来的修改时间（ISO 8601；"  # i18n: 接口文档里用
                                                 "文件夹上传取本机文件时间，zip 取包里记的时间），记在 meta.source_mtime")] = None,  # i18n: 接口文档里用

        sha256: Annotated[str | None, Form(max_length=64, description="秒传：不带 file 和 upload_id，只给内容的 SHA-256、"  # i18n: 接口文档里用
                                           "size 和 filename；网盘里已有这份内容就直接建记录，没有报 need_upload，再正常上传")] = None,  # i18n: 接口文档里用
        size: Annotated[int | None, Form(ge=0, description="秒传时文件的字节数")] = None,  # i18n: 接口文档里用
        filename: Annotated[str | None, Form(max_length=255, description="秒传时原文件名，用来定扩展名和默认名称")] = None,  # i18n: 接口文档里用
        mime: Annotated[str | None, Form(max_length=255, description="秒传时文件类型")] = None,  # i18n: 接口文档里用
    ):
        tree = drive.load_tree(db, user)
        drive.get_folder(tree, folder_id)
        ports.guard_folder(tree, folder_id)
        parts = drive.split_rel_path(rel_path) if rel_path else []
        if on_conflict == "version" and not can(user, "files:edit"):
            raise HTTPException(403, i18n.local(T("version.deny")))
        if file is None and not upload_id and sha256:
            original = Path(filename or "").name
            ext = check_ext(original)
            rel, size, sha = instant.take(db, sha256, size)
        else:
            file = pick(file, upload_id, user)
            original = Path(file.filename or "").name
            ext = check_ext(original)
            rel, size, sha = store(db, file, ext)
            mime = file.content_type
        if parts:  # 文件存好了再建文件夹：类型不对、超限的文件不会留下空文件夹
            folder_id = drive.ensure_path(db, tree, folder_id, parts, username(user))
        if on_conflict != "rename":
            clash = drive.same_name_file(db, folder_id, drive.clean_name(name or original))
            if clash is not None and not rt.site.file_lock(clash):
                if clash.sha256 == sha and clash.size == size:
                    _drop_unused(db, rel)
                    db.commit()
                    return _detail(db, tree, clash, conflict="skipped")
                if on_conflict == "version":
                    put_version(db, clash, user, rel, size, sha, ext)
                    db.commit()
                    rt.queue.kick()
                    db.refresh(clash)
                    return _detail(db, tree, clash, conflict="versioned")
        final = drive.unique_file_name(db, folder_id, drive.clean_name(name or original))
        tag_list = clean_tags((tags or "").split(","))
        auto, suggest = rt.site.upload_hints(db, user, tree.path(folder_id), final, ext)
        tag_list = clean_tags(tag_list + auto)
        item = FileItem(name=final, file_type=file_type, status=status, size=size, ext=ext, storage_path=rel,
                        remark=remark, created_by=username(user), folder_id=folder_id, sha256=sha, version=1,
                        tags=tag_list, public=False, derive_state="queued",
                        mime=mime or None, meta=_source_meta(source_mtime))
        db.add(item)
        db.flush()
        save_text(db, item, "", "")
        rt.queue.add(db, item)
        db.commit()
        rt.queue.kick()
        d = _detail(db, tree, item, suggest_project=suggest)
        if on_conflict != "rename" and final != drive.clean_name(name or original):
            d.conflict = "renamed"
        return d

    @router.put("/{file_id}", response_model=FileOut)
    def update(file_id: int, body: FileUpdate, user: Editor, db: DB):
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        data = body.model_dump(exclude_unset=True)
        if data.keys() - {"tags", "remark"}:
            ports.guard_files([item])
        approval_id = None
        if data.keys() & {"public", "public_name"}:
            approval_id = rt.site.publish(db, user, item, data, path_str(tree, item.folder_id))
        if "name" in data:
            data["name"] = drive.unique_file_name(db, item.folder_id, drive.clean_name(data["name"]), exclude=item.id)
        if "tags" in data:
            data["tags"] = clean_tags(data["tags"])
        for k, v in data.items():
            setattr(item, k, v)
        item.updated_by = username(user)
        if {"name", "tags", "remark"} & data.keys():
            save_text(db, item)
        db.commit()
        db.refresh(item)
        out = file_out(item, tree)
        out.approval_id = approval_id
        return out

    @router.post("/move", status_code=204)
    def move(body: MoveIn, user: Editor, db: DB):
        tree = drive.load_tree(db, user)
        drive.get_folder(tree, body.target_id)
        ports.guard_folder(tree, body.target_id)
        ports.guard_files(alive(db, body.file_ids, tree) if body.file_ids else [])
        for fid in body.folder_ids:
            ports.guard_folder(tree, fid)
        moving = alive(db, body.file_ids, tree) if body.file_ids else []
        folders = [drive.get_folder(tree, fid) for fid in body.folder_ids]
        # 受限文件夹本身移到哪里都还是受限的；它外面的不受限子文件夹和文件不能借「移动」挪出受限范围
        drive.guard_leave_restricted(tree, user, [i.folder_id for i in moving] +
                                     [f.parent_id for f in folders if not drive.keeps_closed(tree, f)], body.target_id, T("verb.move"))
        guard, was = opened.Guard(db, user), [(i.folder_id, i) for i in moving]
        for item in moving:
            if item.folder_id != body.target_id:
                item.folder_id = body.target_id
                item.name = drive.unique_file_name(db, body.target_id, item.name, exclude=item.id)
                item.updated_by = username(user)
                db.flush()
        for fid in body.folder_ids:
            f = drive.get_folder(tree, fid)
            if body.target_id is not None and (body.target_id == f.id or body.target_id in tree.descendants(f.id)):
                raise HTTPException(400, i18n.local(T("move.self", name=f.name)))
            if f.parent_id != body.target_id:
                f.parent_id = body.target_id
                f.name = drive.unique_folder_name(db, body.target_id, f.name, exclude=f.id)
                db.flush()
                opened.unmark_inside(db, f.id)
        guard.check(was)
        db.commit()

    @router.delete("", status_code=204)
    def delete(ids: str, user: Deleter, db: DB, request: Request):
        """放进回收站：记录和磁盘文件都保留，可以恢复。不要二次验证（用户 2026-12-13：只有回收站里的永久删除要验）。
        只有 files:delete 的人只能删自己上传的；删别人的要 files:delete_any，并通知上传人。"""
        now = drive.utcnow()
        items = alive(db, parse_ids(ids), drive.load_tree(db, user))
        ports.guard_files(items)
        trashcare.check_owner(user, [i.created_by for i in items], T("own.files"))
        for item in items:
            item.deleted_at = now
            item.updated_by = username(user)
        trashcare.after_trash(db, user, items, request)
        db.commit()

    @router.post("/restore", status_code=204)
    def restore(user: Viewer, db: DB, request: Request, ids: str = "", folder_ids: str = ""):
        """从回收站恢复：看得到就能恢复（恢复不会丢东西）。原来的文件夹也被删了时恢复到根目录，受限文件夹里的不出受限范围；重名时自动加 (2)。"""
        tree = drive.load_tree(db, user)
        tree_all = drive.load_tree(db, user, include_trashed=True)
        names: list[str] = []
        guard, back = opened.Guard(db, user), []
        for fid in [int(x) for x in folder_ids.split(",") if x.strip()]:
            f = tree_all.folders.get(fid)
            if f is None or f.deleted_at is None:
                raise HTTPException(404, i18n.local(T("trash.folder")))
            if f.parent_id is not None and f.parent_id not in tree.folders:
                # 自己就是受限或私有的，放到根目录也还是
                f.parent_id = None if drive.keeps_closed(tree_all, f) else _restore_place(tree, tree_all, f.parent_id)
            f.deleted_at = None
            f.name = drive.unique_folder_name(db, f.parent_id, f.name, exclude=f.id)
            names.append(f.name + "/")
            db.flush()
            tree = drive.load_tree(db, user)
        for fid in [int(x) for x in ids.split(",") if x.strip()]:
            item = db.get(FileItem, fid)
            # 看不到原文件夹（受限、私有项目）就当不存在，不能借恢复把文件挪到根目录给所有人看
            if item is None or item.deleted_at is None or not tree_all.visible(item.folder_id):
                raise HTTPException(404, i18n.local(T("trash.file")))
            if not tree.visible(item.folder_id):  # 原文件夹自己也在回收站里
                item.folder_id = _restore_place(tree, tree_all, item.folder_id)
            item.deleted_at = None
            back.append((None, item))
            item.name = drive.unique_file_name(db, item.folder_id, item.name, exclude=item.id)
            item.updated_by = username(user)
            names.append(item.name)
            db.flush()
            ports.reindex(db, item)  # 在回收站里时检索可能已经把它去掉了
        guard.check(back)
        if names:
            rt.host.audit(db, user, "file.restore", T("names.items", names=names[:5], n=len(names)) if len(names) > 5 else T("names", names=names),
                  request=request)
        db.commit()

    @router.delete("/purge", status_code=204)
    def purge(user: Viewer, db: DB, request: Request, ids: str = "", folder_ids: str = ""):
        """彻底删除（仅超级管理员）：只删回收站里的。记录马上删掉，原文件再留几天才真删
        （trashcare.py），这期间还能从服务器上找回。"""
        require_admin(db, request, user, T("step.purge"))
        tree = drive.load_tree(db, user, include_trashed=True)
        for fid in [int(x) for x in folder_ids.split(",") if x.strip()]:
            f = tree.folders.get(fid)
            if f is None:
                raise HTTPException(404, i18n.local(T("trash.folder")))
            trashcare.see_all(db, tree, f, include_trashed=True)
            if f.deleted_at is None:
                raise HTTPException(400, i18n.local(T("purge.folder")))
            trashcare.purge_folder(db, f, username(user))
            rt.host.audit(db, user, "folder.purge", f.name)
            db.flush()
        for fid in [int(x) for x in ids.split(",") if x.strip()]:
            item = db.get(FileItem, fid)
            if item is None or not tree.visible(item.folder_id):
                raise HTTPException(404, i18n.local(T("trash.file")))
            if item.deleted_at is None:
                raise HTTPException(400, i18n.local(T("purge.file")))
            name = item.name
            trashcare.purge_file(db, item, username(user))
            rt.host.audit(db, user, "file.purge", name)
        db.commit()
