"""公开文件夹、公开地址和容量保护。"""

import io
import os
import time
from collections import namedtuple

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select, text

from eavekit_drive import clean, opened, ports, storage
from eavekit_drive.models import FileItem
from eavekit_drive.ports import rt

ALL = "files:view files:download files:upload files:edit files:delete files:delete_any files:restricted files:publish"
MEMBER = "files:view files:download files:upload files:edit files:delete"
GPS = {1: "N", 2: (31.0, 14.0, 5.0), 3: "E", 4: (121.0, 28.0, 7.0)}


def photo(kind="JPEG", size=(1200, 900), turn=1, **more):
    im = Image.new("RGB", size, "teal")
    ImageDraw.Draw(im).rectangle((0, 0, size[0] // 2, size[1] // 2), fill="orange")
    exif = Image.Exif()
    exif[0x010F], exif[0x0112] = "SecretCam", turn
    exif.get_ifd(0x8825).update(GPS)
    out = io.BytesIO()
    im.save(out, kind, exif=exif, **more)
    return out.getvalue()


@pytest.fixture
def box(lab):
    """设置开着，有公开、私有两个文件夹，各放一张图。"""
    lab.site.stored["public_folders"] = True
    lab.boss, lab.ann, lab.out = lab.client(ALL), lab.client(MEMBER, id=2), lab.client()
    lab.pub, lab.priv = (folder(lab.boss, n) for n in ("图床", "私有"))
    assert lab.boss.put(f"/files/folders/{lab.pub}/open", json={"open": True}).json()["opened"] is True
    lab.a = up(lab.boss, "a.jpg", photo(), folder_id=lab.pub)
    lab.b = up(lab.boss, "b.jpg", photo(size=(640, 480)), folder_id=lab.priv)
    return lab


def folder(c, name, **more):
    r = c.post("/files/folders", json={"name": name, **more})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def up(c, name, data, **form):
    r = c.post("/files", files={"file": (name, data)}, data=form)
    assert r.status_code == 201, r.text
    return r.json()


def info(c, f):
    return c.get(f"/files/{f['id']}").json()


def key(lab, f):
    with lab.site.session() as db:
        return db.get(FileItem, f["id"]).link_key


def copies():
    root = rt.site.public_dir()
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


def code(lab, at):
    return lab.out.get(at).status_code


# ---------------- 去掉附加信息 ----------------

@pytest.mark.parametrize("kind,more", [("JPEG", {}), ("JPEG", {"progressive": True}), ("PNG", {}), ("WEBP", {"lossless": True})])
@pytest.mark.parametrize("turn", [1, 6])
def test_clean_keeps_the_picture_only(tmp_path, kind, more, turn):
    """附加信息都没了，一个像素也没变，方向还在。"""
    more = {**more, "icc_profile": b"\0" * 128}
    if kind == "JPEG":
        more["comment"] = "SecretCam"
    data = photo(kind, turn=turn, **more)
    assert b"SecretCam" in data
    (tmp_path / "x").write_bytes(data + b"ftyp SecretCam" * 20)  # 实况照片在后面接着一段视频
    out = io.BytesIO()
    clean.strip(tmp_path / "x", out)
    assert b"SecretCam" not in out.getvalue()
    old, new = Image.open(io.BytesIO(data)), Image.open(io.BytesIO(out.getvalue()))
    assert new.convert("RGB").tobytes() == old.convert("RGB").tobytes() and new.info.get("icc_profile") == b"\0" * 128
    exif = new.getexif()
    assert dict(exif) == ({0x0112: 6} if turn == 6 else {}) and not exif.get_ifd(0x8825)


def test_clean_gif_and_png_text(tmp_path):
    frames, out = [Image.new("RGB", (40, 40), x) for x in ("red", "green", "blue")], io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], loop=3, duration=70, comment=b"SecretCam")
    (tmp_path / "x").write_bytes(out.getvalue() + b"SecretCam")
    new = io.BytesIO()
    clean.strip(tmp_path / "x", new)
    im = Image.open(new)
    assert b"SecretCam" in out.getvalue() and b"SecretCam" not in new.getvalue()
    assert (im.n_frames, im.info["loop"], im.info["duration"]) == (3, 3, 70)


