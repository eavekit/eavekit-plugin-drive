"""files：下载"""

import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from eavekit import i18n
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from .. import derive, pdf, work, zipstream
from .. import service as drive
from ..models import FileItem
from ..ports import rt, setting
from ..text import T, why
from ._common import Guards, alive, all_local, download_name, existing_path, log_download, parse_ids, temp_zip

# ---------------- 下载 ----------------


# 「转图片」一次最多渲染这么多页，再多请分批，免得一个请求占着两核跑好几分钟
MAX_JPG_PAGES = 120


def add(router: APIRouter, g: Guards) -> None:
    Downloader, DB = g.Downloader, g.DB

    @router.get("/download")
    def download(ids: str, user: Downloader, db: DB, request: Request):
        items = alive(db, parse_ids(ids), drive.load_tree(db, user))
        if len(items) == 1:
            item = items[0]
            path, name = existing_path(db, item), download_name(item)
            log_download(db, user, request, "file", items)
            return FileResponse(path, filename=name)
        paths = all_local(db, items)
        names: list[str] = []
        used: set[str] = set()
        for item in items:
            names.append(pdf._unique(download_name(item), used))
        log_download(db, user, request, "file", items)
        rt.host.release(db)  # 打包传输可能几分钟：期间不占数据库连接
        return StreamingResponse(zipstream.stream(list(zip(names, paths, strict=False))), media_type="application/zip",
                                 headers={"Content-Disposition": "attachment; filename*=utf-8''"
                                          + quote(i18n.local(T("zip.files", at=f"{datetime.now():%Y%m%d%H%M%S}")))})

    @router.get("/to-jpg")
    def to_jpg(ids: str, user: Downloader, db: DB, request: Request):
        """PDF 转 JPG：单个单页 PDF 返回 JPG；多页或多个文件返回 zip。页面图生成过的直接用缓存。"""
        items = alive(db, parse_ids(ids), drive.load_tree(db, user))
        not_pdf = [i.name for i in items if i.ext != "pdf"]
        if not_pdf:
            raise HTTPException(400, i18n.local(T("jpg.only", names=not_pdf)))
        dpi = setting("pdf_dpi")
        srcs = all_local(db, items)
        counts = [item.page_count or pdf.page_count(src) for item, src in zip(items, srcs, strict=False)]
        if sum(counts) > MAX_JPG_PAGES:
            raise HTTPException(400, i18n.local(T("jpg.many", most=MAX_JPG_PAGES, n=sum(counts))))
        log_download(db, user, request, "jpg", items)
        rt.host.release(db)  # 渲染可能要一两分钟：期间不占数据库连接
        try:
            pages: list[tuple[FileItem, list[Path]]] = []
            for item, src, n in zip(items, srcs, counts, strict=False):
                sha = item.sha256 or derive.sha256_of(src)
                # 放进子进程渲染：大幅面 PDF 撑爆内存时只杀子进程
                out = work.call("render_pages", str(src), sha, list(range(1, n + 1)), dpi)
                pages.append((item, [Path(p) for p in out]))
        except MemoryError:
            raise HTTPException(400, i18n.local(T("jpg.memory"))) from None
        except (RuntimeError, ValueError) as e:  # PyMuPDF 打不开时抛 RuntimeError 的子类
            raise HTTPException(400, i18n.local(T("pdf.bad", why=why(e)))) from None
        if len(pages) == 1 and len(pages[0][1]) == 1:
            fname = Path(download_name(items[0])).stem + ".jpg"
            return Response(pages[0][1][0].read_bytes(), media_type="image/jpeg",
                            headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(fname)}"})
        out = temp_zip()
        flat = len(pages) == 1
        used: set[str] = set()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as zf:
            for item, paths in pages:
                folder = pdf._unique(Path(download_name(item)).stem or "file", used)
                for i, p in enumerate(paths, start=1):
                    zf.write(p, arcname=f"{folder}_{i}.jpg" if flat else f"{folder}/{i}.jpg")
        stem = Path(download_name(items[0])).stem if flat else i18n.local(T("zip.images"))
        return FileResponse(out, filename=f"{stem}.zip", background=BackgroundTask(out.unlink, missing_ok=True))
