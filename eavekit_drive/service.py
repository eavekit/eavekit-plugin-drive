"""网盘的公共逻辑：文件夹可见性、路径、重名处理、去重、检索、预览签名。"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eavekit import i18n
from eavekit.words import terms as textindex
from eavekit.words.match import sounds_like
from fastapi import HTTPException
from sqlalchemy import Select, String, and_, case, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import TSQUERY as _TSQUERY
from sqlalchemy.dialects.postgresql import TSVECTOR as _TSVECTOR
from sqlalchemy.orm import Session

from . import pyindex, storage
from .models import FileItem, FileText, FileVersion, Folder, is_private_folder
from .ports import can, rt
from .text import T


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite 读回来的时间没有时区，当作 UTC。"""
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


EXT_GROUPS: dict[str, set[str]] = {
    "pdf": {"pdf"},
    "image": {"jpg", "jpeg", "png", "gif", "bmp", "webp"},
    "office": {"doc", "docx", "xls", "xlsx", "ppt", "pptx"},
    "text": {"txt", "md", "csv", "json", "yaml", "yml", "toml", "ini", "log", "py", "js", "ts", "sh", "c", "cpp", "h",
             "java", "tex", "css", "sql", "r", "m"},
    "archive": {"zip", "rar", "7z"},
    "video": {"mp4"},
}

_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(name: str) -> str:
    name = _BAD_NAME.sub("_", (name or "").strip()).strip(". ")
    if not name:
        raise HTTPException(400, i18n.local(T("name.empty")))
    return name[:255]


# ---------------- 文件夹 ----------------

@dataclass
class Tree:
    """当前用户能看到的文件夹（不含回收站里的，以及回收站里文件夹下的）。"""

    folders: dict[int, Folder]
    can_download: bool = True  # 当前用户有没有 files:download（决定发不发原文件签名 raw_key）
    open: set[int] | None = None  # 公开的文件夹，列文件时才算，见 api/_common.py 的 file_out

    def visible(self, folder_id: int | None) -> bool:
        return folder_id is None or folder_id in self.folders

    def path(self, folder_id: int | None) -> list[Folder]:
        out: list[Folder] = []
        while folder_id is not None and folder_id in self.folders:
            f = self.folders[folder_id]
            out.append(f)
            folder_id = f.parent_id
        return out[::-1]

    def descendants(self, folder_id: int) -> set[int]:
        children: dict[int | None, list[int]] = {}
        for f in self.folders.values():
            children.setdefault(f.parent_id, []).append(f.id)
        out, stack = set(), [folder_id]
        while stack:
            cur = stack.pop()
            for c in children.get(cur, []):
                if c not in out:
                    out.add(c)
                    stack.append(c)
        return out


def load_tree(db: Session, user: Any | None, include_trashed: bool = False) -> Tree:
    rows = db.scalars(select(Folder)).all()
    by_id = {f.id: f for f in rows}
    can_restricted = user is None or can(user, "files:restricted")
    # 受限文件夹也有例外，如私有项目的材料文件夹，项目成员照样能看能用，由站点说了算（ports.py）
    granted = set() if can_restricted else rt.site.granted_folders(db, user)
    private = [f for f in rows if is_private_folder(f)]
    if private:
        mine = {f.id for f in private} if user is None else rt.site.private_folders(db, user, private)
    ok: dict[int, Folder] = {}

    def good(f: Folder, depth: int = 0) -> bool:
        if depth > 64:  # 防御：数据里出现环
            return False
        if f.deleted_at is not None and not include_trashed:
            return False
        if is_private_folder(f):
            if f.id not in mine:
                return False
        elif f.restricted and not can_restricted and f.id not in granted:
            return False
        if f.parent_id is None:
            return True
        parent = by_id.get(f.parent_id)
        return parent is not None and good(parent, depth + 1)

    for f in rows:
        if good(f):
            ok[f.id] = f
    return Tree(ok, can_download=user is None or can(user, "files:download"))


def closed(f: Folder) -> bool:
    """不是人人看得到的：受限的，和私有的。"""
    return bool(f.restricted) or is_private_folder(f)


def keeps_closed(tree: Tree, f: Folder) -> bool:
    """这个文件夹换到哪里都和现在一样严：自己是私有的，或者是受限的、外面又没有私有的。"""
    root = tree.folders.get(restricted_root(tree, f.parent_id) or 0)
    return is_private_folder(f) or bool(f.restricted) and not (root and is_private_folder(root))


