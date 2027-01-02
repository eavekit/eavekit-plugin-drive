"""网盘插件单独装：用自带的队列，站点什么都不接时按最严的来。"""

import hashlib
import io
import os
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from eavekit import Host, Kit, KitError, Plugin, fit
from eavekit.sql import wipe
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from eavekit_drive import DriveHost, DrivePlugin, LocalQueue, trashcare
from eavekit_drive.models import Base, FileItem, Folder
from eavekit_drive.ports import rt

ALL = {"files:view", "files:download", "files:upload", "files:edit", "files:delete", "files:delete_any", "files:restricted"}
PLAIN = ALL - {"files:delete_any", "files:restricted"}
BOSS, ANN, GUEST = ({"X-User": str(i)} for i in (1, 2, 3))


class Site(Host):
    """1 号什么权限都有，2 号是普通成员，3 号只能看。"""

    capabilities = frozenset({"storage", "step_up"})
    perms = {1: ALL, 2: PLAIN, 3: {"files:view"}}

    def __init__(self, eng, root, settings):
        self.eng, self.root, self.settings, self.verified = eng, root, settings, True

    def engine(self):
        return self.eng

    def session(self):
        return Session(self.eng)

    def db(self):
        def get():
            with Session(self.eng) as db:
                yield db

        return Depends(get)

    def user(self, *perms):
        def current(x_user: int = Header(default=0)):
            if x_user not in self.perms:
                raise HTTPException(401)
            if not set(perms) <= self.perms[x_user]:
                raise HTTPException(403)
            return SimpleNamespace(id=x_user)

        return Depends(current)

    def can(self, user, perm):
        return perm in self.perms[user.id]

    def setting(self, key, default=None):
        return self.settings.get(key, default)

    def step_up(self, db, request, user, what):
        if not self.verified:
            raise HTTPException(403, "先验证身份")

    def data_dir(self, plugin):
        path = self.root / plugin
        path.mkdir(exist_ok=True)
        return path


class Mine(DriveHost):
    """1 号是管理员。"""

    def is_admin(self, user):
        return user.id == 1


class Ears(Plugin):
    """听网盘的全部事件。"""

    name = "ears"
    protocol = "0.1"

    def __init__(self):
        self.heard = []
        self.on = {n: lambda db, item, *a, n=n: self.heard.append((n, item.name, *a))
                   for n in ("file.derived", "file.replaced", "file.text", "file.purged")}


@pytest.fixture
def make(tmp_path):
    """装好网盘，返回能发请求的客户端，上面挂着 kit、site、queue、ears。"""
    old = dict(vars(rt))
    if url := os.environ.get("EAVEKIT_TEST_DB"):
        eng = fit(create_engine(url))
        wipe(eng)
    else:
        eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    def build(host=None, **settings):
        queue, ears = LocalQueue(), Ears()
        site = Site(eng, tmp_path, settings)
        kit = Kit(site, [DrivePlugin(host or Mine(), queue), ears])
        kit.prepare()
        app = FastAPI()
        app.include_router(kit.router())
        c = TestClient(app)
        c.kit, c.site, c.queue, c.ears = kit, site, queue, ears
        return c

    yield build
    eng.dispose()
    vars(rt).clear()
    vars(rt).update(old)


def up(c, h, name, data=b"hello", path="/files", **form):
    r = c.post(path, headers=h, files={"file": (name, data)}, data=form)
    assert r.status_code == 201, r.text
    return r.json()


def names(c, h, **params):
    return [f["name"] for f in c.get("/files", headers=h, params=params).json()["items"]]


def png(size=(600, 400)):
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, "PNG")
    return out.getvalue()


# ---------------- 装上去 ----------------

def test_tables_and_needs(make):
    make()
    assert set(Base.metadata.tables) == {"files", "folders", "file_versions", "file_texts", "purge_holds"}
    site = Site(None, None, {})
    site.capabilities = frozenset({"storage"})
    with pytest.raises(KitError, match="step_up"):
        Kit(site, [DrivePlugin(DriveHost())])


