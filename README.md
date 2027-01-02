<img src="docs/banner.svg" width="100%" alt="网盘：给文件一个固定的家">

# 网盘

简体中文 | [English](README.en.md)

[![版本](https://img.shields.io/github/v/release/eavekit/eavekit-plugin-drive?label=%E7%89%88%E6%9C%AC)](https://github.com/eavekit/eavekit-plugin-drive/releases/latest)
[![测试](https://img.shields.io/github/actions/workflow/status/eavekit/eavekit-plugin-drive/check.yml?event=pull_request&label=%E6%B5%8B%E8%AF%95)](https://github.com/eavekit/eavekit-plugin-drive/actions/workflows/check.yml)
[![框架](https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-drive%2Fmain%2Fpyproject.toml&search=eavekit%3E%3D%28%5B0-9.%5D%2B%29&replace=%E2%89%A5%20$1&label=%E6%A1%86%E6%9E%B6&color=blue)](https://github.com/eavekit/eavekit/releases)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-drive%2Fmain%2Fpyproject.toml&label=Python)](https://www.python.org/downloads/)
[![许可证](https://img.shields.io/github/license/eavekit/eavekit-plugin-drive?label=%E8%AE%B8%E5%8F%AF%E8%AF%81)](LICENSE)

网盘：文件夹、上传秒传、历史版本、回收站、预览和检索。

## 做什么

- 管理文件夹和文件，支持上传、秒传、历史版本、回收站、预览和在线编辑。
- 按文件名、正文和拼音搜索。
- 将文件夹设为公开，其中的图片有固定地址，可以用作图床，并自动提供 WebP 和多种尺寸。
- 限制总容量，磁盘空间不足时停止上传。
- 界面支持简体中文和英文。

提供现成的管理页面，也可以只使用逻辑，自行编写页面。

不支持：带密码和有效期的分享链接、断点续传、对象存储、在线预览 Word 和 Excel、与其他网盘同步。

`examples/site.py` 和 `examples/site.html` 是可以直接运行的例子，运行方法见文件开头。

## 安装和开关

```bash
pip install vendor/*.whl
pip install 'eavekit-drive[pinyin]'   # 安装包从 Releases 下载
```

```python
kit = Kit(Site(), [DrivePlugin()])    # 参数均为可选
```

停用：没有单独的开关，从清单中移除插件，然后重启。

### 自定义权限和存放位置

继承 `DriveHost` 并作为第一个参数传入，可以修改访问权限和文件的存放位置。第二个参数是后台处理的队列，不提供时使用 `LocalQueue`。

```python
class Mine(DriveHost):
    def granted_folders(self, db, user):          # 没有 files:restricted 的用户还可以访问哪些受限文件夹
        return {...}

kit = Kit(Site(), [DrivePlugin(Mine())])
```

`DriveHost` 的函数都有默认实现，**未提供的按最严格的规则处理，只会拒绝访问，不会放宽权限**。只需要编写要修改的函数，说明见 `eavekit_drive/ports.py`：

| 函数 | 默认行为 |
|---|---|
| `is_admin` | 有 `files:purge` 的用户才能永久删除和删除历史版本 |
| `username` | 使用账号编号。必须唯一且不变，用于判断文件是否由本人上传 |
| `granted_folders` | 没有 `files:restricted` 的用户无法访问任何受限文件夹 |
| `private_folders` | 所有人都无法访问私有文件夹 |
| `visible_meta` | 不返回照片识别的结果 |
| `publish` | 不能将单个文件发布到站点自己的公开目录。与公开文件夹无关 |
| `sign`、`check_sign` | 站点有 `vault` 能力时用它签名。没有时使用启动时生成的随机密钥，重启后已打开的页面需要刷新，多进程的站点必须改用固定密钥 |
| `files_dir`、`derived_dir` | 使用 `data_dir` 下的 `files` 和 `derived`。前者需要备份，后者删除后会重新生成 |
| `open_refused` | 可以将文件夹设为公开。已改写 `publish` 的站点默认一律拒绝，改写本函数后才能使用公开文件夹 |
| `public_dir` | `derived_dir` 下的 `open`，存放公开图片的副本。无需备份，删除后会重新生成 |
| `disk_free` | 返回 `files_dir` 所在磁盘的剩余空间。返回 `None` 时不检查 |
| `isolate` | 在当前进程中生成缩略图和处理 PDF。损坏的文件可能耗尽内存，对外开放的站点需要放入子进程 |
| `ensure_local`、`stored`、`prefetch` | 原文件都在当前服务器上 |
| `take_upload` | 不支持分块上传 |
| `aside` | 资料问答不跳过任何文件夹，需要检索 0.2.1 |
| `link` | 打开文件的页面为 `/drive?file=编号` |
| `used_by`、`upload_hints`、`downloaded`、`tell` | 不提醒、不建议、不记录、不通知 |
| `text_fields`、`person_match` | 不提取字段，不支持按人物搜索 |
| `extra_terms` | 在检索中加入照片识别得出的地点、事件和场景，不包含人名 |

### 受限文件夹和签名

- 受限文件夹只有拥有 `files:restricted` 的用户和 `granted_folders` 列出的用户可以查看。上级受限时，其中的内容也受限。列表、搜索、标签、下载、复制和回收站使用同一套规则。
- `folders.system` 以 `task:` 或 `draft:` 开头的是私有文件夹，`files:restricted` 对其无效，只由 `private_folders` 决定。
- `<img>` 无法携带登录信息，因此缩略图、页面图和原文件的地址无需登录，通过地址中一两个小时内有效的签名验证。缩略图的签名不能打开原文件，原文件的签名只提供给拥有 `files:download` 的用户，文件删除后旧签名立即失效。替换 `sign` 时，不同 `purpose` 的签名不能互相代替。
- 秒传在整个网盘中查找重复内容，知道哈希即可取得对应的内容，因此不要向没有权限的用户显示哈希。
- 网页、SVG 和脚本不会在站点的域名下直接打开，只能下载，或在禁止脚本的沙盒中查看。

### 公开文件夹和图床

默认停用。在设置中启用“允许公开文件夹”，并为用户分配 `files:publish` 后，才能将文件夹设为公开。

- 公开文件夹和其中的子文件夹里的文件，凭公开地址即可访问，无需登录。受限文件夹、私有文件夹和回收站中的内容始终不公开。
- 地址为 `/drive/open/编号.扩展名`，编号是 26 位随机字符，无法猜测。重命名、上传新版本、移动到其他公开文件夹，以及移出后再移回，地址都不变。
- 图片地址去掉扩展名，加上 `-400.webp`、`-800.webp` 或 `-1600.webp`，得到相应宽度的 WebP。图片比该宽度窄时不放大。
- 图片公开前会移除拍摄位置、设备等附加信息，画质不变。**SVG、视频、PDF 和其他文件按原样提供，其中的作者、位置等信息不会移除。** HEIC、TIFF、AVIF、RAW 等格式不提供公开地址。
- 移出公开文件夹、取消公开、设为受限或放入回收站后，地址在操作完成时立即失效。浏览器和 CDN 可以缓存，但每次使用前都需要向服务器确认；不遵循 `Cache-Control: no-cache` 的 CDN 需要自行清除缓存。
- 公开文件夹不修改文件的 `public`，也不调用 `publish`。站点可以用 `open_refused` 按文件夹拒绝。
- 移动、复制和恢复时，如果会公开原本不公开的内容，也需要 `files:publish`。拥有 `files:upload` 的用户可以直接上传到公开文件夹。

公开图片第一次访问时生成，保存在 `public_dir`，文件名与地址中的相同。网关可以直接提供该文件夹，后台停止时已生成的图片仍可访问：

```nginx
location ~ "^/api/drive/open/([a-z2-7]{26}(?:-[0-9]+)?\.(?:jpg|png|webp|gif))$" {
    root /srv/site/data/drive/derived/open;   # DriveHost.public_dir 所在的文件夹
    add_header Cache-Control no-cache;
    add_header X-Content-Type-Options nosniff;
    try_files /$1 @drive;               # 还没有生成的由后台生成
}
location @drive { proxy_pass http://127.0.0.1:8000; }
```

由网关直接提供时，停用“允许公开文件夹”后，已生成的图片最多 10 分钟后失效；停用网盘或回退到 0.2.x 之前，需要先删除 `public_dir`。没有配置网关时不受影响。

### 容量和磁盘空间

- `quota_gb` 限制原文件的总大小，包括历史版本、回收站和永久删除后仍在保留期内的文件，内容相同的只计算一次，不包括缩略图。
- `keep_free_mb` 是磁盘需要保留的空间，默认 512 MB。达到任意一项限制时停止上传，返回 507，其他功能不受影响。
- 上传的文件先写入系统的临时文件夹。系统盘较小或 `/tmp` 使用内存时，用环境变量 `TMPDIR` 改为其他磁盘上的文件夹。
- 两项限制只在网盘的上传、新版本、新建和在线保存的接口中检查，复制文件不占用新的空间。站点代码直接调用 `storage.save_stream` 时不检查，也不会被拒绝；之后写入 `files` 或 `file_versions` 的，计入已用空间。
- `max_image_mp` 限制图片的像素，超过的不生成缩略图和 WebP，公开地址仍提供原尺寸，超过 2.4 亿像素的不提供。内存较小的服务器可以调低。

### 后台处理

上传后生成缩略图、PDF 页面图并提取文字，由 `Queue` 排队：

- 默认的 `LocalQueue` 使用一个后台线程，每次处理一个任务，不创建数据表。失败后不自动重试，需要手动重试。只适合单进程。
- 不需要后台线程时，不调用 `kit.start()`，在自己的定时任务中调用 `queue.run_pending()`。
- 已有任务队列的站点继承 `Queue`，处理完成后将 `work.call("derive", …)` 的结果传给 `processing.apply`。

### 定时任务

包括“网盘永久删除到期清理”“网盘回收站自动清空”和“网盘公开图片核对”。站点需要定时调用 `kit.run_tasks`，否则不会自动删除，磁盘占用会持续增长。

### 前端

安装包为 `eavekit-drive-web`，需要 Vue 3.5。`host.api` 需要提供 `get`、`post`、`put`、`del`、`uploadPlain`，出错时抛出异常。

现成的页面在 `page.js`，地址为 `/drive`，在插件管理中安装时自动加载。自己打包前端的站点继续使用 `drivePlugin()` 时，不会增加页面和菜单；需要现成页面时，才引用 `page.js`。支持拖放和粘贴上传、多选、公开地址、历史版本和回收站，适配手机和深色模式。引用方法：

```js
import drive from 'eavekit-drive-web/page.js'
createKit({ host, plugins: [drive(host)] })
```

`host` 还可以提供以下内容，均为可选：

- `can(权限)`：返回当前用户是否拥有权限，用于隐藏不能使用的按钮。
- `url(path)`：将接口地址转换为浏览器可以直接打开的地址。接口不在 `/api` 下时需要提供。
- `download(path)`：自行处理下载。默认直接打开下载地址，登录信息不在 Cookie 中的站点需要提供。
- `uploadPlain` 的第三个参数为 `{ onProgress }`，上传时传入已上传的字节数，页面显示进度。

自行编写页面时使用以下函数：

| 函数 | 提供的功能 |
|---|---|
| `useFolders(host)` | 文件夹树、路径、子文件夹，新建、重命名、删除，设为公开 |
| `useFiles(host, () => 条件)` | 分页列出文件，支持按文件夹、关键词、类型和标签筛选 |
| `useOpenImages(host)` | 列出公开文件夹中的图片，用于在其他页面中选择图片 |
| `linkOf(host, 文件, 宽度)` | 文件的公开地址，宽度为 0 时返回原尺寸，不公开的返回空 |
| `fileActions(host)` | 新建文本文件、重命名、移动、复制、删除 |
| `useTrash(host, folders)` | 回收站，恢复、永久删除 |
| `useProcessing(host, { onIdle })` | 后台剩余的任务数量，全部完成后通知 |
| `uploadFile`、`uploadVersion` | 上传文件和新版本，1 MB 以上先尝试秒传 |
| `instant` | 只尝试秒传，用于自行实现进度条和分块上传 |

`media.js` 用于识别音视频、网页和程序，以及截取视频封面；`text.js` 列出可以在线编辑的扩展名。两者与后端一致。

### 尚未验证

- 拆分为独立的包之后，还没有站点实际使用，只通过例子和测试运行过。
- 没有测试过多进程部署，需要自行替换 `LocalQueue` 和随机的签名密钥。
- 没有测试过单个几 GB 的大文件。
- 没有在真实的 CDN 后面测试过公开图片。

## 依赖

没有必须安装的插件。

- 需要框架 0.1.32 以上。`pymupdf`、`pillow` 用于缩略图和 PDF，`python-multipart` 用于接收上传的表单，会一起安装。`pymupdf` 使用 1.x，2.0 以上没有 Alpine 的安装包。需要在后台安装时，先在站点的环境中安装这三个包。
- 可选：`pypinyin`，用于拼音搜索，未安装时其他功能不受影响。
- 必需：站点的 `Host` 提供 `step_up`，永久删除之前调用。使用默认存放位置时还需要提供 `storage` 并设置 `data_dir`；自行编写了 `files_dir` 和 `derived_dir` 时不需要。
- `kit.large_bodies` 中包含两个上传接口，限制请求体大小的站点和反向代理都需要放宽到 `max_upload_mb` 再加 2 MB，不要设为不限。插件先检查登录和权限，再接收内容，超过上限时停止接收。
- 使用默认的 `LocalQueue` 时只能运行一个进程。
- 可选：安装检索后自动登记文件，全站搜索和资料问答都可以搜索到，权限与网盘一致；没有安装时使用网盘自己的搜索。照片中识别出的人名不提供给检索。
- 提供给其他插件：能力 `files.photos`，返回照片和可以查看照片的用户。照片识别插件使用该能力，两者都安装后自动关联，无需编写代码。
- 提供给其他插件：能力 `drive.public`，返回公开文件夹和其中的图片，适用于选择图片和随机图片。`folders(db, user)` 列出用户有权查看的公开文件夹，`images(db, folder)` 返回图片编号的查询，`links(db, ids)` 将编号转换为地址，不公开的不返回。
- 提供给其他插件：下面的事件。插件在 `on` 中填写事件名即可监听，在同一个事务中执行，不要自行提交，出错时整个操作失败。事件名有误时启动报错。

| 事件 | 触发时机 | 参数 |
|---|---|---|
| `file.derived` | 缩略图和文字处理完成 | 会话、文件 |
| `file.replaced` | 文件内容被替换 | 会话、文件 |
| `file.text` | 正文、名称、标签或备注发生变化 | 会话、文件、正文 |
| `file.purged` | 永久删除之前 | 会话、文件 |
| `drive.changed` | 公开范围或公开文件的内容发生变化。提交之后、返回结果之前执行，用 `after` 监听 | 会话、文件的公开编号，范围变化时为空 |

照片识别插件监听 `file.derived`、`file.replaced` 和 `file.purged`，检索无需监听事件。

## 设置

| 键 | 名称 | 默认 | 说明 |
|---|---|---|---|
| `max_upload_mb` | 单个文件上限 | 200 | 单位 MB |
| `allowed_extensions` | 允许上传的扩展名 | 常见文档、图片、压缩包和音视频 | 多个用逗号分隔 |
| `public_folders` | 允许公开文件夹 | 停用 | 启用后可以将文件夹设为公开，停用后所有公开地址失效 |
| `quota_gb` | 总容量上限 | 0 | 单位 GB，0 表示不限制 |
| `keep_free_mb` | 磁盘保留空间 | 512 | 单位 MB，剩余空间低于此值时停止上传，0 表示不检查 |
| `trash_keep_days` | 回收站保留天数 | 30 | 到期后自动永久删除，0 表示不自动删除 |
| `purge_hold_days` | 永久删除后的原文件保留天数 | 7 | 到期后从磁盘上删除原文件 |
| `thumb_side` | 缩略图边长 | 480 | 单位像素 |
| `max_image_mp` | 图片像素上限 | 50 | 单位百万像素，超过的不生成缩略图 |
| `preview_dpi` | PDF 预览的分辨率 | 110 | 用于 PDF 预览图 |
| `preview_max_pages` | PDF 预先生成页数 | 60 | 超出的页在打开时生成 |
| `pdf_dpi` | PDF 转图片的分辨率 | 300 | 用于 PDF 转 JPG |

## 权限

| 键 | 能做什么 | 建议给谁 |
|---|---|---|
| `files:view` | 查看文件列表和预览 | 所有成员 |
| `files:download` | 下载和打开原文件 | 所有成员 |
| `files:upload` | 上传、新建和复制 | 所有成员 |
| `files:edit` | 重命名、移动、编辑和上传新版本 | 所有成员 |
| `files:delete` | 将自己上传的文件放入回收站 | 所有成员 |
| `files:delete_any` | 将任何人的文件放入回收站 | 管理员 |
| `files:restricted` | 查看和设置受限文件夹 | 管理员 |
| `files:publish` | 将文件夹设为公开，以及会公开内容的移动、复制和恢复 | 管理员 |
| `files:purge` | 永久删除文件和删除历史版本，还需要通过 `step_up` 验证 | 管理员 |

永久删除和删除历史版本由 `DriveHost.is_admin` 决定，默认检查 `files:purge`。

## 接口

可以查看的范围都遵循[受限文件夹和签名](#受限文件夹和签名)中的规则，下表只列出额外需要的权限。

| 接口 | 谁能调 | 做什么 |
|---|---|---|
| `GET /files/folders` | `files:view` | 返回有权查看的全部文件夹，由前端组成树 |
| `POST /files/folders` | `files:upload` | 新建文件夹，新建受限文件夹需要 `files:restricted` |
| `PUT /files/folders/{folder_id}` | `files:edit` | 重命名。修改受限状态需要 `files:restricted`，修改存储方式只有管理员可以操作 |
| `DELETE /files/folders/{folder_id}` | `files:delete` | 将文件夹和其中的内容放入回收站 |
| `GET /files/folders/{folder_id}/open` | `files:publish` | 设为公开前，返回将公开的文件数量 |
| `PUT /files/folders/{folder_id}/open` | `files:publish` | 设为公开或取消公开 |
| `GET /files/space` | `files:upload` | 返回已用空间、总容量上限和磁盘剩余空间 |
| `GET /files` | `files:view` | 列出和搜索文件，支持按文件夹、关键词、类型、标签和上传人筛选 |
| `POST /files` | `files:upload` | 上传文件。只传入哈希和大小时尝试秒传。同名文件保存为新版本时需要 `files:edit` |
| `DELETE /files` | `files:delete` | 放入回收站，删除他人的文件需要 `files:delete_any` |
| `GET /files/trash` | `files:view` | 查看回收站 |
| `POST /files/restore` | `files:view` | 从回收站恢复 |
| `DELETE /files/purge` | `files:view`、管理员 | 永久删除，只能删除回收站中自己有权查看的文件 |
| `GET /files/usage` | `files:view` | 删除前查询文件是否在其他位置使用 |
| `GET /files/jobs` | `files:view` | 返回后台处理队列的概况 |
| `GET /files/tags` | `files:view` | 列出使用过的标签和次数 |
| `GET /files/upload-rules` | `files:view` | 返回允许的扩展名和大小上限 |
| `GET /files/download` | `files:view`、`files:download` | 下载文件，多个文件打包为 zip |
| `GET /files/to-jpg` | `files:view`、`files:download` | 将 PDF 转为 JPG |
| `POST /files/new` | `files:upload` | 新建文本文件 |
| `POST /files/copy` | `files:upload` | 复制文件和文件夹 |
| `POST /files/move` | `files:edit` | 移动文件和文件夹 |
| `GET /files/{file_id}` | `files:view` | 返回文件信息 |
| `PUT /files/{file_id}` | `files:edit` | 修改名称、标签和备注，设为公开 |
| `GET /files/{file_id}/text` | `files:view` | 返回提取的文字 |
| `GET /files/{file_id}/content` | `files:view`、`files:download` | 返回在线编辑使用的原文 |
| `PUT /files/{file_id}/content` | `files:edit` | 保存在线编辑的内容，其他人已修改过时拒绝 |
| `POST /files/{file_id}/reprocess` | `files:edit` | 重新生成缩略图和提取文字 |
| `POST /files/{file_id}/retry` | `files:edit` | 立即重试失败的任务 |
| `POST /files/{file_id}/poster` | `files:view` | 添加视频封面，替换已有封面需要 `files:edit` |
| `GET /files/{file_id}/versions` | `files:view` | 列出历史版本 |
| `POST /files/{file_id}/versions` | `files:edit` | 上传新版本，旧版本进入历史 |
| `POST /files/{file_id}/versions/{version_id}/restore` | `files:edit` | 将历史版本设为当前版本，原来的当前版本进入历史 |
| `GET /files/{file_id}/versions/{version_id}/download` | `files:view`、`files:download` | 下载历史版本 |
| `GET /files/{file_id}/versions/{version_id}/content` | `files:view`、`files:download` | 查看文本文件的历史版本 |
| `DELETE /files/{file_id}/versions/{version_id}` | 管理员 | 删除历史版本，无法撤销 |
| `GET /files/{file_id}/thumb` | 公开，凭缩略图签名 | 返回缩略图 |
| `GET /files/{file_id}/pages/{page}` | 公开，凭缩略图签名 | 返回 PDF 某一页的预览图 |
| `GET /files/{file_id}/view` | 公开，凭原文件签名 | 返回照片的预览大图 |
| `GET /files/{file_id}/motion` | 公开，凭原文件签名 | 返回动态照片中的视频 |
| `GET /files/{file_id}/raw` | 公开，凭原文件签名 | 在浏览器中直接打开 |
| `GET /files/{file_id}/sandbox` | 公开，凭原文件签名 | 在禁止脚本的沙盒中查看网页和 SVG |
| `GET /drive/open/{name}` | 公开，凭公开地址 | 返回公开文件夹中的文件 |

## 数据表

| 表 | 存什么 | 有没有个人信息 |
|---|---|---|
| `files` | 当前版本的文件：名称、大小、哈希、标签、磁盘位置和公开编号。沿用拆分之前的表 | 有，上传人和照片的拍摄地点 |
| `folders` | 文件夹和公开状态。沿用拆分之前的表 | 有，创建人和设为公开的人 |
| `file_versions` | 历史版本。沿用拆分之前的表 | 有，上传人 |
| `file_texts` | 提取的文字和搜索使用的分词。沿用拆分之前的表 | 取决于文件内容 |
| `purge_holds` | 已永久删除、原文件仍在保留期内的记录。沿用拆分之前的表 | 有，删除人 |

- 数据表由框架创建。表名没有以插件名开头，因为拆分之前已经存在。
- 站点自己的表需要引用文件时，使用 `ForeignKey(FileItem.__table__.c.id)`，并在创建自己的表之前调用 `kit.prepare()`。
- PostgreSQL 的搜索索引在升级步骤中创建。无法安装 `pg_trgm` 时只记录日志，此时输入有错字时无法搜索到。

磁盘上有两个目录：`files_dir` 存放原文件，需要与数据库一起备份，缺少任何一个都无法恢复；`derived_dir` 存放缩略图、预览和公开图片的副本，删除后会重新生成。

## 停用和移除

- **停用**：接口不再可用，回收站不再自动清空。五张表和磁盘上的文件保留，重新安装后继续使用。网关直接提供 `public_dir` 时，需要先删除该文件夹，否则已公开的图片仍可访问。
- 照片识别依赖网盘发送的事件，检索的内容来源也可能使用网盘的数据表。停用后新照片不会自动识别，依赖 `files` 的来源需要一并移除。
- 站点自己的表有外键指向 `files` 时，不能只删除网盘的表。
- **移除**：先下载需要保留的文件，删除指向 `files` 的外键，再依次删除 `file_texts`、`file_versions`、`purge_holds`、`files`、`folders`，最后删除 `files_dir` 和 `derived_dir`。此操作无法撤销。

## 升级记录

### 0.3.0

各版本的更新内容、升级方法和能否回退，见 [CHANGELOG.md](CHANGELOG.md)。

## 开发

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

## 许可证

[Apache-2.0](LICENSE)
