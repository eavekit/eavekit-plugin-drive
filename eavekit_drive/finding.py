"""把文件登记给检索插件，和别处提到文件时给出名字、链接。没装检索也不影响网盘自己的搜索。"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from eavekit import Shown
from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from . import service as drive
from .models import FileItem, FileText
from .ports import can, rt
from .text import T


@dataclass(frozen=True)
class Text:
    """检索要的样子，和 eavekit_search.api 的一样，不引用它，没装检索时也能开。"""

    title: str
    body: str
    at: datetime | None
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    read: Any
    visible: Any
    every: Any
    within: Any
    aside: Any
    open: bool = False


def visible(db: Session, user: Any) -> Select:
    """这个人看得到、没在回收站里的。"""
    ids = select(FileItem.id).where(FileItem.deleted_at.is_(None))
    if not can(user, "files:view"):
        return ids.where(FileItem.id.is_(None))
    folders = drive.load_tree(db, user).folders
    return ids.where(or_(FileItem.folder_id.is_(None), FileItem.folder_id.in_(folders)))


def within(db: Session, user: Any, folder: int) -> Select:
    tree = drive.load_tree(db, user)
    drive.get_folder(tree, folder)
    return select(FileItem.id).where(FileItem.folder_id.in_({folder} | tree.descendants(folder)))


def every(db: Session) -> Select:
    return select(FileItem.id).where(FileItem.deleted_at.is_(None))


def aside(db: Session) -> Select:
    tree, skip = drive.load_tree(db, None), set()
    for f in tree.folders.values():
        if f.id not in skip and rt.site.aside(f):
            skip |= {f.id} | tree.descendants(f.id)
    return select(FileItem.id).where(FileItem.folder_id.in_(skip))


def read(db: Session, ids: Collection[int]) -> dict[int, Text]:
    """正文前面放标签和备注，这样按它们也找得到。站点另加的检索词也放。照片里认出的人不放：不是每个看得到照片的人都能按人找。"""
    tree, out = drive.load_tree(db, None), {}
    rows = db.execute(select(FileItem, FileText.content).outerjoin(FileText, FileText.file_id == FileItem.id)
                      .where(FileItem.id.in_(ids), FileItem.deleted_at.is_(None)))
    for f, content in rows:
        marks = [str(y) for x in rt.site.extra_terms(f).values() for y in (x if isinstance(x, list | tuple) else [x])]
        about = "；".join(x for x in ("、".join(f.tags or []), f.remark or "", "、".join(marks)) if x)
        extra = {"file_id": f.id, "name": f.name, "ext": f.ext, "preview_key": drive.sign(f.id), "path": "/" + "/".join(d.name for d in tree.path(f.folder_id))}
        out[f.id] = Text(f.name, "\n".join(x for x in (about, content or "") if x), drive.aware(f.updated_at or f.created_at), extra)
    return out


def look(db: Session, user: Any, ids: Collection[int]) -> dict[int, Shown]:
    rows = db.execute(select(FileItem.id, FileItem.name).where(FileItem.id.in_(ids), FileItem.id.in_(visible(db, user))))
    return {i: Shown(name, rt.site.link(i)) for i, name in rows}


FILES = Source("file", T("file"), read, visible, every, within, aside)
