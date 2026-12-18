"""探测公众号后台草稿箱卡片 & 群发按钮的真实行为（只读，不提交）。

用法：
    python -m wechat_mp_mcp.probe_draft            # 有头，方便看
    python -m wechat_mp_mcp.probe_draft --headless # 无头

输出：JSON，包含每张卡片的标题 / 是否可群发 / 卡片内链接 href / 点击后跳到哪里。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from .login import LOGIN_URL, _launch, is_logged_in, token_from

SHOT_DIR = Path.home() / ".wechat-mp" / "shots"
DRAFT_URL = (
    "https://mp.weixin.qq.com/cgi-bin/appmsg?begin=0&count=10&type=77&action=list_card"
    "&token={token}&lang=zh_CN"
)


def _dump_cards(page) -> list:
    """遍历所有 .weui-desktop-card，抓卡片内可点击链接与群发按钮状态。"""
    cards = page.locator(".weui-desktop-card")
    out = []
    for i in range(cards.count()):
        card = cards.nth(i)
        info: dict = {"idx": i}
        try:
            info["title"] = (card.inner_text() or "").strip().split("\n")[0][:60]
        except Exception:
            info["title"] = ""
        links = []
        try:
            a_loc = card.locator("a")
            for j in range(min(a_loc.count(), 20)):
                a = a_loc.nth(j)
                links.append({
                    "text": ((a.inner_text() or "").strip().replace("\n", " "))[:30],
                    "href": a.get_attribute("href"),
                    "cls": (a.get_attribute("class") or "")[:60],
                })
        except Exception:
            pass
        info["links"] = links
        try:
            sm = card.locator(".weui-desktop-link_send-multi")
            if sm.count():
                info["send_multi"] = {
                    "count": sm.count(),
                    "disabled": sm.first.evaluate("el => !!el.closest('.publish_disable_button') || el.classList.contains('disabled')"),
                }
            else:
                info["send_multi"] = None
        except Exception as exc:
            info["send_multi"] = {"error": str(exc)[:80]}
        out.append(info)
    return out


def run(headless: bool = False) -> dict:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    log: list = []
    with sync_playwright() as p:
        ctx = _launch(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        if not headless:
            page.bring_to_front()
        if not is_logged_in(ctx):
            print("需要扫码（最多 5 分钟）…", flush=True)
            deadline = time.time() + 300
            while time.time() < deadline and not is_logged_in(ctx):
                time.sleep(2)
        page.wait_for_timeout(2500)
        token = token_from(page)
        if not token:
            ctx.close()
            return {"error": "login_required"}

        page.goto(DRAFT_URL.format(token=token), wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        cards = _dump_cards(page)
        log.append({"cards": cards})
        page.screenshot(path=str(SHOT_DIR / "cards_list.png"))

        # 悬停 0 号卡片看按钮浮层，再点标题，抓跳转 URL
        card = page.locator(".weui-desktop-card").first
        if card.count():
            card.hover()
            page.wait_for_timeout(800)
            page.screenshot(path=str(SHOT_DIR / "card_hover.png"))
            before = page.url
            try:
                # 标题链接通常是 a[href*="appmsg_edit"] 或 .js_mpappmsg_title
                title_link = card.locator("a[href*='appmsg']").first
                if not title_link.count():
                    title_link = card.locator("a").first
                href = title_link.get_attribute("href")
                log.append({"click_href": href, "before_url": before})
                title_link.click()
                page.wait_for_timeout(4000)
                log.append({
                    "after_url": page.url,
                    "new_pages": [pg.url for pg in ctx.pages],
                })
                page.screenshot(path=str(SHOT_DIR / "card_opened.png"))
            except Exception as exc:
                log.append({"click_error": str(exc)[:200]})

        if not headless:
            page.wait_for_timeout(1000)
        ctx.close()
    return {"log": log}


if __name__ == "__main__":
    res = run(headless="--headless" in sys.argv)
    sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False, indent=2).encode("utf-8"))
