"""衍生文件：缩略图、PDF 页面图、文字提取、照片 EXIF。

都按内容的 SHA-256 存在 DriveHost.derived_dir 的 <前两位>/<sha>/ 下：
    thumb.jpg            缩略图（PDF 取第一页）
    thumb.webp           同一张缩略图的 WebP（浏览器支持就给它，小 30% 左右；没有时按需从 thumb.jpg 转）
    motion.mp4           动态照片（实况）里嵌的短视频，按需从原图尾部切出来
    view.webp / view.jpg 照片的「预览大图」：最长边 view_side，详情里先看它，原图要点「看原图」（按需生成）
    p<dpi>/<页码>.jpg     页面图（预览用低分辨率；下载「转图片」用 pdf_dpi，按需生成后缓存；.webp 同上）
相同内容的文件共用一份衍生文件。目录可以整个删掉，后台会按需重建。

模糊占位（LQIP）：缩略图再缩到 LQIP_SIDE 像素的小 WebP，base64 存进 files.meta.lqip，列表接口直接带上，
前端先把它当背景铺着（CSS 模糊），真图加载好再盖上去；弱网下不会一片空白。

这里只放「轻活」：一次只处理一页，内存里同时只有一页位图，适合 2c2g 服务器的低优先级线程。
OCR、人脸这些重活不在这里，站点另做，见 README.md。
"""

import hashlib
import io
import logging
import re
import secrets
import shutil
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eavekit.words import terms as textindex
from PIL import ExifTags, Image, ImageOps

from . import storage
from .imgutil import check_pixels, lqip
from .imgutil import flatten as _flatten
from .text import T
from .work import call, conf

if TYPE_CHECKING:  # PyMuPDF 加载后占约 30 MB，用到时才导入
    import pymupdf

log = logging.getLogger(__name__)

IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp"}
PLAIN_EXTS = {"txt", "md", "csv"}
OFFICE_EXTS = {"docx", "pptx", "xlsx"}
MAX_TEXT_CHARS = 500_000
# 平均每页少于这么多字，认为是扫描件，需要 OCR
MIN_LAYER_CHARS_PER_PAGE = 20

Image.MAX_IMAGE_PIXELS = 120_000_000  # 防止解压炸弹；1.2 亿像素足够相机原图
# PDF 一页渲染出来的像素上限：A0 海报按 300dpi 是 1.4 亿像素、四百多 MB，超了就按比例降 dpi
MAX_RENDER_PIXELS = 40_000_000
MAX_THUMB_PIXELS = 4_000_000


def safe_dpi(page: "pymupdf.Page", dpi: int, cap: int = MAX_RENDER_PIXELS) -> int:
    """按页面尺寸把 dpi 降到渲染结果不超过 cap 像素。"""
    w, h = page.rect.width / 72 * dpi, page.rect.height / 72 * dpi
    if w * h <= cap:
        return dpi
    return max(1, int(dpi * (cap / (w * h)) ** 0.5))


