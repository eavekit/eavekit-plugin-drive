"""每个插件都要过的，一般不用改。"""

import ast
import json
import re
import subprocess
import sys
import tomllib
from importlib.metadata import entry_points
from pathlib import Path

from eavekit import Kit, check

from eavekit_drive import DrivePlugin, ports

ROOT = Path(__file__).parent.parent


def test_easy_to_maintain(lab):
    assert check.problems(Kit(lab.site, [DrivePlugin()])) == []


def test_same_version_everywhere():
    here = DrivePlugin.version
    assert tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"] == f"{here}+eave"
    assert json.loads((ROOT / "web/package.json").read_text("utf-8"))["version"] == here
    assert f"protocol: '{DrivePlugin.protocol}'" in (ROOT / "web/index.js").read_text("utf-8")


def test_changelog():
    """最新一段就是当前版本，每个版本都有更新内容、升级和回退三项。发布说明直接取这里的文字。"""
    parts = re.split(r"^## +", (ROOT / "CHANGELOG.md").read_text("utf-8"), flags=re.M)[1:]
    assert re.match(rf"{re.escape(DrivePlugin.version)} - (\d{{4}}-\d{{2}}-\d{{2}}|未发布)\n", parts[0])
    for part in parts:
        assert re.findall(r"^\*\*(.+)\*\*$", part, re.M) == ["更新内容", "升级", "回退"], part.splitlines()[0]


def test_can_be_made_without_arguments():
    """以后要能在后台安装，创建时不能要参数。站点非传不可的，删掉这条，并在说明里写清楚。"""
    assert DrivePlugin().name == "drive"


def test_can_be_found():
    """后台安装靠安装包里的入口点找到插件类。"""
    here = [e for e in entry_points(group="eavekit.plugins") if e.name == DrivePlugin.name]
    assert [e.load() for e in here] == [DrivePlugin]


def test_upgrade_twice_and_stop_twice(lab):
    lab.kit.prepare()
    lab.kit.check()
    lab.kit.stop()
    lab.kit.start()
    assert Kit(lab.site, [DrivePlugin()]).pending() == []


def test_both_sides_know_the_same_extensions():
    from eavekit_drive import media
    from eavekit_drive.api import edit

    js = (ROOT / "web/media.js").read_text("utf-8") + (ROOT / "web/text.js").read_text("utf-8")
    told = {name: set(re.findall(r"'(\w+)'", body)) for name, body in re.findall(r"export const (\w+) = new Set\(\[(.*?)\]\)", js, re.S)}
    assert told["VIDEO_EXTS"] == set(media.VIDEO_EXTS) and told["AUDIO_EXTS"] == set(media.AUDIO_EXTS) and told["TEXT_EXTS"] == set(edit.EDITABLE)


def test_can_be_packed():
    """打插件包时只读源码、不运行代码：名字和版本要直接写出来，不能引用别处的变量。"""
    body = next(n for n in ast.parse((ROOT / "eavekit_drive/__init__.py").read_text("utf-8")).body if isinstance(n, ast.ClassDef) and n.name == "DrivePlugin")
    told = {n.targets[0].id: n.value for n in body.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    plain = ("name", "title", "tags", "protocol", "version", "project", "needs", "uses", "provides")
    assert {k: ast.literal_eval(told[k]) for k in plain} == {k: getattr(DrivePlugin, k) for k in plain}
    assert DrivePlugin.name == ports.NAME


def test_pymupdf_waits_until_needed():
    """PyMuPDF 占内存，装好插件、列出接口都不该加载它。另开一个进程看，别的测试可能已经用过它。"""
    code = "import sys, eavekit_drive, eavekit_drive.api, eavekit_drive.derive, eavekit_drive.pdf; sys.exit('pymupdf' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode == 0