def restricted_root(tree: Tree, folder_id: int | None) -> int | None:
    """folder_id 所在的受限范围：自己或最近一层受限祖先的 id；不在任何受限文件夹里时返回 None。私有文件夹也算受限，
    而且里面再套受限的也按外面那层私有的算：有 files:restricted 的人进得去受限的，进不去私有的。"""
    if private := next((f.id for f in tree.path(folder_id) if is_private_folder(f)), None):
        return private
    for f in reversed(tree.path(folder_id)):
        if closed(f):
            return f.id
    return None


def guard_leave_restricted(tree: Tree, user: Any, sources: list[int | None], target_id: int | None, verb: str) -> None:
    """没有 files:restricted 的人（例如私有项目成员）只能在同一个受限范围里移动、复制，
    不能把受限文件夹里的文件挪到外面，让看不到这个文件夹的人也能看到。sources 是源文件所在的文件夹。"""
    if can(user, "files:restricted"):
        return
    dest = restricted_root(tree, target_id)
    for fid in sources:
        src = restricted_root(tree, fid)
        if src is not None and src != dest:
            raise HTTPException(403, i18n.local(T("leave", verb=verb)))


def get_folder(tree: Tree, folder_id: int | None) -> Folder | None:
    if folder_id is None:
        return None
    f = tree.folders.get(folder_id)
    if f is None:
        raise HTTPException(404, i18n.local(T("folder.none")))
    return f


MAX_PATH_DEPTH = 32


def split_rel_path(rel: str) -> list[str]:
    """批量上传带的相对目录（如「活动/照片/2023」）拆成各级文件夹名。
    只接受相对路径：开头的 / 和空段、「.」会被忽略，出现「..」或盘符直接拒绝；每段按普通文件夹名清理。"""
    parts = [p.strip() for p in (rel or "").replace("\\", "/").split("/")]
    parts = [p for p in parts if p and p != "."]
    if any(p == ".." for p in parts):
        raise HTTPException(400, i18n.local(T("path.up")))
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        raise HTTPException(400, i18n.local(T("path.relative")))
    if len(parts) > MAX_PATH_DEPTH:
        raise HTTPException(400, i18n.local(T("path.deep", n=MAX_PATH_DEPTH)))
    return [clean_name(p) for p in parts]


def ensure_path(db: Session, tree: Tree, parent_id: int | None, parts: list[str], username: str) -> int | None:
    """在 parent_id 下按 parts 逐级找同名文件夹，没有就新建，返回最后一级的 id。
    只会并进当前账号看得到的同名文件夹；看不到的（受限）不会并进去，而是另建一个带序号的。新建的会加进 tree。"""
    cur = parent_id
    for name in parts:
        hit = next((f for f in tree.folders.values() if f.parent_id == cur and f.name == name and f.system is None), None)
        if hit is None:
            f = Folder(name=unique_folder_name(db, cur, name), parent_id=cur, restricted=False, created_by=username)
            db.add(f)
            db.flush()
            tree.folders[f.id] = f
            hit = f
        cur = hit.id
    return cur


def unique_folder_name(db: Session, parent_id: int | None, name: str, exclude: int | None = None) -> str:
    q = select(Folder.name).where(Folder.deleted_at.is_(None),
                                  Folder.parent_id.is_(None) if parent_id is None else Folder.parent_id == parent_id)
    if exclude is not None:
        q = q.where(Folder.id != exclude)
    return _unique(name, set(db.scalars(q).all()))


def same_name_file(db: Session, folder_id: int | None, name: str) -> FileItem | None:
    """文件夹里没删的同名文件（批量上传判断冲突用）。"""
    return db.scalars(select(FileItem).where(
        FileItem.deleted_at.is_(None), FileItem.name == name,
        FileItem.folder_id.is_(None) if folder_id is None else FileItem.folder_id == folder_id).limit(1)).first()


def unique_file_name(db: Session, folder_id: int | None, name: str, exclude: int | None = None) -> str:
    q = select(FileItem.name).where(FileItem.deleted_at.is_(None),
                                    FileItem.folder_id.is_(None) if folder_id is None else FileItem.folder_id == folder_id)
    if exclude is not None:
        q = q.where(FileItem.id != exclude)
    return _unique(name, set(db.scalars(q).all()))


