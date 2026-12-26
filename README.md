<img src="docs/banner.svg" width="100%" alt="网盘：给文件一个固定的家">

# 网盘

文件放进来，按名字、正文、拼音都找得到；删错了能找回来，改错了有历史版本。

## 做什么

文件夹、上传、秒传、历史版本、回收站、预览、在线编辑，按文件名、正文和拼音搜索。

不做的：不带现成的页面，只有例子里那个很简单的；不在线预览 Word 和 Excel；不和别人的网盘同步。

`examples/site.py` 和 `examples/site.html` 是能直接跑的例子，开头写了怎么跑。

## 安装和开关

```bash
pip install vendor/*.whl
pip install 'eavekit-drive[pinyin]'   # 安装包从 Releases 下载
```

```python
kit = Kit(Site(), [DrivePlugin()])    # 参数都可以不给
```

要改谁能看、文件放哪，继承 `DriveHost`，作为第一个参数传进去；第二个参数是后台处理的队列，不给就用 `LocalQueue`。没有单独的开关，不用就从清单里去掉。

```python
class Mine(DriveHost):
    def granted_folders(self, db, user):          # 没有 files:restricted 的人还能进哪些受限文件夹
        return {...}

kit = Kit(Site(), [DrivePlugin(Mine())])
```

`DriveHost` 的函数都有默认做法，**没写的按最严的来，只会看不到、不许做，不会放开**。要改哪个写哪个，说明在 `eavekit_drive/ports.py`：

| 函数 | 不写时 |
|---|---|
| `is_admin` | 有 `files:purge` 的才能永久删除、删历史版本 |
| `username` | 记账号编号。要唯一、不会变，谁能删自己的文件靠它认 |
| `granted_folders` | 没有 `files:restricted` 的人进不了任何受限文件夹 |
| `private_folders` | 私有文件夹谁都进不了 |
| `visible_meta` | 去掉照片识别的结果 |
| `publish` | 不能设为公开 |
| `sign`、`check_sign` | 站点有 `vault` 能力就用它签。没有时用启动时随机的钥匙：重启后已经打开的页面要刷新，多进程的站点必须自己换成固定的 |
| `files_dir`、`derived_dir` | 放在 `data_dir` 下的 `files` 和 `derived`。前一个要备份，后一个删了会重做 |
| `isolate` | 在本进程里做缩略图和 PDF。坏文件会撑爆内存，对外的站点要放进子进程 |
| `ensure_local`、`stored`、`prefetch` | 原文件都在这台服务器上 |
| `take_upload` | 没有分块上传 |
| `aside` | 资料问答不跳过任何文件夹，要检索 0.2.1 |
| `link` | 打开文件的页面是 `/drive?file=编号` |
| `used_by`、`upload_hints`、`downloaded`、`tell` | 不提醒、不建议、不记录、不通知 |
| `text_fields`、`person_match` | 不抽字段，不能按人找 |
| `extra_terms` | 检索里加上照片识别给的地点、事件和场景，没有人名 |

## 依赖

- 框架 0.1.23 以上。`pymupdf`、`pillow` 做缩略图和 PDF，`python-multipart` 收上传的表单，会一起装上。要在后台安装的，先在站点的环境里装好这三个。
- 按拼音找要 `pypinyin`，没装也能用。
- 站点的 `Host` 要有 `step_up` 能力，永久删除之前会调。用默认的存放位置时还要有 `storage`，并写好 `data_dir`；`files_dir`、`derived_dir` 都自己写了的不用。
- `kit.large_bodies` 里有上传的两个接口，限制请求体大小的站点要放行到 `max_upload_mb`，反向代理也一样。
- 用默认的 `LocalQueue` 时只能跑一个进程。
- 不依赖别的插件。装了检索的，文件自动登记过去，全站的搜索框和资料问答都查得到，权限和网盘一样；没装时用网盘自己的搜索。照片里认出的人名不交给检索。

