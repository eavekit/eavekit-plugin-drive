"""文件的后处理：缩略图、页面图、文字和检索词。

排队和重试由 Queue 管。有任务队列的站点继承它接自己的，没有的用 LocalQueue：不另建表，用 files.derive_state 当队列。
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from eavekit import i18n
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import derive, work
from .models import FileItem, FileText
from .ports import emit, rt
from .text import T

log = logging.getLogger(__name__)

# 一个文件最多处理这么久，坏文件不能一直占着队列
TIMEOUT = 300
# 这些 meta 是从文件内容里算出来的，内容换了就作废；来源、品牌、训练产物标记等其余的跟着文件走
CONTENT_META = ("lqip", "motion", "taken_at", "make", "model", "gps", "fields", "ocr", "duration", "video_size", "gallery")


def failure(meta: dict[str, Any] | None) -> str:
    """处理失败的原因。存的是中文，显示时换成对方的语言；站点自己写的原样给。"""
    told, broken = str((meta or {}).get("derive_error") or ""), T("job.broken")
    return broken if told == broken else told or T("job.failed")


class Queue:
    """排队做后处理。除了 kick，都不提交，跟着调用方的事务走。"""

    def add(self, db: Session, item: FileItem, priority: int = 0) -> None:
        """排队处理。derive_state 由调用方改成 queued。"""
        raise NotImplementedError

    def changed(self, db: Session, item: FileItem) -> None:
        """内容换了：正在做的作废，重新排。"""
        self.add(db, item)

    def forget(self, db: Session, item: FileItem) -> None:
        """要彻底删了，排着的都去掉。"""

    def failed(self, db: Session, file_id: int) -> list[dict[str, Any]]:
        """失败的和等着自动重试的，给文件详情看。格式见 schemas.FileDetail.jobs。"""
        return []

    def retry(self, db: Session, item: FileItem) -> int:
        """有人点了「重试」，返回重新排了几个。derive_state 由这里改。"""
        raise NotImplementedError

    def summary(self, db: Session) -> dict[str, dict[str, int]]:
        """{种类: {状态: 数量}}"""
        return {}

    def kick(self) -> None:
        """已经提交，有新的活，马上开始。"""

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class LocalQueue(Queue):
    """一个后台线程逐个做，失败了不自动重试，等人点「重试」。只适合单进程。"""

    def __init__(self, idle: float = 30) -> None:
        self.idle = idle
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def add(self, db, item, priority=0) -> None:
        item.derive_state = "queued"

    def retry(self, db, item) -> int:
        if item.derive_state != "failed":
            return 0
        item.derive_state = "queued"
        return 1

    def failed(self, db, file_id):
        item = db.get(FileItem, file_id)
        if item is None or item.derive_state != "failed":
            return []
        return [{"id": 0, "kind": "derive", "state": "failed", "error": i18n.local(failure(item.meta)),
                 "attempts": 1, "retry_at": None, "auto": False}]

    def summary(self, db):
        rows = db.execute(select(FileItem.derive_state, func.count()).where(FileItem.derive_state.in_(("queued", "failed", "done")))
                          .group_by(FileItem.derive_state))
        return {"derive": {state: n for state, n in rows}}

    def kick(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="drive-files", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                while not self._stop.is_set() and self.run_one():
                    pass
            except Exception:  # noqa: BLE001
                log.exception("处理网盘文件出错")
            self._wake.wait(self.idle)

    def run_pending(self) -> int:
        """把排着的都做完，返回做了几个。不想开线程的站点在自己的定时任务里调。"""
        n = 0
        while self.run_one():
            n += 1
        return n

    def run_one(self) -> bool:
        with rt.host.background() as db:
            item = db.scalar(select(FileItem).where(FileItem.derive_state == "queued", FileItem.deleted_at.is_(None))
                             .order_by(FileItem.id).limit(1))
            if item is None:
                return False
            fid, path, ext, sha = item.id, item.storage_path, item.ext, item.sha256
            rt.host.release(db)  # 处理期间不占数据库连接
            res, err = None, ""
            try:
                res = work.call("derive", path, ext, sha, timeout=TIMEOUT)
            except Exception as e:  # noqa: BLE001  坏文件只记错误，不影响别的
                log.warning("处理文件 %s 失败：%s", fid, e)
                err = str(T("job.broken"))  # 原文里有服务器上的路径，只记日志
            item = db.get(FileItem, fid, with_for_update=True, populate_existing=True)
            if item is None or item.storage_path != path or item.derive_state != "queued":
                db.rollback()  # 期间内容换了或者删了，这次结果不要，换了的还排着
                return True
            meta = {k: v for k, v in (item.meta or {}).items() if k != "derive_error"}
            if err:
                item.derive_state, item.meta = "failed", {**meta, "derive_error": err}
            else:
                item.meta = meta
                apply(db, item, res)
            db.commit()
            return True


# ---------------- 结果写回，自带队列和站点的队列都用 ----------------

def content_changed(db: Session, item: FileItem) -> None:
    """item 已经指向另一份内容（新版本、恢复历史版本、在线保存）：旧内容算出来的结果全部作废，重新处理。
    调用方先锁住 item 这一行，改好 storage_path、sha256、ext 再调，并负责提交。"""
    rt.queue.changed(db, item)
    item.derive_state, item.text_source = "queued", ""
    item.page_count = item.width = item.height = None
    item.meta = {k: v for k, v in (item.meta or {}).items() if k not in CONTENT_META}
    emit("file.replaced", db, item)
    save_text(db, item, "", "")


def save_text(db: Session, item: FileItem, text: str | None = None, source: str | None = None) -> None:
    """更新文件的文字和检索词，不提交。text 为 None 时只按新的名称、标签、备注重算检索词。"""
    row = db.get(FileText, item.id)
    if row is None:
        row = FileText(file_id=item.id, content="", terms="", source="")
        db.add(row)
    if text is not None:
        row.content = text
        row.source = source or ""
        meta = dict(item.meta or {})
        found = rt.site.text_fields(text)
        if found:
            meta["fields"] = found
        else:
            meta.pop("fields", None)
        item.meta = meta
    extra = {**((item.meta or {}).get("fields") or {}), **rt.site.extra_terms(item)}
    row.terms = derive.index_terms(item.name, item.tags, item.remark, row.content, extra)
    emit("file.text", db, item, row.content or "")


def apply(db: Session, item: FileItem, res: dict[str, Any]) -> None:
    """把 derive.derive 的结果写回，不提交。"""
    item.sha256 = res["sha256"]
    for key in ("page_count", "width", "height", "taken_at"):
        if key in res:
            setattr(item, key, res[key])
    if res.get("meta"):
        item.meta = {**(item.meta or {}), **res["meta"]}
    item.text_source = res.get("text_source") or ""
    item.derive_state = "done"
    # 已有 OCR 文字、这次又没抽到文字层：留着 OCR 的。抽到了文字层说明 OCR 是换版本前的旧内容，要盖掉
    existing = db.get(FileText, item.id)
    if existing is not None and existing.source == "ocr" and item.text_source in ("", "none"):
        item.text_source = "ocr"
        save_text(db, item)
    else:
        save_text(db, item, res.get("text") or "", res.get("text_source") or "")
        rt.site.unread(db, item)
    emit("file.derived", db, item)