def _unique(name: str, used: set[str]) -> str:
    if name not in used:
        return name
    p = Path(name)
    stem, suffix = (p.stem, p.suffix) if p.suffix and len(p.suffix) <= 6 else (name, "")
    n = 2
    while f"{stem}({n}){suffix}" in used:
        n += 1
    return f"{stem}({n}){suffix}"


# ---------------- 去重 ----------------

def find_same_content(db: Session, sha: str, size: int) -> str | None:
    """已有相同内容（含历史版本、回收站里的）时返回它的存储路径，用来共用同一份文件。"""
    for model in (FileItem, FileVersion):
        for path in db.scalars(select(model.storage_path).where(model.sha256 == sha, model.size == size).limit(3)):
            try:
                if storage.resolve(path).is_file():
                    return path
            except HTTPException:
                continue
    return None


def duplicates(db: Session, tree: Tree, sha: str, exclude: int) -> list[FileItem]:
    rows = db.scalars(select(FileItem).where(FileItem.sha256 == sha, FileItem.id != exclude,
                                             FileItem.deleted_at.is_(None)).limit(5)).all()
    return [r for r in rows if tree.visible(r.folder_id)]


def path_in_use(db: Session, rel: str) -> bool:
    if db.scalar(select(FileItem.id).where(FileItem.storage_path == rel).limit(1)):
        return True
    return db.scalar(select(FileVersion.id).where(FileVersion.storage_path == rel).limit(1)) is not None


# ---------------- 检索 ----------------

def apply_search(db: Session, q: Select, text_q: str, user: Any = None) -> tuple[Select, list[str]]:
    """在文件名、标签、备注、正文（PDF 文字层 / 文本 / 以后的 OCR）里找，返回加了条件和排序的查询。

    给了 user 时，照片里认出的人也算命中，谁能这样找由站点的 person_match 定；人名不进公共检索词，免得没权限的人按人搜到。

    文件名和标签还能按拼音找（见 pyindex.py）：全拼、首字母、混着打、同音错字、跳字缩写，
    以及打错一两个字母的相似匹配；正文也能按全拼和首字母找，权重最低。
    排序：文件名包含原词 > 正文原样命中 > 文件名拼音 > 文件名跳字 > 正文拼音 > 拼错字母。
    跳字缩写只在原样和文件名拼音都没结果时才用，拼错字母只在前面全都没结果时才用。"""
    words = textindex.query_terms(text_q)
    like = f"%{text_q.strip()}%"
    name_hit = FileItem.name.ilike(like)
    q = q.outerjoin(FileText, FileText.file_id == FileItem.id)
    pg = db.get_bind().dialect.name == "postgresql"
    vec = cast(FileText.terms, _TSVECTOR)

    def text_hit(ws: list[str]):
        if pg:
            return vec.op("@@")(cast(literal(" & ".join(ws)), _TSQUERY))
        padded = literal(" ") + func.coalesce(FileText.terms, "") + literal(" ")  # SQLite（测试）：逐词 LIKE
        return and_(*[padded.like(f"% {w} %") for w in ws])

    person_hit = rt.site.person_match(db, user) if user is not None and text_q.strip() else None
    if person_hit is not None:
        # 每个词要么在正文/标签里，要么是认出的人名；多个词同时满足
        parts = []
        for tok in text_q.split():
            tw = textindex.query_terms(tok)
            if tw:  # 切不出检索词的符号（如「-」）忽略，和没有人物权限时一致
                parts.append(or_(person_hit(tok), text_hit(tw)))
        hit = and_(*parts) if parts else (text_hit(words) if words else None)
    elif words:
        hit = text_hit(words)
    else:
        hit = None

    # 拼音：每个词要么原样命中，要么拼音命中；多个词同时满足
    contig, gapped, any_py = [], [], False
    for tok in text_q.split()[:8]:
        exact = [FileItem.name.ilike(f"%{tok}%")]
        tw = textindex.query_terms(tok)
        if tw:
            exact.append(text_hit(tw))
        if person_hit is not None:
            exact.append(person_hit(tok))
        c, g = sounds_like(db, FileItem.name_py, tok), sounds_like(db, FileItem.name_py, tok, gaps=True)
        if c is not None:
            any_py = True
        contig.append(or_(*exact, c) if c is not None else or_(*exact))
        gapped.append(or_(*exact, g) if g is not None else or_(*exact))
    py_hit = and_(*contig) if any_py else None
    gap_hit = and_(*gapped) if any_py else None
    # 正文的拼音：每个词要么文件名或正文原样命中、要么文件名拼音命中、要么正文拼音命中；排在文件名拼音之后
    body, any_body = [], False
    for tok, c_or_exact in zip(text_q.split()[:8], contig, strict=False):
        cq = pyindex.content_query(tok)
        if cq:
            any_body = True
            body.append(or_(c_or_exact, text_hit(cq)))
        else:
            body.append(c_or_exact)
    body_hit = and_(*body) if any_body else None

    # 放宽一级之前先看严格的有没有结果：有就不掺宽松的，免得噪音
    def nothing(*conds) -> bool:
        conds = [c for c in conds if c is not None]
        return not db.scalar(q.where(or_(name_hit, *conds)).with_only_columns(FileItem.id).order_by(None).limit(1))

    fuzzy = None
    if gap_hit is not None and not nothing(hit, py_hit):
        gap_hit = None  # 跳字只在连续命中都没有时才用
    fp = pyindex.full_pinyin(text_q)
    if len(text_q.split()) == 1 and re.search("[a-z]", fp) and nothing(hit, py_hit, gap_hit, body_hit):
        # 打错一两个字母：漏打、多打、打错、相邻字母对调
        ids = pyindex.fuzzy_ids(db, fp)
        if ids:
            fuzzy = FileItem.id.in_(ids)

    tiers = [(c, w) for c, w in ((hit, 5), (py_hit, 4), (gap_hit, 3), (body_hit, 2), (fuzzy, 1)) if c is not None]
    if not tiers:
        return q.where(name_hit).order_by(FileItem.created_at.desc()), words
    order = [case((name_hit, 6), *tiers, else_=0).desc()]
    if pg and words:
        order.append(func.ts_rank(vec, cast(literal(" & ".join(words)), _TSQUERY)).desc())
    q = q.where(or_(name_hit, *[c for c, _ in tiers])).order_by(*order, FileItem.created_at.desc())
    return q, words