## 受限文件夹和签名

- 受限文件夹只有 `files:restricted` 的人，和 `granted_folders` 里列出的人看得到。上级受限，里面的也受限。列表、搜索、标签、下载、复制和回收站用同一套判断。
- `folders.system` 以 `task:` 或 `draft:` 开头的是私有文件夹，`files:restricted` 对它们不管用，只看 `private_folders`。
- `<img>` 带不了登录信息，所以缩略图、页面图和原文件的地址不用登录，靠地址里一两个小时有效的签名。缩略图的签名打不开原文件，原文件的签名只给有 `files:download` 的人，删掉的文件旧签名马上失效。换掉 `sign` 时，`purpose` 不同的签名不能互相顶替。
- 秒传在整个网盘里查重，知道一份内容的哈希就能借它拿到这份内容。哈希不要给没权限的人看。
- 网页、SVG 和脚本不会在站点的域名下直接打开，只能下载，或在不跑脚本的沙箱里看。

## 后台处理

缩略图、PDF 页面图和文字在上传之后做，由 `Queue` 排队：

- 默认的 `LocalQueue` 开一个后台线程，一次做一个，不另建表。失败的不自动重试，等人点重试。只适合单进程。
- 不想开线程时不调 `kit.start()`，在自己的定时任务里调 `queue.run_pending()`。
- 有任务队列的站点继承 `Queue`，做完把 `work.call("derive", …)` 的结果交给 `processing.apply`。

## 事件

别的插件在 `on` 里写事件名就能听到，在同一个事务里，不要自己提交，出错会让整个操作失败。事件名写错，启动时报错。

| 事件 | 什么时候 | 参数 |
|---|---|---|
| `file.derived` | 缩略图和文字处理完 | 会话、文件 |
| `file.replaced` | 换成了另一份内容 | 会话、文件 |
| `file.text` | 正文、名称、标签或备注变了 | 会话、文件、正文 |
| `file.purged` | 永久删除之前 | 会话、文件 |

照片识别插件听其中三个。它还用网盘提供的能力 `files.photos` 知道有哪些照片、谁看得到，两个都装上就连起来了，不用写代码。检索不用听事件，见「依赖」。

## 设置

| 键 | 名字 | 默认 | 说明 |
|---|---|---|---|
| `max_upload_mb` | 单个文件上限 | 200 | 单个文件上限，单位 MB |
| `allowed_extensions` | 允许上传的扩展名 | 常见文档、图片、压缩包和音视频 | 允许上传的扩展名，逗号分隔 |
| `trash_keep_days` | 回收站保留天数 | 30 | 回收站满几天自动永久删除，0 就是不自动删 |
| `purge_hold_days` | 永久删除后原文件再留几天 | 7 | 永久删除后原文件再留几天 |
| `thumb_side` | 缩略图边长 | 480 | 缩略图边长，单位像素 |
| `preview_dpi` | PDF 预览的分辨率 | 110 | PDF 预览图的分辨率 |
| `preview_max_pages` | PDF 预先生成多少页 | 60 | PDF 预先生成多少页，更多的页打开时再做 |
| `pdf_dpi` | PDF 转图片的分辨率 | 300 | PDF 转图片的分辨率 |

## 权限

| 键 | 能做什么 | 建议给谁 |
|---|---|---|
| `files:view` | 看文件列表和预览 | 所有成员 |
| `files:download` | 下载、打开原文件 | 所有成员 |
| `files:upload` | 上传、新建和复制 | 所有成员 |
| `files:edit` | 改名、移动、编辑和传新版本 | 所有成员 |
| `files:delete` | 把自己上传的文件放进回收站 | 所有成员 |
| `files:delete_any` | 把任何人的文件放进回收站 | 管理员 |
| `files:restricted` | 看和设置受限文件夹 | 管理员 |
| `files:purge` | 永久删除、删历史版本，还要先过 `step_up` | 管理员 |

