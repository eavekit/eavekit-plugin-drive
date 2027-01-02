"""网盘的接口，都在 /files 下，按小节拆开。

登记的先后有讲究：/files/folders、/files/trash 这些固定的地址要排在 /files/{file_id} 前面。"""

from typing import Any

from eavekit import public
from fastapi import APIRouter

from . import download, edit, folders, items, listing, media_api, open_api, preview_api, versions
from ._common import Guards


def build(host: Any) -> list[APIRouter]:
    g = Guards(host)
    router = APIRouter(prefix="/files", tags=["网盘"])  # i18n: 接口文档里用
    for part in (folders, open_api, listing, download, items, versions, media_api, edit):
        part.add(router, g)
    # <img> 带不了登录信息，缩略图和页面图单独一组，每个接口自己核对签名
    preview = APIRouter(prefix="/files", tags=["网盘"], dependencies=[public("地址里带短期签名，每个接口自己核对")])  # i18n: 接口文档里用
    preview_api.add(preview, g)
    link = APIRouter(prefix="/drive", tags=["网盘"], dependencies=[public("只给公开文件夹里的文件，地址里是猜不出来的随机编号，每次现查还公不公开")])  # i18n: 接口文档里用
    open_api.add_public(link, g)
    return [router, preview, link]
