"""files：列表与检索"""

from typing import Annotated

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select

from .. import opened as openly
from .. import service as drive
from ..models import FileItem, Folder
from ..ports import extensions, rt, setting
from ..schemas import FileOut, Page, TrashOut
from ..text import T
from ._common import Guards, alive, file_out, parse_ids

# ---------------- 列表与检索 ----------------


def _int(v: str) -> int:
    try:
        return int(v)
    except ValueError:
        raise HTTPException(400, i18n.local(T("folder.id"))) from None


def _hidden_folder_ids(db, tree: drive.Tree) -> list[int]:
    all_ids = set(db.scalars(select(Folder.id)).all())
    return sorted(all_ids - set(tree.folders))


def add(router: APIRouter, g: Guards) -> None:
    Viewer, DB = g.Viewer, g.DB

    @router.get("", response_model=Page[FileOut])
    def list_files(
        user: Viewer,
        db: DB,
        folder: str | None = Query(None, description="文件夹 id；root = 根目录；不传 = 全部"),  # i18n: 接口文档里用
        recursive: bool = False,
        q: str | None = Query(None, max_length=100, description="在名称、标签、备注、正文里搜"),  # i18n: 接口文档里用
        name: str | None = None,
        file_type: str | None = None,
        status: str | None = None,
        kind: str | None = Query(None, description="pdf / image / office / text / archive / video"),  # i18n: 接口文档里用
        tag: str | None = None,
        public: bool | None = None,
        opened: bool | None = Query(None, description="true 只列公开文件夹里的，给选图用"),  # i18n: 接口文档里用
        uploader: str | None = Query(None, max_length=64, description="上传人账号名"),  # i18n: 接口文档里用
        sort: str = Query("-created", pattern=r"^-?(created|name|size|taken)$"),
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=200)] = 20,
    ):
        tree = drive.load_tree(db, user)
        query = select(FileItem).where(FileItem.deleted_at.is_(None))
        if folder is not None:
            fid = None if folder == "root" else _int(folder)
            drive.get_folder(tree, fid)
            if recursive and fid is not None:
                query = query.where(FileItem.folder_id.in_(tree.descendants(fid) | {fid}))
            elif not recursive:
                query = query.where(FileItem.folder_id.is_(None) if fid is None else FileItem.folder_id == fid)
        # 受限文件夹、回收站里的文件夹：里面的文件不出现
        hidden = _hidden_folder_ids(db, tree)
        if hidden:
            query = query.where((FileItem.folder_id.is_(None)) | (FileItem.folder_id.not_in(hidden)))
        if name:
            query = query.where(FileItem.name.ilike(f"%{name}%"))
        if file_type:
            query = query.where(FileItem.file_type == file_type)
        if status:
            query = query.where(FileItem.status == status)
        if kind:
            if kind not in drive.EXT_GROUPS:
                raise HTTPException(400, i18n.local(T("kind.bad")))
            query = query.where(FileItem.ext.in_(drive.EXT_GROUPS[kind]))
        if tag:
            query = query.where(drive.has_tag(db, tag))
        if uploader:
            query = query.where(FileItem.created_by == uploader)
        if public is not None:
            query = query.where(FileItem.public.is_(True)) if public else query.where(FileItem.public.isnot(True))
        if opened is not None:
            now = openly.folders(tree) if openly.on() else set()
            query = query.where(FileItem.folder_id.in_(now) if opened else FileItem.folder_id.is_(None) | FileItem.folder_id.not_in(now))
        words: list[str] = []
        if q and q.strip():
            query, words = drive.apply_search(db, query, q, user)
        total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
        if not (q and q.strip()):
            col = {"created": FileItem.created_at, "name": FileItem.name, "size": FileItem.size,
                   "taken": FileItem.taken_at}[sort.lstrip("-")]
            query = query.order_by(col.desc() if sort.startswith("-") else col.asc(), FileItem.id.desc())
        rows = db.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()
        snips = drive.snippets(db, [r.id for r in rows], q or "", words) if words else {}
        items = [file_out(r, tree, snippet=snips.get(r.id, "") if words else None) for r in rows]
        return Page[FileOut](total=total, page=page, page_size=page_size, items=items)

    @router.get("/trash", response_model=TrashOut)
    def trash(user: Viewer, db: DB, page: int = 1, page_size: int = 200):
        """回收站：自己能看到的、被删除的文件夹和文件（只列最上层被删的那一级），按删除时间倒序分页。"""
        page, page_size = max(1, page), min(max(1, page_size), 500)
        tree_all = drive.load_tree(db, user, include_trashed=True)
        tree = drive.load_tree(db, user)
        folders = [f for f in tree_all.folders.values() if f.deleted_at is not None
                   and (f.parent_id is None or f.parent_id in tree.folders)]
        ids = [i for i, fid in db.execute(select(FileItem.id, FileItem.folder_id).where(FileItem.deleted_at.isnot(None))
                                          .order_by(FileItem.deleted_at.desc(), FileItem.id.desc())) if tree.visible(fid)]
        want = ids[(page - 1) * page_size: page * page_size]
        rows = {f.id: f for f in db.scalars(select(FileItem).where(FileItem.id.in_(want or [-1])))}
        return TrashOut(folders=folders if page == 1 else [], files=[file_out(rows[i], tree) for i in want if i in rows],
                        total=len(ids), page=page, page_size=page_size, keep_days=setting("trash_keep_days"))

    @router.get("/usage")
    def usage(ids: str, user: Viewer, db: DB):
        """删除前看一眼：这些文件有没有在别处用着，如网站上的文章、图片。返回 [{id, name, used_by}]，没被用的不列。"""
        items = alive(db, parse_ids(ids), drive.load_tree(db, user))
        used = rt.site.used_by(db, {i.id for i in items})
        return [{"id": i.id, "name": i.name, "used_by": used[i.id]} for i in items if used.get(i.id)]

    @router.get("/jobs")
    def job_summary(_: Viewer, db: DB):
        """后台处理队列概况：{种类: {状态: 数量}}。"""
        return rt.queue.summary(db)

    @router.get("/tags")
    def all_tags(user: Viewer, db: DB):
        """用过的标签和次数（给输入框联想用）。"""
        # 受限文件夹、私有项目里的标签不给看不到的人
        hidden = _hidden_folder_ids(db, drive.load_tree(db, user))
        seen = [FileItem.deleted_at.is_(None)]
        if hidden:
            seen.append(FileItem.folder_id.is_(None) | FileItem.folder_id.not_in(hidden))
        if db.get_bind().dialect.name == "postgresql":  # 在库里展开数，不把每个文件的标签都搬出来
            from sqlalchemy import func, text

            t = func.jsonb_array_elements_text(FileItem.tags).table_valued("value").alias("t")
            rows = db.execute(select(t.c.value, func.count()).select_from(FileItem).join(t, text("true"))
                              .where(*seen, FileItem.tags.is_not(None),
                                     func.jsonb_typeof(FileItem.tags) == "array")
                              .group_by(t.c.value).order_by(func.count().desc()).limit(200)).all()
            return [{"tag": k, "count": v} for k, v in rows]
        counts: dict[str, int] = {}
        for tags in db.scalars(select(FileItem.tags).where(*seen)):
            for t in tags or []:
                counts[t] = counts.get(t, 0) + 1
        return sorted(({"tag": k, "count": v} for k, v in counts.items()), key=lambda x: -x["count"])[:200]

    @router.get("/upload-rules")
    def upload_rules(_: Viewer):
        """允许上传的扩展名和单个文件上限（批量上传前先在浏览器里筛一遍，不用等一个个失败）。"""
        return {"extensions": sorted(extensions()), "max_mb": setting("max_upload_mb")}
