"""网盘和站点的分界：网盘自己不认识账号表、项目、存储节点、图集，要用到它们时都来问 DriveHost。

- 站点继承 DriveHost，填自己有的，建 DrivePlugin 时传进来。登录、权限、数据库和设置用框架的 Host，不在这里。
- 没填的按最严的来：不放行受限文件夹和私有文件夹，去掉来路不明的识别结果，不能公开，谁都不是管理员。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eavekit import i18n
from fastapi import HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from . import storage
from .models import FileItem, FileVersion, Folder
from .text import T

if TYPE_CHECKING:
    from eavekit import Kit

    from .processing import Queue

NAME = "drive"
SIGN_WINDOW = 3600


class DriveHost:
    def __init__(self) -> None:
        self._key = os.urandom(32)

    # ---------------- 人 ----------------

    def username(self, user: Any) -> str:
        """记在 created_by 里的名字。要唯一、不会变：谁能删自己的文件、谁在编辑都靠它认。"""
        return str(user.id)

    def display_name(self, user: Any) -> str:
        """写在通知里给别人看的名字。"""
        return self.username(user)

    def is_admin(self, user: Any) -> bool:
        """能永久删除、删历史版本、改存储级别的人。"""
        return can(user, "files:purge")

    def tell(self, db: Session, username: str, kind: str, title: str, body: str, link: str, dedup_key: str | None = None) -> int:
        """按 username 给人发一条站内通知，返回发了几条。dedup_key 相同的只发一次。不提交。"""
        return 0

    # ---------------- 谁能看 ----------------

    def granted_folders(self, db: Session, user: Any) -> set[int]:
        """没有 files:restricted 的人还能进哪些受限文件夹，例如自己项目的材料文件夹。"""
        return set()

    def private_folders(self, db: Session, user: Any, folders: list[Folder]) -> set[int]:
        """folders 都是私有文件夹（models.py 的 is_private_folder），返回这个人能进的。files:restricted 对它们不管用。"""
        return set()

    def visible_meta(self, meta: dict[str, Any] | None, user: Any) -> dict[str, Any]:
        """文件 meta 里能给这个人看的部分。拍摄的位置只给能下载原文件的人。"""
        hide = {"gallery"} if can(user, "files:download") else {"gallery", "gps"}
        return {k: v for k, v in (meta or {}).items() if k not in hide}

    def person_match(self, db: Session, user: Any) -> Callable[[str], Any] | None:
        """能按人找照片的站点返回一个函数：搜索词 → FileItem 上的查询条件，照片里有这个人就算命中。没有返回 None。"""
        return None

    # ---------------- 短期签名 ----------------
    # 缩略图、原文件的地址带不了登录信息，靠它认。purpose 不同的签名不能互相顶替

    def sign(self, purpose: str, file_id: int) -> str:
        """不改也能用。站点有 vault 能力就用它，没有时钥匙是启动时随机生成的：重启后旧地址失效，多进程时各签各的。"""
        return self._mac(purpose, file_id, int(time.time()) // SIGN_WINDOW)

    def check_sign(self, k: str, purpose: str, file_id: int) -> bool:
        b = int(time.time()) // SIGN_WINDOW
        return any(hmac.compare_digest(k.encode("utf-8", "surrogatepass"), self._mac(purpose, file_id, x).encode())
                   for x in (b, b - 1))

    def _mac(self, purpose: str, file_id: int, window: int) -> str:
        if vault := rt.kit.service("vault"):
            return vault.tag("drive.sign", f"{purpose}:{file_id}:{window}")[:32]
        return hmac.new(self._key, f"{purpose}:{file_id}:{window}".encode(), hashlib.sha256).hexdigest()[:24]

    # ---------------- 只读内容 ----------------

    def aside(self, folder: Folder) -> bool:
        """资料问答不指定文件夹时要不要跳过它和它下面的，例如什么都提一句的素材库。搜索照样搜得到。"""
        return False

    def folder_lock(self, folder: Folder) -> str | None:
        """由站点维护、不许改的文件夹返回提示语，其余返回 None。"""
        return None

    def file_lock(self, item: FileItem) -> str | None:
        """同上。只读文件仍可以改标签和备注。"""
        return None

    def own_thumb(self, item: FileItem) -> tuple[str, dict[str, str]] | None:
        """可以直接拿原文件当缩略图的，返回 (类型, 另加的响应头)。只给内容可信的文件用。"""
        return None

    # ---------------- 原文件放在哪 ----------------

    def files_dir(self) -> Path:
        """原文件的目录，要备份。"""
        return rt.host.data_dir(NAME) / "files"

    def derived_dir(self) -> Path:
        """缩略图和页面图的目录，删了会重做，不用备份。"""
        return rt.host.data_dir(NAME) / "derived"

    def public_dir(self) -> Path:
        """公开图片的副本，丢了会重做，不用备份。网关可以直接提供这个文件夹，见 README。"""
        return self.derived_dir() / "open"

    def disk_free(self) -> int | None:
        """放原文件的磁盘还剩多少字节。返回空就不核对剩余空间，原文件不在本机的站点用。"""
        here = self.files_dir()
        while not here.exists() and here != here.parent:
            here = here.parent
        return shutil.disk_usage(here).free

    def take_upload(self, upload_id: str, user: Any) -> UploadFile:
        """站点有分块上传时，按编号取走传好的文件。"""
        raise HTTPException(400, i18n.local(T("chunk.none")))

    def need_upload(self) -> Exception:
        """秒传没对上时抛的错误，前端据此接着正常上传。站点有自己的响应格式时换掉。"""
        return HTTPException(404, i18n.local({"message": T("need.upload"), "need_upload": True}))

    def isolate(self, target: str, *args: Any, timeout: float = 600) -> Any:
        """跑 "模块:函数"，用来做缩略图、渲染 PDF 这些吃内存的活。放进子进程更稳：坏文件撑爆内存或者卡死，不会连累服务。

        默认就在本进程里做，timeout 不起作用。参数和返回值都能 pickle。"""
        from .work import resolve

        return resolve(target)(*args)

    def local_path(self, rel: str) -> Path | None:
        """原文件在这台服务器上时返回路径，否则返回 None，不等也不报错。"""
        try:
            p = storage.resolve(rel)
        except HTTPException:
            return None
        return p if p.is_file() else None

    def stored(self, db: Session, rel: str, sha: str) -> bool:
        """这份内容还拿得到，不管在服务器上还是在别处。"""
        return self.local_path(rel) is not None

    def prefetch(self, db: Session, items: list[FileItem]) -> None:
        """这些文件马上要用，不在服务器上的先去取，不等结果。不提交。"""

    def ensure_local(self, db: Session, item: FileItem | FileVersion) -> Path:
        """返回原文件路径；要等的抛 409，拿不到的抛 410 或 503。"""
        p = self.local_path(item.storage_path)
        if p is None:
            name = getattr(item, "name", None) or getattr(item, "original_name", "") or T("file")
            raise HTTPException(410, i18n.local(T("disk.gone", name=name)))
        return p

    def wait_local(self, db: Session, item: FileItem) -> Path:
        """同上，在这里等一会儿再报错，给没法重试的图片地址用。"""
        return self.ensure_local(db, item)

    # ---------------- 文件动了告诉站点 ----------------

    def link(self, file_id: int) -> str:
        """打开这个文件的页面，别处提到它时用。"""
        return f"/drive?file={file_id}"

    def used_by(self, db: Session, file_ids: set[int]) -> dict[int, list[dict[str, Any]]]:
        """这些文件被站点别处用着的地方，删除前提醒用。没被用的不列。"""
        return {}

    def upload_hints(self, db: Session, user: Any, path: list[Folder], name: str, ext: str) -> tuple[list[str], dict | None]:
        """上传时自动加的标签，和建议改放到哪 {id, name, folder_id}。path 是所在文件夹的各级上级，根目录为空。"""
        return [], None

    def publish(self, db: Session, user: Any, item: FileItem, changes: dict[str, Any], path: str) -> int | None:
        """处理 changes 里的 public 和 public_name：权限、审批、留底。不许改的从 changes 里去掉或抛 403，要等审批的返回审批单号。"""
        changes.pop("public", None)
        changes.pop("public_name", None)
        return None

    def open_refused(self, db: Session, user: Any, folder: Folder) -> str | None:
        """能不能把这个文件夹设为公开，不能的返回原因。公开文件夹不经过 publish，也不改文件的 public。

        改写了 publish 的站点有自己的公开流程，默认一律不许，免得绕过去。要用公开文件夹就改写这一个，自己核对或者走审批。"""
        return i18n.local(T("open.site")) if opens_itself(self) else None

    def copied(self, src: FileItem, item: FileItem) -> None:
        """item 是 src 的副本，还没写库：去掉不该跟着走的站点标记。"""

    def reprocess(self, db: Session, item: FileItem) -> None:
        """有人点了「重新处理」，缩略图和文字已经排队，站点另做的在这里排。不提交。"""

    def downloaded(self, db: Session, user: Any, request: Request, kind: str, items: list[tuple[str, int, str]]) -> None:
        """有人下载：kind 是 file、jpg 或 version，items 是编号、字节数、文件名。原文件已经备齐，开始传之前调用，自己提交。"""

    def unread(self, db: Session, item: FileItem) -> None:
        """缩略图和文字处理完，而且没有沿用以前的 OCR 文字。要不要排队做 OCR 在这里定，text_source 是 none 的是扫描件。不提交。"""

    # ---------------- 文字 ----------------

    def text_fields(self, text: str) -> dict[str, Any]:
        """从正文里抽关键字段，存进 meta.fields 并参与检索。"""
        return {}

    def extra_terms(self, item: FileItem) -> dict[str, Any]:
        """检索词里另加的：名称 → 值。所有搜得到这个文件的人都能用它搜到，不要放不能给人看的。

        不改时是图集里的地点、事件和场景，没有人名：不是每个看得到照片的人都能按人找。"""
        labels = (item.meta or {}).get("gallery") or {}
        return {f"g_{k}": labels[k] for k in ("place", "event", "event_note", "scenes") if labels.get(k)}


class Runtime:
    """DrivePlugin 装上时填好，各模块从这里取。一个进程只装一份网盘。"""

    kit: Kit
    site: DriveHost
    queue: Queue

    @property
    def host(self) -> Any:
        return self.kit.host


rt = Runtime()

def opens_itself(site: DriveHost) -> bool:
    """站点自己管公开，又没说公开文件夹怎么办。"""
    own = type(site)
    return own.publish is not DriveHost.publish and own.open_refused is DriveHost.open_refused


def setting(key: str) -> Any:
    return rt.host.setting(key)


def extensions() -> set[str]:
    return {x.strip().lower().lstrip(".") for x in setting("allowed_extensions").split(",") if x.strip()}


def can(user: Any, perm: str) -> bool:
    return rt.host.can(user, perm)


def username(user: Any) -> str:
    return rt.site.username(user)


def emit(name: str, db: Session, item: FileItem, *args: Any) -> None:
    rt.kit.emit(name, db, item, *args)
    if name == "file.text":
        reindex(db, item)
    elif name == "file.purged" and (search := rt.kit.service("search")):
        search.forget(db, "file", [item.id])


def reindex(db: Session, item: FileItem) -> None:
    """请检索重新取一次这个文件。没装检索就什么也不做。"""
    if search := rt.kit.service("search"):
        search.changed(db, "file", [item.id])


def require_admin(db: Session, request: Request, user: Any, what: str) -> None:
    """先看是不是管理员，再要求重新验证身份。"""
    if not rt.site.is_admin(user):
        raise HTTPException(403, i18n.local(T("admin.only")))
    rt.host.step_up(db, request, user, what)


def guard_folder(tree, folder_id: int | None) -> None:
    """往这个文件夹里放东西、改它之前调用。tree 是 service.Tree。"""
    f = tree.folders.get(folder_id) if folder_id is not None else None
    if f is not None and (msg := rt.site.folder_lock(f)):
        raise HTTPException(403, i18n.local(msg))


def guard_files(items: Iterable[FileItem]) -> None:
    for i in items:
        if msg := rt.site.file_lock(i):
            raise HTTPException(403, i18n.local(msg))
