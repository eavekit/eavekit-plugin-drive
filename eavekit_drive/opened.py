"""公开文件夹：设为公开的文件夹和它下面的一切，凭地址就能打开，不用登录。

- 公开记在文件夹上（folders.open_at），受限和私有的文件夹怎么放都不公开，回收站里的也不公开。
- 每个文件有一个固定的随机编号（files.link_key），地址由它拼成：换新版本、改名、移出再移回都不变，猜不出来。能不能打开每次现查。
- 图片的公开地址给的是去掉附加信息的一份，放在 DriveHost.public_dir 里，网关可以直接提供这个文件夹，后台停着图也看得到。
  所以不再公开的要在那次操作返回之前删掉：提交以后发 drive.changed，由 sweep 来删。
"""

from __future__ import annotations

import logging
import mimetypes
import re
import threading
import time
from collections.abc import Callable, Collection, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from eavekit import i18n
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from . import clean, derive, work
from . import service as drive
from .models import KEY_LENGTH, FileItem, Folder, new_key
from .ports import can, opens_itself, rt, setting
from .text import T

log = logging.getLogger(__name__)

WIDTHS = (400, 800, 1600)
# 公开的图片用哪个扩展名。BMP 太大，转成 PNG
IMAGES = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "webp": "webp", "gif": "gif", "bmp": "png"}
# 里面可能有拍摄位置、又没法去掉的图片，不给公开地址
RAW = {"heic", "heif", "avif", "tif", "tiff", "jxl", "jp2", "dng", "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "psd"}
NAME = re.compile(rf"([a-z2-7]{{{KEY_LENGTH}}})(?:-({'|'.join(map(str, WIDTHS))})\.webp|\.[a-z0-9]{{1,16}})?")


# ---------------- 哪些是公开的 ----------------

def _open(get: Callable[[int], Folder | None], folder_id: int | None) -> bool:
    found, depth = False, 0
    while folder_id is not None:
        f = get(folder_id)
        depth += 1
        if f is None or f.deleted_at is not None or drive.closed(f) or depth > 64:
            return False
        found |= f.open_at is not None
        folder_id = f.parent_id
    return found


def folders(tree: drive.Tree) -> set[int]:
    """tree 里公开的文件夹，只看标记，不看设置。上级公开的，下面的也算。"""
    return {i for i in tree.folders if _open(tree.folders.get, i)}


def marked(db: Session) -> set[int]:
    return folders(drive.load_tree(db, None))


def on() -> bool:
    return bool(setting("public_folders")) and not opens_itself(rt.site)


def shows(ext: str) -> bool:
    """这种文件有没有公开地址。"""
    return ext not in RAW and (ext in IMAGES or ext == "svg" or not (mimetypes.guess_type(f"a.{ext}")[0] or "").startswith("image/"))


def is_open(db: Session, item: FileItem | None) -> bool:
    """现在能不能凭地址打开。"""
    return bool(on() and item and item.link_key and item.deleted_at is None and shows(item.ext) and _open(lambda i: db.get(Folder, i), item.folder_id))


def path(item: FileItem) -> str:
    ext = IMAGES.get(item.ext, item.ext)
    return f"/drive/open/{item.link_key}" + (f".{ext}" if re.fullmatch("[a-z0-9]{1,16}", ext) else "")


def url(at: str) -> str | None:
    """完整网址。站点没写 Host.api 的返回空，由前端自己拼。"""
    try:
        return rt.host.api(at) or None
    except NotImplementedError:
        return None


# ---------------- 设为公开，和不许绕过去 ----------------

def mark(db: Session, tree: drive.Tree, f: Folder, user: Any, want: bool) -> None:
    """改 f 的公开标记，不提交。tree 是这个人的。"""
    if want and drive.restricted_root(tree, f.id) is not None:
        raise HTTPException(400, i18n.local(T("open.closed")))
    if want and (why := rt.site.open_refused(db, user, f)):
        raise HTTPException(403, why)
    f.open_at, f.open_by = (drive.utcnow(), rt.site.username(user)) if want else (None, None)
    db.flush()
    if want:
        fill(db)


def unmark_inside(db: Session, folder_id: int) -> None:
    """这个文件夹现在在受限范围里了：它和下面的公开标记都去掉，以后再移出来也不会自己变回公开。"""
    tree = drive.load_tree(db, None, include_trashed=True)
    if drive.restricted_root(tree, folder_id) is not None:
        for i in {folder_id} | tree.descendants(folder_id):
            if tree.folders[i].open_at is not None:
                tree.folders[i].open_at = tree.folders[i].open_by = None
        db.flush()


def fill(db: Session) -> None:
    """给公开文件夹里还没有编号的补上：升级以前的，和换回旧版期间添加的。"""
    if ids := marked(db):
        for item in db.scalars(select(FileItem).where(FileItem.folder_id.in_(ids), FileItem.link_key.is_(None))).all():
            item.link_key, item.updated_at = new_key(), item.updated_at
            flag_modified(item, "updated_at")  # 只是补编号，不算改过
        db.flush()


class Guard:
    """移动、复制、恢复、取消受限会不会让本来不公开的内容变公开。会的要有 files:publish。

    动手之前建，改完 db.flush() 以后调 check。上传和新建不算：自己传进公开文件夹的，本来就是要公开。"""

    def __init__(self, db: Session, user: Any) -> None:
        self.db, self.user, self.before = db, user, marked(db)

    def check(self, files: Iterable[tuple[int | None, FileItem]] = ()) -> None:
        """files 是动过的文件和它原来所在的文件夹，原来在回收站里的写空。"""
        now = marked(self.db)
        if not now:
            return
        if now - self.before or any(f.folder_id in now and was not in self.before for was, f in files):
            if not can(self.user, "files:publish"):
                raise HTTPException(403, i18n.local(T("open.deny")))
            fill(self.db)


# ---------------- 图片的公开副本 ----------------

_slot = threading.BoundedSemaphore(1)  # 不用登录就能让服务器做图，所以一次只做一张
_bad: dict[str, float] = {}  # 做不出来的：内容 → 什么时候可以再试
WAIT, AGAIN = 15, 600


class Busy(RuntimeError):
    pass


def picture(db: Session, item: FileItem, width: int | None) -> Path | None:
    """公开用的那一份，没有就现做。做不出来返回空，人太多抛 Busy。"""
    key, sha = item.link_key, item.sha256 or item.storage_path
    name = f"{key}-{width}.webp" if width else f"{key}.{IMAGES[item.ext]}"
    out = rt.site.public_dir() / name
    if out.is_file():
        return out
    mark_ = f"{sha}-{width or 0}"
    if _bad.get(mark_, 0) > time.monotonic():
        return None
    src, bmp, item_id, version = rt.site.wait_local(db, item), item.ext == "bmp", item.id, item.storage_path
    rt.host.release(db)  # 排队和做图期间不占数据库连接
    if not _slot.acquire(timeout=WAIT):
        raise Busy
    try:
        if out.is_file():
            return out
        tmp = derive._tmp(out)
        try:
            if width or bmp:
                work.call("open_picture", str(src), str(tmp), width or 0, timeout=120)
            else:
                with tmp.open("wb") as fh:
                    clean.strip(src, fh)
            tmp.replace(out)
        except (OSError, SyntaxError, ValueError, MemoryError, TimeoutError, Image.DecompressionBombError) as e:
            log.warning("公开图片 %s 做不出来：%s", item_id, e)
            for k in [k for k, t in _bad.items() if t <= time.monotonic()]:
                del _bad[k]
            _bad[mark_] = time.monotonic() + AGAIN
            return None
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        _slot.release()
    # 做图期间可能移走了、换了内容：撤的一方先提交再删，这里先放好再查，不管谁先谁后都不会剩下
    db.expire_all()
    now = db.get(FileItem, item_id)
    if now is None or now.storage_path != version or now.link_key != key or not is_open(db, now):
        drop({key})
        return None
    return out


def drop(keys: Collection[str]) -> None:
    for key in keys:
        for p in rt.site.public_dir().glob(f"{key}*"):
            p.unlink(missing_ok=True)


def sweep(db: Session, key: str = "") -> int:
    """删掉不该再公开的副本，返回几张图。给了 key 就是这个文件换了内容，直接删。"""
    if key:
        drop({key})
        return 1
    root = rt.site.public_dir()
    if not root.is_dir():
        return 0
    have = {m[1] for p in root.iterdir() if (m := NAME.match(p.name))}
    if have and on():
        ids, keys = marked(db), sorted(have)
        for i in range(0, len(keys), 500):
            rows = db.execute(select(FileItem.link_key, FileItem.folder_id).where(FileItem.link_key.in_(keys[i:i + 500]), FileItem.deleted_at.is_(None)))
            have -= {k for k, folder in rows if folder in ids}
    drop(have)
    return len(have)


def drop_old(db: Session) -> None:
    """启动时调：做好以后文件又改过的，副本删掉重做。换回旧版期间换了内容，旧版不会来删。"""
    root = rt.site.public_dir()
    made: dict[str, float] = {}
    for p in root.iterdir() if root.is_dir() else ():
        if m := NAME.match(p.name):
            made[m[1]] = min(p.stat().st_mtime, made.get(m[1], float("inf")))
    keys = sorted(made)
    for i in range(0, len(keys), 500):
        rows = db.execute(select(FileItem.link_key, FileItem.updated_at).where(FileItem.link_key.in_(keys[i:i + 500]), FileItem.updated_at.is_not(None)))
        # 数据库的时间只到秒，多算一秒：多删一张只是重做
        drop({k for k, at in rows if (drive.aware(at) + timedelta(seconds=1)).timestamp() > made[k]})


WATCHED = {Folder: ("parent_id", "restricted", "deleted_at", "open_at", "system"), FileItem: ("folder_id", "deleted_at", "link_key")}


@event.listens_for(Session, "after_flush")
def _notice(db: Session, _: Any) -> None:
    """公开范围可能变小了的，不管是谁改的，提交以后、返回以前去删副本。站点自己移动、删除文件的也算。"""
    kit = getattr(rt, "kit", None)
    if kit is None:
        return
    told = set[str]()
    for x in db.dirty:
        for model, names in WATCHED.items():
            if isinstance(x, model):
                state = inspect(x).attrs
                if any(state[n].history.has_changes() for n in names):
                    told.add("")
                if model is FileItem and x.link_key and state.storage_path.history.has_changes():
                    told.add(x.link_key)
    if any(isinstance(x, FileItem | Folder) for x in db.deleted):
        told.add("")
    for key in told:
        kit.after(db, "drive.changed", key, wait=True)


# ---------------- 给别的插件用 ----------------

class Public:
    """能力 drive.public：公开文件夹里的图片。只给得出现在真的公开的，写作选图、随机图片用它。都不提交。"""

    def folders(self, db: Session, user: Any) -> list[dict[str, Any]]:
        """这个人看得到的公开文件夹：{id, name, path, files}，path 是各级名称。给设置页选用。"""
        if not on() or not can(user, "files:view"):
            return []
        tree = drive.load_tree(db, user)
        return sorted(({"id": i, "name": tree.folders[i].name, "path": "/" + "/".join(f.name for f in tree.path(i))} for i in folders(tree)), key=lambda x: x["path"])

    def images(self, db: Session, folder: int | None = None, recursive: bool = True) -> Any:
        """公开图片的编号，是一条只选编号的查询。folder 不给就是全部。"""
        ids = select(FileItem.id).where(FileItem.deleted_at.is_(None), FileItem.ext.in_(sorted(IMAGES)), FileItem.link_key.is_not(None))
        tree = drive.load_tree(db, None)
        now = folders(tree) if on() else set()
        if folder is not None:
            now &= {folder} | (tree.descendants(folder) if recursive else set())
        return ids.where(FileItem.folder_id.in_(sorted(now)))

    def links(self, db: Session, ids: Collection[int]) -> dict[int, dict[str, Any]]:
        """编号换成地址。不公开的不在结果里。

        每张是 {id, name, url, path, sizes, width, height, taken_at, lqip}。url 是完整网址，站点没配时为空；
        path 是不含站点前缀的接口地址；sizes 是各种宽度的 WebP，{宽度: path}。"""
        out = {}
        for item in db.scalars(select(FileItem).where(FileItem.id.in_(ids), FileItem.id.in_(self.images(db)))):
            out[item.id] = show(item)
        return out


def show(item: FileItem) -> dict[str, Any]:
    at, taken = path(item), item.taken_at
    return {"id": item.id, "name": item.name, "url": url(at), "path": at, "sizes": {w: f"/drive/open/{item.link_key}-{w}.webp" for w in WIDTHS},
            "width": item.width, "height": item.height, "taken_at": drive.aware(taken) if isinstance(taken, datetime) else None, "lqip": (item.meta or {}).get("lqip")}


