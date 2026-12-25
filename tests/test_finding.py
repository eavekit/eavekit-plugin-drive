"""默认参数装上就能用；登记给检索的，只给看得到的人。"""

import pytest
from eavekit.testing import Me
from fastapi import HTTPException

from eavekit_drive import finding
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
