"""files.photos 能力：网盘里的照片，给照片识别插件用。谁看得到和网盘一样，它不用知道网盘的表长什么样。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eavekit import i18n
from fastapi import HTTPException
from sqlalchemy import Select, func
from sqlalchemy.orm import Session

from . import derive, finding
from . import service as drive
from .models import FileItem
from .ports import rt
from .processing import save_text
from .text import T


class Photos:
    model = FileItem  # 有整数 id 和拍摄时间 taken_at

    # ---------------- 哪些照片 ----------------

    def takes(self, item: FileItem) -> bool:
        """这个文件算不算照片。"""
        return (item.ext or "").lower() in derive.IMAGE_EXTS

    def alive(self, stmt: Select) -> Select:
        """去掉回收站里的，不看权限。"""
        return stmt.where(FileItem.deleted_at.is_(None))

    def visible(self, db: Session, user: Any, stmt: Select) -> Select:
        """只留这个人看得到、没在回收站里的。"""
        return stmt.where(FileItem.id.in_(finding.visible(db, user)))

    def images(self, stmt: Select) -> Select:
        return stmt.where(func.lower(FileItem.ext).in_(sorted(derive.IMAGE_EXTS)))

    def in_folder(self, db: Session, user: Any, stmt: Select, folder: str, recursive: bool) -> Select:
        """folder 是编号，root 是最外层。没有或看不到抛 404。"""
        if folder == "root":
            return stmt if recursive else stmt.where(FileItem.folder_id.is_(None))
        if not folder.isdecimal():
            raise HTTPException(400, i18n.local(T("folder.number")))
        if recursive:
            return stmt.where(FileItem.id.in_(finding.within(db, user, int(folder))))
        drive.get_folder(drive.load_tree(db, user), int(folder))
        return stmt.where(FileItem.folder_id == int(folder))

    def search(self, db: Session, stmt: Select, q: str) -> Select:
        """按名字、标签、正文和图集里的地点、事件、场景找。人名不在里面。"""
        return drive.apply_search(db, stmt, q)[0]

    # ---------------- 长什么样 ----------------

    def show(self, item: FileItem) -> dict[str, Any]:
        meta = item.meta or {}
        return {"id": item.id, "name": item.name, "ext": item.ext, "taken_at": item.taken_at, "created_at": item.created_at, "width": item.width,
                "height": item.height, "preview_key": drive.sign(item.id), "lqip": meta.get("lqip"), "gps": meta.get("gps")}

    def sign(self, file_id: int) -> str:
        """缩略图地址里的签名。"""
        return drive.sign(file_id)

    def gps(self, item: FileItem) -> Any:
        return (item.meta or {}).get("gps")

    def path(self, db: Session, item: FileItem) -> Path:
        """原图在这台电脑上的位置，在本机识别时用。不在时抛 409 或 410。"""
        return rt.site.ensure_local(db, item)

    # ---------------- 识别的结果存回来，都不提交 ----------------

    def set_labels(self, db: Session, item: FileItem, labels: dict[str, Any]) -> None:
        """图集里的地点、事件、场景和人名。人名（people）只存着，不进检索，也不给前端。"""
        meta = dict(item.meta or {})
        if meta.get("gallery", {}) == labels:
            return
        if labels:
            meta["gallery"] = labels
        else:
            meta.pop("gallery", None)
        item.meta = meta
        save_text(db, item)

    def save_text(self, db: Session, item: FileItem, text: str, info: dict[str, Any]) -> None:
        """照片上认出来的字。空的是没有字，不盖掉已有的，只记一下做过了。"""
        item.meta = {**(item.meta or {}), "ocr": {**info, "at": drive.utcnow().isoformat(timespec="seconds")}}
        if text.strip():
            item.text_source = "ocr"
            save_text(db, item, text, "ocr")
