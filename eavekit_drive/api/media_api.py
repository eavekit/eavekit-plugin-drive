"""files：视频封面（浏览器截一帧传上来，服务器不装 ffmpeg）"""

from typing import Annotated

from eavekit import i18n
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from sqlalchemy import select

from .. import media
from .. import service as drive
from ..models import FileItem
from ..ports import can
from ..schemas import FileOut
from ..text import T, why
from ._common import Guards, alive, file_out, takes


def add(router: APIRouter, g: Guards) -> None:
    Viewer, DB = g.Viewer, g.DB

    @takes(router, "/{file_id}/poster", Viewer, lambda: media.POSTER_MAX_BYTES, response_model=FileOut)
    def set_poster(
        file_id: int,
        user: Viewer,
        db: DB,
        image: Annotated[UploadFile, File()],
        duration: Annotated[float | None, Form()] = None,
        width: Annotated[int | None, Form()] = None,
        height: Annotated[int | None, Form()] = None,
    ):
        """视频封面。能看到这个视频的人都能补第一张封面；已经有封面的，只有能修改文件的人才能换。"""
        tree = drive.load_tree(db, user)
        item = alive(db, [file_id], tree)[0]
        if item.ext not in media.VIDEO_EXTS:
            raise HTTPException(400, i18n.local(T("poster.video")))
        if not item.sha256:
            raise HTTPException(409, i18n.local(T("poster.wait")))
        if media.has_poster(item) and not can(user, "files:edit"):
            return file_out(item, tree)
        try:
            lq = media.save_poster(item.sha256, image.file.read(media.POSTER_MAX_BYTES + 1))
        except ValueError as e:
            raise HTTPException(400, i18n.local(why(e))) from None
        # 同一内容的副本共用一份缩略图，时长尺寸一起记上
        for f in db.scalars(select(FileItem).where(FileItem.sha256 == item.sha256)):
            f.meta = media.poster_meta(f.meta, duration, width, height, lq)
        db.commit()
        db.refresh(item)
        return file_out(item, tree)