永久删除和删历史版本由 `DriveHost.is_admin` 定，默认就是看 `files:purge`。

## 接口

看得到的范围都按「受限文件夹和签名」那一套，下面只写另外要的权限。

| 接口 | 谁能调 | 做什么 |
|---|---|---|
| `GET /files/folders` | `files:view` | 看得到的全部文件夹，前端自己拼成树 |
| `POST /files/folders` | `files:upload` | 建文件夹，建受限的要有 `files:restricted` |
| `PUT /files/folders/{folder_id}` | `files:edit` | 改名。改受限要有 `files:restricted`，改存储方式只有管理员能做 |
| `DELETE /files/folders/{folder_id}` | `files:delete` | 连同里面的内容放进回收站 |
| `GET /files` | `files:view` | 列表和搜索，能按文件夹、关键词、类型、标签、上传人筛 |
| `POST /files` | `files:upload` | 上传。只给哈希和大小就是试秒传。同名时存成新版本要有 `files:edit` |
| `DELETE /files` | `files:delete` | 放进回收站，删别人的要有 `files:delete_any` |
| `GET /files/trash` | `files:view` | 回收站 |
| `POST /files/restore` | `files:view` | 从回收站恢复 |
| `DELETE /files/purge` | `files:view`、管理员 | 永久删除，只能删回收站里自己看得到的 |
| `GET /files/usage` | `files:view` | 删除前看这些文件在别处有没有用着 |
| `GET /files/jobs` | `files:view` | 后台处理队列的概况 |
| `GET /files/tags` | `files:view` | 用过的标签和次数 |
| `GET /files/upload-rules` | `files:view` | 允许的扩展名和大小上限 |
| `GET /files/download` | `files:view`、`files:download` | 下载，几个一起时打成 zip |
| `GET /files/to-jpg` | `files:view`、`files:download` | PDF 转 JPG |
| `POST /files/new` | `files:upload` | 新建文本文件 |
| `POST /files/copy` | `files:upload` | 复制文件和文件夹 |
| `POST /files/move` | `files:edit` | 移动文件和文件夹 |
| `GET /files/{file_id}` | `files:view` | 一个文件的信息 |
| `PUT /files/{file_id}` | `files:edit` | 改名称、标签、备注，设为公开 |
| `GET /files/{file_id}/text` | `files:view` | 抽取出来的文字 |
| `GET /files/{file_id}/content` | `files:view`、`files:download` | 在线编辑用的原文 |
| `PUT /files/{file_id}/content` | `files:edit` | 保存在线编辑，别人先改过时会拒绝 |
| `POST /files/{file_id}/reprocess` | `files:edit` | 重新做缩略图和文字 |
| `POST /files/{file_id}/retry` | `files:edit` | 失败的处理马上重试 |
| `POST /files/{file_id}/poster` | `files:view` | 补视频封面，换已有的要有 `files:edit` |
| `GET /files/{file_id}/versions` | `files:view` | 历史版本 |
| `POST /files/{file_id}/versions` | `files:edit` | 传新版本，旧的进历史 |
| `POST /files/{file_id}/versions/{version_id}/restore` | `files:edit` | 把历史版本设为当前，现在的也进历史 |
| `GET /files/{file_id}/versions/{version_id}/download` | `files:view`、`files:download` | 下载历史版本 |
| `GET /files/{file_id}/versions/{version_id}/content` | `files:view`、`files:download` | 看文本文件的历史版本 |
| `DELETE /files/{file_id}/versions/{version_id}` | 管理员 | 删掉一个历史版本，不能撤销 |
| `GET /files/{file_id}/thumb` | 公开，凭缩略图签名 | 缩略图 |
| `GET /files/{file_id}/pages/{page}` | 公开，凭缩略图签名 | PDF 某一页的预览图 |
| `GET /files/{file_id}/view` | 公开，凭原文件签名 | 照片的预览大图 |
| `GET /files/{file_id}/motion` | 公开，凭原文件签名 | 动态照片里的视频 |
| `GET /files/{file_id}/raw` | 公开，凭原文件签名 | 在浏览器里直接打开 |
| `GET /files/{file_id}/sandbox` | 公开，凭原文件签名 | 在不跑脚本的沙箱里看网页和 SVG |

