"""会员库（SQLite）。

表结构：
  members         会员主表，openid 唯一；level 预留等级扩展，expires_at 预留有效期扩展
  quota_events    直链发放流水（只增不改），幂等键入参 msg_id
  command_log     命令处理日志（排障 + 运营分析）
  quota_daily     每日视图，按 quota_events 汇总（读取次数，不落库）
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    openid          TEXT PRIMARY KEY,
    unionid         TEXT,
    nickname        TEXT,
    avatar          TEXT,
    subscribe       INTEGER NOT NULL DEFAULT 1,
    subscribe_at    TEXT,
    unsubscribe_at  TEXT,
    registered_at   TEXT NOT NULL,
    last_seen_at    TEXT,
    level           TEXT NOT NULL DEFAULT 'free',
    expires_at      TEXT,
    reg_channel     TEXT NOT NULL DEFAULT 'keyword',
    reg_msg_id      TEXT
);
CREATE INDEX IF NOT EXISTS idx_members_registered ON members(registered_at);
CREATE INDEX IF NOT EXISTS idx_members_level ON members(level);

CREATE TABLE IF NOT EXISTS quota_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    openid      TEXT NOT NULL,
    day         TEXT NOT NULL,
    library_key TEXT NOT NULL,
    item_id     TEXT NOT NULL,
    msg_id      TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE(openid, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_quota_openid_day ON quota_events(openid, day);
CREATE INDEX IF NOT EXISTS idx_quota_created ON quota_events(created_at);

CREATE TABLE IF NOT EXISTS command_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    openid      TEXT NOT NULL,
    day         TEXT NOT NULL,
    msg_id      TEXT,
    command     TEXT NOT NULL,
    raw         TEXT,
    outcome     TEXT NOT NULL,
    detail      TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cmd_created ON command_log(created_at);
"""


def connect(db_file: Path) -> sqlite3.Connection:
    db_file = Path(db_file)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_file: Path) -> None:
    conn = connect(db_file)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def transaction(db_file: Path) -> Iterator[sqlite3.Connection]:
    """写事务：BEGIN IMMEDIATE 先拿写锁，保证「查次数 + 写流水」原子，防止并发多扣。"""
    conn = connect(db_file)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()
