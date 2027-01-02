"""网盘里的音视频和网页：类型表、视频封面、网页正文。

服务器是 2c2g，不装 ffmpeg、不转码：
- 视频按原样在浏览器里播放，浏览器放不了的编码就下载到本机看；
- 视频封面由浏览器截一帧传上来（上传后或第一次打开详情时），存成和图片一样的 thumb.jpg / thumb.webp；
- 网页 HTML 和 SVG 在带 CSP 沙箱的独立地址里看，不跑脚本、拿不到后台登录令牌。
"""

import html
import io
import re
from typing import Any

from PIL import Image, ImageOps

from . import derive
from .imgutil import check_pixels, lqip
from .text import T, why
from .work import conf

VIDEO_EXTS = {"mp4", "m4v", "mov", "webm", "mkv", "avi"}
AUDIO_EXTS = {"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus"}
HTML_EXTS = {"html", "htm"}
# 程序和脚本：一律当下载给，哪怕系统 mimetypes 认成文本
PROGRAM_EXTS = {"exe", "msi", "apk", "bat", "cmd", "ps1", "vbs", "jar", "dll", "deb", "rpm", "dmg", "appimage", "iso"}
# 不同系统的 mimetypes 表不一样，精简镜像里可能缺，这里写死
MIME = {
    "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
    "mkv": "video/x-matroska", "avi": "video/x-msvideo",
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "aac": "audio/aac",
    "flac": "audio/flac", "ogg": "audio/ogg", "opus": "audio/ogg",
}
# 沙箱：不跑脚本、不同源、不连外网，只认内嵌的样式、图片和字体
SANDBOX_CSP = ("sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
               "font-src data:; media-src data:")
POSTER_MAX_BYTES = 3 * 1024 * 1024


def mime_of(ext: str) -> str | None:
    return MIME.get(ext)


def has_poster(item) -> bool:
    """视频的封面按内容存（换了新版本就没有了，等浏览器再截一帧），所以看磁盘上有没有，不记在 meta 里。"""
    return item.ext in VIDEO_EXTS and bool(item.sha256) and derive.thumb_path(item.sha256).is_file()


def save_poster(sha: str, data: bytes) -> str | None:
    """把浏览器截的一帧存成缩略图，返回模糊占位。不是图片时抛 ValueError。"""
    if len(data) > POSTER_MAX_BYTES:
        raise ValueError(T("poster.large"))
    side = conf().thumb_side
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError(T("poster.kind"))
            im.draft("RGB", (side * 2, side * 2))  # JPEG 按缩小比例解码
            check_pixels(im)
            im = ImageOps.exif_transpose(im).convert("RGB")
    except (OSError, SyntaxError, Image.DecompressionBombError) as e:
        raise ValueError(T("poster.bad", why=why(e))) from None
    im.thumbnail((side, side))
    derive._save_thumb(sha, im)
    return lqip(im)


def poster_meta(meta: dict[str, Any] | None, duration: float | None, width: int | None, height: int | None,
                lq: str | None) -> dict[str, Any]:
    m = dict(meta or {})
    if lq:
        m["lqip"] = lq
    if duration and 0 < duration < 360000:
        m["duration"] = round(float(duration), 1)
    if width and height and 0 < width < 20000 and 0 < height < 20000:
        m["video_size"] = [int(width), int(height)]
    return m


# 标签里不许再出现 <，每个正则都是一遍扫完：上传的网页可能全是没闭合的 <，按「找不到就从下一个再找」会是平方级
_DROP = re.compile(r"<(script|style|noscript|template)\b[^<>]*>|<!--", re.I)
_DROP_END = {k: re.compile(rf"</{k}\s*>", re.I) for k in ("script", "style", "noscript", "template")}
_DROP_END["!--"] = re.compile("-->")
_TAG = re.compile(r"<[^<>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|tr|h[1-6]|section|article|header|footer|table)\b[^<>]*>", re.I)
_SPACE = re.compile(r"[ \t\r\f\v\xa0\u3000]+")
_LINES = re.compile(r"\n\s*\n+")


def _drop_blocks(raw: str) -> str:
    """去掉脚本、样式和注释整段。没有结尾的原样留着，并记下这一种后面不会再有结尾，不用再找。"""
    out, pos, at, endless = [], 0, 0, set()
    while m := _DROP.search(raw, at):
        kind = (m[1] or "!--").lower()
        end = None if kind in endless else _DROP_END[kind].search(raw, m.end())
        if end is None:
            endless.add(kind)
            at = m.end()
            continue
        out.append(raw[pos:m.start()])
        pos = at = end.end()
    out.append(raw[pos:])
    return " ".join(out)


def html_text(raw: str) -> str:
    """网页去掉标签、脚本和样式，留正文给检索用。"""
    t = _drop_blocks(raw)
    t = _BLOCK.sub("\n", t)
    t = html.unescape(_TAG.sub(" ", t))
    t = _SPACE.sub(" ", t)
    return _LINES.sub("\n\n", "\n".join(x.strip() for x in t.split("\n"))).strip()
