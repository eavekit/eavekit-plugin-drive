"""files：公开文件夹、公开地址和剩余空间"""

import hashlib
import mimetypes

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select

from .. import media, opened, ports, space
from .. import service as drive
from ..models import FileItem
from ..ports import rt, setting
from ..schemas import FolderOut, OpenIn, OpenLook, SpaceOut
from ..text import T
from ._common import Guards, download_name
from .folders import folder_out
from .preview_api import inline_or_download

GONE = {"Cache-Control": "no-store"}
# 浏览器和 CDN 可以存，但每次都要回来问一句还能不能用，移出以后才会马上失效
FRESH = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def add(router: APIRouter, g: Guards) -> None:
    Publisher, Uploader, DB = g.Publisher, g.Uploader, g.DB

    def find(db, user, folder_id: int) -> tuple[drive.Tree, drive.Folder]:
        if not opened.on():
            raise HTTPException(409, i18n.local(T("open.site") if ports.opens_itself(rt.site) else T("open.off")))
        tree = drive.load_tree(db, user)
        return tree, drive.get_folder(tree, folder_id)

    @router.get("/space", response_model=SpaceOut)
    def space_now(_: Uploader, db: DB):
        """用了多少、上限多少、磁盘还剩多少，单位都是字节。"""
        return SpaceOut(used=space.used(db), quota=setting("quota_gb") * space.GB or None, free=rt.site.disk_free(), keep=setting("keep_free_mb") * space.MB)

    @router.get("/folders/{folder_id}/open", response_model=OpenLook)
    def look(folder_id: int, user: Publisher, db: DB):
        """设为公开之前看一眼会公开多少。"""
        tree, f = find(db, user, folder_id)
        all_ = drive.load_tree(db, None)
        inside = {f.id} | all_.descendants(f.id)
        shut = {i for i in inside if drive.restricted_root(all_, i) is not None}
        rows = db.execute(select(FileItem.ext, func.count()).where(FileItem.folder_id.in_(inside - shut), FileItem.deleted_at.is_(None)).group_by(FileItem.ext)).all()
        return OpenLook(files=sum(n for ext, n in rows if opened.shows(ext)), images=sum(n for ext, n in rows if ext in opened.IMAGES),
                        kept=sum(n for ext, n in rows if not opened.shows(ext)), folders=len(inside - shut) - 1, closed=f.id in shut)

    @router.put("/folders/{folder_id}/open", response_model=FolderOut)
    def set_open(folder_id: int, body: OpenIn, user: Publisher, db: DB):
        """设为公开或取消。取消时公开地址在返回之前就已失效。"""
        tree, f = find(db, user, folder_id) if body.open else (t := drive.load_tree(db, user), drive.get_folder(t, folder_id))
        ports.guard_folder(tree, f.id)
        if body.open != (f.open_at is not None):
            opened.mark(db, tree, f, user, body.open)
            rt.host.audit(db, user, "folder.open" if body.open else "folder.close", f.name)
            db.commit()
        return folder_out(f, opened.folders(tree))


def add_public(router: APIRouter, g: Guards) -> None:
    DB = g.DB

    @router.get("/open/{name}")
    def open_file(name: str, request: Request, db: DB):
        """公开文件夹里的文件。图片去掉附加信息后给出，加 -400、-800、-1600 和 .webp 是这么宽的 WebP。扩展名不核对。"""
        m = opened.NAME.fullmatch(name)
        item = db.scalar(select(FileItem).where(FileItem.link_key == m[1])) if m else None
        width = int(m[2]) if m and m[2] else None
        if item is None or not opened.is_open(db, item) or width and item.ext not in opened.IMAGES:
            raise HTTPException(404, i18n.local(T("file.none")), GONE)
        tag = f'"{hashlib.sha256(f"{item.sha256 or item.storage_path} {width} {item.ext}".encode()).hexdigest()[:32]}"'
        head = {**FRESH, "ETag": tag}
        if tag in [x.strip().removeprefix("W/") for x in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers=head)
        if item.ext in opened.IMAGES:
            kind = "webp" if width else opened.IMAGES[item.ext]
            try:
                p = opened.picture(db, item, width)
            except opened.Busy:
                raise HTTPException(503, i18n.local(T("open.busy")), {**GONE, "Retry-After": "5"}) from None
            if p is None:
                raise HTTPException(404, i18n.local(T("file.none")), GONE)
            return FileResponse(p, media_type="image/jpeg" if kind == "jpg" else f"image/{kind}", headers=head)
        src, title, ext = rt.site.wait_local(db, item), download_name(item), item.ext
        rt.host.release(db)  # 大文件要传很久，期间不占数据库连接
        if ext == "svg":  # 在 <img> 里照常显示，直接打开也不跑脚本
            return FileResponse(src, media_type="image/svg+xml", headers={**head, "Content-Security-Policy": media.SANDBOX_CSP})
        if (mimetypes.guess_type(title)[0] or "") != "application/pdf":  # 浏览器自带的 PDF 阅读器在沙盒里打不开
            head["Content-Security-Policy"] = media.SANDBOX_CSP
        return inline_or_download(src, title, head)
