"""只装网盘的最小站点，页面自己写，见 site.html。没有登录，自己一个人用。

在仓库里跑起来：
  pip install vendor/*.whl && pip install --find-links vendor -e '.[dev]' uvicorn
  uvicorn examples.site:app
然后打开 http://127.0.0.1:8000

能建文件夹、上传、秒传、传新版本、按正文和拼音搜索、进回收站再恢复。文件和数据库都在当前目录的 drive-data，删掉就从头来。
没有登录就不要让别的电脑连上来：uvicorn 默认只听本机，不要加 --host 0.0.0.0。
页面从 jsdelivr 取 Vue，要能上网。
"""

import os
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from eavekit import Host, Kit, on_sqlite
from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from eavekit_drive import DriveHost, DrivePlugin

HERE = Path(__file__).resolve().parent
WEB = Path(os.environ.get("KIT_WEB", HERE.parent / "web"))
DATA = Path(os.environ.get("DRIVE_DATA", "drive-data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)

engine = on_sqlite(create_engine(f"sqlite:///{DATA}/drive.db", connect_args={"timeout": 30}))
event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA journal_mode=WAL"))  # 后台处理时页面照样能用


class Site(Host):
    """有登录的站点在 user 和 can 里认人。"""

    capabilities = frozenset({"storage", "step_up"})

    def engine(self):
        return engine

    def session(self):
        return Session(engine)

    def db(self):
        def get():
            with Session(engine) as db:
                yield db

        return Depends(get)

    def user(self, *perms: str):
        return Depends(lambda: SimpleNamespace(id=1))

    def can(self, user, perm: str) -> bool:
        return True

    def step_up(self, db, request, user, what: str) -> None:
        """永久删除之前会调。有登录的站点在这里要求再输一次密码。"""

    def data_dir(self, plugin: str) -> Path:
        path = DATA / plugin
        path.mkdir(exist_ok=True)
        return path


class Mine(DriveHost):
    """只改这一处：自己就是管理员，能永久删除。其余都用默认的。"""

    def is_admin(self, user) -> bool:
        return True


kit = Kit(Site(), [DrivePlugin(Mine())])


@asynccontextmanager
async def lifespan(_: FastAPI):
    kit.prepare()
    kit.start()  # 开始在后台做缩略图、抽文字
    yield
    kit.stop()


app = FastAPI(lifespan=lifespan)
app.include_router(kit.router(), prefix="/api")
app.mount("/kit", StaticFiles(directory=WEB))


@app.get("/eavekit-web.js")
def framework():
    """平时由打包工具引用，这里没有打包，直接从 vendor/ 的安装包里取。"""
    with tarfile.open(next((HERE.parent / "vendor").glob("eavekit-web-*.tgz"))) as t:
        return Response(t.extractfile("package/index.js").read(), media_type="text/javascript")


@app.get("/")
def page():
    return FileResponse(HERE / "site.html")
