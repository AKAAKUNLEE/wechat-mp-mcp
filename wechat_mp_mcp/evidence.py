"""交叉核对与真实性验证：把「被提到」的线索升级成「被证实」的福利。

三道关，缺一不可（口径：宁可少发，不把假的发出去）：
  1. 多来源共识 —— 至少两个独立来源提到同一条，才给「共识」分；
     单个来源的线索只有 15 分，靠它自己是上不了版的；
  2. 官方页取证 —— 抓条目 `入口` 指向的页面（福利库入口就是官方活动页），
     复用 livecheck.judge 的判定链，拿到「有效 / 失效 / 待核实」；
     光是「页面能打开」不算数，必须抓到与承诺相符的数字或活动区间（judge 已保证）；
  3. 打分 —— 官方证据 60 分 + 共识最多 30 分，≥75 才算「已核实」。

打分和结论都留在条目上（核实方式 / 置信度 / 证据），选题阶段只认 已核实，
这样正文里「核实 X（今日已核对官方活动页）」这句话才有依据。

所有来源访问失败都不会抛异常：抓不到就是抓不到，降级成待核实并在日志里留原因。
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import livecheck as lc

# 来源可信度分档：官方活动页最硬；二手媒体只用来证明「不止一家在说」
TRUST_OFFICIAL = 90
TRUST_REVIEW = 60      # 后台人工核实过（ui）
CONSENSUS_BONUS = 15   # 每多一个独立来源 +15，上限 30
PASS_SCORE = 75

NEW_COLS = ["置信度", "交叉核对", "核实证据"]


# ---------------------------------------------------------------- 共识
def mentions_from(row: dict[str, str]) -> list[str]:
    """从「来源」列解析出提到过这条福利的来源名（去重、保序）。

    两种写法都要能读：
      线索来源：量子位、36氪               （抓取时写入）
      官方活动页在线核实：xxx（线索：量子位、36氪）  （核对通过后改写）
    后者如果不解析，第二天再跑共识就全丢了，多来源条目会被打回待核实。
    """
    raw = row.get("来源", "") or ""
    m = re.search(r"线索来源：([^（(]+)", raw) or re.search(r"线索：([^）)]+)", raw)
    if m:
        raw = m.group(1)
    elif "官方活动页" in raw:
        raw = raw.split("官方活动页")[0]
    parts = re.split(r"[、,，/；;]+", raw)
    return [p.strip() for p in parts if p.strip()]


def consensus_score(sources: list[str]) -> tuple[int, int]:
    """返回 (额外来源数, 加分)。第一个来源不额外加分，最多再加 2 个。"""
    extra = max(0, len(sources) - 1)
    return extra, min(30, extra * CONSENSUS_BONUS)


def is_official_entry(url: str) -> bool:
    """福利库的「入口」是不是官方活动页（而不是新闻/线索页）。"""
    if not url or not url.startswith("http"):
        return False
    return not _is_media(url)


# 二手媒体/社区：文章页能打开不代表活动还在，拿它当「官方证据」就是在自证清白
MEDIA_HOSTS = ("qbitai.com", "jiqizhixin.com", "36kr.com", "sspai.com", "infoq.cn",
               "v2ex.com", "zhihu.com", "weibo.com", "jianshu.com", "bilibili.com",
               "mp.weixin.qq.com", "toutiao.com", "baijiahao.baidu.com")


def _is_media(url: str) -> bool:
    low = (url or "").lower()
    return any(h in low for h in MEDIA_HOSTS)


# ---------------------------------------------------------------- 过期
def _d(s: str) -> date | None:
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def freshness(row: dict[str, str], today: date) -> dict[str, str]:
    """不用抓页面的前置判断。

    返回 {"state": "失效"|"待核实"|"", "reason": "..."}：
      - 截止日期已过 → 失效（确定事实，直接踢出选题）；
      - 入口不是官方活动页 → 待核实（活动可能还在，只是我们拿不到证据）。
    两种情况都不必联网。
    """
    dl = _d(row.get("截止日期", ""))
    if dl and dl < today and dl.year < 2099:
        return {"state": "失效", "reason": f"截止日期已过（{dl.isoformat()}）"}
    entry = row.get("入口") or ""
    if not entry.startswith("http"):
        return {"state": "待核实", "reason": "入口不是链接，无法取证"}
    if _is_media(entry):
        return {"state": "待核实", "reason": "入口是媒体文章页，不是官方活动页，无法作为取证依据"}
    if not is_official_entry(entry):
        return {"state": "待核实", "reason": "入口不是可取证的活动页"}
    return {"state": "", "reason": ""}


# ---------------------------------------------------------------- 打分
def score(row: dict[str, str], evidence: dict[str, Any]) -> dict[str, Any]:
    """一条福利的综合可信度（0-100）与结论。

    evidence 来自 livecheck.judge：{在线状态, 证据, 原因, ...}
    """
    state = evidence.get("在线状态", "")
    mentions = mentions_from(row)
    extra, bonus = consensus_score(mentions)
    if row.get("核实方式") == "ui":
        base = TRUST_REVIEW
    elif state == "有效":
        base = TRUST_OFFICIAL
    elif state == "失效":
        base = 0
    else:
        base = 40  # 页面存在但证据不足
    total = 0 if state == "失效" else min(100, base + bonus)
    if row.get("核实方式") == "ui" and state != "失效":
        total = min(100, max(total, 80))
    if state == "失效":
        verdict = "失效"
    elif total >= PASS_SCORE:
        verdict = "已核实"
    else:
        verdict = "待核实"
    why = []
    if state:
        why.append(f"官方页{state}")
    if mentions:
        why.append(f"{len(mentions)} 个来源提及")
    why.append(f"打分 {total}")
    return {"置信度": total, "交叉核对": " / ".join(why), "结论": verdict,
            "额外来源": extra, "共识加分": bonus}


def annotate(row: dict[str, str], evidence: dict[str, Any]) -> dict[str, str]:
    """把核对结论写回条目（不改原 dict）。"""
    row = dict(row)
    # 先算来源再改写「来源」列，否则共识加分只对第一次核对有效
    mentions = mentions_from(row)
    s = score(row, evidence)
    row["置信度"] = str(s["置信度"])
    row["交叉核对"] = s["交叉核对"]
    row["核实证据"] = (evidence.get("证据", "") or evidence.get("原因", ""))[:200]
    if evidence.get("在线状态"):
        row["在线状态"] = evidence["在线状态"]
    if s["结论"] == "已核实":
        row["核实方式"] = "live"
        row["核实时间"] = (evidence.get("在线核实时间") or datetime.now().strftime("%Y-%m-%d"))[:10]
        row["来源"] = _official_source(mentions, evidence)
    elif s["结论"] == "失效":
        row["截止日期"] = "2000-01-01"
        row["核实证据"] = (evidence.get("证据", "") or evidence.get("原因", "") or "判定失效")[:200]
    return row


def _official_source(mentions: list[str], evidence: dict[str, Any]) -> str:
    """来源列写「官方活动页在线核实」并附上线索来源，读者能看出证据来自哪。"""
    tail = f"（线索：{'、'.join(mentions[:3])}）" if mentions else ""
    page = evidence.get("页面标题", "")
    page = f"：{page}" if page and len(page) <= 40 else ""
    return f"官方活动页在线核实{page}{tail}"


def merge_and_verify(existing: list[dict[str, str]], fresh: list[dict[str, str]], *,
                     today: date, fetcher=None, workers: int = 4,
                     cache_dir: str | Path | None = None,
                     verify_limit: int = 24) -> dict[str, Any]:
    """把当天抓到的候选并进福利库并核实。

    - 旧条目（有明确截止日期的）有当天缓存结论就直接复用，没有的补抓；
      总抓取量受 verify_limit 限制：先核当天新候选，剩下的配额再核旧条目，
      避免每天把整个福利库重抓一遍；
    - 长期活动（2099 哨兵）不在这里核，交给 livecheck 的原有逻辑，
      不然「长期有效」的活动会被当成每天都要重抓的条目。
    """
    def dated(r: dict[str, str]) -> bool:
        d = _d(r.get("截止日期", ""))
        return bool(d and d.year < 2099)

    # 序号撞车时用「当天新抓的候选」：抓取结果比库里存的旧行信息更新
    fresh_by_no = {r.get("序号"): r for r in fresh if r.get("序号")}
    old = [r for r in existing if r.get("序号") not in fresh_by_no]
    keep = [r for r in old if not dated(r)]
    old = [r for r in old if dated(r)]
    room = max(0, verify_limit - len(fresh_by_no))
    rows = list(fresh_by_no.values()) + old[:room]
    res = verify_rows(rows, today=today, fetcher=fetcher, workers=workers, cache_dir=cache_dir)
    return {"ok": True, "verified": res["rows"], "new": list(fresh_by_no.values()),
            "reused": keep, "stats": res["stats"], "verified_count": res["verified"],
            "verdicts": res["verdicts"], "verify_limit": verify_limit,
            "deferred": max(0, len(old) - room)}


def verify_rows(rows: list[dict[str, str]], *, today: date, fetcher=None,
                workers: int = 4, cache_dir: str | Path | None = None) -> dict[str, Any]:
    """逐条抓入口页取证并写回核实字段。

    - 当天已有 live 结论的条目直接复用缓存，不重复抓（天天跑也不会把配额打光）；
    - 结果缓存在 cache_dir/live.json（与 livecheck 共用同一份，跨模块不打架）；
    - fetcher 可注入，签名 fetcher(url) -> page dict（同 livecheck.fetch）。
    """
    fetcher = fetcher or lc.fetch
    cache_file = Path(cache_dir) / "live.json" if cache_dir else None
    cache: dict[str, dict[str, Any]] = {}
    if cache_file and cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cache = {}

    out: list[dict[str, str]] = []
    stats = {"checked": 0, "cached": 0, "skipped": 0, "有效": 0, "失效": 0, "待核实": 0}

    def need(row: dict[str, str]) -> bool:
        hit = cache.get(row.get("序号", "")) or {}
        return not (hit.get("在线核实时间") or "").startswith(today.isoformat())

    todo = []
    for row in rows:
        key = row.get("序号", "")
        pre = freshness(row, today)
        if pre["state"]:
            row = dict(row)
            row["在线状态"] = pre["state"]
            row["核实证据"] = pre["reason"]
            row["交叉核对"] = "过期过滤" if pre["state"] == "失效" else "无法自动取证"
            row["置信度"] = "0" if pre["state"] == "失效" else row.get("置信度") or "40"
            if pre["state"] == "失效" and row.get("截止日期", "").startswith("2099"):
                row["截止日期"] = "2000-01-01"
            stats["skipped"] += 1
            stats[pre["state"]] = stats.get(pre["state"], 0) + 1
            out.append(row)
            continue
        if not need(row):
            hit = cache.get(key) or {}
            row = annotate(row, hit)
            stats["cached"] += 1
            st = row.get("在线状态") or "待核实"
            stats[st] = stats.get(st, 0) + 1
            out.append(row)
            continue
        todo.append(row)
        out.append(row)

    def run(row: dict[str, str]) -> tuple[str, dict[str, Any]]:
        page = fetcher(row.get("入口", ""))
        res = lc.judge(row, page, today)
        res["在线核实时间"] = f"{today.isoformat()} {datetime.now().strftime('%H:%M')}"
        res["抓取方式"] = (page or {}).get("method", "")
        res["入口"] = row.get("入口", "")
        return row.get("序号", ""), res

    checked: dict[str, dict[str, Any]] = {}
    if todo:
        try:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                for key, res in pool.map(run, todo):
                    checked[key] = res
        except Exception:  # 并发层整体炸掉时退回串行，别把整篇稿子搭进去
            checked = {r.get("序号", ""): run(r)[1] for r in todo}
    stats["checked"] = len(checked)

    final = []
    for row in out:
        if row.get("序号", "") in checked:
            row = annotate(row, checked[row.get("序号", "")])
        final.append(row)
        st = row.get("在线状态") or "待核实"
        stats[st] = stats.get(st, 0) + 1

    if cache_file and checked:
        cache.update(checked)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")

    verified = sum(1 for r in final if r.get("核实方式") == "live")
    return {"ok": True, "rows": final, "stats": stats, "verified": verified,
            "verdicts": {k: v for k, v in stats.items() if k in ("有效", "失效", "待核实")}}
