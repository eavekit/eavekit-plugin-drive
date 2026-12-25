"""PDF 转 JPG（PyMuPDF）。逐页渲染、逐页写入，内存里同一时间只有一页位图。"""

from collections.abc import Iterable
from pathlib import Path

import pymupdf


def _render_pages(pdf_path: Path, dpi: int) -> Iterable[tuple[int, bytes]]:
    with pymupdf.open(pdf_path) as doc:
        for i, page in enumerate(doc, start=1):
            from .derive import safe_dpi

            pix = page.get_pixmap(dpi=safe_dpi(page, dpi))
            yield i, pix.tobytes("jpeg", jpg_quality=90)


def page_count(pdf_path: Path) -> int:
    with pymupdf.open(pdf_path) as doc:
        return doc.page_count


def _unique(name: str, used: set[str]) -> str:
    candidate, n = name, 2
    while candidate in used:
        candidate, n = f"{name}({n})", n + 1
    used.add(candidate)
    return candidate