@pytest.mark.parametrize("data", [b"", b"<html><script>1</script>", b"\xff\xd8\xff\xe1\xff\xff", photo()[:900], photo("PNG")[:200], photo("WEBP")[:50], b"GIF89a" + b"\0" * 7,
                                  b"\xff\xd8\xff\xd9", b"\xff\xd8", b"II*\0" + b"\0" * 50])
def test_clean_refuses_what_it_cannot_read(tmp_path, data):
    (tmp_path / "x").write_bytes(data)
    with pytest.raises(ValueError):
        clean.strip(tmp_path / "x", io.BytesIO())


# ---------------- 公开地址 ----------------

def test_open_address(box):
    a, b = info(box.boss, box.a), info(box.boss, box.b)
    assert a["open_path"].endswith(".jpg") and a["open_url"] == f"https://site.test/api{a['open_path']}"
    assert (b["opened"], b["open_path"], b["open_url"]) == (False, None, None)
    got = box.out.get(a["open_path"])
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg" and got.headers["cache-control"] == "no-cache"
    assert b"SecretCam" not in got.content and Image.open(io.BytesIO(got.content)).size == (1200, 900)
    again = box.out.get(a["open_path"], headers={"If-None-Match": got.headers["etag"]})
    assert again.status_code == 304 and not again.content
    small = box.out.get(f"/drive/open/{key(box, a)}-400.webp")
    assert small.headers["content-type"] == "image/webp" and Image.open(io.BytesIO(small.content)).size == (400, 300)
    assert box.out.get(f"/drive/open/{key(box, a)}").status_code == 200  # 扩展名可以不写
    for bad in (f"{key(box, b)}.jpg", f"{key(box, b)}-400.webp", f"{key(box, a)}-401.webp", "a" * 26, str(a["id"]), "..%2f..%2fx", "%00"):
        assert code(box, f"/drive/open/{bad}") == 404, bad


def test_off_by_default(lab):
    boss, lab.out = lab.client(ALL), lab.client()
    d = folder(boss, "图床")
    assert boss.put(f"/files/folders/{d}/open", json={"open": True}).status_code == 409
    with lab.site.session() as db:
        db.execute(text("UPDATE folders SET open_at = CURRENT_TIMESTAMP"))
        db.commit()
    f = up(boss, "a.jpg", photo(), folder_id=d)
    assert f["opened"] is False and f["open_path"] is None and boss.get("/files/folders").json()[0]["opened"] is False
    assert code(lab, f"/drive/open/{key(lab, f)}.jpg") == 404


def close_by_moving(box):
    return box.boss.post("/files/move", json={"file_ids": [box.a["id"]], "target_id": box.priv})


def close_by_moving_folder(box):
    top = folder(box.boss, "锁", restricted=True)
    return box.boss.post("/files/move", json={"folder_ids": [box.pub], "target_id": top})


CLOSE = {
    "移出": close_by_moving, "整个文件夹移进受限的": close_by_moving_folder,
    "删除": lambda x: x.boss.delete("/files", params={"ids": x.a["id"]}),
    "删除文件夹": lambda x: x.boss.delete(f"/files/folders/{x.pub}"),
    "设为受限": lambda x: x.boss.put(f"/files/folders/{x.pub}", json={"restricted": True}),
    "取消公开": lambda x: x.boss.put(f"/files/folders/{x.pub}/open", json={"open": False}),
}


@pytest.mark.parametrize("how", CLOSE)
def test_gone_before_it_returns(box, how):
    at = info(box.boss, box.a)["open_path"]
    small = at.replace(".jpg", "-800.webp")
    assert code(box, at) == code(box, small) == 200 and len(copies()) == 2
    assert CLOSE[how](box).status_code in (200, 204)
    assert copies() == set()  # 网关直接提供的那一份也没了
    got = box.out.get(at)
    assert got.status_code == 404 and got.headers["cache-control"] == "no-store" and code(box, small) == 404


def test_same_address_after_moving_back_and_new_version(box):
    at = info(box.boss, box.a)["open_path"]
    old = box.out.get(at)
    close_by_moving(box)
    box.boss.post("/files/move", json={"file_ids": [box.a["id"]], "target_id": box.pub})
    assert info(box.boss, box.a)["open_path"] == at and box.out.get(at).content == old.content
    box.boss.post(f"/files/{box.a['id']}/versions", files={"file": ("n.jpg", photo(size=(50, 60)))})
    assert copies() == set()
    new = box.out.get(at, headers={"If-None-Match": old.headers["etag"]})
    assert info(box.boss, box.a)["open_path"] == at and Image.open(io.BytesIO(new.content)).size == (50, 60)


