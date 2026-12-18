"""探测群发按钮点击后的真实流程（不点最终确认）。

策略：
  1. 打开草稿箱列表
  2. 悬停目标卡片 → 点「群发」图标 (.weui-desktop-link_send-multi 或 .weui-desktop-link_send)
  3. 抓所有新开的 page / 弹层文字，截图
  4. 绝不点最终「群发」「确定」按钮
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
TARGET_TITLE = "发布链路测试"


def _snapshot(page, tag: str) -> dict:
    info = {"tag": tag, "url": page.url}
    try:
        info["body"] = page.inner_text("body")[:1000].replace("\n", " | ")
    except Exception:
        pass
    page.screenshot(path=str(SHOT_DIR / f"flow_{tag}.png"), full_page=False)
    return info


def run(headless: bool = False, target: str = TARGET_TITLE) -> dict:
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
        log.append(_snapshot(page, "01_list"))

        # 找目标卡片
        card = None
        cards = page.locator(".weui-desktop-card")
        for i in range(cards.count()):
            c = cards.nth(i)
            txt = c.inner_text() or ""
            if target in txt:
                card = c
                log.append({"matched_card": i, "text": txt[:60].replace("\n", " ")})
                break
        if card is None:
            ctx.close()
            return {"error": "card_not_found", "log": log}

        card.hover()
        page.wait_for_timeout(1200)
        log.append(_snapshot(page, "02_hover"))

        # 抓浮层里所有可见的可点击元素（图标按钮 → 标题）
        vis_btns = []
        all_a = card.locator("a")
        for j in range(all_a.count()):
            a = all_a.nth(j)
            try:
                if not a.is_visible():
                    continue
                bb = a.bounding_box() or {}
                title_attr = a.get_attribute("title")
                cls = a.get_attribute("class") or ""
                vis_btns.append({
                    "idx": j, "cls": cls, "title": title_attr,
                    "x": round(bb.get("x", 0)), "y": round(bb.get("y", 0)),
                })
            except Exception:
                pass
        log.append({"visible_links": vis_btns})

        # 点击群发图标（优先多篇群发，其次普通群发）
        send_icon = card.locator(".weui-desktop-link_send-multi")
        if not (send_icon.count() and not send_icon.first.evaluate(
                "el => !!el.closest('.publish_disable_button') || el.classList.contains('disabled')")):
            send_icon = card.locator(".weui-desktop-link_send")
        log.append({"send_icon_count": send_icon.count()})
        if send_icon.count():
            before_pages = len(ctx.pages)
            send_icon.first.click(force=True)
            page.wait_for_timeout(4000)
            log.append({"pages_after_click": [pg.url for pg in ctx.pages],
                        "new_page_count": len(ctx.pages) - before_pages})
            # 新 tab 若存在，切过去截屏
            if len(ctx.pages) > before_pages:
                newp = ctx.pages[-1]
                newp.wait_for_timeout(2500)
                log.append(_snapshot(newp, "03_newtab"))
                # 抓 tab 内的按钮
                btns = []
                for sel in ("button", "a.weui-desktop-btn", "[class*='btn']"):
                    loc = newp.locator(sel)
                    for k in range(min(loc.count(), 40)):
                        el = loc.nth(k)
                        try:
                            if el.is_visible():
                                t = (el.inner_text() or "").strip().replace("\n", " ")
                                if t:
                                    btns.append({"text": t[:16], "cls": (el.get_attribute("class") or "")[:50]})
                        except Exception:
                            continue
                log.append({"newtab_buttons": btns})
            else:
                # 弹层在当前 tab
                log.append(_snapshot(page, "03_dialog"))
                dlg = page.locator(".weui-desktop-dialog, .weui-desktop__dialog")
                if dlg.count():
                    log.append({"dialog_text": (dlg.first.inner_text() or "")[:800]})

        if not headless:
            page.wait_for_timeout(1500)
        ctx.close()
    return {"log": log}


if __name__ == "__main__":
    res = run(headless="--headless" in sys.argv)
    sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False, indent=2).encode("utf-8"))