## 定时任务

「网盘永久删除到期清理」和「网盘回收站自动清空」两个。站点要定时调 `kit.run_tasks`，不调就不会自动删，磁盘会一直涨。

## 前端

安装包是 `eavekit-drive-web`，只有逻辑，要 Vue 3.5，不带页面和样式。`host.api` 要有 `get`、`post`、`put`、`del`、`uploadPlain`，出错时抛错。

| 函数 | 给出什么 |
|---|---|
| `useFolders(host)` | 文件夹树、路径、子文件夹，新建、改名、删除 |
| `useFiles(host, () => 条件)` | 一页页的文件，能按文件夹、关键词、类型、标签筛 |
| `fileActions(host)` | 新建文本、改名、移动、复制、删除 |
| `useTrash(host, folders)` | 回收站，恢复、永久删除 |
| `useProcessing(host, { onIdle })` | 后台还有几个没处理完，做完了叫一声 |
| `uploadFile`、`uploadVersion` | 传文件和新版本，1 MB 以上先试秒传 |
| `instant` | 只试秒传。有自己的进度条和分块上传时用它 |

另外 `media.js` 分得清音视频、网页和程序，能给视频截封面，`text.js` 列出能在线编辑的扩展名，两份都和后端一致。

## 数据表

| 表 | 存什么 | 有没有个人信息 |
|---|---|---|
| `files` | 当前版本的文件：名称、大小、哈希、标签、在磁盘上的位置。沿用拆出来之前的老表 | 有，上传人，照片的拍摄地点 |
| `folders` | 文件夹。沿用拆出来之前的老表 | 有，谁建的 |
| `file_versions` | 历史版本。沿用拆出来之前的老表 | 有，上传人 |
| `file_texts` | 抽取出来的文字和检索用的词。沿用拆出来之前的老表 | 看文件内容 |
| `purge_holds` | 已经永久删除、原文件还在留存期里的。沿用拆出来之前的老表 | 有，谁删的 |

由框架建。名字不以插件名开头，是因为拆出来之前就有这些表。站点自己的表要引用文件时写 `ForeignKey(FileItem.__table__.c.id)`，并且要先调 `kit.prepare()` 再建自己的表。PostgreSQL 上搜索用的索引在升级步骤里建，`pg_trgm` 装不上时只记日志，打错字母的就找不到。

磁盘上有两个目录：`files_dir` 是原文件，和数据库一起备份，缺一个都恢复不了；`derived_dir` 是缩略图和预览，删了会重做。

## 停用和移除

- **从清单里去掉**：接口没有了，回收站不再自动清空。五张表和磁盘上的文件都留着，再装回来接着用。
- 照片识别靠网盘发事件，检索的文档来源也常用网盘的表。停用后新照片不会自动识别，依赖 `files` 的来源要一起去掉。
- 站点自己的表有外键指着 `files` 的，不能只删网盘的表。
- **彻底删除**：先把要留的文件下载出来，再删指着 `files` 的外键，然后依次删 `file_texts`、`file_versions`、`purge_holds`、`files`、`folders`，最后删 `files_dir` 和 `derived_dir`。不能撤销。

## 没验证的

- 搬成单独的包以后，还没有站点真正用过，只有例子和测试跑过。
- 多进程部署没试过，要自己换掉 `LocalQueue` 和随机的签名钥匙。
- 单个几 GB 的大文件没试过。

## 升级记录

### 0.2.1