def sha256_of(path: str | Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def derived_dir(sha: str) -> Path:
    return conf().derived_dir / sha[:2] / sha


def drop(sha: str) -> None:
    """只删本模块自己做的：目录下的文件和页面图。别的子目录是站点放的，例如人脸小图，由放的一方删。"""
    home = derived_dir(sha)
    for p in home.glob("*"):
        if p.is_dir() and not p.is_symlink():
            if re.fullmatch(r"p\d+", p.name):
                shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    try:
        home.rmdir()
    except OSError:  # 还有别人的东西，或者本来就没有
        pass


def thumb_path(sha: str) -> Path:
    return derived_dir(sha) / "thumb.jpg"


def page_path(sha: str, page: int, dpi: int) -> Path:
    return derived_dir(sha) / f"p{dpi}" / f"{page}.jpg"


def motion_path(sha: str) -> Path:
    return derived_dir(sha) / "motion.mp4"


_MOTION_RE = re.compile(rb'(?:MicroVideoOffset="(\d+)"|Item:Semantic="MotionPhoto"[^>]*?Item:Length="(\d+)"|Item:Length="(\d+)"[^>]*?Item:Semantic="MotionPhoto")')


def motion_len(src: Path) -> int:
    """动态照片：谷歌、小米、三星通用的实况格式，JPG 尾部接一段 MP4，XMP 里写着视频长度。不是就返回 0。"""
    try:
        size = src.stat().st_size
        with src.open("rb") as fh:
            head = fh.read(256 * 1024)
            if not head.startswith(b"\xff\xd8"):
                return 0
            m = _MOTION_RE.search(head)
            if not m:
                return 0
            n = int(next(g for g in m.groups() if g))
            if not 0 < n < size:
                return 0
            fh.seek(size - n + 4)
            return n if fh.read(4) == b"ftyp" else 0
    except (OSError, ValueError):
        return 0


def extract_motion(src: Path, sha: str, n: int) -> Path:
    dest = motion_path(sha)
    if not dest.is_file():
        tmp = _tmp(dest)
        with src.open("rb") as fh, tmp.open("wb") as out:  # n 是照片自己写的，最大接近文件大小，不能整段读进内存
            fh.seek(src.stat().st_size - n)
            shutil.copyfileobj(fh, out, 1024 * 1024)
        tmp.replace(dest)
    return dest


def view_path(sha: str, webp: bool) -> Path:
    return derived_dir(sha) / ("view.webp" if webp else "view.jpg")


# 预览大图的最长边：1600 在 2K 屏的抽屉里足够清楚，一张手机照片从几 MB 降到两三百 KB
VIEW_SIDE = 1600
# 原图不超过这个大小、边长也不超过 VIEW_SIDE 时，预览大图直接给原图（再压也省不了多少）
VIEW_PASS_BYTES = 400 * 1024


def _tmp(dest: Path) -> Path:
    """临时文件名带随机后缀：同一张图同时首次生成时，各写各的，后换上的盖掉先换上的。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.tmp")


def _atomic_write(dest: Path, data: bytes) -> None:
    tmp = _tmp(dest)
    tmp.write_bytes(data)
    tmp.replace(dest)


def _jpeg(img: Image.Image, quality: int = 85) -> bytes:
    if img.mode not in ("RGB", "L"):
        img = _flatten(img)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def _webp(img: Image.Image, quality: int = 78) -> bytes:
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if img.mode in ("LA", "P") and ("transparency" in img.info or img.mode == "LA") else "RGB")
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=quality, method=4)
    return buf.getvalue()


def _save_thumb(sha: str, img: Image.Image) -> None:
    """缩略图同时存 JPG（兼容老浏览器、下载打包）和 WebP。"""
    _atomic_write(thumb_path(sha), _jpeg(img))
    _atomic_write(thumb_path(sha).with_suffix(".webp"), _webp(_flatten(img)))


def webp_sibling(jpg: Path) -> Path | None:
    """给已有的 JPG 衍生图（缩略图、页面图）配一份 WebP，缓存在旁边；转不了返回 None（调用方回退给 JPG）。"""
    out = jpg.with_suffix(".webp")
    if out.is_file():
        return out
    if not jpg.is_file():
        return None
    try:
        with Image.open(jpg) as im:
            check_pixels(im)  # 大幅面 PDF 的页面图有几千万像素，在接口进程里解码太占内存，照旧给 JPG
            _atomic_write(out, _webp(im, 76))
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        log.warning("转 WebP 失败 %s：%s", jpg, e)
        return None
    return out


def render_view(src: Path, sha: str, webp: bool) -> Path:
    """照片的预览大图（最长边 VIEW_SIDE），按需生成后缓存。GIF 动图不处理（调用方直接给原图）。"""
    out = view_path(sha, webp)
    if out.is_file():
        return out
    return Path(call("_render_view", str(src), sha, webp, timeout=120))


def _render_view(src: str, sha: str, webp: bool) -> str:
    out = view_path(sha, webp)
    with Image.open(src) as img:
        img.draft("RGB", (VIEW_SIDE, VIEW_SIDE))
        check_pixels(img, conf().max_pixels)
        im = ImageOps.exif_transpose(img)
        im.thumbnail((VIEW_SIDE, VIEW_SIDE), Image.Resampling.LANCZOS)
        _atomic_write(out, _webp(im, 80) if webp else _jpeg(_flatten(im), 84))
    return str(out)


def open_picture(src: str, dest: str, width: int) -> None:
    """公开地址用的：width 是多宽的 WebP，0 是原尺寸的 PNG。附加信息都不带。"""
    with Image.open(src, formats=("JPEG", "PNG", "WEBP", "GIF", "BMP")) as img:
        if width:
            img.draft("RGB", (width * 2, width * 2))
        check_pixels(img, conf().max_pixels)
        icc, im = img.info.get("icc_profile"), ImageOps.exif_transpose(img)
        if width:
            im.thumbnail((width, 16000), Image.Resampling.LANCZOS)  # WebP 一边最长 16383
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if im.mode in ("LA", "PA") or "transparency" in im.info else "RGB")
        im.info = {}
        im.save(dest, "WEBP" if width else "PNG", quality=80, method=4, icc_profile=icc if icc and img.mode in ("RGB", "RGBA", "P") else None)


def view_passthrough(src: Path, ext: str, width: int | None, height: int | None) -> bool:
    """这张图不用另做预览大图，直接给原图就行。"""
    if ext == "gif":
        return True
    small_side = bool(width and height and max(width, height) <= VIEW_SIDE)
    try:
        return small_side and src.stat().st_size <= VIEW_PASS_BYTES
    except OSError:
        return False


# ---------------- PDF ----------------

def render_page(src: Path, sha: str, page: int, dpi: int) -> Path:
    """生成（或直接返回已缓存的）某一页的 JPG。page 从 1 开始。"""
    out = page_path(sha, page, dpi)
    if out.is_file():
        return out
    import pymupdf

    with pymupdf.open(src) as doc:
        if not 1 <= page <= doc.page_count:
            raise ValueError(T("page.range", n=doc.page_count))
        pg = doc[page - 1]
        pix = pg.get_pixmap(dpi=safe_dpi(pg, dpi))
        _atomic_write(out, pix.tobytes("jpeg", jpg_quality=85 if dpi < 200 else 90))
    return out


PAGE_TIMEOUT = 20
# 同时只渲染一页：子进程也算在容器的 512MB 里。排队最多等 PAGE_WAIT 秒
PAGE_WAIT = 15
PAGE_RETRY = 600
_page_slot = threading.BoundedSemaphore(1)
_bad_pdfs: dict[str, float] = {}  # 渲染超时或内存不够的 PDF：内容 sha → 什么时候可以再试


class RenderBusy(RuntimeError):
    """别的页面正在渲染，稍后再试。"""


def preview_page(src: Path, sha: str, page: int, dpi: int) -> Path:
    """详情里看的某一页，没预生成过的放进子进程现做。

    PyMuPDF 渲染时一直占着 GIL，几 KB 的嵌套图形就能渲染几十分钟；在接口进程里做，整个后台都会停住。"""
    out = page_path(sha, page, dpi)
    if out.is_file():
        return out
    if _bad_pdfs.get(sha, 0) > time.monotonic():
        raise RuntimeError(T("pdf.complex"))
    if not _page_slot.acquire(timeout=PAGE_WAIT):
        raise RenderBusy(T("page.busy"))
    try:
        if _bad_pdfs.get(sha, 0) > time.monotonic():  # 排队时前一页已经失败
            raise RuntimeError(T("pdf.complex"))
        return Path(call("render_pages", str(src), sha, [page], dpi, timeout=PAGE_TIMEOUT)[0])
    except (TimeoutError, MemoryError):
        now = time.monotonic()
        for k in [k for k, t in _bad_pdfs.items() if t <= now]:
            del _bad_pdfs[k]
        _bad_pdfs[sha] = now + PAGE_RETRY
        raise RuntimeError(T("pdf.complex")) from None
    finally:
        _page_slot.release()


def render_pages(src: str, sha: str, pages: list[int], dpi: int) -> list[str]:
    """批量生成页面图（转图片用，经 work.call 调用）。返回路径。"""
    return [str(render_page(Path(src), sha, i, dpi)) for i in pages]


def _pdf(src: Path, sha: str) -> dict[str, Any]:
    s = conf()
    texts: list[str] = []
    ph = None
    import pymupdf

    with pymupdf.open(src) as doc:
        pages = doc.page_count
        total = 0
        for page in doc:
            if total < MAX_TEXT_CHARS:
                t = page.get_text("text") or ""
                texts.append(t)
                total += len(t)
        if pages:
            pix = doc[0].get_pixmap(dpi=safe_dpi(doc[0], 72, MAX_THUMB_PIXELS))
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples) if pix.n < 4 else \
                Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
            # 缩略图用 72dpi 渲染再缩，A4 约 595×842，够 480 边长
            img.thumbnail((s.thumb_side, s.thumb_side))
            _save_thumb(sha, img)
            ph = lqip(img)
    # 预览页面图：前 N 页先生成好，其余页面打开时再生成
    for i in range(1, min(pages, s.preview_max_pages) + 1):
        render_page(src, sha, i, s.preview_dpi)
    content = "\n".join(texts)
    dense = len(re.sub(r"\s+", "", content)) >= MIN_LAYER_CHARS_PER_PAGE * max(pages, 1)
    return {"page_count": pages, "text": content if dense else content.strip(),
            "text_source": "layer" if dense else "none", "meta": {"lqip": ph} if ph else {}}


# ---------------- 图片 ----------------

_EXIF_TAGS = {v: k for k, v in ExifTags.TAGS.items()}


def _gps_deg(v: Any) -> float:
    d, m, s = (float(x) for x in v)
    return d + m / 60 + s / 3600


def _exif(img: Image.Image) -> tuple[dict[str, Any], datetime | None]:
    meta: dict[str, Any] = {}
    taken: datetime | None = None
    try:
        exif = img.getexif()
    except Exception:  # noqa: BLE001
        return meta, None
    if not exif:
        return meta, None
    ifd = exif.get_ifd(ExifTags.IFD.Exif)
    raw = ifd.get(_EXIF_TAGS["DateTimeOriginal"]) or exif.get(_EXIF_TAGS["DateTime"])
    if isinstance(raw, str):
        try:
            # EXIF 时间没有时区，按北京时间理解
            local = datetime.strptime(raw.strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone(timedelta(hours=8)))
            meta["taken_at"] = local.isoformat()
            taken = local.astimezone(UTC)
        except ValueError:
            pass
    for key in ("Make", "Model"):
        v = exif.get(_EXIF_TAGS[key])
        if isinstance(v, str) and v.strip():
            meta[key.lower()] = v.strip()[:60]
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    try:
        if gps and 2 in gps and 4 in gps:
            lat, lon = _gps_deg(gps[2]), _gps_deg(gps[4])
            if gps.get(1) == "S":
                lat = -lat
            if gps.get(3) == "W":
                lon = -lon
            if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
                meta["gps"] = [round(lat, 6), round(lon, 6)]
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return meta, taken


def _image(src: Path, sha: str) -> dict[str, Any]:
    s = conf()
    with Image.open(src) as img:
        meta, taken = _exif(img)
        w, h = img.size
        if img.getexif().get(0x0112) in (5, 6, 7, 8):  # 竖拍：EXIF 里要求旋转 90°
            w, h = h, w
        img.draft("RGB", (s.thumb_side * 2, s.thumb_side * 2))  # JPEG 直接按缩小比例解码，省内存
        if img.width * img.height <= s.max_pixels:  # 超过的不做缩略图，照样能下载
            im = ImageOps.exif_transpose(img)
            im.thumbnail((s.thumb_side, s.thumb_side))
            _save_thumb(sha, im)
            meta["lqip"] = lqip(im)
    n = motion_len(src)
    if n:
        meta["motion"] = n
    return {"width": w, "height": h, "meta": meta, "taken_at": taken, "text": "", "text_source": ""}


# ---------------- 文字 ----------------

def _plain(src: Path) -> str:
    with src.open("rb") as fh:
        data = fh.read(MAX_TEXT_CHARS * 3)
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "ignore")


_OFFICE_PARTS = {
    "docx": re.compile(r"^word/(document|header\d*|footer\d*|footnotes)\.xml$"),
    "pptx": re.compile(r"^ppt/slides/slide\d+\.xml$"),
    "xlsx": re.compile(r"^xl/sharedStrings\.xml$"),
}


def _office(src: Path, ext: str) -> str:
    pat = _OFFICE_PARTS[ext]
    out: list[str] = []
    total = 0
    with zipfile.ZipFile(src) as zf:
        for info in zf.infolist():
            if not pat.match(info.filename) or info.file_size > 50 * 1024 * 1024:
                continue
            xml = zf.read(info).decode("utf-8", "ignore")
            # 段落、换行变成换行，其余标签去掉
            xml = re.sub(r"</(w:p|a:p|si)>|<w:br/>", "\n", xml)
            t = re.sub(r"<[^<>]+>", "", xml)
            t = re.sub(r"&lt;", "<", re.sub(r"&gt;", ">", re.sub(r"&amp;", "&", t)))
            out.append(t)
            total += len(t)
            if total > MAX_TEXT_CHARS:
                break
    return "\n".join(out)


# ---------------- 入口 ----------------

def derive(storage_path: str, ext: str, sha: str | None) -> dict[str, Any]:
    """处理一个文件，返回要写回数据库的字段（sha256、page_count、width、height、meta、taken_at、text、text_source）。"""
    src = storage.resolve(storage_path)
    if not src.is_file():
        raise FileNotFoundError(T("disk.none", path=storage_path))
    sha = sha or sha256_of(src)
    out: dict[str, Any] = {"sha256": sha}
    if ext == "pdf":
        out.update(_pdf(src, sha))
    elif ext in IMAGE_EXTS:
        out.update(_image(src, sha))
    elif ext in PLAIN_EXTS:
        out.update(text=_plain(src)[:MAX_TEXT_CHARS], text_source="plain")
    elif ext in ("html", "htm"):
        from .media import html_text  # media 引用本模块，这里晚一点导入

        out.update(text=html_text(_plain(src))[:MAX_TEXT_CHARS], text_source="plain")
    elif ext in OFFICE_EXTS:
        try:
            out.update(text=_office(src, ext)[:MAX_TEXT_CHARS], text_source="office")
        except zipfile.BadZipFile:
            out.update(text="", text_source="")
    else:
        out.update(text="", text_source="")
    out["text"] = (out.get("text") or "").replace("\x00", "")
    return out


def index_terms(name: str, tags: list[str] | None, remark: str | None, text: str,
                fields: dict[str, Any] | None = None) -> str:
    extra = " ".join(str(v) if not isinstance(v, list) else " ".join(v) for v in (fields or {}).values())
    # 开头的 0py 标记表示带了正文的拼音词，拼音词放最后（见 pyindex.content_terms）
    from . import pyindex

    regular = textindex.index_text(name, " ".join(tags or []), remark or "", extra, text)
    return " ".join(x for x in (pyindex.PY_MARK, regular, pyindex.content_terms(remark, extra, text)) if x)