def test_restricted_stays_closed_afterwards(box):
    """受限过的，取消受限以后不会自己变回公开。"""
    inner = folder(box.boss, "里面", parent_id=box.pub)
    box.boss.put(f"/files/folders/{inner}/open", json={"open": True})
    for on in (True, False):
        box.boss.put(f"/files/folders/{box.pub}", json={"restricted": on})
    assert not any(f["open"] or f["opened"] for f in box.boss.get("/files/folders").json())


def test_inherits_but_not_restricted(box):
    inner, shut = folder(box.boss, "里面", parent_id=box.pub), folder(box.boss, "锁", parent_id=box.pub, restricted=True)
    f, g = up(box.boss, "c.png", photo("PNG"), folder_id=inner), up(box.boss, "d.png", photo("PNG"), folder_id=shut)
    assert info(box.boss, f)["open_path"] and info(box.boss, g)["open_path"] is None
    assert code(box, f"/drive/open/{key(box, g)}.png") == 404
    assert box.boss.put(f"/files/folders/{shut}/open", json={"open": True}).status_code == 400
    assert box.boss.get(f"/files/folders/{box.pub}/open").json() == {"files": 2, "images": 2, "kept": 0, "folders": 1, "closed": False}


def test_nobody_publishes_by_the_side_door(box):
    """没有 files:publish 的人，不能借移动、复制、恢复、取消受限把不公开的变公开。自己上传进去可以。"""
    ann = box.ann
    assert ann.put(f"/files/folders/{box.priv}/open", json={"open": True}).status_code == 403
    assert ann.get(f"/files/folders/{box.priv}/open").status_code == 403
    assert ann.post("/files/move", json={"file_ids": [box.b["id"]], "target_id": box.pub}).status_code == 403
    assert ann.post("/files/move", json={"folder_ids": [box.priv], "target_id": box.pub}).status_code == 403
    assert ann.post("/files/copy", json={"file_ids": [box.b["id"]], "target_id": box.pub}).status_code == 403
    assert ann.post("/files/copy", json={"folder_ids": [box.priv], "target_id": box.pub}).status_code == 403
    assert code(box, f"/drive/open/{key(box, box.b)}.jpg") == 404 and info(box.boss, box.b)["folder_id"] == box.priv
    box.boss.delete("/files", params={"ids": box.a["id"]})
    assert ann.post("/files/restore", params={"ids": box.a["id"]}).status_code == 403
    assert up(ann, "mine.jpg", photo(), folder_id=box.pub)["open_path"]
    shut = folder(box.boss, "锁", parent_id=box.pub, restricted=True)
    helper = box.client(MEMBER + " files:restricted", id=3)
    assert helper.put(f"/files/folders/{shut}", json={"restricted": False}).status_code == 403
    assert box.boss.post("/files/restore", params={"ids": box.a["id"]}).status_code == 204 and info(box.boss, box.a)["open_path"]


def test_copy_has_its_own_address(box):
    box.boss.post("/files/copy", json={"file_ids": [box.a["id"]], "target_id": box.priv})
    with box.site.session() as db:
        keys = db.scalars(select(FileItem.link_key)).all()
    assert len(set(keys)) == len(keys) == 3 and None not in keys


def test_other_kinds_of_files(box):
    box.site.stored["allowed_extensions"] = "txt,html,svg,heic,jpg,pdf,mp4"
    put = lambda name, data: up(box.boss, name, data, folder_id=box.pub)  # noqa: E731
    page = box.out.get(put("x.html", b"<script>1</script>")["open_path"])
    assert page.headers["content-disposition"].startswith("attachment") and "sandbox" in page.headers["content-security-policy"]
    svg = box.out.get(put("x.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>")["open_path"])
    assert svg.headers["content-type"] == "image/svg+xml" and svg.headers["content-security-policy"].startswith("sandbox; default-src 'none'")
    assert svg.headers["x-content-type-options"] == "nosniff"
    heic = put("x.heic", b"GPS")
    assert heic["opened"] is True and heic["open_path"] is None and code(box, f"/drive/open/{key(box, heic)}.heic") == 404
    fake = put("fake.jpg", b"<html><script>1</script>")  # 冒充的图片不会原样给出去
    assert code(box, fake["open_path"]) == 404
    assert box.out.get(put("x.mp4", b"0123456789")["open_path"], headers={"Range": "bytes=2-4"}).content == b"234"


