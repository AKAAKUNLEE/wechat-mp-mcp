"""在线核实：把福利库里的条目拿到官方活动页上「问一遍」。

只做两件事：
  1. 抓活动页原文（requests → 失败再退 Playwright 渲染，应对 JS 单页活动页）；
  2. 在原文里找日期 / 价格 / 关键权益词，和福利库里的承诺比对，给出 有效 / 失效 / 待核实。

判断规则故意保守（口径是「别把已结束的福利说成还能领」）：
  - 页面出现「活动已结束 / 已下线 / 售罄」这类词 → 失效；
  - 同一段话里既有「结束/截止/过期」又有已经过去的日期 → 失效；
  - 承诺的数字（19.5 元、16 元、500 积分…）一个都没出现在页面上 → 待核实（改价/改档/登录墙）；
  - 数字出现 → 有效；
  - 抓不到（403/登录墙/需要 App）→ 待核实，并记原因，好人工补。

已知局限（写清楚，别自己脑补）：
  - 登录墙页面（如 cloud.siliconflow.cn）永远是「待核实」，只能人工打开看；
  - 价格数字命中的是「页面任何地方出现过这个数字」，不保证就是那一档的价格；
  - 活动结束词出现在公告栏/历史文章里也会判失效（宁可漏发，不可错发）。
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Any

LIVE_COLS = ["序号", "在线状态", "在线核实时间", "页面标题", "证据", "原因"]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 页面里出来这些词，说明活动已经结束，比任何日期都硬
END_WORDS = ["活动已结束", "活动结束", "已下线", "优惠已结束", "该活动已过期", "已售罄", "名额已满"]
END_HINTS = ["截止", "结束", "过期", "失效", "下线", "停止发放", "领完"]

# 归一化：BeautifulSoup 会把数字拆成单独一行、&nbsp; 也会换成 \xa0，比对前统一压掉空白
_WS = re.compile(r"\s+")


def norm(t: str) -> str:
    return _WS.sub(" ", (t or "").replace("\xa0", " ")).strip()


DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*元")
# 金额 / 折扣 / 积分 / 额度；「30 天」「6 个月」这种时长单独处理（见 claims）
CLAIM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:元|折|积分|额度|Credits?)", re.I)
DURATION_RE = re.compile(r"(?:首月|前|共|连续|每月|为期|试用)?\s*(\d+)\s*(个月|天)", re.I)


# ---------------------------------------------------------------- 抓取
_RENDER_LOCK = None


def _render_lock():
    """Playwright 的 sync API 是进程级单例：多线程同时 sync_playwright() 会 RuntimeError，
    并发核实里只有一个线程真正渲染，其余排队。"""
    global _RENDER_LOCK
    if _RENDER_LOCK is None:
        import threading

        _RENDER_LOCK = threading.Lock()
    return _RENDER_LOCK


def fetch(url: str, *, timeout: int = 20, crash: int = 1) -> dict[str, Any]:
    """抓页面。返回 {ok, text, title, method, status, reason}。

    crash>=2 时浏览器渲染会先睡几秒再重试一次：Windows 上 Playwright 偶发
    「Target page, context or browser has been closed」，多数是启动瞬间的竞争。
    """
    if not url or not url.startswith("http"):
        return {"ok": False, "reason": f"入口不是链接（{url or '空'}）", "method": "none"}
    try:
        import requests

        r = requests.get(url, timeout=timeout, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                         allow_redirects=True)
        text = r.text or ""
        title = _title(text)
        body = _visible_text(text)
        if r.status_code < 400 and len(norm(body)) > 120:
            return {"ok": True, "status": r.status_code, "title": title, "text": body,
                    "url": r.url, "method": "requests"}
        reason = (f"HTTP {r.status_code}" if r.status_code >= 400
                  else f"正文过短（{len(norm(body))} 字，可能是 JS 渲染页）")
    except Exception as exc:
        reason = f"请求失败：{type(exc).__name__}"

    for i in range(max(1, crash)):
        if i:
            import time

            time.sleep(3)
        got = _render(url, timeout=timeout)
        if got.get("ok"):
            return got
        reason = f"{reason}；{got.get('reason', '')}"
        if got.get("reason", "").startswith("渲染后仍过短"):
            break  # 页面真是空的，重试没用
    return {"ok": False, "reason": reason, "method": "failed"}


def _render(url: str, *, timeout: int) -> dict[str, Any]:
    """浏览器渲染一页（复用登录态 profile，登录墙/单页活动页也能拿到）。"""
    try:
        from playwright.sync_api import sync_playwright

        from .login import _launch

        with _render_lock():
            with sync_playwright() as pw:
                ctx = _launch(pw, headless=True)
                try:
                    page = ctx.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                    page.wait_for_timeout(2500)
                    body = page.inner_text("body")
                    title = page.title()
                    page.close()
                finally:
                    ctx.close()
        if len(norm(body)) > 120:
            return {"ok": True, "status": 200, "title": title, "text": body, "url": url, "method": "playwright"}
        return {"ok": False, "reason": f"渲染后仍过短（{len(norm(body))} 字）"}
    except Exception as exc:
        return {"ok": False, "reason": f"浏览器渲染失败：{type(exc).__name__}"}


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return norm(m.group(1))[:80] if m else ""


def _visible_text(html: str) -> str:
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        return norm(soup.get_text("\n"))
    except Exception:
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
        return norm(re.sub(r"<[^>]+>", " ", text))


# ---------------------------------------------------------------- 比对
def _dates(text: str) -> list[date]:
    out = []
    for y, mo, d in DATE_RE.findall(text):
        try:
            out.append(date(int(y), int(mo), int(d)))
        except ValueError:
            continue
    return out


def _validity(text: str, today: date) -> str | None:
    """「活动时间：2026.12.10 - 2027.1.31」这种起止区间，比单个日期可靠。

    只在句子确实在讲活动时间时才用，返回 'expired' / 'open' / None（没区间或判断不了）。
    """
    if not any(h in text for h in ("活动时间", "有效期", "活动期间", "起止", "至", "-")):
        return None
    for seg in re.split(r"[。；;！!？?\n]", text):
        if not any(h in seg for h in ("活动时间", "有效期", "活动期间", "起止")):
            continue
        ds = _dates(seg)
        if len(ds) < 2:
            continue
        start, end = min(ds), max(ds)
        if end < today:
            return "expired"
        if start <= today <= end and end.year < 2099:
            return "open"
    return None


def _d(s: str) -> date | None:
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def claims(card: dict[str, str]) -> list[str]:
    """从优惠内容/标题里抽「承诺的数字」，这才是能在页面上验证的东西。

    时长（30 天 / 6 个月）也收，但要求页面上是同一种写法：单个「500」在页面上到处都是，
    把「500 积分」退化成裸数字会让判定虚高。
    """
    text = (card.get("优惠内容", "") or "") + " " + (card.get("标题", "") or "")
    seen, out = set(), []

    def add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            out.append(k)

    for raw in CLAIM_RE.findall(text):
        add(norm(raw))
    for num, unit in DURATION_RE.findall(text):
        add(f"{num}{unit}")
    return out[:8]


def _claim_variants(claim: str) -> list[str]:
    """页面排版会把「19.5 元」写成「19.5元」「19.5\n元」；只有金额才允许退化成裸数字。"""
    m = re.match(r"([\d.]+)\s*(元|折|积分|额度|Credits?|天|个月)$", claim, re.I)
    if not m:
        return [claim]
    num, unit = m.group(1), m.group(2)
    out = [f"{num}{unit}", f"{num} {unit}"]
    if unit == "元":
        out.append(num)
    return out


def judge(card: dict[str, str], page: dict[str, Any], today: date) -> dict[str, Any]:
    """页面原文 vs 福利库承诺 → 在线状态。宁可「待核实」，也不猜「应该还有」。"""
    if not page.get("ok"):
        return {"在线状态": "待核实", "页面标题": "", "证据": "",
                "原因": f"抓不到活动页（{page.get('reason', '未知')}），需人工打开确认"}

    full = norm(page.get("text", ""))
    title = page.get("title", "")
    dl = _d(card.get("截止日期", ""))
    long_run = (card.get("截止日期") or "").startswith("2099")

    if dl and dl < today and not long_run:
        return {"在线状态": "失效", "页面标题": title, "证据": dl.isoformat(),
                "原因": f"承诺截止 {dl} 已过"}

    for w in END_WORDS:
        if w in full:
            return {"在线状态": "失效", "页面标题": title, "证据": w,
                    "原因": f"页面出现「{w}」"}

    # 「截止 2026年11月30日」这种句子：结束词 + 过去的日期，比单看日期可靠。
    # 排除两类误判：①「2023年10月31日开始，结束时间以官网为准」——有过去的开始日期，讲的是规则；
    # ②「2026年11月14日 - 官方通知结束时间」——区间写法，结束日未知，不能当成已截止。
    for seg in re.split(r"[。；;！!？?\n]", full):
        if any(h in seg for h in END_HINTS):
            past = [x for x in _dates(seg) if x < today]
            if not past or "开始" in seg or "起" in seg:
                continue
            if re.search(r"\d\s*[-~—–至到]\s*(?:官方|以|待定|另行|通知)", seg):
                continue
            if "月" in seg or "年" in seg:
                return {"在线状态": "失效", "页面标题": title, "证据": norm(seg)[:60],
                        "原因": f"页面写着已截止 {past[0].isoformat()}"}

    # 页面自己写的活动区间（活动时间：2026.12.10 - 2027.1.31），比单看数字硬得多
    window = _validity(full, today)
    if window == "expired":
        end = max(_dates(full))
        return {"在线状态": "失效", "页面标题": title, "证据": f"活动区间止于 {end.isoformat()}",
                "原因": f"页面活动时间已在 {end.isoformat()} 结束"}

    cl = claims(card)
    hit = [k for k in cl if any(v in full for v in _claim_variants(k))]
    miss = [k for k in cl if k not in hit]
    # 命中比例：只命中 1 个数字、其余全不沾边的，多半是页面别处恰好有同一个数字（积分/字数/年份），
    # 不足以证明「这一档还在」，只能算部分核实。
    weak = len(cl) >= 3 and len(hit) * 2 < len(cl)

    if window == "open":
        ev = "活动时间覆盖今天" + ("；" + "、".join(hit[:3]) if hit else "")
        return {"在线状态": "有效", "页面标题": title, "证据": ev,
                "原因": "页面写的活动区间包含今天"}
    if cl and not hit:
        price = sorted(set(PRICE_RE.findall(full)))[:3]
        ev = f"承诺 {'/'.join(cl[:4])} 均未在页面出现" + (f"；页面金额 {'/'.join(price)} 元" if price else "")
        return {"在线状态": "待核实", "页面标题": title, "证据": ev,
                "原因": "页面没出现承诺的数字（可能改价/改档/登录墙），需人工确认"}
    if weak:
        return {"在线状态": "待核实", "页面标题": title,
                "证据": "仅命中 " + "、".join(hit[:3]) + f"；未命中 {'、'.join(miss[:3])}",
                "原因": "只命中个别数字，可能页面已换档，需人工确认"}
    if hit:
        ev = "、".join(hit[:4]) + (f"（未命中 {'、'.join(miss[:3])}）" if miss else "")
        return {"在线状态": "有效", "页面标题": title, "证据": ev,
                "原因": "活动页数字与承诺一致" if not miss else "核心数字命中，部分表述需人工核对"}
    # 抓到的正文太短（多半是 JS 片段页，页面数字在脚本里不渲染），没有可比对的东西
    if len(full) < 300:
        return {"在线状态": "待核实", "页面标题": title,
                "证据": f"正文仅 {len(full)} 字",
                "原因": "页面正文不完整（可能在脚本/接口里渲染），需人工打开确认"}
    # 承诺里根本没有数字（纯文案活动）：页面在、又没有结束词，只能算待核实
    return {"在线状态": "待核实", "页面标题": title,
            "证据": f"页面 {len(full)} 字，无数字可对",
            "原因": "活动页还在但承诺不含数字，需人工看一眼"}


# ---------------------------------------------------------------- 批量
def verify_cards(cards: list[dict[str, str]], *, today: date | None = None,
                 limit: int = 12, cache_dir: str | Path | None = None,
                 workers: int = 4) -> dict[str, Any]:
    """逐条核实（并发），结果按 序号 缓存到 live.json，当天重复调用不重复抓。"""
    today = today or date.today()
    cache_file = Path(cache_dir) / "live.json" if cache_dir else None
    cache: dict[str, dict[str, Any]] = {}
    if cache_file and cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    todo: list[dict[str, str]] = []
    out: dict[str, dict[str, Any]] = {}
    for card in cards[:limit]:
        key = card.get("序号", "")
        hit = cache.get(key) or {}
        if (hit.get("在线核实时间") or "").startswith(today.isoformat()):
            out[key] = hit
        else:
            todo.append(card)

    def run(card: dict[str, str]) -> tuple[str, dict[str, Any]]:
        page: dict[str, Any] = {}
        try:
            page = fetch(card.get("入口", ""), crash=2)
            res = judge(card, page, today)
        except Exception as exc:  # 单条解析炸了不能拖垮当天整篇
            res = {"在线状态": "待核实", "页面标题": "", "证据": "",
                   "原因": f"核实过程异常：{type(exc).__name__}"}
        res["在线核实时间"] = f"{today.isoformat()} {datetime.now().strftime('%H:%M')}"
        res["抓取方式"] = page.get("method", "")
        res["入口"] = card.get("入口", "")
        return card.get("序号", ""), res

    if todo:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for key, res in pool.map(run, todo):
                out[key] = res

    if cache_file:
        cache.update(out)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")

    stats = {"有效": 0, "失效": 0, "待核实": 0}
    for v in out.values():
        stats[v["在线状态"]] = stats.get(v["在线状态"], 0) + 1
    return {"ok": True, "date": today.isoformat(), "stats": stats, "items": out,
            "cached": len(out) - len(todo), "fetched": len(todo)}


def merge(cards: list[dict[str, str]], live: dict[str, Any]) -> list[dict[str, str]]:
    """把在线核实结果写回卡片。

    - 有效：核实时间换成今天、核实方式=live、来源标「官方活动页在线核实」；
    - 失效：截止日期改成 2000-01-01，选题阶段自动剔除（不静默保留）；
    - 待核实：只在卡片上标注在线状态，不动核实时间——二手知识库的说法仍然是二手。
    """
    items = live.get("items") or {}
    out = []
    for c in cards:
        c = dict(c)
        v = items.get(c.get("序号", ""))
        if v:
            c["在线状态"] = v.get("在线状态", "")
            c["在线证据"] = v.get("证据", "")
            if v.get("在线状态") == "有效":
                c["核实方式"] = "live"
                c["核实时间"] = v["在线核实时间"][:10]
                c["来源"] = "官方活动页在线核实"
            elif v.get("在线状态") == "失效":
                c["截止日期"] = "2000-01-01"
                c["在线证据"] = v.get("证据", "") or v.get("原因", "")
        out.append(c)
    return out
