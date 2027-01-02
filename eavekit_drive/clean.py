"""去掉图片里的拍摄位置、设备、时间这些附加信息，给公开地址用。

不解码、不重新压缩：照格式一段一段地抄，只抄显示要用的，所以画质不变，再大的图也不占内存。认不全的格式一律报错，不原样放出去。
旋转方向也记在附加信息里，单独留下，不然竖拍的照片会横过来。
"""

from __future__ import annotations

import mmap
import re
import zlib
from pathlib import Path
from typing import BinaryIO

from PIL import Image

PNG = b"\x89PNG\r\n\x1a\n"
# 显示要用的段：量化表、霍夫曼表、算术编码、尺寸、重启间隔
_JPEG_KEEP = {0xDB, 0xC4, 0xCC, 0xDD, 0xDC, *(x for x in range(0xC0, 0xD0) if x not in (0xC4, 0xC8, 0xCC))}
_JPEG_MARK = re.compile(rb"\xff+[^\x00\xff\xd0-\xd7]")
_PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"cICP", b"sBIT", b"bKGD", b"pHYs", b"acTL", b"fcTL", b"fdAT"}
_WEBP_KEEP = {b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}


def strip(src: Path, out: BinaryIO) -> None:
    """抄一份干净的。不是 JPG、PNG、WebP、GIF，或者格式坏了，抛 ValueError。"""
    with src.open("rb") as fh:
        try:
            m = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # 空文件
            raise ValueError("空文件") from None  # i18n: 只记日志
        with m:
            write = {b"\xff\xd8": _jpeg, b"\x89P": _png, b"RI": _webp, b"GI": _gif}.get(m[:2])
            if write is None:
                raise ValueError("不是能处理的图片")  # i18n: 只记日志
            write(m, out, _turn(src) if write is not _gif else 1)


def _turn(src: Path) -> int:
    """要怎么转才是正的，1 是不用转。"""
    try:
        with Image.open(src, formats=("JPEG", "PNG", "WEBP")) as im:
            n = im.getexif().get(0x0112)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError("图片打不开") from e  # i18n: 只记日志
    return n if isinstance(n, int) and 2 <= n <= 8 else 1


def _tiff(turn: int) -> bytes:
    """只写了旋转方向的 EXIF。"""
    return b"II*\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0" + bytes([turn]) + b"\0\0\0\0\0\0\0"


def _need(ok: object) -> None:
    if not ok:
        raise ValueError("图片格式不完整")  # i18n: 只记日志


def _jpeg(m: mmap.mmap, out: BinaryIO, turn: int) -> None:
    out.write(b"\xff\xd8")
    at, size, told, frame, scan = 2, len(m), turn == 1, False, False
    while True:
        while at < size - 1 and m[at] == 0xFF == m[at + 1]:
            at += 1
        _need(at + 2 <= size and m[at] == 0xFF)
        mark = m[at + 1]
        if mark == 0xD9:  # 到这里图就完了。后面接着的实况视频、第二张图不要
            _need(frame and scan)
            out.write(b"\xff\xd9")
            return
        n = int.from_bytes(m[at + 2:at + 4])
        end = at + 2 + n
        _need(n >= 2 and end <= size)
        part = m[at:end] if mark != 0xDA else b""
        if mark == 0xE0 and part[4:9] == b"JFIF\0" and n >= 16:
            out.write(b"\xff\xe0\0\x10" + part[4:16] + b"\0\0")  # 里面的小图不要
        if not told and mark != 0xE0:
            exif = b"Exif\0\0" + _tiff(turn)
            out.write(b"\xff\xe1" + (len(exif) + 2).to_bytes(2) + exif)
            told = True
        if mark in _JPEG_KEEP or mark == 0xE2 and part[4:16] == b"ICC_PROFILE\0":
            frame |= 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xCC)
            out.write(part)
        elif mark == 0xEE and part[4:9] == b"Adobe" and n >= 14:  # 颜色怎么算记在这里
            out.write(b"\xff\xee\0\x0e" + part[4:16])
        elif mark == 0xDA:
            scan = True
            stop = _JPEG_MARK.search(m, end)
            _need(stop)  # 没有结尾的是传坏了的
            out.write(m[at:stop.start()])
            end = stop.start()
        at = end


def _png(m: mmap.mmap, out: BinaryIO, turn: int) -> None:
    _need(m[:8] == PNG and m[12:16] == b"IHDR")
    out.write(PNG)
    at = 8
    while True:
        n = int.from_bytes(m[at:at + 4])
        kind, end = m[at + 4:at + 8], at + 12 + n
        _need(len(kind) == 4 and end <= len(m))
        if kind in _PNG_KEEP:
            out.write(m[at:end])
        if kind == b"IHDR" and turn != 1:
            body = b"eXIf" + _tiff(turn)
            out.write((len(body) - 4).to_bytes(4) + body + zlib.crc32(body).to_bytes(4))
        if kind == b"IEND":
            return
        at = end


def _webp(m: mmap.mmap, out: BinaryIO, turn: int) -> None:
    _need(m[:4] == b"RIFF" and m[8:12] == b"WEBP")
    stop = 8 + int.from_bytes(m[4:8], "little")
    _need(stop <= len(m))
    parts, at, seen = [], 12, False
    while at + 8 <= stop:
        kind, n = m[at:at + 4], int.from_bytes(m[at + 4:at + 8], "little")
        end = at + 8 + n + n % 2
        _need(at + 8 + n <= stop)
        if kind == b"VP8X":
            flags = m[at + 8] & ~0x0C | (0x08 if turn != 1 else 0)  # 0x08 有 EXIF，0x04 有 XMP
            parts.append((at, at + 8, bytes([flags]), at + 9, end))
        elif kind in _WEBP_KEEP:
            parts.append((at, end, b"", end, end))
            seen |= kind in (b"VP8 ", b"VP8L", b"ANMF")
        at = end
    _need(seen)
    exif = b""
    if turn != 1:
        body = _tiff(turn)
        exif = b"EXIF" + len(body).to_bytes(4, "little") + body
    total = sum(b - a + len(x) + d - c for a, b, x, c, d in parts) + len(exif)
    out.write(b"RIFF" + (total + 4).to_bytes(4, "little") + b"WEBP")
    for a, b, x, c, d in parts:
        out.write(m[a:b] + x + m[c:d])
    out.write(exif)


def _gif(m: mmap.mmap, out: BinaryIO, _: int) -> None:
    _need(m[:6] in (b"GIF87a", b"GIF89a") and len(m) > 13)
    table = lambda flags: 3 << (flags & 7) + 1 if flags & 0x80 else 0  # noqa: E731

    def blocks(at: int) -> int:
        while True:
            _need(at < len(m))
            n = m[at]
            at += 1 + n
            if not n:
                return at

    at = 13 + table(m[10])
    out.write(m[:at])
    while True:
        _need(at < len(m))
        kind = m[at]
        if kind == 0x3B:
            out.write(b";")
            return
        if kind == 0x21:
            end = blocks(at + 2)
            # 要的是每帧的停留时间和循环次数。说明文字和别的程序塞进来的不要
            if m[at + 1] == 0xF9 or m[at + 1] == 0xFF and m[at + 3:at + 14] in (b"NETSCAPE2.0", b"ANIMEXTS1.0"):
                out.write(m[at:end])
        else:
            _need(kind == 0x2C and at + 10 <= len(m))
            end = blocks(at + 11 + table(m[at + 9]))
            out.write(m[at:end])
        at = end
