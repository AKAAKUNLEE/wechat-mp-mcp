"""已签直链（本地文件引擎）。

/f/<token> 每次访问都会校验：
  1) token 未过期（默认 24 小时）；
  2) token 与 (openid, item_id, path) 绑定，签名不符即拒绝；
  3) 访问者 openid 必须等于签发对象（防止链接被转发）；
  4) 当日直链额度未用完（防止把链接当成无限次通道）。
签名密钥落在 <data_dir>/member/links.key，首次运行自动生成。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    token       TEXT PRIMARY KEY,
    openid      TEXT NOT NULL,
    item_id     TEXT NOT NULL,
    path        TEXT NOT NULL,
    file_name   TEXT NOT NULL DEFAULT '',
    expires_at  INTEGER NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_links_expires ON links(expires_at);
"""


def _conn(links_file: Path) -> sqlite3.Connection:
    links_file = Path(links_file)
    links_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(links_file), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _key(links_file: Path) -> bytes:
    path = Path(links_file).parent / "links.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(32))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_bytes()


def _sign(links_file: Path, token: str, openid: str, item_id: str, path: str, exp: int) -> str:
    msg = f"{token}|{openid}|{item_id}|{path}|{exp}".encode("utf-8")
    return hmac.new(_key(links_file), msg, hashlib.sha256).hexdigest()


def issue(links_file: Path, *, openid: str, item_id: str, path: str, ttl_seconds: int = 86400) -> str:
    """签发直链 token（形如 <token>.<sig>），返回可直接拼进 URL 的片段。"""
    token = secrets.token_urlsafe(12)
    exp = int(time.time()) + max(int(ttl_seconds), 60)
    conn = _conn(links_file)
    try:
        conn.execute(
            "INSERT INTO links(token, openid, item_id, path, file_name, expires_at, created_at) VALUES(?,?,?,?,?,?,?)",
            (token, openid, item_id, path, Path(path).name, exp, int(time.time())),
        )
        conn.execute("DELETE FROM links WHERE expires_at < ?", (int(time.time()) - 3600,))
    finally:
        conn.close()
    sig = _sign(links_file, token, openid, item_id, path, exp)
    return f"{token}.{sig}"


def verify(links_file: Path, signed: str) -> dict[str, Any] | None:
    """校验 token 签名，合法返回 {openid, item_id, path, file_name, expires_at}。"""
    if not signed or "." not in signed:
        return None
    token, _, sig = signed.rpartition(".")
    conn = _conn(links_file)
    try:
        row = conn.execute("SELECT * FROM links WHERE token=?", (token,)).fetchone()
    finally:
        conn.close()
    if row is None or int(row["expires_at"]) < int(time.time()):
        return None
    expect = _sign(links_file, token, row["openid"], row["item_id"], row["path"], int(row["expires_at"]))
    if not hmac.compare_digest(expect, sig):
        return None
    return dict(row)


def auth_url(base_url: str, signed: str, return_to: str = "") -> str:
    """未登录访问直链时，跳到网页授权，授权后回到 /f/<token>。"""
    target = return_to or f"/f/{signed}"
    return f"{base_url.rstrip('/')}/oauth?{quote(target, safe='')}"