def snippets(db: Session, file_ids: list[int], text_q: str, words: list[str]) -> dict[int, str]:
    """一批文件的检索摘要。正文一份最多 50 万字，一次搜索可能命中两百个，所以分批取、算完就丢，不全留在内存里。"""
    if not file_ids:
        return {}
    rows = db.execute(select(FileText.file_id, FileText.content).where(FileText.file_id.in_(file_ids))
                      .execution_options(yield_per=8))
    return {fid: snippet(content or "", text_q, words) for fid, content in rows}


def snippet(content: str, text_q: str, words: list[str], width: int = 60) -> str:
    if not content:
        return ""
    idx = content.find(text_q.strip()) if text_q.strip() else -1
    if idx < 0:
        for w in words:
            idx = content.lower().find(w)
            if idx >= 0:
                break
    if idx < 0:
        return ""
    start = max(0, idx - width // 2)
    s = re.sub(r"\s+", " ", content[start:start + width + len(text_q)]).strip()
    return ("…" if start else "") + s + ("…" if start + width + len(text_q) < len(content) else "")


def has_tag(db: Session, tag: str):
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import JSONB

        return FileItem.tags.op("@>")(cast(literal(json.dumps([tag], ensure_ascii=False)), JSONB))
    return cast(FileItem.tags, String).like(f'%{json.dumps(tag)}%')  # SQLite 里 JSON 按 ASCII 转义存


# ---------------- 预览签名 ----------------
# <img src> 带不了 Authorization 头，缩略图和页面图用短期签名：有权看到列表的人才拿得到签名。

# 两种用途分开签：preview = 缩略图、PDF 页面图；raw = 原文件，只发给有 files:download 的人。
# 一个签名两用的话，只有查看权限的人也能拿列表里的签名下载原文件，照片还带 EXIF 位置
def sign(file_id: int, purpose: str = "preview") -> str:
    return rt.site.sign(purpose, file_id)


def check_sign(file_id: int, k: str, purpose: str = "preview") -> None:
    if not k or not rt.site.check_sign(k, purpose, file_id):
        raise HTTPException(403, i18n.local(T("link.old")))
