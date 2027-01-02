"""files：预览（签名鉴权）"""

import mimetypes
from pathlib import Path

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from .. import derive, media
from .. import service as drive
from ..models import FileItem
from ..ports import rt, setting
from ..text import T, why
from ._common import Guards, download_name

# ---------------- 预览（签名鉴权） ----------------

def _preview_item(db, file_id: int, k: str, purpose: str = "preview") -> FileItem:
    drive.check_sign(file_id, k, purpose)
    item = db.get(FileItem, file_id)
    if item is None or item.deleted_at is not None:  # 删了的文件旧签名立即失效
        raise HTTPException(404, i18n.local(T("file.none")))
    return item


CACHE = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
# 能在浏览器里直接打开的类型。其余（HTML、SVG、XML 等能带脚本的）一律按下载给：预览地址和后台同源，
# 登录令牌在 localStorage 里，成员上传一个 .html/.svg，管理员一点「预览」就会被读走令牌
INLINE_SAFE = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "application/pdf", "text/plain")


def inline_or_download(src: Path, filename: str, headers: dict[str, str]) -> FileResponse:
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext in media.PROGRAM_EXTS:
        return FileResponse(src, filename=filename, media_type="application/octet-stream", headers=headers)
    mime = media.mime_of(ext) or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if mime in INLINE_SAFE or mime.startswith(("video/", "audio/")):
        return FileResponse(src, filename=filename, media_type=mime, content_disposition_type="inline", headers=headers)
    if mime in ("text/html", "text/xml", "application/xhtml+xml", "application/xml"):
        return FileResponse(src, filename=filename, media_type="application/octet-stream", headers=headers)
    if mime.startswith("text/") or mime in ("application/json", "application/javascript"):
        # 文本类当纯文本显示（不解析 HTML、不执行脚本）
        return FileResponse(src, filename=filename, media_type="text/plain; charset=utf-8",
                            content_disposition_type="inline", headers=headers)
    return FileResponse(src, filename=filename, media_type="application/octet-stream", headers=headers)


def _wants_webp(request: Request) -> bool:
    # 浏览器给 <img> 发的 Accept 里有 image/webp 就给 WebP（同一地址两种格式，响应带 Vary: Accept）
    return "image/webp" in (request.headers.get("accept") or "")


def _picture(jpg: Path, request: Request) -> FileResponse:
    """衍生的 JPG 图：浏览器支持就换成旁边的 WebP（没有就现转一份缓存）。"""
    headers = {**CACHE, "Vary": "Accept"}
    if _wants_webp(request):
        w = derive.webp_sibling(jpg)
        if w is not None:
            return FileResponse(w, media_type="image/webp", headers=headers)
    return FileResponse(jpg, media_type="image/jpeg", headers=headers)


def _charset(src: Path) -> str:
    """老网页常是 GBK 又没写 meta charset：按 UTF-8 解不开就当 GB18030。"""
    with src.open("rb") as fh:
        head = fh.read(64 * 1024)
    try:
        head.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as e:
        return "utf-8" if e.start > len(head) - 4 else "gb18030"


