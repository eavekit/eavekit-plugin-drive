"""默认参数装上就能用；登记给检索的，只给看得到的人。"""

import pytest
from eavekit.testing import Me
from fastapi import HTTPException
from test_drive import png

from eavekit_drive import DriveHost, finding, trashcare
from eavekit_drive import service as drive
from eavekit_drive.models import FileItem, Folder
from eavekit_drive.ports import rt

PLAIN = "files:view files:download files:upload files:edit files:delete"
BOSS = f"{PLAIN} files:delete_any files:restricted files:purge"


def up(me, name, data=b"hello", **form):
    r = me.post("/files", files={"file": (name, data)}, data=form)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def seen(db, who, stmt=finding.visible):
    return set(db.scalars(stmt(db, Me(who[0], frozenset(who[1].split())))))


def test_only_files_this_person_may_see(lab):
    boss, ann = lab.client(BOSS), lab.client(PLAIN, 2)
    secret = boss.post("/files/folders", json={"name": "内部", "restricted": True}).json()["id"]
    a, b, c = up(ann, "公开.txt"), up(boss, "工资.txt", b"secret", folder_id=secret), up(boss, "扔掉.txt", b"x")
    boss.delete("/files", params={"ids": c})
    with lab.site.session() as db:
        assert seen(db, (2, PLAIN)) == {a} and seen(db, (1, BOSS)) == {a, b} and seen(db, (3, "")) == set()
        assert set(finding.look(db, Me(2, frozenset(PLAIN.split())), [a, b, c])) == {a}
        shown = finding.look(db, Me(1, frozenset(BOSS.split())), [b])[b]
        assert (shown.title, shown.link) == ("工资.txt", f"/drive?file={b}")
        assert set(finding.read(db, [a, b, c])) == {a, b} and set(db.scalars(finding.every(db))) == {a, b}
        assert set(db.scalars(finding.within(db, Me(1, frozenset(BOSS.split())), secret))) == {b}
        with pytest.raises(HTTPException):
            finding.within(db, Me(2, frozenset(PLAIN.split())), secret)


def test_what_goes_into_the_index(lab):
    me = lab.client(BOSS)
    i = up(me, "记录.txt", "太湖水样".encode(), tags="采样,夏天", remark="给老师看")
    rt.queue.run_pending()
    with lab.site.session() as db:
        got = finding.read(db, [i])[i]
        assert got.title == "记录.txt" and got.body == "采样、夏天；给老师看\n太湖水样" and got.extra["path"] == "/" and got.at
    assert ("changed", "file", [i]) in lab.search.told
    me.delete("/files", params={"ids": i})
    assert me.delete("/files/purge", params={"ids": i}).status_code == 204
    assert lab.search.told[-1] == ("forget", "file", [i])


def test_purge_needs_its_own_permission(lab):
    i = up(lab.client(BOSS), "a.txt")
    lab.client(BOSS).delete("/files", params={"ids": i})
    assert lab.client(BOSS.replace("files:purge", "")).delete("/files/purge", params={"ids": i}).status_code == 403


def test_signatures_outlive_a_restart_with_a_vault(lab, monkeypatch):
    class Vault:
        def tag(self, what, value):
            return f"{what}|{value}".encode().hex()[::-1]

    real = lab.kit.service
    monkeypatch.setattr(lab.kit, "service", lambda name: Vault() if name == "vault" else real(name))
    k, other = rt.site.sign("raw", 7), type(rt.site)()
    assert other.check_sign(k, "raw", 7) and not other.check_sign(k, "preview", 7) and not other.check_sign(k, "raw", 8)


@pytest.mark.parametrize("name,q", [("1" * 200, "1" * 16 + "x"), ("a" * 200, "a" * 23 + "b")])
def test_repeated_letters_do_not_hang(lab, name, q):
    import time

    me = lab.client(BOSS)
    up(me, f"{name}.txt")
    began = time.monotonic()
    assert me.get("/files", params={"q": q}).status_code == 200 and time.monotonic() - began < 2


def test_indexes_come_with_the_tables(lab):
    from sqlalchemy import text

    if lab.site.engine().dialect.name == "postgresql":
        with lab.site.session() as db:
            assert {"ix_file_texts_tsv", "ix_files_name_py_trgm"} <= set(db.scalars(text("SELECT indexname FROM pg_indexes")))