def test_only_signed_previews_are_public(make):
    """不用登录的接口只有带签名的几个图片和预览地址，和公开文件夹里的文件。"""
    c = make()
    assert {(m, p) for m, p, _ in c.kit.public_routes} == {
        ("GET", f"/files/{{file_id}}/{x}") for x in ("thumb", "pages/{page}", "view", "motion", "raw", "sandbox")} | {("GET", "/drive/open/{name}")}


def test_needs_permission(make):
    c = make()
    f = up(c, BOSS, "a.txt")
    assert c.get("/files").status_code == 401
    assert c.post("/files", headers=GUEST, files={"file": ("b.txt", b"x")}).status_code == 403
    assert c.get("/files/download", headers=GUEST, params={"ids": f["id"]}).status_code == 403
    assert c.get(f"/files/{f['id']}/content", headers=GUEST).status_code == 403
    assert c.delete("/files", headers=GUEST, params={"ids": f["id"]}).status_code == 403
    got = c.get(f"/files/{f['id']}", headers=GUEST).json()
    assert got["preview_key"] and got["raw_key"] is None  # 只能看缩略图的人拿不到原文件的签名


# ---------------- 什么都不接时最严 ----------------

def test_bare_host_is_strict(make):
    c = make(DriveHost())
    with Session(c.site.eng) as s:
        s.add_all([Folder(name="受限", restricted=True), Folder(name="任务", system="task:1", restricted=True),
                   Folder(name="草稿", system="draft:2"), Folder(name="公开")])
        s.commit()
        secret = s.scalar(select(Folder.id).where(Folder.name == "受限"))
    seen = lambda h: {f["name"] for f in c.get("/files/folders", headers=h).json()}  # noqa: E731
    assert seen(ANN) == {"公开"}
    assert seen(BOSS) == {"公开", "受限"}  # 私有文件夹连有 files:restricted 的人也看不到
    inside = up(c, BOSS, "s.txt", b"secret", folder_id=secret)
    assert names(c, ANN) == [] and names(c, ANN, q="secret") == []
    assert c.get(f"/files/{inside['id']}", headers=ANN).status_code == 404
    assert c.get("/files/download", headers=ANN, params={"ids": inside["id"]}).status_code == 404
    assert c.post("/files", headers=ANN, files={"file": ("x.txt", b"x")}, data={"folder_id": secret}).status_code == 404

    f = up(c, BOSS, "a.txt")
    r = c.put(f"/files/{f['id']}", headers=BOSS, json={"public": True, "remark": "改了"})
    assert r.status_code == 200 and r.json()["public"] is False and r.json()["remark"] == "改了"
    c.delete("/files", headers=BOSS, params={"ids": f["id"]})
    assert c.delete("/files/purge", headers=BOSS, params={"ids": f["id"]}).status_code == 403  # 谁都不是管理员

    host = rt.site
    assert host.visible_meta({"gallery": {"people": ["张三"]}, "make": "X"}, SimpleNamespace(id=1)) == {"make": "X"}
    for path, code in (("2026/01/none.pdf", 410), ("../../etc/passwd", 410)):
        assert host.local_path(path) is None
        with pytest.raises(HTTPException) as e:
            host.ensure_local(None, SimpleNamespace(storage_path=path, name="x"))
        assert e.value.status_code == code


def test_signatures(make):
    c = make()
    a, b = up(c, BOSS, "a.txt", b"aaa"), up(c, BOSS, "b.txt", b"bbb")
    raw = lambda i, k: c.get(f"/files/{i}/raw", params={"k": k})  # noqa: E731
    assert raw(a["id"], a["raw_key"]).content == b"aaa"
    assert raw(a["id"], a["preview_key"]).status_code == 403  # 缩略图的签名打不开原文件
    assert raw(b["id"], a["raw_key"]).status_code == 403
    assert raw(a["id"], "").status_code == 403 and raw(a["id"], "乱写").status_code == 403
    assert DriveHost().check_sign(a["raw_key"], "raw", a["id"]) is False  # 每个站点的钥匙不一样
    c.delete("/files", headers=BOSS, params={"ids": a["id"]})
    assert raw(a["id"], a["raw_key"]).status_code == 404