def add(router: APIRouter, g: Guards) -> None:
    DB = g.DB

    @router.get("/{file_id}/thumb")
    def thumb(file_id: int, request: Request, db: DB, k: str = ""):
        item = _preview_item(db, file_id, k)
        if own := rt.site.own_thumb(item):
            return FileResponse(rt.site.wait_local(db, item), media_type=own[0], headers={**CACHE, **own[1]})
        p = derive.thumb_path(item.sha256) if item.sha256 else None
        if p is None or not p.is_file():
            raise HTTPException(404, i18n.local(T("thumb.wait")))
        return _picture(p, request)

    @router.get("/{file_id}/pages/{page}")
    def page_image(file_id: int, page: int, request: Request, db: DB, k: str = ""):
        """PDF 某一页的预览图（没生成过的现场生成并缓存）。"""
        item = _preview_item(db, file_id, k)
        if item.ext != "pdf":
            raise HTTPException(400, i18n.local(T("pdf.not")))
        if item.sha256 and derive.page_path(item.sha256, page, setting("preview_dpi")).is_file():
            return _picture(derive.page_path(item.sha256, page, setting("preview_dpi")), request)
        src = rt.site.wait_local(db, item)
        sha = item.sha256 or derive.sha256_of(src)
        rt.host.release(db)  # 渲染和排队期间不占数据库连接
        try:
            p = derive.preview_page(src, sha, page, setting("preview_dpi"))
        except derive.RenderBusy as e:
            raise HTTPException(429, i18n.local(why(e))) from None
        except ValueError as e:
            raise HTTPException(404, i18n.local(why(e))) from None
        except RuntimeError as e:
            raise HTTPException(400, i18n.local(T("pdf.bad", why=why(e)))) from None
        return _picture(p, request)

    @router.get("/{file_id}/view")
    def view(file_id: int, request: Request, db: DB, k: str = ""):
        """照片的预览大图（最长边 1600、WebP/JPG）：详情里默认看它，比原图小一个数量级。

        和原图一样要 raw 签名（只发给有 files:download 的人）；本来就不大的图、GIF 动图直接给原图。
        """
        item = _preview_item(db, file_id, k, "raw")
        if item.ext not in derive.IMAGE_EXTS:
            raise HTTPException(400, i18n.local(T("image.not")))
        src = rt.site.wait_local(db, item)
        if derive.view_passthrough(src, item.ext, item.width, item.height):
            return inline_or_download(src, download_name(item), CACHE)
        sha = item.sha256 or derive.sha256_of(src)
        webp = _wants_webp(request)
        try:
            p = derive.render_view(src, sha, webp)
        except (OSError, SyntaxError, ValueError) as e:  # ValueError 是像素太多
            raise HTTPException(400, i18n.local(T("image.bad", why=why(e)))) from None
        return FileResponse(p, media_type="image/webp" if webp else "image/jpeg", headers={**CACHE, "Vary": "Accept"})

    @router.get("/{file_id}/motion")
    def motion(file_id: int, db: DB, k: str = ""):
        """动态照片里的实况视频（MP4）。和原图一样要 raw 签名。"""
        item = _preview_item(db, file_id, k, "raw")
        if item.ext not in ("jpg", "jpeg"):
            raise HTTPException(400, i18n.local(T("motion.not")))
        src = rt.site.wait_local(db, item)
        n = derive.motion_len(src)
        if not n:
            raise HTTPException(404, i18n.local(T("motion.none")))
        p = derive.extract_motion(src, item.sha256 or derive.sha256_of(src), n)
        return FileResponse(p, media_type="video/mp4", headers=CACHE)

    @router.get("/{file_id}/raw")
    def raw(file_id: int, db: DB, k: str = ""):
        """在浏览器里直接打开（图片、PDF、视频、文本）。"""
        item = _preview_item(db, file_id, k, "raw")
        src = rt.site.wait_local(db, item)
        return inline_or_download(src, download_name(item), CACHE)

    @router.get("/{file_id}/sandbox")
    def sandbox(file_id: int, db: DB, k: str = ""):
        """网页和 SVG 的在线查看：CSP 沙箱，不跑脚本、不同源、不连外网，读不到后台的登录令牌。和原图一样要 raw 签名。"""
        item = _preview_item(db, file_id, k, "raw")
        if item.ext not in (*media.HTML_EXTS, "svg"):
            raise HTTPException(400, i18n.local(T("sandbox.only")))
        src = rt.site.wait_local(db, item)
        mime = "image/svg+xml" if item.ext == "svg" else "text/html; charset=" + _charset(src)
        return FileResponse(src, media_type=mime, content_disposition_type="inline", filename=download_name(item),
                            headers={**CACHE, "Content-Security-Policy": media.SANDBOX_CSP,
                                     "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin"})