def test_photos_for_the_album(lab):
    """给照片识别的：看得到的和网盘一样，标签能搜到，人名搜不到。"""
    from sqlalchemy import select

    boss, ann, it = lab.client(BOSS), lab.client(PLAIN, 2), lab.kit.service("files.photos")
    secret = boss.post("/files/folders", json={"name": "内部", "restricted": True}).json()["id"]
    a, b, note = up(ann, "一.png", png()), up(boss, "二.PNG", png((30, 30)), folder_id=secret), up(ann, "三.txt")
    rt.queue.run_pending()
    plain, admin = Me(2, frozenset(PLAIN.split())), Me(1, frozenset(BOSS.split()))
    with lab.site.session() as db:
        ids = lambda stmt: set(db.scalars(stmt.with_only_columns(FileItem.id)))
        base, pic = select(FileItem), db.get(FileItem, a)
        assert ids(it.images(it.visible(db, plain, base))) == {a} and ids(it.images(it.visible(db, admin, base))) == {a, b}
        assert it.takes(pic) and not it.takes(db.get(FileItem, note)) and it.show(pic)["width"] == 600 and it.path(db, pic).read_bytes() == png()
        assert ids(it.in_folder(db, admin, base, str(secret), True)) == {b} == ids(it.in_folder(db, admin, base, str(secret), False))
        for folder, code in ((str(secret), 404), ("x", 400)):
            with pytest.raises(HTTPException) as e:
                it.in_folder(db, plain, base, folder, False)
            assert e.value.status_code == code
        it.set_labels(db, pic, {"people": ["张三"], "place": "太湖", "scenes": ["湖泊", "合影"]})
        it.save_text(db, pic, "水站", {"engine": "x"})
        it.save_text(db, pic, "", {"engine": "x"})
        db.commit()
        assert ids(it.search(db, base, "太湖")) == ids(it.search(db, base, "合影")) == ids(it.search(db, base, "水站")) == {a}
        assert ids(it.search(db, base, "张三")) == set() and "张三" not in finding.read(db, [a])[a].body and "太湖" in finding.read(db, [a])[a].body
    assert "张三" not in ann.get(f"/files/{a}").text


class Tasks(DriveHost):
    """2 号能进私有的任务附件。"""

    def private_folders(self, db, user, folders):
        return {f.id for f in folders} if user.id == 2 else set()


def folder(me, name, parent=None, **more):
    return me.post("/files/folders", json={"name": name, "parent_id": parent, **more}).json()["id"]


def private(lab, parent=None):
    with lab.site.session() as db:
        f = Folder(name="任务附件", system="task:1", restricted=False, parent_id=parent)
        db.add(f)
        db.commit()
        return f.id


def test_a_folder_with_something_unseen_stays(lab):
    boss, ann = lab.client(BOSS), lab.client(PLAIN, 2)
    top = folder(ann, "安的")
    inner = folder(boss, "合同", top, restricted=True)
    up(boss, "合同.txt", folder_id=inner)
    r = ann.delete(f"/files/folders/{top}")
    assert r.status_code == 403 and "无权查看" in r.json()["detail"] and "合同" not in r.json()["detail"]
    assert lab.client(f"{PLAIN} files:delete_any", 3).delete(f"/files/folders/{top}").status_code == 403
    assert boss.delete(f"/files/folders/{top}").status_code == 204
    assert lab.client("files:view files:purge", 3).delete("/files/purge", params={"folder_ids": top}).status_code == 403
    assert boss.delete("/files/purge", params={"folder_ids": top}).status_code == 204


def test_purge_only_what_one_can_see(lab):
    boss = lab.client(BOSS)
    secret = folder(boss, "内部", restricted=True)
    i = up(boss, "工资.txt", folder_id=secret)
    boss.delete("/files", params={"ids": i})
    assert lab.client("files:purge", 3).delete("/files/purge", params={"ids": i}).status_code == 403
    cleaner = lab.client("files:view files:purge", 3)
    boss.delete(f"/files/folders/{secret}")
    assert cleaner.delete("/files/purge", params={"ids": i}).status_code == 404
    assert cleaner.delete("/files/purge", params={"folder_ids": secret}).status_code == 404
    assert boss.delete("/files/purge", params={"ids": i}).status_code == 204


def test_pictures_go_with_the_original(lab):
    me, data = lab.client(BOSS), png()
    a, b = up(me, "身份证.png", data), up(me, "同一张.png", data)
    rt.queue.run_pending()
    made = lambda: [p for p in rt.site.derived_dir().rglob("*") if p.is_file()]
    assert made()
    lab.site.stored["purge_hold_days"] = 0
    for i, left in ((a, True), (b, False)):  # 还有一个在用的，图留着
        me.delete("/files", params={"ids": i})
        assert me.delete("/files/purge", params={"ids": i}).status_code == 204
        with lab.site.session() as db:
            trashcare.release_holds(db)
        assert bool(made()) is left
    assert [p for p in rt.site.files_dir().rglob("*") if p.is_file()] == []


