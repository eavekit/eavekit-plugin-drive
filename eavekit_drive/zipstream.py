"""流式打包：边压边传，不在磁盘和内存里攒出整个 zip。网盘多文件下载、成果佐证包都用它。"""

import zipfile
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

# 本身已经压缩过的格式：打包时原样存，不再白费 CPU
STORED_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "heic", "mp4", "mov", "m4v", "mkv", "avi", "webm", "mp3", "m4a", "aac",
               "ogg", "flac", "zip", "rar", "7z", "gz", "tgz", "bz2", "xz", "docx", "xlsx", "pptx", "pdf", "apk", "exe", "iso"}
CHUNK = 1024 * 1024


class _Pipe:
    """zipfile 往这里写，生成器把写进来的字节交给响应。不支持 seek，zipfile 会用数据描述符，边压边传。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.pos = 0

    def write(self, b) -> int:
        self.buf += b
        self.pos += len(b)
        return len(b)

    def tell(self) -> int:
        return self.pos

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def stream(files: Iterable[tuple[str, Path | bytes]]):
    """逐个写进 zip，边压边产出字节。每项是（包里的路径，磁盘文件或现成的内容）。"""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w", allowZip64=True) as zf:
        for name, src in files:
            if isinstance(src, bytes):
                zf.writestr(zipfile.ZipInfo(name, datetime.now().timetuple()[:6]), src, zipfile.ZIP_DEFLATED)
                yield pipe.take()
                continue
            ext = Path(name).suffix.lower().lstrip(".")
            info = zipfile.ZipInfo.from_file(src, arcname=name)
            info.compress_type = zipfile.ZIP_STORED if ext in STORED_EXTS else zipfile.ZIP_DEFLATED
            with src.open("rb") as fh, zf.open(info, "w", force_zip64=True) as dst:
                while chunk := fh.read(CHUNK):
                    dst.write(chunk)
                    if len(pipe.buf) >= CHUNK:
                        yield pipe.take()
            yield pipe.take()
    yield pipe.take()
