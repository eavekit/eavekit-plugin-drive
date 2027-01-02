"""网盘数据表：files、folders、file_versions、file_texts、purge_holds。

created_by、updated_by 存的是 DriveHost.username 给的名字，不对账号表建外键。表名和列名沿用拆出来之前的，老库不用搬。
"""

import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# PostgreSQL 用 BIGINT，SQLite 需要 INTEGER 才能自增
BigId = BigInteger().with_variant(Integer, "sqlite")
Json = JSON().with_variant(JSONB, "postgresql")


KEY_LENGTH = 26  # 32 个字符里选 26 个，130 位，猜不出来


def new_key() -> str:
    """公开地址里的编号。只有小写字母和数字，哪种数据库、哪种文件系统都分得清。"""
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(KEY_LENGTH))


class Base(DeclarativeBase):
    pass


class FileItem(Base):
    """支撑材料。文件实体在磁盘上，storage_path 是相对 {storage_dir}/files 的路径。"""

    __tablename__ = "files"
    __table_args__ = (Index("ux_files_link_key", "link_key", unique=True),  # 老库的由升级步骤建，见 indexes.py
                      {"sqlite_autoincrement": True})  # 编号不重用，不然旧签名能打开后来的文件

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    file_type: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(16), default="0", index=True)
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    ext: Mapped[str] = mapped_column(String(16), default="")
    storage_path: Mapped[str] = mapped_column(String(500))
    remark: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # 从别的系统搬来的记录留着原来的编号，搬的脚本能重复跑
    legacy_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)

    # ---- 网盘（以下列都可为空或有默认值，老库由框架自动补上）----
    # 所在文件夹，空 = 根目录
    folder_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("folders.id"), index=True)
    # 内容的 SHA-256：相同内容只存一份，衍生文件（缩略图、页面图、文字）也按它存放
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    mime: Mapped[str | None] = mapped_column(String(100))
    version: Mapped[int | None] = mapped_column(Integer, default=1)
    tags: Mapped[list[str] | None] = mapped_column(Json, default=list)
    # 公开：怎么公开、公开到哪由站点的 DriveHost.publish 定
    public: Mapped[bool | None] = mapped_column(Boolean, default=False)
    # 公开时显示的名称，空着用文件名
    public_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # 衍生处理状态：''（未处理）/ queued / done / failed；text_source：layer（PDF 文字层）、plain、office、ocr、none（无文字，待 OCR）
    derive_state: Mapped[str | None] = mapped_column(String(16), default="")
    text_source: Mapped[str | None] = mapped_column(String(16), default="")
    page_count: Mapped[int | None] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    # 照片的拍摄时间、GPS 等（EXIF），以及以后处理节点写回的结果
    meta: Mapped[dict[str, Any] | None] = mapped_column(Json, default=dict)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # 文件名和标签的拼音，检索全拼、首字母、同音错字和打错字母用（见 pyindex.py，改名或改标签时那里的钩子自动重算）
    name_py: Mapped[str | None] = mapped_column(Text)
    name_fp: Mapped[str | None] = mapped_column(Text)
    # 公开地址里的固定编号，新文件都有，只有在公开文件夹里时才打得开，见 opened.py。复制出来的另有一个
    link_key: Mapped[str | None] = mapped_column(String(32), default=new_key)


class Folder(Base):
    """网盘文件夹。restricted 的文件夹（及其下的一切）只有拥有 files:restricted 的人能看到。"""

    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("folders.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # 存储级别（空 = 跟上级文件夹。给有存储节点的站点用，插件自己不看）：
    # replicas 在几台存储节点上各放一份；server_copy 服务器上也始终留一份原文件
    replicas: Mapped[int | None] = mapped_column(Integer)
    server_copy: Mapped[bool | None] = mapped_column(Boolean)
    # task:<任务 id>、draft:<账号 id> 是不属于项目的任务附件，只有相关的人看得到（DriveHost.private_folders）
    # 其余是站点自己维护的文件夹，能不能改由 DriveHost.folder_lock 定
    system: Mapped[str | None] = mapped_column(String(64), index=True)
    # 什么时候、由谁设为公开，空的是没有。记在这一行上，不另建表：SQLite 会重用文件夹的编号，另记的会落到后来的文件夹上
    open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    open_by: Mapped[str | None] = mapped_column(String(64))


TASK_FOLDER, DRAFT_FOLDER = "task:", "draft:"  # Folder.system 的前缀


def is_private_folder(f: Folder) -> bool:
    return (f.system or "").startswith((TASK_FOLDER, DRAFT_FOLDER))


class PurgeHold(Base):
    """永久删除后先留 7 天的原文件：服务器上的文件和存储节点上的副本都等到期才真删，期间超级管理员还能找人恢复。
    trashcare.py 到期清理。站点在别处存了副本的，留存期里也不要删。"""

    __tablename__ = "purge_holds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    storage_path: Mapped[str] = mapped_column(String(500), index=True)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    purged_by: Mapped[str] = mapped_column(String(64), default="")
    hold_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FileVersion(Base):
    """文件的历史版本。当前版本就是 files 那一行，上传新版本时把旧的挪到这里。"""

    __tablename__ = "file_versions"

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("files.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    storage_path: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    ext: Mapped[str] = mapped_column(String(16), default="")
    original_name: Mapped[str] = mapped_column(String(255), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FileText(Base):
    """文件的文字（PDF 文字层、文本文件、以后的 OCR）和检索用的分词结果。

    terms 是切好的词（见 eavekit.words.terms），用空格隔开；PostgreSQL 上对 CAST(terms AS tsvector) 建 GIN 索引做全文检索。
    """

    __tablename__ = "file_texts"

    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("files.id", ondelete="CASCADE"), primary_key=True)
    content: Mapped[str] = mapped_column(Text, default="")
    terms: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(16), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
