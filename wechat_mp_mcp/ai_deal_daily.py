"""每日「AI 羊毛」自动出稿：选题 → 互动排版 → 贴图长图。

设计约束（都是踩过的坑，别改回去）：
  - 公众号编辑器会丢 <style>/class，所以正文一律内联样式；
  - 长 HTML 走 MCP 参数会被传输层截断，必须落盘后用 html_path 让服务端读；
  - 正文里不能有本地图片路径（会上传失败变破图），贴图稿整篇只有本机上传的贴图；
  - 同一条福利连续两天上版会让读者觉得重复，所以选题要跨天去重（见 picks.json）。
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

ACCENT = "#1E6FD9"
ACCENT_SOFT = "#EAF1FD"
WARN = "#C7254E"
WARN_SOFT = "#FFF7F0"
INK = "#1F2328"
BODY = "#3A3F47"
MUTED = "#6B7280"
LINE = "#E5E9F0"

# 「核实时间」的来源口径：
#   live = 今天在线抓了官方活动页，页面证据命中（最硬）
#   ui   = 有人（或人工核实流程）打开页面看过
#   wiki = 只有知识库/汇总稿里的二手说法，没打开页面
# 选题只要有核实时间就能上版，排版时按口径写清「核实 X｜来源 Y」，不把二手说法说成在线核实。
CARD_COLS = ["序号", "标题", "优惠内容", "参与平台", "领取步骤", "有效期", "截止日期", "入口",
             "核实时间", "核实方式", "在线状态", "在线证据", "来源"]

VERIFY_LABEL = {
    ("live", "有效"): "今日已核对官方活动页",
    ("live", "待核实"): "页面已打开，细节待复核",
    ("ui", ""): "后台人工核实",
    ("ui", "待核实"): "后台人工核实，细节待复核",
    ("wiki", ""): "来自知识库整理，未逐条打开活动页",
    ("wiki", "待核实"): "来自知识库整理，未逐条打开活动页",
}


def verify_phrase(c: dict[str, str]) -> str:
    """卡片底部那句话，别让读者把「知识库整理」当成「今天在线核实过」。"""
    key = (c.get("核实方式", ""), c.get("在线状态", ""))
    label = VERIFY_LABEL.get(key) or VERIFY_LABEL.get((key[0], "")) or "已核实"
    when = c.get("核实时间", "") or "未标注"
    return f"核实 {when}（{label}）｜来源：{c.get('来源', '') or '官方活动页'}"

# 七日打卡：按 9 模映射，任意一天重新开始都不会记成同一天两次
CHECKIN_TOPICS = [
    "今天用 AI 省下的第一件事是什么？（一句话就行）",
    "你手里最常用的 AI 工具有哪两个？",
    "今天有哪个福利已经领到手了？晒一下",
    "你更想要「免费额度」还是「会员折扣」？为什么？",
    "用 AI 做过最省时间的一件事是什么？",
    "这周最想吐槽哪个 AI 产品的定价？",
    "明天打算领哪一条？先说好，免得忘了",
]


def esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline(t: str) -> str:
    t = esc(t)
    t = re.sub(r"`([^`]+)`", lambda m: (
        f'<code style="background:{ACCENT_SOFT};color:{ACCENT};padding:2px 6px;border-radius:4px;'
        f'font-size:14px;">{m.group(1)}</code>'), t)
    t = re.sub(r"\*\*([^*]+)\*\*", lambda m: f'<strong style="font-weight:bold;color:{INK};">{m.group(1)}</strong>', t)
    t = re.sub(r"(?<![(=])(https?://[^\s<）)。]+)",
               lambda m: f'<a href="{m.group(1)}" style="color:{ACCENT};text-decoration:none;word-break:break-all;">{m.group(1)}</a>', t)
    return t


def load_cards(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        if not (r.get("标题") or "").strip():
            continue
        out.append({k.strip(): (v or "").strip() for k, v in r.items() if k})
    return out


def _dl(s: str) -> date | None:
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _vr(s: str) -> date | None:
    return _dl(s)


def pick(
    cards: list[dict[str, str]],
    today: date,
    *,
    used: dict[str, str] | None = None,
    limit: int = 6,
    stale_days: int = 7,
) -> dict[str, Any]:
    """选题：核实新鲜 + 今日有效 + 跨天未用过 + 越临近截止越靠前。"""
    used = used or {}
    ok, skipped, hard = [], [], []
    for c in cards:
        key = (c.get("序号") or "").strip()
        why = ""
        dl = _dl(c.get("截止日期", ""))
        vr = _vr(c.get("核实时间", ""))
        if not key:
            hard.append(c)
            continue
        if dl and dl < today:
            why = f"已过期（{dl.isoformat()}）"
            stale = True
        elif "2099" not in (c.get("截止日期") or "") and vr and (today - vr).days > stale_days:
            # 没有硬截止的长期活动，只要核实过一次就还能领；有硬截止的才要求核实新鲜
            why = f"核实已超 {stale_days} 天，需重核"
            stale = True
        elif key in used:
            why = f"昨天已发过（{used[key]}）"
            stale = False
        else:
            stale = False
        if why:
            skipped.append({"序号": key, "标题": c.get("标题", ""), "原因": why})
            if stale:
                hard.append(c)
            continue
        ok.append(c)

    def urgency(c: dict[str, str]) -> int:
        dl = _dl(c.get("截止日期", ""))
        if not dl or dl.year >= 2099:
            return 999
        return (dl - today).days

    def live(c: dict[str, str]) -> bool:
        dl = _dl(c.get("截止日期", ""))
        vr = _vr(c.get("核实时间", ""))
        return bool(dl and dl >= today and vr and (today - vr).days <= stale_days)

    ok.sort(key=urgency)
    chosen = ok[:limit]
    backup = [c for c in ok[limit:]] + [c for c in hard if live(c)]
    return {
        "chosen": chosen,
        "backup": backup,
        "skipped": skipped,
        "urgent": [c for c in chosen if _days_left(c, today) is not None and _days_left(c, today) <= 2],
    }


def _days_left(c: dict[str, str], today: date) -> int | None:
    dl = _dl(c.get("截止日期", ""))
    if not dl or dl.year >= 2099:
        return None
    return (dl - today).days


def checkin_topic(today: date) -> str:
    return CHECKIN_TOPICS[today.toordinal() % len(CHECKIN_TOPICS)]


def short(t: str, n: int) -> str:
    """投票选项要短：在冒号/括号/空格处断，断不开再硬截。"""
    t = t.strip()
    if len(t) <= n:
        return t
    for sep in (":", "：", "（", "(", " ", "×"):
        i = t.find(sep)
        if 4 <= i <= n:
            return t[:i].rstrip()
    return t[:n]


def _tag(text: str, *, bg: str, fg: str, size: int = 13, radius: int = 6, pad: str = "2px 10px") -> str:
    return (f'<span style="display:inline-block;background:{bg};color:{fg};border-radius:{radius}px;'
            f'padding:{pad};font-size:{size}px;line-height:1.6;">{inline(text)}</span>')


def card_html(n: int, c: dict[str, str], today: date) -> str:
    left = _days_left(c, today)
    if left is None:
        badge = _tag("长期有效", bg=ACCENT_SOFT, fg=ACCENT)
    elif left <= 0:
        badge = _tag("今天最后一天", bg=WARN_SOFT, fg=WARN)
    elif left <= 2:
        badge = _tag(f"剩 {left} 天", bg=WARN_SOFT, fg=WARN)
    else:
        badge = _tag(f"剩 {left} 天", bg=ACCENT_SOFT, fg=ACCENT)

    rows = []
    steps = c.get("领取步骤", "")
    steps_html = "".join(
        f'<p style="margin:0 0 6px 22px;font-size:15px;line-height:1.8;color:{BODY};">'
        f'<span style="color:{ACCENT};font-weight:bold;">{i}.</span> {inline(s.strip())}</p>'
        for i, s in enumerate([x for x in re.split(r"→|；|;", steps) if x.strip()], 1))
    for label, val in (("优惠内容", c.get("优惠内容", "")), ("参与平台", c.get("参与平台", "")),
                       ("有效期", c.get("有效期", ""))):
        if val:
            rows.append(
                f'<p style="margin:0 0 9px;font-size:15.5px;line-height:1.8;color:{BODY};">'
                f'<span style="display:inline-block;min-width:66px;color:{ACCENT};font-weight:bold;">'
                f'{label}</span>{inline(val)}</p>')
    if steps_html:
        rows.append(
            f'<p style="margin:0 0 6px;font-size:15.5px;line-height:1.8;color:{BODY};">'
            f'<span style="display:inline-block;min-width:66px;color:{ACCENT};font-weight:bold;">领取步骤</span></p>'
            f'{steps_html}')
    entry = c.get("入口", "")
    if entry:
        rows.append(
            f'<p style="margin:0 0 9px;font-size:15.5px;line-height:1.8;color:{BODY};">'
            f'<span style="display:inline-block;min-width:66px;color:{ACCENT};font-weight:bold;">入口</span>'
            f'{inline(entry)}</p>')
    rows.append(
        f'<p style="margin:12px 0 0;font-size:13.5px;line-height:1.7;color:{MUTED};">'
        f'{esc(verify_phrase(c))}</p>')

    return (
        f'<section style="margin:20px 0;padding:18px 18px 16px;background:#FFFFFF;border:1px solid {LINE};'
        f'border-radius:12px;">'
        f'<p style="margin:0 0 6px;font-size:17px;font-weight:bold;color:{INK};line-height:1.5;">'
        f'<span style="display:inline-block;background:{ACCENT};color:#fff;border-radius:8px;'
        f'padding:1px 9px;margin-right:8px;font-size:15px;">{n:02d}</span>{inline(c.get("标题", ""))}</p>'
        f'<p style="margin:0 0 12px;">{badge}</p>'
        f'{"".join(rows)}</section>')


def poll_html(options: list[str], *, question: str = "今天你最想先领哪一个？") -> str:
    opts = "".join(
        f'<p style="margin:0 0 8px;font-size:15px;line-height:1.7;color:{BODY};">'
        f'<span style="display:inline-block;width:22px;height:22px;line-height:22px;text-align:center;'
        f'background:{ACCENT_SOFT};color:{ACCENT};border-radius:11px;font-weight:bold;font-size:13px;'
        f'margin-right:6px;">{chr(65 + i)}</span>{inline(o)}</p>'
        for i, o in enumerate(options))
    return (
        f'<section style="margin:22px 0;padding:18px;background:{ACCENT_SOFT};border-radius:12px;">'
        f'<p style="margin:0 0 12px;font-size:17px;font-weight:bold;color:{INK};line-height:1.5;">'
        f'🗳 今日投票：{inline(question)}</p>{opts}'
        f'<p style="margin:10px 0 0;font-size:13.5px;line-height:1.7;color:{MUTED};">'
        f'在留言区回复序号（A/B/C/…），我按票数排明天的顺序。</p></section>')


def quiz_html(items: list[dict[str, Any]]) -> str:
    body = "".join(
        f'<p style="margin:0 0 6px;font-size:15.5px;font-weight:bold;color:{INK};line-height:1.75;">'
        f'{i}. {inline(it["q"])}</p>'
        f'<p style="margin:0 0 14px;font-size:15px;line-height:1.75;color:{BODY};">'
        f'{"　".join(inline(o) for o in it["opts"])}</p>'
        for i, it in enumerate(items, 1))
    return (
        f'<section style="margin:22px 0;padding:18px 18px 10px;background:#FFFFFF;border:1px dashed {ACCENT};'
        f'border-radius:12px;">'
        f'<p style="margin:0 0 12px;font-size:17px;font-weight:bold;color:{INK};line-height:1.5;">'
        f'🧠 三道题验一验（答案在文末）</p>{body}</section>')


def checkin_html(today: date, topic: str) -> str:
    d = f"{today.month}月{today.day}日"
    cells = "".join(
        f'<span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;'
        f'background:#fff;border:1px solid {ACCENT};color:{ACCENT};border-radius:8px;font-size:13px;'
        f'margin:0 6px 6px 0;">{i}</span>' for i in range(1, 8))
    return (
        f'<section style="margin:22px 0;padding:18px;background:{WARN_SOFT};border-radius:12px;">'
        f'<p style="margin:0 0 8px;font-size:17px;font-weight:bold;color:{INK};line-height:1.5;">'
        f'✅ 七日打卡 · 第 {today.toordinal() % 7 + 1} 天</p>'
        f'<p style="margin:0 0 10px;font-size:15px;line-height:1.8;color:{BODY};">'
        f'今天的问题：{inline(topic)}</p>'
        f'<p style="margin:0 0 8px;">{cells}</p>'
        f'<p style="margin:0;font-size:13.5px;line-height:1.7;color:{WARN};">'
        f'在留言区写下答案即算打卡；连续 7 天都打卡的，留言里报个到，下次合集优先放你关心的品类。</p></section>')


def comment_html(question: str, keyword: str = "想要") -> str:
    return (
        f'<section style="margin:22px 0;padding:18px;background:#F7F8FA;border-left:3px solid {ACCENT};'
        f'border-radius:0 12px 12px 0;">'
        f'<p style="margin:0 0 8px;font-size:17px;font-weight:bold;color:{INK};line-height:1.5;">'
        f'💬 评论区见</p>'
        f'<p style="margin:0 0 8px;font-size:15px;line-height:1.8;color:{BODY};">{inline(question)}</p>'
        f'<p style="margin:0;font-size:13.5px;line-height:1.7;color:{MUTED};">'
        f'留言里带上关键词「{esc(keyword)}」，明天优先整理你点名的那一类。</p></section>')


def h2(text: str) -> str:
    return (f'<h2 style="margin:34px 0 14px;padding:0 0 0 12px;border-left:4px solid {ACCENT};'
            f'font-size:20px;font-weight:bold;color:{INK};line-height:1.5;">{esc(text)}</h2>')


def p(text: str) -> str:
    return (f'<p style="margin:0 0 16px;font-size:16px;line-height:1.85;color:{BODY};'
            f'letter-spacing:0.3px;text-align:justify;">{inline(text)}</p>')


def rule() -> str:
    return f'<p style="margin:26px auto;width:60px;border-top:2px solid {LINE};"></p>'


def build_daily(d: date, pack: dict[str, Any]) -> dict[str, Any]:
    """把选题结果拼成正文 + 标题 + 摘要 + 投票选项。"""
    chosen = pack["chosen"]
    urgent = pack["urgent"]
    n = len(chosen)
    title = f"AI羊毛日报 {d.month}月{d.day}日｜今天能领的 {n} 条，{len(urgent)} 条今天就截止"
    if len(title) > 64:
        title = f"{d.month}月{d.day}日AI羊毛：{n} 条今天能领，{len(urgent)} 条今天截止"
    digest = (f"{d.month}-{d.day} 核实 {n} 条仍有效的 AI 福利，逐条标了剩余天数和领取步骤；"
              f"文末有投票、三道题和七日打卡，一起玩。")[:120]

    out = [p(f"{d.strftime('%Y.%m.%d')}，今天仍然能领的 AI 福利一共 {n} 条，核实时间都写在每条末尾。"
             f"越靠前的越紧急：**{len(urgent)} 条在两天内截止**，先领再往下看。")]
    out.append(p("先花 10 秒投个票，我按票数决定明天的排序 → 结果在留言区公布。"))
    out.append(poll_html([short(c.get("标题", ""), 18) for c in chosen[:4]]))
    out.append(h2(f"一、今天能领的 {n} 条"))
    for i, c in enumerate(chosen, 1):
        out.append(card_html(i, c, d))
    out.append(rule())
    out.append(h2("二、两道避坑题，先做对再领"))
    out.append(quiz_html([
        {"q": "「新客首月 5 折」续费时按什么价？", "opts": ["A. 首月价", "B. 原价 / 次月价"]},
        {"q": "领券当天的入口链接，第二天还一定有效吗？", "opts": ["A. 一定有效", "B. 可能失效，需重新找活动页"]},
    ]))
    out.append(checkin_html(d, checkin_topic(d)))
    out.append(comment_html("你领到了哪一条？卡在哪一步？说清楚，我明天帮你排错。"))
    out.append(rule())
    out.append(p("**答案**：两道都选 B。首月折扣只管首月，续费按原价；活动入口按活动期下线，"
                 "过期就回平台首页找当天的活动页。"))
    out.append(p("觉得有用：点个「在看」和「赞」，转给一起薅羊毛的朋友。明天 7:00 继续更新。"))
    out.append(
        f'<section style="margin:26px 0 8px;padding:18px;background:{ACCENT};border-radius:12px;">'
        f'<p style="margin:0 0 8px;font-size:17px;font-weight:bold;color:#FFFFFF;line-height:1.6;">'
        f'想不错过下一期：把公众号设为星标</p>'
        f'<p style="margin:0;font-size:14px;line-height:1.75;color:#DCE8FB;">'
        f'每天 7:00 更新；福利按小时变动，以你点开时的活动页为准。</p></section>')
    out.append(f'<blockquote style="margin:20px 0;padding:14px 16px;background:#F7F8FA;'
               f'border-left:3px solid {ACCENT};border-radius:0 8px 8px 0;font-size:14.5px;'
               f'line-height:1.8;color:{MUTED};">本文核实截止 {d.isoformat()}，价格与截止时间可能随时调整，'
               f'最终以各平台结算页为准。部分链接为官方活动入口，不含第三方推广。</blockquote>')
    return {"title": title, "digest": digest, "html": "\n".join(out),
            "poll": [c.get("标题", "") for c in chosen[:4]], "count": n, "urgent": len(urgent)}


def build_poster(d: date, pack: dict[str, Any]) -> dict[str, Any]:
    """贴图稿：一句话导语 + 投票提示，正文就是一张长图（图片标题即文章标题）。"""
    chosen = pack["chosen"]
    n = len(chosen)
    title = f"AI羊毛日报 {d.month}月{d.day}日｜一张图看懂今天能领的 {n} 条"
    if len(title) > 64:
        title = f"{d.month}月{d.day}日 一张图看懂 {n} 条AI羊毛"
    digest = f"{d.month}-{d.day} 的 AI 福利速查长图：剩余天数、领取要点一眼看完，文末还有投票和打卡。"
    options = [short(c.get("标题", ""), 16) for c in chosen[:4]]
    html = "\n".join([
        p(f"{d.month}月{d.day}，把今天能领的 {n} 条压成一张图，截图转给朋友就能一起领。"),
        '<!--POSTER-->',
        poll_html(options, question="长图里你最想先领哪一个？"),
        comment_html("截图里哪条没看懂？留言报序号，我单独拆解。"),
    ])
    return {"title": title, "digest": digest, "html": html, "poll": options, "count": n}


# ---------------------------------------------------------------- 长图渲染
def render_poster(pack: dict[str, Any], d: date, out_path: str | Path, *, width: int = 1080) -> dict[str, Any]:
    """把当天的选题画成一张竖版长图。

    高度不能估算——估错一定裁字，所以这里先把每个卡片的行都算出来，
    记下精确高度再画；同时留一个 line_draw 统一处理「换行 + 计数」。
    """
    from PIL import Image, ImageDraw, ImageFont

    F = "C:/Windows/Fonts/msyh.ttc"
    FB = "C:/Windows/Fonts/msyhbd.ttc"
    f_title = ImageFont.truetype(FB, 52)
    f_sub = ImageFont.truetype(F, 26)
    f_h2 = ImageFont.truetype(FB, 34)
    f_item = ImageFont.truetype(FB, 30)
    f_body = ImageFont.truetype(F, 24)
    f_small = ImageFont.truetype(F, 20)

    chosen = pack["chosen"]
    urgent = pack["urgent"]
    margin = 56
    inner = width - margin * 2
    HEAD_H = 220          # 蓝色标题栏
    PAD_TOP = 56          # 标题栏到第一张卡
    CARD_PAD = 26         # 卡片内上下留白
    TITLE_H = 44          # 卡片标题行高
    BODY_LH = 40
    STEP_LH = 36
    LIMIT_LH = 32
    GAP = 24              # 卡片间距

    def wrap(text: str, font, max_w: int) -> list[str]:
        lines, cur = [], ""
        for ch in text:
            if ch == "\n":
                lines.append(cur)
                cur = ""
                continue
            if font.getlength(cur + ch) > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
        return lines or [""]

    # ---- 1. 先排版：每张卡片的每一行都算好，高度由此得出
    cards: list[dict[str, Any]] = []
    for i, c in enumerate(chosen, 1):
        steps = [x.strip() for x in re.split(r"→|；|;", c.get("领取步骤", "")) if x.strip()][:4]
        left = _days_left(c, d)
        body_lines = wrap(c.get("优惠内容", ""), f_body, inner - 56)
        step_lines: list[tuple[str, bool]] = []
        for k, s in enumerate(steps):
            for j, ln in enumerate(wrap(s, f_body, inner - 56 - 28)):
                step_lines.append((ln, j == 0))
        note = f"有效期 {c.get('有效期', '')}" if c.get("有效期") else ""
        note_lines = wrap(note, f_small, inner - 56) if note else []
        # 卡片高度 = 各段行高之和 + 上下留白（顺序：留白 / 标题 / 正文 / 步骤 / 有效期 / 留白）
        h = (CARD_PAD + TITLE_H + 14 + BODY_LH * len(body_lines)
             + STEP_LH * len(step_lines) + LIMIT_LH * len(note_lines) + CARD_PAD)
        cards.append({"i": i, "c": c, "left": left, "h": h, "body": body_lines,
                      "steps": step_lines, "note": note_lines})

    poll_opts = [f"{chr(65 + k)}. {short(c.get('标题', ''), 20)}" for k, c in enumerate(chosen[:4])]
    topic = f"打卡题：{checkin_topic(d)}"
    topic_lines = wrap(topic, f_body, inner - 56)
    POLL_H = CARD_PAD * 2 + TITLE_H + 16 + 36 * len(poll_opts) + 10 + BODY_LH * len(topic_lines)
    FOOT_H = 170

    height = (HEAD_H + PAD_TOP + sum(x["h"] + GAP for x in cards) + POLL_H + GAP + FOOT_H + 32)

    img = Image.new("RGB", (width, height), "#F4F6FA")
    dr = ImageDraw.Draw(img)
    dr.rectangle([0, 0, width, HEAD_H], fill=ACCENT)
    dr.text((margin, 40), f"AI 羊毛日报 · {d.month}月{d.day}日", font=f_title, fill="#FFFFFF")
    dr.text((margin, 112), f"今天能领 {len(chosen)} 条｜{len(urgent)} 条两天内截止",
            font=f_sub, fill="#DCE8FB")
    dr.text((margin, 154), "逐条标剩余天数 · 截图转给朋友就能一起领", font=f_small, fill="#C9DCF7")
    chip = "每天 7:00 更新"
    cw = f_small.getlength(chip) + 28
    dr.rounded_rectangle([width - margin - cw, 40, width - margin, 40 + 44], 10, fill="#FFFFFF")
    dr.text((width - margin - cw + 14, 40 + 10), chip, font=f_small, fill=ACCENT)

    # ---- 2. 再绘制：坐标全部来自上面的排版结果
    y = HEAD_H + PAD_TOP
    for card in cards:
        i, c, h = card["i"], card["c"], card["h"]
        left = card["left"]
        tag = ("今天最后一天" if left is not None and left <= 0 else
               f"剩 {left} 天" if left is not None else "长期有效")
        tag_bg = WARN_SOFT if left is not None and left <= 2 else ACCENT_SOFT
        tag_fg = WARN if left is not None and left <= 2 else ACCENT
        dr.rounded_rectangle([margin - 16, y, width - margin + 16, y + h], 16, fill="#FFFFFF")
        cy = y + CARD_PAD
        dr.rounded_rectangle([margin + 6, cy + 2, margin + 6 + 56, cy + 2 + 46], 10, fill=ACCENT)
        dr.text((margin + 6 + 14, cy + 8), f"{i:02d}", font=f_item, fill="#FFFFFF")
        # 标题按可用宽度换行，最多两行，超出的部分不画（避免压到下面的正文）
        tw = f_small.getlength(tag) + 26
        dr.rounded_rectangle([width - margin - tw, cy + 6, width - margin, cy + 6 + 38], 8, fill=tag_bg)
        dr.text((width - margin - tw + 13, cy + 13), tag, font=f_small, fill=tag_fg)
        title_lines = wrap(c.get("标题", ""), f_item, inner - 56 - 28 - tw - 24)[:2]
        for k, ln in enumerate(title_lines):
            dr.text((margin + 6 + 70, cy - 2 + k * 42), ln, font=f_item, fill=INK)
        cy += TITLE_H + 14
        # 间距必须和算高时一致，否则卡片底部会空出一大块
        for ln in card["body"]:
            dr.text((margin + 10, cy), ln, font=f_body, fill=BODY)
            cy += BODY_LH
        for ln, first in card["steps"]:
            if first:
                dr.ellipse([margin + 18, cy + 12, margin + 26, cy + 20], fill=ACCENT)
            dr.text((margin + 38, cy), ln, font=f_body, fill=BODY)
            cy += STEP_LH
        for ln in card["note"]:
            dr.text((margin + 10, cy), ln, font=f_small, fill=MUTED)
            cy += LIMIT_LH
        y += h + GAP

    # 投票 / 打卡
    dr.rounded_rectangle([margin - 16, y, width - margin + 16, y + POLL_H], 16, fill=ACCENT_SOFT)
    cy = y + CARD_PAD
    dr.text((margin, cy), "投票 + 七日打卡 · 评论区见", font=f_h2, fill=INK)
    cy += TITLE_H + 16
    for o in poll_opts:
        dr.text((margin + 6, cy), o, font=f_body, fill=BODY)
        cy += 36
    for ln in topic_lines:
        dr.text((margin + 6, cy), ln, font=f_body, fill=WARN)
        cy += BODY_LH
    y += POLL_H + GAP

    dr.text((margin, y + 18), "点个「在看」+「赞」，转给一起薅羊毛的朋友", font=f_h2, fill=ACCENT)
    for k, ln in enumerate(wrap(f"核实截止 {d.isoformat()}｜福利按小时变动，以活动页实时展示为准",
                                f_small, inner)):
        dr.text((margin, y + 76 + k * 30), ln, font=f_small, fill=MUTED)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, quality=92)
    return {"ok": True, "path": str(out_path), "size": {"width": width, "height": height},
            "bytes": Path(out_path).stat().st_size}


def html_digest(html: str) -> str:
    text = re.sub(r"<[^>]+>", "", html)
    return hashlib.sha1(re.sub(r"\s+", "", text).encode("utf-8")).hexdigest()[:12]


def save_picks(state_dir: str | Path, d: date, chosen: list[dict[str, str]]) -> dict[str, Any]:
    """跨天去重记录：同一序号 3 天内不重复上版。"""
    p = Path(state_dir) / "picks.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    today_s = d.isoformat()
    data[today_s] = [(c.get("序号") or "") for c in chosen]
    # 只留最近 7 天
    keep = sorted(data)[-7:]
    data = {k: data[k] for k in keep}
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"path": str(p), "days": len(data)}


def used_recently(state_dir: str | Path, d: date, days: int = 2) -> dict[str, str]:
    p = Path(state_dir) / "picks.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for k, v in data.items():
        try:
            kd = date.fromisoformat(k)
        except ValueError:
            continue
        if 0 <= (d - kd).days <= days:
            for key in v:
                out[key] = k
    return out


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
