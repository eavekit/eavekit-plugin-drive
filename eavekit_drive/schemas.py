"""网盘接口的请求和返回格式。"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    file_type: str
    status: str
    size: int
    ext: str
    remark: str | None
    created_by: str
    created_at: datetime
    updated_by: str | None
    updated_at: datetime | None
    # 网盘
    folder_id: int | None = None
    version: int | None = 1
    tags: list[str] | None = None
    public: bool | None = False
    public_name: str | None = None
    derive_state: str | None = ""
    text_source: str | None = ""
    page_count: int | None = None
    width: int | None = None
    height: int | None = None
    taken_at: datetime | None = None
    sha256: str | None = None
    approval_id: int | None = None  # 设为公开要审批时：提交的审批单（public 还没变）
    # 由接口填：缩略图签名（拼成 /files/{id}/thumb?k=…）、检索摘要、所在路径
    preview_key: str | None = None
    raw_key: str | None = None  # 原文件签名（有 files:download 才给）
    motion: bool | None = None  # 动态照片：带实况视频，详情里可以播放
    poster: bool | None = None  # 视频有封面（浏览器截的一帧，走 thumb 接口）
    duration: float | None = None  # 音视频时长，秒
    lqip: str | None = None  # 模糊占位小图（data: URI，见 derive.py），图片加载出来前先铺着
    snippet: str | None = None
    path: str | None = None
    opened: bool = False  # 在公开文件夹里
    open_path: str | None = None  # 公开地址，不含站点加的前缀；不公开的、这种格式不给公开的为空
    open_url: str | None = None  # 完整的公开网址，站点没写 Host.api 时为空


class FileBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    folder_id: int | None = None
    path: str | None = None


class FileDetail(FileOut):
    meta: dict | None = None
    duplicates: list[FileBrief] = []
    used_by: list[dict] = []
    # 上传到项目文件夹以外、文件名像某个项目时，建议移过去：{"id", "name", "folder_id"}（work/autofile.py）
    suggest_project: dict | None = None
    # 批量上传遇到同名文件时怎么处理的：skipped 内容相同没存 / versioned 存成已有文件的新版本 / renamed 另存带序号
    conflict: str | None = None
    # 失败的、和失败过正在等自动重试的处理任务：[{"id", "kind", "state", "error", "attempts", "retry_at", "auto"}]
    jobs: list[dict] = []


class FileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    file_type: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=16)
    remark: str | None = None
    tags: list[str] | None = Field(default=None, max_length=50)
    public: bool | None = None
    public_name: str | None = Field(default=None, max_length=120)


class FolderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    parent_id: int | None
    name: str
    restricted: bool
    created_by: str
    created_at: datetime
    deleted_at: datetime | None = None
    replicas: int | None = None
    server_copy: bool | None = None
    system: str | None = None  # 系统维护的只读文件夹，如品牌素材（brand…）
    files: int = 0  # 直接放在这个文件夹里的文件数，不含子文件夹和回收站

    open: bool = False  # 这个文件夹自己设了公开
    opened: bool = False  # 现在是公开的，自己设了或者上级公开


class OpenIn(BaseModel):
    open: bool


class OpenLook(BaseModel):
    files: int  # 会有公开地址的文件
    images: int  # 其中的图片
    kept: int  # 格式不能去掉拍摄位置，不给公开地址的
    folders: int  # 一起公开的子文件夹
    closed: bool  # 在受限范围里，不能公开


class SpaceOut(BaseModel):
    used: int
    quota: int | None  # 空是不限
    free: int | None  # 空是不知道
    keep: int


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: int | None = None
    restricted: bool = False


class FolderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    restricted: bool | None = None
    # 存储级别：replicas 0 = 跟上级；server_copy null = 跟上级（两个一起传，见 Drive.vue「存储级别」）
    replicas: int | None = Field(default=None, ge=0, le=5)
    server_copy: bool | None = None
    storage: bool = False  # true 时才改 replicas / server_copy


class MoveIn(BaseModel):
    file_ids: list[int] = Field(default_factory=list, max_length=500)
    folder_ids: list[int] = Field(default_factory=list, max_length=200)
    target_id: int | None = None


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    version: int
    size: int
    ext: str
    original_name: str
    created_by: str
    created_at: datetime


class TrashOut(BaseModel):
    folders: list[FolderOut]
    files: list[FileOut]
    total: int = 0  # 回收站里看得到的文件数（分页用）
    page: int = 1
    page_size: int = 200
    keep_days: int = 0  # 放进去满这么多天自动永久删除；0 = 不自动清


class Page[T](BaseModel):
    total: int
    page: int = 1
    page_size: int = 0
    items: list[T]
