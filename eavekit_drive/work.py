"""吃内存的活交给 DriveHost.isolate，可能在子进程里做。子进程没有装网盘，要用的目录和设置随参数一起带过去。"""

from __future__ import annotations

import importlib
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Conf:
    files_dir: Path
    derived_dir: Path
    thumb_side: int
    preview_dpi: int
    preview_max_pages: int
    max_pixels: int = 50_000_000  # 要整张解码的图最多多少像素


_given: ContextVar[Conf | None] = ContextVar("drive_conf", default=None)


def conf() -> Conf:
    if (c := _given.get()) is not None:
        return c
    from .ports import rt, setting

    return Conf(rt.site.files_dir(), rt.site.derived_dir(), setting("thumb_side"), setting("preview_dpi"), setting("preview_max_pages"),
                setting("max_image_mp") * 1_000_000)


def resolve(target: str) -> Any:
    mod, _, name = target.partition(":")
    return getattr(importlib.import_module(mod), name)


def call(name: str, *args: Any, timeout: float = 600) -> Any:
    """做 derive.py 里的 name。"""
    from .ports import rt

    return rt.site.isolate("eavekit_drive.work:run", conf(), name, args, timeout=timeout)


def run(c: Conf, name: str, args: tuple[Any, ...]) -> Any:
    from . import derive

    token = _given.set(c)
    try:
        return getattr(derive, name)(*args)
    finally:
        _given.reset(token)