MySQL、MariaDB 也能用了，以前按拼音找文件、永久删掉带下级的文件夹会出错。别的没有变。这两种数据库没有全文索引，文件几万个以后，搜索会比 PostgreSQL 慢。

要框架 0.1.25。没有升级步骤，能直接退回 0.2.0。

### 0.2.0

要框架 0.1.23。前端照新写法登记。站点自己传菜单的，`drivePlugin({ menus })` 改成 `drivePlugin({ blocks })`，每一项加 `id` 和 `fits: ['page']`，`path` 不变，挪过的位置还在。没有升级步骤，能直接退回 0.1.4，退回时把站点那一处也改回去。

### 0.1.4

写明要用 `storage` 能力，没地方放文件的站点在装之前就会知道，不用等到上传时才出错。

升级前看一眼：站点用默认的存放位置，又没在 `capabilities` 里写 `storage` 的，要补上，不然启动时会报缺这一项。没有别的升级步骤，能直接退回 0.1.3。

### 0.1.3

- 永久删除后清缩略图时，只删网盘自己做的。站点在同一个目录下放了别的，例如人脸小图，不会被一起删掉。
- 站点能让资料问答跳过某些文件夹，见 `DriveHost.aside`。

没有升级步骤，能直接退回 0.1.2。

### 0.1.2

- 检索只收照片的地点、事件、事件说明和场景，别的标签一概不收。照片换成另一张，旧的人名和地点马上清掉；复制照片不带归类。
- 私有文件夹里再套受限文件夹的，里层移动、恢复时也按私有的算，不会让有 `files:restricted` 的人都看到。
- 只能看的人，看不到照片的拍摄位置。处理失败时不再把服务器上的路径给前端。
- 上传、编辑、删除也要有 `files:view`。天数、大小这些设置有了上限。
- SQLite 新建的库，永久删掉的编号不再给别的文件用。以前建的库不变。

没有升级步骤，能直接退回 0.1.1。只给了上传、没给查看的角色，要补上 `files:view`。

### 0.1.1

照审查改了五处：

- 文件夹里有自己看不到的内容，不能整个放进回收站，永久删除也一样。以前会把受限的内容一起删掉。
- 永久删除要 `files:view`，并且只能删自己看得到的。
- 原文件过了留存期真删时，没有别的文件在用的，缩略图和 PDF 页面图一起删。
- 私有文件夹没标受限的，里面的东西不会再因为恢复、移动、复制跑到外面。复制出来的文件夹是受限的。
- 从回收站恢复的文件，全站检索一分钟内能找到。

另外：

- 提供能力 `files.photos`，照片识别装上就能用网盘里的照片。
- 照片的地点、事件、场景进检索，人名不进。自己写了 `extra_terms` 的不变。

没有升级步骤，能直接退回 0.1.0。

### 0.1.0

从实验室网站后台拆出来，单独成一个仓库。一个升级步骤：PostgreSQL 上补搜索用的索引，已经有的不重复建。能退回，索引留着不碍事。

原来那份在用的站点，`eavekit.plugins.drive` 改成 `eavekit_drive`，模块、函数和表名都没变，另外留意：

- 多一个权限 `files:purge`，`DriveHost.is_admin` 默认看它。自己写了 `is_admin` 的不受影响。
- 没写 `sign` 的，有 `vault` 能力时改用它签，换版本那一刻打开着的页面要刷新。
- 名字和正文的拼音改用框架的 `eavekit.words`，和存着的完全一样，不用重算。
- 装了检索的，文件会自动登记过去，种类叫 `file`。

更早的改动：

- 2026-12-25：去掉 `DriveHost.event`。靠它转发文件变化的站点，改成在自己插件的 `on` 里听上面「事件」里的名字。
- 2026-12-25：插件的表只由 `kit.prepare()` 建。以前自己先建网盘表的站点去掉那一步，把 `kit.prepare()` 提到建自己的表之前。

## 动手改

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

许可证：[Apache-2.0](LICENSE)。
