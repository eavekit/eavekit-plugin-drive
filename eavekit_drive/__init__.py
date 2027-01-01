"""网盘插件：文件夹、上传、秒传、历史版本、回收站、预览和文件检索。接法见 README.md。

谁能看哪些文件夹、原文件放在哪、能不能公开，由站点继承 DriveHost 来定，没填的按最严的来。
"""

from collections.abc import Sequence

from eavekit import Kind, Kit, Migration, Permission, Plugin, Setting, Task
from fastapi import APIRouter

from . import finding, indexes, pyindex, trashcare  # noqa: F401  pyindex 登记了文件名拼音的钩子
from .models import Base
from .photos import Photos
from .ports import DriveHost, rt
from .processing import LocalQueue, Queue

__all__ = ["DriveHost", "DrivePlugin", "LocalQueue", "Queue"]

EXTENSIONS = "pdf,doc,docx,xls,xlsx,ppt,pptx,txt,md,csv,jpg,jpeg,png,gif,bmp,webp,zip,rar,7z,mp4,mov,webm,mp3,wav,m4a"


class DrivePlugin(Plugin):
    name = "drive"  # 和 ports.NAME 一样；打插件包时只读源码，要直接写出来
    title = "网盘"
    tags = ("文件",)
    protocol = "0.1"
    version = "0.2.3"
    project = "eavekit/eavekit-plugin-drive"
    needs = ("storage", "step_up")  # 站点自己放文件的不用 storage，见 __init__
    uses = ("vault", "search")
    provides = ("files.photos",)
    kinds = (Kind("file", "文件", finding.look),)
    sources = (finding.FILES,)
    large_bodies = (("POST", "/files"), ("POST", "/files/{file_id}/versions"))
    metadata = Base.metadata
    permissions = (
        Permission("files:view", "查看文件列表和预览", "网盘"),
        Permission("files:download", "下载原文件", "网盘"),
        Permission("files:upload", "上传、新建和复制", "网盘"),
        Permission("files:edit", "重命名、移动、编辑和上传新版本", "网盘"),
        Permission("files:delete", "删除自己上传的文件", "网盘"),
        Permission("files:delete_any", "删除任何人的文件", "网盘"),
        Permission("files:restricted", "查看受限文件夹", "网盘"),
        Permission("files:purge", "永久删除文件和历史版本", "网盘"),
    )
    settings = (
        Setting("max_upload_mb", "单个文件上限", 200, unit="MB", least=1, most=102400),
        Setting("allowed_extensions", "允许上传的扩展名", EXTENSIONS, "多个用逗号分隔"),
        Setting("trash_keep_days", "回收站保留天数", 30, "到期后自动永久删除，0 表示不自动删除", unit="天", least=0, most=3650),
        Setting("purge_hold_days", "永久删除后的原文件保留天数", 7, unit="天", least=0, most=3650),
        Setting("thumb_side", "缩略图边长", 480, unit="像素", least=32, most=2000),
        Setting("preview_dpi", "PDF 预览的分辨率", 110, unit="DPI", least=36, most=400),
        Setting("preview_max_pages", "PDF 预先生成页数", 60, "其余页面在打开时生成", unit="页", least=1, most=5000),
        Setting("pdf_dpi", "PDF 转图片的分辨率", 300, unit="DPI", least=36, most=600),
    )
    migrations = (Migration("search_indexes", lambda db: indexes.create(db.connection()), new_site=True),)
    tasks = (
        Task("网盘永久删除到期清理", trashcare.release_holds),
        Task("网盘回收站自动清空", trashcare.auto_empty),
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

    def routers(self) -> Sequence[APIRouter]:
        from .api import build  # 用到时才引入：做缩略图的子进程也要引入本包，不必带上接口

        return build(self.kit.host)

    def start(self) -> None:
        self.queue.start()

    def stop(self) -> None:
        self.queue.stop()
