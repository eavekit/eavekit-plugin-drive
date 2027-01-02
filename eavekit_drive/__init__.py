"""网盘插件：文件夹、上传、秒传、历史版本、回收站、预览和文件检索。接法见 README.md。

谁能看哪些文件夹、原文件放在哪、能不能公开，由站点继承 DriveHost 来定，没填的按最严的来。
"""

from collections.abc import Sequence

from eavekit import Kind, Kit, Migration, Permission, Plugin, Setting, Task
from fastapi import APIRouter
from sqlalchemy.orm import Session

from . import finding, indexes, opened, pyindex, trashcare  # noqa: F401  pyindex 登记了文件名拼音的钩子
from .models import Base
from .photos import Photos
from .ports import DriveHost, rt
from .processing import LocalQueue, Queue
from .text import T

__all__ = ["DriveHost", "DrivePlugin", "LocalQueue", "Queue"]

EXTENSIONS = "pdf,doc,docx,xls,xlsx,ppt,pptx,txt,md,csv,jpg,jpeg,png,gif,bmp,webp,zip,rar,7z,mp4,mov,webm,mp3,wav,m4a"


class DrivePlugin(Plugin):
    name = "drive"  # 和 ports.NAME 一样；打插件包时只读源码，要直接写出来
    title = "网盘"
    tags = ("文件",)
    protocol = "0.1"
    version = "0.3.0"
    project = "eavekit/eavekit-plugin-drive"
    needs = ("storage", "step_up")  # 站点自己放文件的不用 storage，见 __init__
    uses = ("vault", "search")
    provides = ("files.photos", "drive.public")
    emits = ("drive.changed",)
    after = {"drive.changed": "changed"}
    kinds = (Kind("file", T("file"), finding.look),)
    sources = (finding.FILES,)
    large_bodies = (("POST", "/files"), ("POST", "/files/{file_id}/versions"))
    metadata = Base.metadata
    permissions = (
        Permission("files:view", T("perm.view"), T("plugin.title")),
        Permission("files:download", T("perm.download"), T("plugin.title")),
        Permission("files:upload", T("perm.upload"), T("plugin.title")),
        Permission("files:edit", T("perm.edit"), T("plugin.title")),
        Permission("files:delete", T("perm.delete"), T("plugin.title")),
        Permission("files:delete_any", T("perm.delete_any"), T("plugin.title")),
        Permission("files:restricted", T("perm.restricted"), T("plugin.title")),
        Permission("files:publish", T("perm.publish"), T("plugin.title")),
        Permission("files:purge", T("perm.purge"), T("plugin.title")),
    )
    settings = (
        Setting("max_upload_mb", T("set.upload"), 200, unit="MB", least=1, most=102400),
        Setting("allowed_extensions", T("set.ext"), EXTENSIONS, T("set.ext.help")),
        Setting("public_folders", T("set.open"), False, T("set.open.help"), careful=(True,)),
        Setting("quota_gb", T("set.quota"), 0, T("set.quota.help"), unit="GB", least=0, most=1048576),
        Setting("keep_free_mb", T("set.keep"), 512, T("set.keep.help"), unit="MB", least=0, most=1048576),
        Setting("trash_keep_days", T("set.trash"), 30, T("set.trash.help"), unit=T("unit.day"), least=0, most=3650),
        Setting("purge_hold_days", T("set.hold"), 7, unit=T("unit.day"), least=0, most=3650),
        Setting("thumb_side", T("set.thumb"), 480, unit=T("unit.px"), least=32, most=2000),
        Setting("max_image_mp", T("set.pixels"), 50, T("set.pixels.help"), unit=T("unit.mp"), least=1, most=120),
        Setting("preview_dpi", T("set.preview"), 110, unit="DPI", least=36, most=400),
        Setting("preview_max_pages", T("set.pages"), 60, T("set.pages.help"), unit=T("unit.page"), least=1, most=5000),
        Setting("pdf_dpi", T("set.pdf"), 300, unit="DPI", least=36, most=600),
    )
    migrations = (Migration("search_indexes", lambda db: indexes.create(db.connection()), new_site=True),
                  Migration("link_key_index", lambda db: indexes.link_key(db.connection())))
    tasks = (
        Task("网盘永久删除到期清理", trashcare.release_holds, title=T("task.holds")),
        Task("网盘回收站自动清空", trashcare.auto_empty, title=T("task.trash")),
        Task("网盘公开图片核对", trashcare.check_open, minutes=10, title=T("task.open")),
    )

    def __init__(self, site: DriveHost | None = None, queue: Queue | None = None) -> None:
        self.site, self.queue = site or DriveHost(), queue or LocalQueue()
        own = type(self.site)
        if own.files_dir is not DriveHost.files_dir and own.derived_dir is not DriveHost.derived_dir:
            self.needs = ("step_up",)

    def setup(self, kit: Kit) -> None:
        super().setup(kit)
        rt.kit, rt.site, rt.queue = kit, self.site, self.queue
        kit.provide("files.photos", Photos())
        kit.provide("drive.public", opened.Public())

    def routers(self) -> Sequence[APIRouter]:
        from .api import build  # 用到时才引入：做缩略图的子进程也要引入本包，不必带上接口

        return build(self.kit.host)

    def changed(self, db: Session, key: str) -> None:
        opened.sweep(db, key)

    def start(self) -> None:
        with self.kit.host.background() as db:  # 换回旧版期间添加的文件没有公开编号
            opened.fill(db)
            db.commit()
            opened.sweep(db)
            opened.drop_old(db)
        self.queue.start()

    def stop(self) -> None:
        self.queue.stop()
