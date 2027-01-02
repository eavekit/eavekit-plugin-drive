"""PostgreSQL 上检索用的索引。都是「没有才建」，建表之后调一次，每次启动都调也没关系。SQLite 上什么也不做。"""

import logging

from sqlalchemy import Connection, inspect, text

from .models import FileItem

log = logging.getLogger(__name__)


def create(conn: Connection) -> None:
    """全文检索和文件名模糊匹配的索引。pg_trgm 是 PostgreSQL 自带的扩展，库的属主就能建，建不了时只记日志。"""
    if conn.dialect.name != "postgresql":
        return
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_file_texts_tsv ON file_texts USING gin (CAST(terms AS tsvector))"))
    try:
        with conn.begin_nested():
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_files_name_trgm ON files USING gin (name gin_trgm_ops)"))
            # 拼音：name_py 给正则匹配挑候选，name_fp 给打错字母的相似匹配
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_files_name_py_trgm ON files USING gin (name_py gin_trgm_ops)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_files_name_fp_trgm ON files USING gin (name_fp gin_trgm_ops)"))
    except Exception as e:  # noqa: BLE001  没有权限时不影响启动，只是文件名搜索慢一点
        log.warning("pg_trgm 不可用，文件名搜索不走索引：%s", e)


def link_key(conn: Connection) -> None:
    """公开地址按编号找文件，老库补上唯一索引。"""
    index = next(i for i in FileItem.__table__.indexes if i.name == "ux_files_link_key")
    if index.name not in {i["name"] for i in inspect(conn).get_indexes("files")}:
        index.create(conn)