def test_moved_away_while_being_made(box, monkeypatch):
    """做图做到一半被移走了，做好的不能再放回去。"""
    at, real = info(box.boss, box.a)["open_path"], clean.strip

    def slow(src, out):
        real(src, out)
        assert close_by_moving(box).status_code == 204

    monkeypatch.setattr(clean, "strip", slow)
    assert code(box, at) == 404 and copies() == set()


def test_sweep_after_setting_is_off(box):
    assert code(box, info(box.boss, box.a)["open_path"]) == 200 and copies()
    box.site.stored["public_folders"] = False
    with box.site.session() as db:
        assert opened.sweep(db) == 1
    assert copies() == set()


def test_list_and_ability(box):
    names = lambda **q: [f["name"] for f in box.boss.get("/files", params=q).json()["items"]]  # noqa: E731
    assert names(opened=True) == ["a.jpg"] and names(opened=False) == ["b.jpg"]
    it = box.kit.service("drive.public")
    with box.site.session() as db:
        me = type("Me", (), {"id": 1, "perms": frozenset(["files:view"])})()
        assert it.folders(db, me) == [{"id": box.pub, "name": "图床", "path": "/图床"}]
        assert db.scalars(it.images(db)).all() == [box.a["id"]] and db.scalars(it.images(db, box.priv)).all() == []
        got = it.links(db, [box.a["id"], box.b["id"]])
    assert list(got) == [box.a["id"]] and got[box.a["id"]]["url"].startswith("https://site.test/api/drive/open/")
    assert code(box, got[box.a["id"]]["sizes"][400]) == 200


def test_old_files_get_an_address(box):
    """升级以前的文件没有编号。设公开、移进去、重启时补。"""
    with box.site.session() as db:
        db.execute(text("UPDATE files SET link_key = NULL"))
        db.commit()
    assert info(box.boss, box.a)["open_path"] is None
    box.boss.post("/files/move", json={"file_ids": [box.b["id"]], "target_id": box.pub})
    assert info(box.boss, box.a)["open_path"] and info(box.boss, box.b)["open_path"]


def test_filling_in_addresses_is_not_an_edit(box):
    rt.queue.stop()  # 后台做完缩略图也会动更新时间
    with box.site.session() as db:
        db.execute(text("UPDATE files SET link_key = NULL, updated_at = NULL"))
        db.commit()
        opened.fill(db)
        db.commit()
        item = db.get(FileItem, box.a["id"])
        assert item.link_key and item.updated_at is None


def test_site_can_refuse(box, monkeypatch):
    """站点按文件夹拒绝。自己管公开流程、又没说公开文件夹怎么办的，一律不行，已经公开的也打不开。"""
    at, go = info(box.boss, box.a)["open_path"], lambda f: box.boss.put(f"/files/folders/{f}/open", json={"open": True})
    asked = []

    class Mine(ports.DriveHost):
        def publish(self, *a):
            asked.append(a)

    monkeypatch.setattr(rt, "site", Mine())
    r = go(box.priv)
    assert r.status_code == 409 and "自己的公开流程" in r.text and code(box, at) == 404
    Mine.open_refused = lambda self, db, user, folder: "要先审批" if folder.name == "私有" else None
    r = go(box.priv)
    assert r.status_code == 403 and "要先审批" in r.text and code(box, at) == 200
    with box.site.session() as db:
        assert asked == [] and not db.get(FileItem, box.a["id"]).public


def test_direct_writes_are_not_limited(lab, monkeypatch):
    """站点代码直接存文件的，不看容量和剩余空间。"""
    monkeypatch.setattr(rt.site, "disk_free", lambda: 0)
    assert storage.save_stream(io.BytesIO(b"x"), "txt", 10)[1] == 1