def test_private_folders_do_not_leak(lab, monkeypatch):
    monkeypatch.setattr(rt, "site", Tasks())
    ann, bob, root = lab.client(PLAIN, 2), lab.client(PLAIN, 3), folder(lab.client(PLAIN, 2), "公开")
    box = private(lab)
    i = up(ann, "附件.txt", folder_id=box)
    for path in ("move", "copy"):
        assert ann.post(f"/files/{path}", json={"file_ids": [i], "target_id": root}).status_code == 403
    assert ann.post("/files/copy", json={"folder_ids": [box], "target_id": root}).status_code == 403
    ann.delete("/files", params={"ids": i})
    with lab.site.session() as db:
        db.get(Folder, box).deleted_at = drive.utcnow()
        db.commit()
    assert ann.post("/files/restore", params={"ids": i}).status_code == 409
    assert ann.post("/files/restore", params={"folder_ids": box}).status_code == 204
    assert ann.post("/files/restore", params={"ids": i}).status_code == 204
    # 有「受限文件夹」权限、又进得去的人能复制，得到的是受限的
    assert lab.client(f"{PLAIN} files:restricted", 2).post("/files/copy", json={"folder_ids": [box], "target_id": root}).status_code == 201
    assert [f["name"] for f in bob.get("/files/folders").json()] == ["公开"] and bob.get("/files").json()["items"] == []


def test_restored_files_are_looked_up_again(lab):
    me = lab.client(BOSS)
    i = up(me, "a.txt")
    me.delete("/files", params={"ids": i})
    lab.search.told.clear()
    me.post("/files/restore", params={"ids": i})
    assert ("changed", "file", [i]) in lab.search.told


def test_only_known_labels_are_searchable(lab):
    me, it = lab.client(BOSS), lab.kit.service("files.photos")
    a = up(me, "一.png", png())
    rt.queue.run_pending()
    with lab.site.session() as db:
        it.set_labels(db, db.get(FileItem, a), {"people": ["张三"], "faces": ["李四"], "place": "太湖"})
        db.commit()
        assert set(rt.site.extra_terms(db.get(FileItem, a))) == {"g_place"}
    b = me.post("/files/copy", json={"file_ids": [a]}).status_code
    assert b == 201
    assert me.post(f"/files/{a}/versions", files={"file": ("二.png", png((9, 9)))}).status_code == 201
    with lab.site.session() as db:
        assert all("gallery" not in (f.meta or {}) for f in db.query(FileItem))
    assert me.get("/files", params={"q": "太湖"}).json()["items"] == []


def test_restricted_inside_private_stays_private(lab, monkeypatch):
    monkeypatch.setattr(rt, "site", Tasks())
    ann, other, box = lab.client(f"{PLAIN}", 2), lab.client(BOSS, 3), private(lab)
    with lab.site.session() as db:
        inner = Folder(name="里层", restricted=True, parent_id=box)
        db.add(inner)
        db.commit()
        inner = inner.id
    monkeypatch.setattr(Tasks, "granted_folders", lambda self, db, user: {inner}, raising=False)
    assert ann.post("/files/move", json={"folder_ids": [inner], "target_id": None}).status_code == 403
    ann.delete(f"/files/folders/{inner}")
    with lab.site.session() as db:
        db.get(Folder, inner).deleted_at = db.get(Folder, box).deleted_at = drive.utcnow()
        db.commit()
    assert ann.post("/files/restore", params={"folder_ids": inner}).status_code == 409
    assert "里层" not in str(other.get("/files/folders").json())


def test_the_place_and_paths_are_kept_back(lab):
    a = up(lab.client(BOSS), "坏.png", b"not a picture")
    rt.queue.run_pending()
    with lab.site.session() as db:
        f = db.get(FileItem, a)
        f.meta = {**f.meta, "gps": [31.2, 120.1]}
        db.commit()
    got = lab.client("files:view", 3).get(f"/files/{a}")
    assert "gps" not in got.json()["meta"] and str(lab.site.folder) not in got.text and "无法处理此文件" in got.text
    assert lab.client(PLAIN, 2).get(f"/files/{a}").json()["meta"]["gps"]
    assert lab.client("files:upload", 3).post("/files", files={"file": ("a.txt", b"x")}).status_code == 403


def test_only_our_own_pictures_are_dropped(lab):
    from eavekit_drive import derive

    me = lab.client(BOSS)
    a = up(me, "一.png", png())
    rt.queue.run_pending()
    with lab.site.session() as db:
        sha = db.get(FileItem, a).sha256
    home = derive.derived_dir(sha)
    for name in ("faces/1.jpg", "p110/1.jpg"):
        (home / name).parent.mkdir(exist_ok=True)
        (home / name).write_bytes(b"x")
    derive.drop(sha)
    assert [str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()] == ["faces/1.jpg"]
    (home / "faces/1.jpg").unlink()
    (home / "faces").rmdir()
    derive.drop(sha)
    derive.drop(sha)
    assert not home.exists()


def test_folders_put_aside(lab, monkeypatch):
    boss = lab.client(BOSS)
    top = folder(boss, "素材")
    a = up(boss, "标志.txt", folder_id=folder(boss, "里层", top))
    up(boss, "别的.txt", b"x")
    monkeypatch.setattr(type(rt.site), "aside", lambda self, f: f.id == top)
    with lab.site.session() as db:
        assert set(db.scalars(finding.aside(db))) == {a}
        monkeypatch.undo()
        assert set(db.scalars(finding.aside(db))) == set()
