"""网盘文件名的拼音检索：全拼、首字母、混着打、同音错字、跳字缩写和打错字母。

服务器只有 2G 内存，不另建拼音词典，也不在进程里缓存文件名：每个文件存两列，检索交给数据库。

- files.name_py：文件名和每个标签各一段，段之间空格隔开；段里每个字写成「<字拼音>」，
  如「环境监测」→ <环huan><境jing><监jian><测ce>。字母和数字的拼音就是它自己（<gg><pp><ss>），
  标点、空格等其他字符不写进去，所以「环境-监测」和「环境监测」一样。
- files.name_fp：同样分段的连写全拼，如 huanjingjiance，给打错字母的相似匹配用：
  PostgreSQL 先用 pg_trgm 挑候选，再算编辑距离，「huanjingjainche」「环境检则」都能找到。

查询词也按字拆开，转成正则在 name_py 上匹配：
- 字母串按顺序拆到相邻几个字的拼音开头上，每个字至少用一个字母：hjjc、huanjing、huanjjc 都能匹配「环境监测」。
- 汉字匹配同一个字，或者拼音相同的字：打成「环镜监侧」也能找到。
- 跳字：查询有 4 个字或字母以上、连续匹配又找不到时，相邻两个之间允许跳过最多 3 个字，「hjbg」能找到「环境监测报告」。
"""


from eavekit.words.content import PY_MARK, content_query, content_terms  # noqa: F401  网盘各处从这里取
from eavekit.words.match import _substr_edits, encode, full_pinyin, max_edits, pattern, usable  # noqa: F401
from sqlalchemy import event, inspect

from .models import FileItem


def fuzzy_ids(db, fp: str, limit: int = 300) -> list[int]:
    """全拼打错几个字母时的候选文件。PostgreSQL 先用 pg_trgm 挑出有点像的几百个，再逐个算编辑距离。"""
    from sqlalchemy import func, select

    cap = max_edits(fp)
    if not cap:
        return []
    stmt = select(FileItem.id, FileItem.name_fp).where(FileItem.deleted_at.is_(None), FileItem.name_fp.is_not(None),
                                                       FileItem.name_fp != "")
    if db.get_bind().dialect.name == "postgresql":
        if not trgm_ok(db):
            return []
        from sqlalchemy import literal, text

        # <% 走 name_fp 上的 trgm 索引；门槛只在这个事务里放低到 0.3，粗筛用
        db.execute(text("SET LOCAL pg_trgm.word_similarity_threshold = 0.3"))
        stmt = stmt.where(literal(fp).op("<%")(FileItem.name_fp)).order_by(
            func.word_similarity(fp, FileItem.name_fp).desc())
    else:  # SQLite 只在测试里用，数据量小，直接逐个算
        stmt = stmt.order_by(FileItem.id.desc())
    out = []
    for fid, segs in db.execute(stmt.limit(limit)):
        if any(_substr_edits(fp, seg, cap) <= cap for seg in segs.split()):
            out.append(fid)
    return out


_trgm: bool | None = None


def trgm_ok(db) -> bool:
    """库里装了 pg_trgm 才做相似匹配（装不上时 indexes.py 只记日志），查一次记住。"""
    global _trgm
    if _trgm is None:
        from sqlalchemy import text

        _trgm = bool(db.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")))
    return _trgm


def content_backfill(db, batch: int = 50) -> int:
    """老文件的正文补拼音词：只处理 terms 开头还没有 0py 标记的，一批提交一次。返回处理了几个。"""
    from sqlalchemy import or_, select

    from .models import FileText
    from .processing import save_text

    n, last = 0, 0
    while True:
        rows = db.scalars(select(FileText).where(FileText.file_id > last, or_(
            FileText.terms.is_(None), ~FileText.terms.like(PY_MARK + " %"))).order_by(FileText.file_id).limit(batch)).all()
        if not rows:
            return n
        for t in rows:
            last = t.file_id
            item = db.get(FileItem, t.file_id)
            if item is not None:
                save_text(db, item)  # 不传正文就是按现有正文重算检索词
        db.commit()
        n += len(rows)


def content_backfill_start() -> None:
    """启动后在后台线程里补，不拖慢启动；补完的不会再碰，重启后接着补。"""
    import logging
    import threading

    from .ports import rt

    def run():
        try:
            with rt.host.background() as db:
                n = content_backfill(db)
            if n:
                logging.getLogger(__name__).info("正文拼音词补建完成：%d 个文件", n)  # i18n: 日志
        except Exception as e:  # noqa: BLE001
            logging.getLogger(__name__).error("正文拼音词补建失败：%s", e)  # i18n: 日志

    threading.Thread(target=run, name="pyindex-backfill", daemon=True).start()


def fill_missing(db, batch: int = 500) -> int:
    """老数据补算拼音列（启动时调用，只算还空着的）。"""
    from sqlalchemy import select

    n = 0
    while True:
        rows = db.scalars(select(FileItem).where(FileItem.name_py.is_(None)).limit(batch)).all()
        if not rows:
            break
        for f in rows:
            f.name_py, f.name_fp = encode(f.name, f.tags)
        db.commit()
        n += len(rows)
    return n


@event.listens_for(FileItem, "before_insert")
@event.listens_for(FileItem, "before_update")
def _keep_fresh(_mapper, _conn, f: FileItem) -> None:
    """新建、改名、改标签时重算拼音列。"""
    st = inspect(f)
    if f.name_py is None or st.attrs.name.history.has_changes() or st.attrs.tags.history.has_changes():
        f.name_py, f.name_fp = encode(f.name or "", f.tags)
