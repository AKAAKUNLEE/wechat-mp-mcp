"""发布日志：每次流水线跑完写一条结构化记录，另有一份人读的文本日志。

为什么要两份：
  - `publish-log.jsonl` 一行一条 JSON，用来做统计/排障（`publish_log_summary`），
    字段固定、可机器处理；
  - `daily.log` 是过程流水（daily.log() 里写），跟着 step 走，适合 `type` 直接看。

约定：
  - 永远不记录凭证/TokEN，只记 media_id、标题、结果；
  - 写入失败不能影响发布结果——日志是旁路，不是主链路（OSError 吞掉）。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

RECORD_KEYS = ("date", "stage", "ok", "channel", "title", "media_id", "publish_id",
               "errcode", "error", "detail", "took_seconds")


def log_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / "publish-log.jsonl"


def append(state_dir: str | Path, record: dict[str, Any]) -> dict[str, Any]:
    """追加一条记录；缺的字段补空，多的字段原样保留（funnel 里可能带 live/drafts 统计）。"""
    rec = {k: record.get(k) for k in RECORD_KEYS}
    rec.update({k: v for k, v in record.items() if k not in RECORD_KEYS})
    rec["logged_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not rec.get("date"):
        # RECORD_KEYS 预置的是 None，setdefault 不会补，必须显式判空
        rec["date"] = date.today().isoformat()
    p = log_path(state_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True, "path": str(p), "record": rec}
    except OSError as exc:
        return {"ok": False, "path": str(p), "error": type(exc).__name__, "detail": str(exc)}


def read(state_dir: str | Path, *, days: int = 7) -> list[dict[str, Any]]:
    """读最近 days 天的记录（坏行跳过，不让一条脏数据毁掉整份日志）。"""
    p = log_path(state_dir)
    if not p.exists():
        return []
    cutoff = date.today().toordinal() - days
    out = []
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            if date.fromisoformat(str(rec.get("date", ""))).toordinal() < cutoff:
                continue
        except ValueError:
            pass
        out.append(rec)
    return out


def summary(state_dir: str | Path, *, days: int = 7) -> dict[str, Any]:
    """按天汇总：每天各阶段成功/失败、走的是哪条发布通道。"""
    by_day: dict[str, dict[str, Any]] = {}
    for rec in read(state_dir, days=days):
        day = str(rec.get("date") or "")
        slot = by_day.setdefault(day, {"records": 0, "ok": 0, "fail": 0, "channels": {},
                                       "failures": []})
        slot["records"] += 1
        if rec.get("ok"):
            slot["ok"] += 1
        else:
            slot["fail"] += 1
            slot["failures"].append({"stage": rec.get("stage"), "error": rec.get("error"),
                                     "detail": str(rec.get("detail") or rec.get("errcode") or "")[:160]})
        ch = rec.get("channel")
        if ch:
            slot["channels"][ch] = slot["channels"].get(ch, 0) + 1
    return {"days": days, "path": str(log_path(state_dir)),
            "by_day": dict(sorted(by_day.items()))}