def test_says_it_needs_a_place_for_files():
    """插件管理照 needs 在安装前试放一个文件。只有两个目录都由站点自己给，才不用。"""
    class Half(DriveHost):
        def files_dir(self):
            return Path("/a")

    class Own(Half):
        def derived_dir(self):
            return Path("/b")

    assert "storage" in DrivePlugin.needs and "storage" in DrivePlugin().needs and "storage" in DrivePlugin(Half()).needs
    assert DrivePlugin(Own()).needs == ("step_up",)


def test_purge_needs_admin_and_step_up(make):
    c = make()
    f = up(c, ANN, "a.txt")
    c.delete("/files", headers=ANN, params={"ids": f["id"]})
    purge = lambda h: c.delete("/files/purge", headers=h, params={"ids": f["id"]}).status_code  # noqa: E731
    assert purge(ANN) == 403
    c.site.verified = False
    assert purge(BOSS) == 403
    c.site.verified = True
    assert purge(BOSS) == 204
    assert c.ears.heard[-1] == ("file.purged", "a.txt")


# ---------------- 功能 ----------------

def test_upload_instant_and_versions(make):
    c = make()
    one = b"first " * 100
    f = up(c, ANN, "报告.txt", one, tags="材料")
    ask = {"sha256": hashlib.sha256(one).hexdigest(), "size": len(one), "filename": "副本.txt"}
    again = c.post("/files", headers=ANN, data=ask)
    assert again.status_code == 201 and again.json()["id"] != f["id"]
    miss = c.post("/files", headers=ANN, data={**ask, "sha256": "0" * 64})
    assert miss.status_code == 404 and miss.json()["detail"]["need_upload"] is True
    stored = [p for p in (c.site.root / "drive" / "files").rglob("*") if p.is_file()]
    assert len(stored) == 1  # 两个文件共用一份
    assert c.post("/files", headers=ANN, files={"file": ("x.exe", b"MZ")}).status_code == 400

    v2 = up(c, ANN, "报告.txt", b"second", path=f"/files/{f['id']}/versions")
    assert v2["version"] == 2 and ("file.replaced", "报告.txt") in c.ears.heard
    old = c.get(f"/files/{f['id']}/versions", headers=ANN).json()
    back = c.post(f"/files/{f['id']}/versions/{old[0]['id']}/restore", headers=ANN).json()
    assert back["version"] == 3
    assert c.get("/files/download", headers=ANN, params={"ids": f["id"]}).content == one


def test_local_queue_makes_thumbnails_and_text(make):
    c = make()
    pic, note = up(c, ANN, "图.png", png()), up(c, ANN, "笔记.txt", "太湖采样记录".encode())
    assert c.get("/files/jobs", headers=ANN).json() == {"derive": {"queued": 2}}
    assert c.queue.run_pending() == 2
    assert c.get("/files/jobs", headers=ANN).json() == {"derive": {"done": 2}}
    r = c.get(f"/files/{pic['id']}/thumb", params={"k": pic["preview_key"]})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert names(c, ANN, q="采样") == ["笔记.txt"] == names(c, ANN, q="biji")
    heard = [e[:2] for e in c.ears.heard]
    assert ("file.derived", "图.png") in heard and ("file.derived", "笔记.txt") in heard
    assert ("file.text", "笔记.txt", "太湖采样记录") in c.ears.heard
    assert note["name"] == "笔记.txt"


