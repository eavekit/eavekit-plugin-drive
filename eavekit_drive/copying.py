"""复制网盘文件：新建一条记录，指向同一份内容，预览、文字都带过去，不重新处理。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from . import service as drive
from .models import FileItem, FileText
from .ports import rt
from .processing import save_text


def copy_item(db: Session, src: FileItem, folder_id: int | None, user: str) -> FileItem:
    meta = {k: v for k, v in (src.meta or {}).items() if k not in ("edited", "gallery")}  # 图集的归类跟着原来那张，副本由图集自己重新归
    item = FileItem(name=drive.unique_file_name(db, folder_id, src.name), file_type=src.file_type,
                    status=src.status, size=src.size, ext=src.ext, storage_path=src.storage_path, remark=src.remark,
                    created_by=user, folder_id=folder_id, sha256=src.sha256, version=1, tags=list(src.tags or []),
                    public=False, derive_state=src.derive_state, page_count=src.page_count, mime=src.mime, meta=meta,
                    width=src.width, height=src.height, taken_at=src.taken_at)
    rt.site.copied(src, item)
    db.add(item)
    db.flush()
    t = db.get(FileText, src.id)
    save_text(db, item, t.content if t else "", t.source if t else "")
    if src.derive_state != "done":
        rt.queue.add(db, item)
    return item
