"""图片小工具（网盘缩略图和站点的图片共用）。"""

import base64
import io

from PIL import Image

from .text import T

LQIP_SIDE = 20
# 在接口进程里直接解码的图片最多这么多像素：RGBA 一份约 64MB，加上旋转、转色的副本仍在容器内存里放得下
MAX_INLINE_PIXELS = 16_000_000


def check_pixels(img: Image.Image, limit: int = MAX_INLINE_PIXELS) -> None:
    """解码之前按宽高拦下超大图，超了抛 ValueError。

    几百 KB 的 PNG 可以解出上亿像素，字节数上限拦不住；Pillow 自己的 MAX_IMAGE_PIXELS 要超过两倍才报错。
    要在 Image.open 之后、碰到像素（load、convert、exif_transpose、thumbnail）之前调用。
    JPEG 先 draft 降采样再调，手机原图就不会被误拦。
    """
    w, h = img.size
    if w * h > limit:
        raise ValueError(T("pixels.many", w=w, h=h, most=limit))


def flatten(img: Image.Image) -> Image.Image:
    """透明底铺白再转 RGB（直接 convert 会把透明变成黑底）。"""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def lqip(img: Image.Image) -> str:
    """模糊占位（LQIP）：20 像素见方以内的小 WebP 的 data: URI，一两百字节；前端放大加模糊铺在真图下面。"""
    im = flatten(img)
    im.thumbnail((LQIP_SIDE, LQIP_SIDE))
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=40, method=6)
    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()
