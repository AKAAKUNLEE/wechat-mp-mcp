"""会员注册与资料。

注册即「入库」：任何一次从公众号发来的有效消息（关注事件 / 菜单点击 / 文本命令）都会
保证 openid 存在，首次出现时写入 members 并标记 reg_channel。
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from .db import connect, transaction
from .quota import local_now


def _now_str() -> str:
    return local_now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_member(
    db_file: Path,
    openid: str,
    *,
    channel: str = "keyword",
    msg_id: str | None = None,
    subscribed: bool | None = None,
) -> dict[str, Any]:
    """保证会员存在，返回 {member, is_new}。is_new=True 表示本次完成注册。"""
    openid = (openid or "").strip()
    if not openid:
        raise ValueError("openid 不能为空")
    now = _now_str()
    with transaction(db_file) as conn:
        row = conn.execute("SELECT * FROM members WHERE openid=?", (openid,)).fetchone()
        if row is None:
            sub = 0 if subscribed is False else 1
            conn.execute(
                "INSERT INTO members(openid, subscribe, subscribe_at, registered_at, last_seen_at, reg_channel, reg_msg_id)"
                " VALUES(?,?,?,?,?,?,?)",
                (openid, sub, now if sub else None, now, now, channel, msg_id),
            )
            is_new = True
        else:
            is_new = False
            updates: dict[str, Any] = {"last_seen_at": now}
            if subscribed is True and int(row["subscribe"]) == 0:
                updates.update(subscribe=1, subscribe_at=now, unsubscribe_at=None)
            elif subscribed is False:
                updates.update(subscribe=0, unsubscribe_at=now)
            _update(conn, openid, updates)
        row = conn.execute("SELECT * FROM members WHERE openid=?", (openid,)).fetchone()
        return {"member": dict(row), "is_new": is_new}


def get_member(db_file: Path, openid: str) -> dict[str, Any] | None:
    conn = connect(db_file)
    try:
        row = conn.execute("SELECT * FROM members WHERE openid=?", (openid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_profile(
    db_file: Path,
    openid: str,
    *,
    nickname: str | None = None,
    avatar: str | None = None,
    unionid: str | None = None,
) -> None:
    """授权回调（网页授权拿到昵称/头像）或管理员改名时调用；不存在则先注册。"""
    ensure_member(db_file, openid, channel="oauth")
    fields = {
        k: v
        for k, v in (("nickname", nickname), ("avatar", avatar), ("unionid", unionid))
        if v is not None
    }
    if not fields:
        return
    with transaction(db_file) as conn:
        _update(conn, openid, fields)


def stats(db_file: Path, *, days: int = 1) -> dict[str, Any]:
    """运营概览：总会员、区间新增、区间活跃、区间直链发放总量、区间命令数。"""
    now = local_now()
    days = max(int(days), 1)
    start_day = (now.date() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    since = f"{start_day} 00:00:00"
    conn = connect(db_file)
    try:
        def one(sql: str, *args: Any) -> int:
            return int(conn.execute(sql, args).fetchone()[0])

        return {
            "days": days,
            "since_day": start_day,
            "total_members": one("SELECT COUNT(*) FROM members"),
            "new_members": one("SELECT COUNT(*) FROM members WHERE registered_at>=?", since),
            "active_members": one("SELECT COUNT(DISTINCT openid) FROM command_log WHERE created_at>=?", since),
            "direct_links_sent": one("SELECT COUNT(*) FROM quota_events WHERE day>=?", start_day),
            "commands": one("SELECT COUNT(*) FROM command_log WHERE created_at>=?", since),
            "next_reset_at": (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).strftime(
                "%Y-%m-%d 00:00"
            ),
        }
    finally:
        conn.close()


def _update(conn: sqlite3.Connection, openid: str, fields: dict[str, Any]) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE members SET {sets} WHERE openid=?", (*fields.values(), openid))