def test_changed_while_on_the_old_version(box):
    """换回旧版期间换了内容，旧版不删副本。再升级后给的是新内容，没改过的不重做。"""
    other = up(box.boss, "c.jpg", photo(size=(300, 200)), folder_id=box.pub)
    at, keep = info(box.boss, box.a)["open_path"], other["open_path"]
    assert code(box, at) == code(box, keep) == 200
    with box.site.session() as db:
        for p in rt.site.public_dir().iterdir():
            os.utime(p, (time.time() + 60,) * 2)
        opened.drop_old(db)
        assert len(copies()) == 2
        path, sha = db.execute(select(FileItem.storage_path, FileItem.sha256).where(FileItem.id == box.b["id"])).one()
        db.execute(text("UPDATE files SET storage_path = :p, sha256 = :s, updated_at = CURRENT_TIMESTAMP WHERE id = :i"), {"p": path, "s": sha, "i": box.a["id"]})
        db.commit()
        os.utime(rt.site.public_dir() / at.rsplit("/", 1)[1], (time.time() - 60,) * 2)
        opened.drop_old(db)
    assert copies() == {keep.rsplit("/", 1)[1]}
    assert Image.open(io.BytesIO(box.out.get(at).content)).size == (640, 480)


def test_far_too_many_pixels(box, monkeypatch):
    """像素多到 Pillow 不肯打开的，当作没有，不报错。"""
    at = info(box.boss, box.a)["open_path"]
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    monkeypatch.setattr(opened, "_bad", {})  # 记下的失败不要带到别的测试里
    assert code(box, at) == code(box, at.replace(".jpg", "-400.webp")) == 404


# ---------------- 容量 ----------------

def test_quota_counts_shared_content_once(lab):
    c = lab.client(ALL)
    up(c, "a.txt", b"x" * 1000)
    up(c, "b.txt", b"x" * 1000)
    f = up(c, "c.txt", b"y" * 500)
    c.post(f"/files/{f['id']}/versions", files={"file": ("c.txt", b"z" * 300)})
    assert c.get("/files/space").json()["used"] == 1800
    assert lab.client("files:view").get("/files/space").status_code == 403


def test_full(lab, monkeypatch):
    from eavekit_drive import space

    c = lab.client(ALL)
    f = up(c, "a.txt", b"x" * 1000)
    monkeypatch.setattr(space, "GB", 1500)
    lab.site.stored["quota_gb"] = 1
    full = c.post("/files", files={"file": ("b.txt", b"y" * 600)})
    assert full.status_code == 507 and "1 GB" in full.json()["detail"]
    assert c.put(f"/files/{f['id']}/content", json={"content": "y" * 600}).status_code == 507
    assert up(c, "same.txt", b"x" * 1000) and up(c, "small.txt", b"y" * 400)  # 内容相同的不占地方
    stored = [p for p in rt.site.files_dir().rglob("*") if p.is_file()]
    assert len(stored) == 2  # 没留下半截


def test_low_disk(lab, monkeypatch):
    c = lab.client(ALL)
    monkeypatch.setattr(type(rt.site), "disk_free", lambda self: 100 * 1024 * 1024)
    assert c.post("/files", files={"file": ("b.txt", b"y")}).status_code == 507
    lab.site.stored["keep_free_mb"] = 90
    assert up(c, "b.txt", b"y")
    assert c.post("/files", files={"file": ("c.txt", b"y" * 6 * 1024 * 1024)}).status_code == 507  # 先进临时目录再抄一份，要两倍
    lab.site.stored["keep_free_mb"] = 0
    assert up(c, "c.txt", b"y" * 6 * 1024 * 1024)
    monkeypatch.setattr("eavekit_drive.space._same_disk", lambda a, b: False)
    monkeypatch.setattr("shutil.disk_usage", lambda p: namedtuple("U", "total used free")(1, 1, 1))
    assert "临时目录" in c.post("/files", files={"file": ("d.txt", b"y" * 2 * 1024 * 1024)}).json()["detail"]


def test_huge_png_has_no_thumbnail(lab):
    lab.site.stored["max_image_mp"] = 2
    c = lab.client(ALL)
    f = up(c, "big.png", photo("PNG", (2100, 1000)))
    g = up(c, "big.jpg", photo("JPEG", (2200, 2000)))
    while rt.queue.run_one():
        pass
    f, g = info(c, f), info(c, g)
    assert (f["derive_state"], f["width"]) == ("done", 2100) and c.get(f"/files/{f['id']}/thumb", params={"k": f["preview_key"]}).status_code == 404
    assert c.get(f"/files/{g['id']}/thumb", params={"k": g["preview_key"]}).status_code == 200  # JPG 边读边缩，不用整张解开


