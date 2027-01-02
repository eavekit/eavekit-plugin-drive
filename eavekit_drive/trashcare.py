"""网盘回收站与永久删除的规则。

- 删除分两档：files:delete 只能删自己上传的文件、自己建的且里面全是自己东西的文件夹；files:delete_any 能删任何人的。
- 放进回收站写操作日志；删的是别人的文件时通知上传人。
- 回收站里满 trash_keep_days 天自动永久删除，到期前 3 天提醒删除人。
- 永久删除先删记录，原文件和存储节点上的副本记进 purge_holds 再留 purge_hold_days 天才真删。
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import timedelta

from eavekit import i18n
from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import derive, opened, storage
from . import service as drive
from .models import FileItem, FileText, FileVersion, Folder, PurgeHold
from .ports import can, emit, rt, setting
from .text import T

log = logging.getLogger(__name__)

REMIND_DAYS = 3


def can_delete_any(user) -> bool:
    return can(user, "files:delete_any")


def check_owner(user, owners: list[str], what: str) -> None:
    if can_delete_any(user):
        return
    others = sorted({o for o in owners if o != rt.site.username(user)})
    if others:
        raise HTTPException(403, i18n.local(T("own", what=what)))


def see_all(db: Session, tree: drive.Tree, f: Folder, include_trashed: bool = False) -> None:
    """这个文件夹里的每一层都看得到才放行。tree 是这个人的。"""
    if drive.load_tree(db, None, include_trashed).descendants(f.id) - set(tree.folders):
        raise HTTPException(403, i18n.local(T("hidden.inside")))


def check_folder(db: Session, user, tree: drive.Tree, f: Folder) -> None:
    """里面有自己看不到的，谁都不能整个删：不然受限的内容会跟着没了，还没人知道。
    只有 files:delete 的人：文件夹是自己建的，里面的子文件夹和文件也都是自己的，才能整个删。"""
    see_all(db, tree, f)
    if can_delete_any(user):
        return
    sub = tree.descendants(f.id) | {f.id}
    owners = [tree.folders[i].created_by for i in sub if i in tree.folders]
    owners += list(db.scalars(select(FileItem.created_by).where(FileItem.folder_id.in_(sub), FileItem.deleted_at.is_(None))))
    check_owner(user, owners, T("own.all"))


def after_trash(db: Session, user, items: list[FileItem], request=None) -> None:
    names, me = [i.name for i in items], rt.site.username(user)
    rt.host.audit(db, user, "file.trash", T("names.files", names=names[:5], n=len(names)) if len(names) > 5 else T("names", names=names), request=request)
    by_owner: dict[str, list[str]] = defaultdict(list)
    for i in items:
        if i.created_by and i.created_by != me:
            by_owner[i.created_by].append(i.name)
    for owner, files in by_owner.items():
        rt.site.tell(db, owner, "file.trashed", T("tell.trashed", who=rt.site.display_name(user), n=len(files)),
                     T("names", names=files[:10]), "/drive?view=trash")


# ---------------- 永久删除 ----------------

# 合并保存替换掉的内容和删掉的历史版本不再用了，过这么久才从磁盘删：别的请求可能刚按相同内容取了这个路径、
# 记录还没提交，马上删会留下指向空文件的记录
DISCARD_AFTER = timedelta(minutes=10)


def discard(db: Session, path: str, sha: str | None, name: str, by: str) -> None:
    """这份内容从 item 上换下来了：没有别的记录在用就过一会儿删掉。不提交。"""
    db.flush()
    if not drive.path_in_use(db, path):
        _hold(db, path, sha, name, by, DISCARD_AFTER)


def _hold(db: Session, path: str, sha: str | None, name: str, by: str, keep: timedelta | None = None) -> None:
    until = drive.utcnow() + (keep if keep is not None else timedelta(days=setting("purge_hold_days")))
    db.add(PurgeHold(storage_path=path, sha256=sha, name=name[:255], purged_by=by, hold_until=until))


def purge_file(db: Session, item: FileItem, by: str) -> None:
    versions = list(db.execute(select(FileVersion.storage_path, FileVersion.sha256).where(FileVersion.file_id == item.id)))
    _hold(db, item.storage_path, item.sha256, item.name, by)
    for path, sha in versions:
        _hold(db, path, sha, item.name, by)
    emit("file.purged", db, item)
    rt.queue.forget(db, item)
    for model in (FileVersion, FileText):
        db.execute(sa_delete(model).where(model.file_id == item.id))
    db.delete(item)
    db.flush()


def purge_folder(db: Session, f: Folder, by: str) -> None:
    tree_all = drive.load_tree(db, None, include_trashed=True)
    sub = tree_all.descendants(f.id) | {f.id}
    for item in db.scalars(select(FileItem).where(FileItem.folder_id.in_(sub))).all():
        purge_file(db, item, by)
    # 先松开上下级再一条语句一起删，不然父文件夹排在前面时外键会报错。会话里的也随之移除，调用方能看出已经没了
    db.flush()
    db.execute(update(Folder).where(Folder.id.in_(sub)).values(parent_id=None))
    db.execute(sa_delete(Folder).where(Folder.id.in_(sub)))


def _drop_derived(db: Session, sha: str | None) -> None:
    """这份内容没有任何记录在用、也不在留存期里了，缩略图和页面图一起删，不能原文件没了图还在。"""
    if not sha or not re.fullmatch(r"[0-9a-f]{64}", sha):
        return
    if not any(db.scalar(select(m.id).where(m.sha256 == sha).limit(1)) for m in (FileItem, FileVersion, PurgeHold)):
        derive.drop(sha)


def check_open(db: Session) -> int:
    """不该再公开的图片副本删掉。平时在移动、删除时就删了，这里管直接改库的、关了公开文件夹设置的。"""
    return opened.sweep(db)


def release_holds(db: Session) -> int:
    n = 0
    for h in db.scalars(select(PurgeHold).where(PurgeHold.hold_until <= drive.utcnow()).limit(500)).all():
        still = db.scalar(select(PurgeHold.id).where(PurgeHold.storage_path == h.storage_path, PurgeHold.id != h.id,
                                                     PurgeHold.hold_until > drive.utcnow()).limit(1))
        if not still and not drive.path_in_use(db, h.storage_path):
            storage.remove(h.storage_path)
        db.delete(h)
        db.flush()
        _drop_derived(db, h.sha256)
        n += 1
    db.commit()
    return n


# ---------------- 回收站自动清空 ----------------

def auto_empty(db: Session) -> dict[str, int]:
    days = setting("trash_keep_days")
    out = {"purged": 0, "reminded": 0}
    if not days:
        return out
    now = drive.utcnow()
    cutoff = now - timedelta(days=days)
    soon = now - timedelta(days=days - REMIND_DAYS)
    # 到期提醒：每份只提醒一次（按删除人汇总）
    due: dict[str, list[FileItem]] = defaultdict(list)
    for i in db.scalars(select(FileItem).where(FileItem.deleted_at.is_not(None), FileItem.deleted_at <= soon,
                                               FileItem.deleted_at > cutoff).limit(1000)):
        due[i.updated_by or i.created_by].append(i)
    for who, items in due.items():
        day = min(drive.aware(i.deleted_at) for i in items).date().isoformat()
        out["reminded"] += rt.site.tell(db, who, "file.trash_expiring",
                                        T("tell.expiring", n=len(items), days=REMIND_DAYS),
                                        T("names", names=[i.name for i in items[:10]]), "/drive?view=trash", f"trash-expiring:{day}")
    # 到期：先清文件夹（连同里面的），再清单个文件
    # 逐项提交：一项出错只跳过它，不能让整个回收站从此清不动
    db.commit()
    folders = db.scalars(select(Folder.id).where(Folder.deleted_at.is_not(None), Folder.deleted_at <= cutoff).order_by(Folder.id)).all()
    files = db.scalars(select(FileItem.id).where(FileItem.deleted_at.is_not(None), FileItem.deleted_at <= cutoff)
                       .order_by(FileItem.id).limit(500)).all()
    for model, ids_, purge in ((Folder, folders, purge_folder), (FileItem, files, purge_file)):
        for oid in ids_:
            try:
                obj = db.get(model, oid, populate_existing=True)
                if obj is None or obj.deleted_at is None:  # 随上层文件夹一起删了，或者刚被恢复
                    continue
                if model is Folder and rt.site.folder_lock(obj):  # 站点自己维护的，由站点放回去
                    continue
                purge(db, obj, "回收站自动清空")  # i18n: 存下来的值
                db.commit()
                out["purged"] += 1
            except Exception:  # noqa: BLE001
                db.rollback()
                log.exception("回收站自动清空：%s %s 删不掉，跳过", model.__tablename__, oid)
    return out
