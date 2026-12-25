import pytest
from eavekit import Plugin, testing

from eavekit_drive import DrivePlugin
from eavekit_drive.ports import rt


class Search(Plugin):
    """假的检索，只记下说过什么。"""

    name = "search"
    title = "检索"
    protocol = "0.1"
    provides = ("search",)

    def setup(self, kit):
        super().setup(kit)
        self.told = []
        kit.provide("search", self)

    def changed(self, db, kind, ids):
        self.told.append(("changed", kind, list(ids)))

    def forget(self, db, kind, ids):
        self.told.append(("forget", kind, list(ids)))


@pytest.fixture
def lab(tmp_path):
    """装好网盘和假检索的站点，参数全用默认的。"""
    old = dict(vars(rt))
    with testing.lab(tmp_path, Search(), DrivePlugin(), capabilities={"storage", "step_up"}) as it:
        it.search = it.kit.service("search")
        yield it
    vars(rt).clear()
    vars(rt).update(old)
