"""每日直链配额：统计、原子扣减、超限判定。

计数口径
  - 「次数」= 本日已发放的直链条数（quota_events 当日行数），每次命令只扣 1 次。
  - 「日」按 data_dir 所在时区的自然日（默认 Asia/Shanghai），零点重置，不做补发。
  - 同一 msg_id 重试不重复计数（幂等），微信重推推送不会多扣。
  - 管理员不计次、不限次（便于自测），同样不写流水。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .db import transaction

_TZ_OFFSET = {"Asia/Shanghai": 8, "Asia/Hong_Kong": 8, "Asia/Singapore": 8, "Asia/Tokyo": 9, "UTC": 0}


def local_now(tz_name: str = "Asia/Shanghai") -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=_TZ_OFFSET.get(tz_name, 8))


def today_key(now: datetime | None = None) -> str:
    return (now or local_now()).strftime("%Y-%m-%d")


def next_reset_at(now: datetime | None = None) -> str:
    cur = now or local_now()
    return (cur + timedelta(days=1)).strftime("%Y-%m-%d 00:00")


@dataclass(frozen=True)
class QuotaResult:
    used: int
    limit: int
    remaining: int
    charged: bool
    unlimited: bool
    granted: bool

    @property
    def allowed(self) -> bool:
        """本次请求是否获准使用直链（发放与重放都算获准，查询不扣次时为 False）。"""
        return self.granted or self.unlimited

    def to_dict(self) -> dict[str, Any]:
        return {
            "used": self.used,
            "limit": self.limit,
            "remaining": self.remaining,
            "charged": self.charged,
            "unlimited": self.unlimited,
            "granted": self.granted,
            "allowed": self.allowed,
        }


def used_today(db_file: Path, openid: str, *, now: datetime | None = None) -> int:
    from .db import connect

    day = today_key(now)
    conn = connect(db_file)
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM quota_events WHERE openid=? AND day=?", (openid, day)
        ).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def status(db_file: Path, openid: str, limit: int, *, now: datetime | None = None) -> QuotaResult:
    used = used_today(db_file, openid, now=now)
    return QuotaResult(used=used, limit=limit, remaining=max(limit - used, 0), charged=False, unlimited=False,
                       granted=False)


def consume(
    db_file: Path,
    openid: str,
    *,
    limit: int,
    msg_id: str | None = None,
    library_key: str = "",
    item_id: str = "",
    now: datetime | None = None,
    admin: bool = False,
) -> QuotaResult:
    """原子地「检查额度 + 记账」。

    - 额度未满：写一条流水，返回 used=写入后计数（1..limit），granted=True。
    - 额度已满：不写流水，返回 used=limit，granted=False。
    - 同 msg_id 重放：不再写流水、不计次，返回 charged=False、granted=True（原回复可重发）。
    - admin：不计数，返回 unlimited=True。
    """
    cur = now or local_now()
    day = today_key(cur)
    if admin:
        return QuotaResult(used=used_today(db_file, openid, now=cur), limit=limit, remaining=limit,
                           charged=False, unlimited=True, granted=False)

    with transaction(db_file) as conn:
        if msg_id:
            dup = conn.execute(
                "SELECT COUNT(*) AS n FROM quota_events WHERE openid=? AND msg_id=?", (openid, msg_id)
            ).fetchone()
            if int(dup["n"]) > 0:
                used = _count(conn, openid, day)
                return QuotaResult(used, limit, max(limit - used, 0), charged=False, unlimited=False, granted=True)

        used = _count(conn, openid, day)
        if used >= limit:
            return QuotaResult(used, limit, 0, charged=False, unlimited=False, granted=False)

        conn.execute(
            "INSERT INTO quota_events(openid, day, library_key, item_id, msg_id, created_at) VALUES(?,?,?,?,?,?)",
            (openid, day, library_key, item_id, msg_id, cur.strftime("%Y-%m-%d %H:%M:%S")),
        )
        return QuotaResult(used + 1, limit, limit - used - 1, charged=True, unlimited=False, granted=True)


def _count(conn: sqlite3.Connection, openid: str, day: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM quota_events WHERE openid=? AND day=?", (openid, day)
    ).fetchone()
    return int(row["n"])


def daily_summary(db_file: Path, openid: str, *, days: int = 7, now: datetime | None = None) -> list[dict[str, Any]]:
    """最近 N 天的计数（只返回有记录的日子，前端可自行补零）。"""
    from .db import connect

    start = (local_now(now).date() - timedelta(days=max(days - 1, 0))).strftime("%Y-%m-%d")
    conn = connect(db_file)
    try:
        rows = conn.execute(
            "SELECT day, COUNT(*) AS n FROM quota_events WHERE openid=? AND day>=? GROUP BY day ORDER BY day DESC",
            (openid, start),
        ).fetchall()
        return [{"day": r["day"], "used": int(r["n"])} for r in rows]
    finally:
        conn.close()
