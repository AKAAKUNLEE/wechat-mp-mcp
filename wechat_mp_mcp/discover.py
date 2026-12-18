"""多来源实时抓取：把各家 AI 优惠线索从线上「捡」进候选池。

设计口径（都是刻意选的，别改成「抓到就信」）：
  - 只做「发现」，不做「判定」：这里产出的每一条都是 candidate（待核实），
    能不能上版由 evidence + livecheck 决定；
  - 多来源而不是单来源：同一条福利至少被两个来源提到的，才算「有共识」；
  - 来源配置全落盘：默认源写在 DEFAULT_SOURCES，用户可用 sources.json 覆盖，
    加源 / 停源不需要改代码；
  - 不用 feedparser：标准库 ElementTree 就够解析 RSS 2.0 / Atom，
    少一个依赖，计划任务里也更稳。

产物：~/.wechat-mp/daily/raw-YYYY-MM-DD.json
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from .livecheck import norm

# 「优惠」这件事的判据：标题/摘要里至少出现一个「给钱给额度」的词，
# 再加一个「AI」上下文词，才认为是 AI 福利而不是一般的电商优惠券。
# 命中率宁可低一点——抓错一条要在核实阶段多花一次页面抓取的配额。
BENEFIT_WORDS = [
    "免费", "白嫖", "0 元", "0元", "零元", "优惠", "折扣", "半价", "立减", "返现",
    "额度", "积分", "代金券", "优惠券", "体验金", "试用", "首月", "限时", "加赠",
    "送", "赠", "会员", "免费试用", "Credits", "credits", "free", "trial",
]
AI_WORDS = [
    "AI", "ai", "大模型", "模型", "智能体", "Agent", "agent", "GPT", "Claude", "Gemini",
    "豆包", "通义", "文心", "kimi", "Kimi", "DeepSeek", "deepseek", "可灵", "即梦", "扣子",
    "元宝", "混元", "智谱", "GLM", "MiniMax", "Sora", "Midjourney", "Cursor", "Copilot",
]
# 新闻体裁：只有这些词、没有领取语境时，不算能领的福利
NEWS_WORDS = ("发布", "官宣", "融资", "收购", "财报", "裁员", "起诉", "开源", "更新", "推送",
              "评测", "实测", "综述", "报告", "访谈", "对话", "融资", "上市", "涨价", "翻倍",
              "翻三倍", "突破")
# 标题里出现就说明「有东西可拿」的强信号（区别于「额度」「会员」这类泛词）
GIVE_WORDS = ("送", "赠", "0 元", "0元", "白嫖", "免费试用", "免费领", "限免", "代金券",
              "优惠券", "体验金", "返现", "立减", "半价", "折扣", "首月", "免费使用")
# 明确的领取语境：有它就不管标题是不是新闻体，都当线索去核实。
# 只放「动作 + 对象」组合词：单放「免费」「额度」会被新闻标题带偏（「免费开放」是新闻，
# 「免费领 100 积分」才是福利），实测 IT之家/爱范儿的早报就是这么混进来的。
CLAIM_WORDS = ("领取", "领券", "报名", "申请", "兑换", "开通", "白嫖", "0 元", "0元",
               "免费领", "限免", "试用", "代金券", "优惠券", "邀请", "拉新", "注册送",
               "注册即", "送会员", "领额度")

# 非官方来源的默认可信度：官方活动页 90，这 40-70 之间是「二手线索」，
# 只用来争取「被提到」的次数，不能单独把一个条目推上版。
DEFAULT_SOURCES: list[dict[str, Any]] = [
    {"name": "量子位", "url": "https://www.qbitai.com/feed", "kind": "rss", "trust": 66},
    {"name": "IT之家", "url": "https://www.ithome.com/rss/", "kind": "rss", "trust": 60},
    {"name": "少数派", "url": "https://sspai.com/feed", "kind": "rss", "trust": 58},
    {"name": "爱范儿", "url": "https://www.ifanr.com/feed", "kind": "rss", "trust": 58},
    {"name": "InfoQ 中文", "url": "https://www.infoq.cn/feed", "kind": "rss", "trust": 60},
    {"name": "开源中国", "url": "https://www.oschina.net/news/rss", "kind": "rss", "trust": 52},
    {"name": "V2EX 分享创造", "url": "https://www.v2ex.com/feed/tab/create.json",
     "kind": "v2ex", "trust": 45},
]
# 机器之心 / 36氪 的官方 RSS 已下线（/rss、/feed 返回的是 HTML 首页），
# 留着只会每天两条「解析 0 条」，已从默认源移除；要恢复自己往 sources.json 里加。

PLATFORMS: list[tuple[str, tuple[str, ...]]] = [
    ("豆包", ("豆包", "doubao")),
    ("可灵", ("可灵", "kling")),
    ("即梦", ("即梦", "jimeng")),
    ("Kimi", ("kimi", "月之暗面")),
    ("通义/百炼", ("通义", "百炼", "qwen", "dashscope")),
    ("文心", ("文心", "文小言", "ernie")),
    ("元宝", ("元宝", "hunyuan", "混元")),
    ("智谱", ("智谱", "glm", "chatglm")),
    ("MiniMax", ("minimax", "海螺")),
    ("DeepSeek", ("deepseek",)),
    ("Qoder", ("qoder",)),
    ("Cursor", ("cursor",)),
    ("Copilot", ("copilot",)),
    ("OpenAI/ChatGPT", ("openai", "chatgpt", "sora")),
    ("Claude", ("claude", "anthropic")),
    ("Gemini", ("gemini",)),
    ("Midjourney", ("midjourney",)),
    ("扣子/Coze", ("扣子", "coze")),
]

TITLE_CLEAN = re.compile(r"[\s|｜\-–—_:：]+")
DATE_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
# 「12月14日截止」这种没写年份的，按当年处理
DATE_NO_YEAR = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日")
DEADLINE_WORDS = ("截止", "截至", "结束", "到期", "有效期至", "至")

# 判断「同一件事」时只看关键 token：品牌词 / 数字额度 / 日期。
# 各家标题写法差异太大（「智谱 GLM 新用户注册送 100 万 tokens」vs
# 「GLM 新用户注册 送 100万 tokens」），整句哈希一条都合不上。
_FILLER = re.compile(r"(新用户|用户|注册|限时|免费|领取|送|赠|福利|活动|上线|开启|来袭|重磅|快讯|"
                     r"即可|现在|正式|可以|中国|版|的|了|吧|！|!|，|。|,|\?|？)")
_KEY_NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(万|w|千|k|亿)?", re.IGNORECASE)
# 指纹用不到「截止日期」里的日期，否则同一件事在两家标题里写不写截止日就合不起来
_DATE_SEG = re.compile(r"[^，,。；;]*(截止|截至|结束|到期|有效期)[^，,。；;]*")


@dataclass
class SourceResult:
    name: str
    url: str
    trust: int
    ok: bool = False
    method: str = ""
    items: int = 0
    candidates: int = 0
    error: str = ""
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "url": self.url, "trust": self.trust, "ok": self.ok,
            "method": self.method, "items": self.items, "candidates": self.candidates,
            "error": self.error, "seconds": self.seconds,
        }


def title_signature(title: str) -> str:
    """把标题压成「品牌 + 关键数字 + 日期」的指纹，用于判断两个来源说的是不是同一件事。

    整句哈希会把同一条福利拆成 N 条（各家语序/虚词/标点都不一样）；
    只取前 12 个字又会把「智谱 GLM 上线新功能」和「智谱 GLM 送额度」误判成同一条。
    """
    low = (title or "").lower()
    brand = platform_of(low)
    if not brand:
        words = [w for w in re.findall(r"[a-z][a-z+.]{2,}", low)
                 if w not in ("the", "and", "for", "with", "new", "free", "app")]
        brand = words[0] if words else TITLE_CLEAN.sub("", _FILLER.sub("", title or ""))[:4]
    body = _FILLER.sub("", _DATE_SEG.sub("", title or ""))
    nums = []
    for m in _KEY_NUM.finditer(body):
        unit = {"万": "w", "w": "w", "千": "k", "k": "k", "亿": "e"}.get(m.group(2) or "", "")
        nums.append(f"{float(m.group(1)):g}{unit}")
    return "|".join([brand] + sorted(set(nums))[:4])


@dataclass
class Candidate:
    """一条待核实线索：先攒 mentions，再由 to_card 转成福利库行。"""

    platform: str
    title: str
    claim: str
    url: str
    mentions: list[dict[str, Any]] = field(default_factory=list)
    published: str = ""
    deadline: str = ""
    trust: int = 0
    # 线索原文里的活动入口（比媒体文章链接更接近官方活动页）；为空时 to_cards 才退回 url
    entry: str = ""

    @property
    def key(self) -> str:
        return f"{self.platform}::{self.title_hash}"

    @property
    def title_hash(self) -> str:
        """品牌 + 数字额度 + 日期的指纹：顺序、虚词、标点不同也能对上同一条。"""
        import hashlib

        sig = title_signature(self.title)
        return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "platform": self.platform, "title": self.title, "claim": self.claim,
            "url": self.url, "entry": self.entry, "mentions": self.mentions,
            "published": self.published, "deadline": self.deadline, "trust": self.trust,
            "sources": [m["source"] for m in self.mentions],
        }


# ---------------------------------------------------------------- 来源配置
def sources_path(state_dir: str | Path | None = None) -> Path:
    return Path(state_dir or (Path.home() / ".wechat-mp" / "daily")) / "sources.json"


def load_sources(state_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """sources.json 存在就用它（用户可增删源），否则用内置默认源。

    文件里某条 enabled=false 的源会被跳过，方便临时停掉频繁 403 的站。
    """
    p = sources_path(state_dir)
    src = DEFAULT_SOURCES
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                src = data
        except (json.JSONDecodeError, OSError):
            src = DEFAULT_SOURCES  # 配置坏了就退回默认，不阻断出稿
    out = []
    for s in src:
        if not isinstance(s, dict) or not s.get("url"):
            continue
        if s.get("enabled", True) is False:
            continue
        out.append({"name": s.get("name") or s["url"], "url": s["url"],
                    "kind": s.get("kind") or "auto", "trust": int(s.get("trust", 50))})
    return out


# ---------------------------------------------------------------- 抓取
def _fetch(url: str, timeout: int = 15, attempts: int = 2) -> tuple[bool, str, str]:
    """返回 (ok, body, err)。RSS 优先 requests 直连，不启浏览器（计划任务要快）。

    实测 qbitai 的 feed 会偶发 SSLEOFError（服务端中途断 TLS），同一 URL 重试就好；
    HTTP 4xx/5xx 不重试，那是地址本身的问题，重试只是浪费时间。
    """
    last = ""
    for i in range(max(1, attempts)):
        try:
            import requests

            from .livecheck import UA

            r = requests.get(url, timeout=timeout,
                             headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                             allow_redirects=True)
            if r.status_code >= 400:
                return False, "", f"HTTP {r.status_code}"
            if not r.text.strip():
                return False, "", "响应为空"
            return True, r.text, ""
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"[:160]
            if i + 1 < attempts:
                import time

                time.sleep(1.5)
    return False, "", last


# ---------------------------------------------------------------- 解析
def _strip_html(s: str) -> str:
    if not s:
        return ""
    try:
        from bs4 import BeautifulSoup

        return norm(BeautifulSoup(s, "html.parser").get_text(" "))
    except Exception:
        return norm(re.sub(r"<[^>]+>", " ", s))


def parse_feed(text: str) -> list[dict[str, str]]:
    """RSS 2.0 / Atom → [{title, link, summary, published}]。解析失败返回空表。"""
    text = (text or "").lstrip("\ufeff").strip()
    if not text:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    entries: list[dict[str, str]] = []
    for node in root.iter():
        if local(node.tag) not in ("item", "entry"):
            continue
        e = {"title": "", "link": "", "summary": "", "published": ""}
        for child in node:
            name = local(child.tag)
            if name in ("title", "summary") and not e[name]:
                e[name] = norm("".join(child.itertext()))
            elif name in ("content", "description") and not e["summary"]:
                e["summary"] = norm("".join(child.itertext()))
            elif name == "link" and not e["link"]:
                href = child.get("href") or ""
                e["link"] = href if child.get("rel") in (None, "alternate") else (e["link"] or href)
                if not e["link"]:
                    e["link"] = norm("".join(child.itertext()))
            elif name in ("pubdate", "published", "updated", "date") and not e["published"]:
                e["published"] = norm("".join(child.itertext()))
        if e["title"]:
            e["summary"] = _strip_html(e["summary"])[:600]
            entries.append(e)
    return entries


def parse_v2ex(text: str) -> list[dict[str, str]]:
    """V2EX 的 .json feed：结构简单，比 HTML 稳定。"""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for it in (data or [])[:50]:
        if not isinstance(it, dict):
            continue
        out.append({
            "title": norm(str(it.get("title") or "")),
            "link": str(it.get("url") or ""),
            "summary": _strip_html(str(it.get("content") or it.get("content_rendered") or ""))[:600],
            "published": str(it.get("created") or ""),
        })
    return out


def parse_source(text: str, kind: str) -> list[dict[str, str]]:
    if kind == "v2ex":
        return parse_v2ex(text)
    if kind == "html":
        return _parse_html_list(text)
    return parse_feed(text) or parse_v2ex(text)


def _parse_html_list(html: str) -> list[dict[str, str]]:
    """兜底：没有 RSS 的站点把首页当列表页，取 <a> 文本与 href。"""
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        out = []
        for a in soup.find_all("a", href=True)[:200]:
            t = norm(a.get_text())
            if len(t) >= 8:
                out.append({"title": t, "link": a["href"], "summary": "", "published": ""})
        return out
    except Exception:
        return []


# ---------------------------------------------------------------- 判定
def platform_of(text: str) -> str:
    low = (text or "").lower()
    for name, keys in PLATFORMS:
        if any(k.lower() in low for k in keys):
            return name
    return ""


def is_deal(title: str, summary: str = "") -> bool:
    """福利词 + AI 词同时出现才算线索。

    但新闻标题里也常同时出现（「GPT-6.3 发布，额度翻三倍」），这类只是报道，
    不是能领的东西——标题带发布/融资/新品等新闻词且没有领取语境时直接排除。
    """
    blob = f"{title} {summary}".lower()
    if not any(w.lower() in blob for w in BENEFIT_WORDS):
        return False
    if not any(w.lower() in blob for w in AI_WORDS):
        return False
    # 福利词必须出现在标题里：正文顺带提一句「限时」「免费」的新闻也会命中，那是噪音
    tl = title.lower()
    if not any(w.lower() in tl for w in BENEFIT_WORDS):
        return False
    if any(w in f"{title} {summary}" for w in CLAIM_WORDS):
        return True
    # 新闻体裁标题 + 只靠「额度/免费/会员」这类泛词命中 → 报道，不是能领的东西
    if any(w in title for w in NEWS_WORDS):
        return False
    # 非新闻标题也要有个「给东西」的强信号，否则「额度快满自动提醒」这种工具更新会混进来
    return any(w.lower() in tl for w in GIVE_WORDS)


def extract_deadline(text: str, today: date) -> str:
    """从文案里找截止日期；找不到返回空串（空串的条目在选题里按「长期/未知」处理）。

    只认带「截止/结束/至」上下文的日期，避免把发布时间当成截止时间。
    """
    text = text or ""
    for seg in re.split(r"[。；;！!？?\n]", text):
        if not any(w in seg for w in DEADLINE_WORDS):
            continue
        m = DATE_RE.search(seg)
        if m:
            try:
                d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
            return d.isoformat() if d >= today.replace(month=1, day=1) else ""
        m = DATE_NO_YEAR.search(seg)
        if m:
            try:
                d = date(today.year, int(m.group(1)), int(m.group(2)))
            except ValueError:
                continue
            # 年底看「1 月 5 日截止」多半是明年，跨年不要倒推成过去
            if (d - today).days < -150:
                d = date(today.year + 1, d.month, d.day)
            return d.isoformat()
    return ""


def _entry_date(published: str) -> str:
    m = DATE_RE.search(published or "")
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return ""


def to_candidate(entry: dict[str, str], source: dict[str, Any], today: date) -> Candidate | None:
    title = norm(entry.get("title", ""))
    summary = norm(entry.get("summary", ""))
    if not title or not is_deal(title, summary):
        return None
    url = entry.get("link", "")
    return Candidate(
        platform=platform_of(f"{title} {summary}") or "AI 通用",
        title=title[:60],
        claim=summary[:220] or title,
        url=url,
        entry=extract_entry(f"{title}。{summary}", url),
        mentions=[{"source": source["name"], "trust": source["trust"], "url": url}],
        published=_entry_date(entry.get("published", "")),
        deadline=extract_deadline(f"{title}。{summary}", today),
        trust=source["trust"],
    )


# 媒体文章里的正文链接往往是活动落地页（报名页/官网/优惠页），比文章本身更适合当取证入口
_ENTRY_HREF = re.compile(
    r"""(?:href=["']?|(?<![\w/.:]))(https?://[^\s"'<>，。；、）)]+)""", re.IGNORECASE)
_LANDING_HINT = re.compile(
    r"(活动|campaign|register|signup|sign-up|invite|referral|promo|coupon|trial|free|"
    r"credit|console|platform|billing|/pricing|/offer)", re.IGNORECASE)
_SKIP_HOST = ("qbitai.com", "jiqizhixin.com", "36kr.com", "sspai.com", "infoq.cn",
              "v2ex.com", "zhihu.com", "weibo.com", "twitter.com", "x.com", "github.com",
              "mp.weixin.qq.com", "jianshu.com", "bilibili.com", "youtube.com", "douyin.com")


def extract_entry(text: str, fallback: str = "") -> str:
    """从线索原文里找活动落地页：优先带活动/注册/优惠特征的站外链接，其次回退原文链接。

    找不到就返回空串——由 evidence 判「无法取证」，绝不用媒体文章页冒充官方页。
    """
    cands = []
    for href in _ENTRY_HREF.findall(text or ""):
        href = href.rstrip(".,);]\"'")
        low = href.lower()
        if any(h in low for h in _SKIP_HOST):
            continue
        if not low.startswith("https://"):
            continue
        cands.append((2 if _LANDING_HINT.search(low) else 1, href))
    if not cands:
        return ""
    cands.sort(key=lambda x: -x[0])
    return cands[0][1]


def gather(entries: Iterable[Any], today: date) -> list[Candidate]:
    """把多个来源的条目合并成候选池：同平台 + 标题近似 → 合为一条多来源线索。

    entries 可以混用 `Candidate` 对象和它的 `to_dict()` 结果（落盘的 raw-*.json
    读回来就是 dict），统一在内部转成 Candidate 再合并。
    """
    pool: dict[str, Candidate] = {}
    for e in entries:
        e = _as_candidate(e)
        if e is None:
            continue
        existing = pool.get(e.key)
        if existing:
            names = {m["source"] for m in existing.mentions}
            for m in e.mentions:
                if m["source"] not in names:
                    existing.mentions.append(m)
                    names.add(m["source"])
            existing.trust = max(existing.trust, e.trust)
            if not existing.deadline and e.deadline:
                existing.deadline = e.deadline
            continue
        pool[e.key] = e
    out = list(pool.values())
    out.sort(key=lambda c: (-len(c.mentions), -c.trust, c.deadline or "2099-12-31"))
    return out


def _as_candidate(e: Any) -> Candidate | None:
    if isinstance(e, Candidate):
        return e
    if not isinstance(e, dict) or not e.get("title"):
        return None
    mentions = e.get("mentions") or [{"source": s, "trust": e.get("trust", 0), "url": e.get("url", "")}
                                      for s in (e.get("sources") or [])]
    return Candidate(platform=e.get("platform", ""), title=e.get("title", ""),
                     claim=e.get("claim", ""), url=e.get("url", ""), mentions=list(mentions),
                     published=e.get("published", ""), deadline=e.get("deadline", ""),
                     trust=int(e.get("trust", 0) or 0), entry=e.get("entry", "") or "")


# ---------------------------------------------------------------- 主入口
def crawl(
    *,
    today: date | None = None,
    state_dir: str | Path | None = None,
    limit_per_source: int = 20,
    workers: int = 6,
    fetcher=None,
) -> dict[str, Any]:
    """并发抓所有源 → 解析 → 抽候选 → 合并去重 → 落盘 raw-YYYY-MM-DD.json。

    fetcher 可注入（测试用）：签名 fetcher(url) -> (ok, body, err)。
    """
    today = today or date.today()
    fetcher = fetcher or _fetch
    sources = load_sources(state_dir)
    results: list[SourceResult] = []
    entries: list[Candidate] = []

    def run(src: dict[str, Any]) -> tuple[SourceResult, list[Candidate]]:
        import time

        t0 = time.time()
        sr = SourceResult(name=src["name"], url=src["url"], trust=src["trust"])
        ok, body, err = fetcher(src["url"])
        sr.ok, sr.method, sr.error = ok, src["kind"], err
        sr.seconds = round(time.time() - t0, 2)
        if not ok:
            return sr, []
        items = parse_source(body, src["kind"])[:limit_per_source]
        sr.items = len(items)
        got = [c for c in (to_candidate(it, src, today) for it in items) if c]
        sr.candidates = len(got)
        return sr, got

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for sr, got in pool.map(run, sources):
            results.append(sr)
            entries.extend(got)

    candidates = gather(entries, today)
    payload = {
        "ok": True,
        "date": today.isoformat(),
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sources": [r.to_dict() for r in results],
        "stats": {
            "sources": len(results),
            "sources_ok": sum(1 for r in results if r.ok),
            "entries": sum(r.items for r in results),
            "candidates": len(candidates),
            "multi_source": sum(1 for c in candidates if len(c.mentions) >= 2),
        },
        "candidates": [c.to_dict() for c in candidates],
    }
    _write(state_dir, today, payload)
    return payload


def _write(state_dir: str | Path | None, today: date, payload: dict[str, Any]) -> Path:
    d = Path(state_dir or (Path.home() / ".wechat-mp" / "daily"))
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"raw-{today.isoformat()}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def load_raw(state_dir: str | Path | None, today: date) -> dict[str, Any] | None:
    p = Path(state_dir or (Path.home() / ".wechat-mp" / "daily")) / f"raw-{today.isoformat()}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def to_cards(candidates: list[dict[str, Any]], cards: list[dict[str, str]], today: date,
             *, start_no: int = 90) -> list[dict[str, str]]:
    """候选 → 福利库行（还没核实，核实方式=wiki，在线状态留空）。

    这批行的入口是「线索原文里的活动落地页」，不是官方活动页，所以只能当二手线索用；
    evidence.verify_rows 会去抓入口页补证，没补到的不许进正刊。
    找不到活动落地页（只有媒体文章）的候选直接丢弃：写进库里也永远只能停在待核实，
    只会把福利库越滚越大、把选题槽位占满。
    已存在的序号（同平台 + 同一条福利）会被跳过，避免每天重复插入同一条。
    """
    seen = {(c.get("参与平台") or "", title_signature(c.get("标题") or "")) for c in cards}
    out = []
    no = start_no
    for cand in candidates:
        seen_key = (cand["platform"], title_signature(cand["title"]))
        if seen_key in seen:
            continue
        entry = cand.get("entry") or ""
        if not entry:
            continue
        seen.add(seen_key)
        existing = next((c for c in cards
                         if (c.get("参与平台") or "") == cand["platform"]
                         and title_signature(c.get("标题") or "") == seen_key[1]), None)
        names = "、".join(dict.fromkeys(list((cand.get("sources") or []))
                                        + mentions_from_source((existing or {}).get("来源", ""))))
        out.append({
            "序号": str(no),
            "标题": cand["title"],
            "优惠内容": cand["claim"],
            "参与平台": cand["platform"],
            "领取步骤": "",
            "有效期": cand["deadline"] or "未标注",
            "截止日期": cand["deadline"] or "2099-12-31",
            "入口": entry,
            "核实时间": "",
            "核实方式": "wiki",
            "在线状态": "",
            "在线证据": "",
            "来源": f"线索来源：{names}",
        })
        no += 1
    return out


def mentions_from_source(src: str) -> list[str]:
    """从「来源」列取回线索来源名（已核实的行会把线索塞在括号里）。"""
    m = re.search(r"线索来源：([^（(]+)", src or "") or re.search(r"线索：([^）)]+)", src or "")
    if not m:
        return []
    return [p.strip() for p in re.split(r"[、,，/；;]+", m.group(1)) if p.strip()]