def test_local_queue_failure_waits_for_retry(make):
    c = make()
    f = up(c, ANN, "坏.png", b"not a picture")
    c.queue.run_pending()
    with Session(c.site.eng) as s:
        assert s.get(FileItem, f["id"]).derive_state == "failed"
    assert c.queue.run_pending() == 0  # 不会自己一直重试
    assert c.get(f"/files/{f['id']}", headers=ANN).json()["jobs"][0]["state"] == "failed"
    assert c.post(f"/files/{f['id']}/retry", headers=ANN).json()["count"] == 1


def test_local_queue_thread(make):
    c = make()
    c.kit.start()
    try:
        f = up(c, ANN, "a.txt", b"thread")
        for _ in range(100):
            if c.get(f"/files/{f['id']}", headers=ANN).json()["derive_state"] == "done":
                break
            time.sleep(0.05)
        else:
            pytest.fail("后台线程没做")
    finally:
        c.kit.stop()
    assert c.queue._thread is None


def test_trash_restore_and_auto_empty(make):
    c = make(trash_keep_days=30)
    d = c.post("/files/folders", headers=ANN, json={"name": "资料"}).json()
    f = up(c, ANN, "a.txt", folder_id=d["id"])
    assert c.delete(f"/files/folders/{d['id']}", headers=ANN).status_code == 204
    assert names(c, ANN) == []
    assert [x["name"] for x in c.get("/files/trash", headers=ANN).json()["folders"]] == ["资料"]
    assert c.post("/files/restore", headers=ANN, params={"folder_ids": d["id"]}).status_code == 204
    assert names(c, ANN, folder=d["id"]) == ["a.txt"]

    c.delete("/files", headers=ANN, params={"ids": f["id"]})
    with Session(c.site.eng) as s:
        assert trashcare.auto_empty(s)["purged"] == 0  # 没到日子
        s.get(FileItem, f["id"]).deleted_at -= timedelta(days=31)
        s.commit()
        assert trashcare.auto_empty(s)["purged"] == 1
        assert s.get(FileItem, f["id"]) is None


def test_task_names_carry_the_plugin():
    """框架按任务名记上次什么时候做的，重名的后一个不会跑。"""
    assert all(t.name.startswith("网盘") for t in DrivePlugin.tasks)


def test_in_english(make):
    """存的是中文，英文的人看到英文。站点没开英文的仍是中文。"""
    c, en = make(), {**ANN, "Accept-Language": "en"}
    c.site.languages = ("zh-CN", "en")
    f = up(c, ANN, "坏.png", b"not a picture")
    c.queue.run_pending()
    with Session(c.site.eng) as s:
        assert s.get(FileItem, f["id"]).meta["derive_error"].startswith("无法处理此文件")
    told = c.get(f"/files/{f['id']}", headers=en).json()
    assert told["jobs"][0]["error"] == told["meta"]["derive_error"] == "Couldn't process this file. It may be damaged"
    assert c.get(f"/files/{f['id']}", headers=ANN).json()["jobs"][0]["error"].startswith("无法处理此文件")
    missing = c.post("/files", headers=en, data={"sha256": "0" * 64, "size": "5", "filename": "a.txt"})
    assert missing.json()["detail"] == {"message": "This content isn't in Drive yet. Upload the file", "need_upload": True}
    assert c.post("/files", headers=en, files={"file": ("a.exe", b"x")}).json()["detail"].startswith("Files of type .exe aren't supported")
    mine = up(c, BOSS, "a.txt")
    assert c.delete("/files", headers=en, params={"ids": mine["id"]}).json()["detail"].startswith("You can only delete files you uploaded")
    assert c.delete("/files", headers=ANN, params={"ids": mine["id"]}).json()["detail"].startswith("只能删除自己上传的文件；")
    c.site.languages = ("zh-CN",)
    assert c.get(f"/files/{f['id']}", headers=en).json()["jobs"][0]["error"].startswith("无法处理此文件")
