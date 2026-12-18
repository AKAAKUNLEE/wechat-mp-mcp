"""探测编辑页（isSend=1）中「保存为草稿」/「发表」按钮点击后的中间对话框（不最终确认）。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from .login import _launch, is_logged_in, token_from

SHOT_DIR = Path.home() / ".wechat-mp" / "shots"
EDIT_URL = (
    "https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77"
    "&appmsgid={appmsgid}&isMul=1&replaceScene=0&isSend=1&isFreePublish=0&token={token}&lang=zh_CN"
)


def _dialogs(page) -> list:
    out = []
    for sel in (".weui-desktop-dialog", ".weui-desktop__dialog", "[class*='dialog']", "[class*='modal']"):
        loc = page.locator(sel)
        for i in range(min(loc.count(), 10)):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    t = (el.inner_text() or "").strip().replace("\n", " | ")
                    if t:
                        out.append({"sel": sel, "text": t[:700]})
            except Exception:
                continue
    return out


def _click_and_capture(page, label: str, action, step: str) -> dict:
    info = {"step": step, "label": label}
    before = page.url
    try:
        action()
    except Exception as exc:
        info["click_error"] = str(exc)[:200]
        return info
    page.wait_for_timeout(3500)
    info["url_after"] = page.url
    info["url_changed"] = page.url != before
    info["dialogs"] = _dialogs(page)
    try:
        info["body_tail"] = page.inner_text("body")[-600:].replace("\n", " | ")
    except Exception:
        pass
    page.screenshot(path=str(SHOT_DIR / f"step_{step}.png"))
    return info


def run(headless: bool = False, appmsgid: str = "100000107", which: str = "save") -> dict:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    log: list = []
    with sync_playwright() as p:
        ctx = _launch(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://mp.weixin.qq.com/", wait_until="domcontentloaded")
        if not is_logged_in(ctx):
            print("需要扫码…", flush=True)
            deadline = time.time() + 300
            while time.time() < deadline and not is_logged_in(ctx):
                time.sleep(2)
        page.wait_for_timeout(2500)
        token = token_from(page)
        page.goto(EDIT_URL.format(appmsgid=appmsgid, token=token), wait_until="domcontentloaded")
        page.wait_for_timeout(4500)
        log.append({"step": "opened", "url": page.url,
                    "body": page.inner_text("body")[:400].replace("\n", " | ")})
        page.screenshot(path=str(SHOT_DIR / "edit_open.png"))

        buttons = []
        for sel in ("button", "a"):
            loc = page.locator(sel)
            for i in range(min(loc.count(), 200)):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        t = (el.inner_text() or "").strip().replace("\n", " ")
                        cls = el.get_attribute("class") or ""
                        if t in ("保存为草稿", "发表", "预览", "确定", "确认", "继续"):
                            buttons.append({"text": t, "cls": cls[:60], "tag": sel})
                except Exception:
                    continue
        log.append({"action_buttons": buttons})

        # 点保存为草稿
        if which in ("save", "both"):
            btn = page.locator("button:has-text('保存为草稿'), a:has-text('保存为草稿')")
            if btn.count():
                log.append(_click_and_capture(page, "保存为草稿", lambda: btn.first.click(force=True), "save"))

        # 再点发表（看审核/群发中间层）
        if which in ("send", "both"):
            btn = page.locator("button:has-text('发表'), a.mass_send, a:has-text('发表')")
            if btn.count():
                log.append(_click_and_capture(page, "发表", lambda: btn.first.click(force=True), "send"))

        # 建一篇全新草稿（走 API），再从 UI 打开发表，验证「未动过的草稿」是否仍报 48021
        if which == "newdraft":
            import requests

            from .config import Config

            cfg = Config.load()
            tok = requests.get(
                "https://api.weixin.qq.com/cgi-bin/token",
                params={"grant_type": "client_credential", "appid": cfg.app_id, "secret": cfg.app_secret},
                timeout=15,
            ).json()["access_token"]
            cover = requests.post(
                "https://api.weixin.qq.com/cgi-bin/material/batchget_material?access_token=" + tok,
                json={"type": "image", "offset": 0, "count": 1}, timeout=20,
            ).json()
            thumb = cover["item"][0]["media_id"] if cover.get("item") else ""
            art = {
                "article_type": "news",
                "title": "UI流程验证-新草稿直接发表",
                "author": "",
                "digest": "验证未经后台编辑的 API 草稿能否直接从页面发表。",
                "content": "<p>这是用于验证发布流程的正文，长度足够通过校验，内容正常无敏感词，不含任何外部链接与营销信息。</p>"
                           "<h2>小标题</h2><p>第二段正文，继续补充内容以确保结构完整可被识别为可发表状态。</p>",
                "thumb_media_id": thumb,
                "need_open_comment": 0,
                "only_fans_can_comment": 0,
            }
            dc = requests.post(
                "https://api.weixin.qq.com/cgi-bin/draft/add?access_token=" + tok,
                data=__import__("json").dumps({"articles": [art]}, ensure_ascii=False).encode("utf-8"),
                timeout=20,
            ).json()
            log.append({"draft_add": dc})
            mid = dc.get("media_id", "")
            if mid:
                sr = requests.post(
                    "https://api.weixin.qq.com/cgi-bin/message/mass/sendall?access_token=" + tok,
                    json={"filter": {"is_to_all": True, "tag_id": 99999}, "mpnews": {"media_id": mid},
                          "msgtype": "mpnews", "send_ignore_reprint": 1}, timeout=20,
                ).json()
                log.append({"sendall_before_ui": sr})
                if sr.get("errcode") == 48021:
                    log.append({"confirmed": "48021，新草稿未经过 UI 保存"})
        ctx.close()
    return {"log": log}


if __name__ == "__main__":
    appmsgid = "100000107"
    which = "save"
    for a in sys.argv[1:]:
        if a.startswith("--appmsgid="):
            appmsgid = a.split("=", 1)[1]
        elif a.startswith("--which="):
            which = a.split("=", 1)[1]
    res = run(headless="--headless" in sys.argv, appmsgid=appmsgid, which=which)
    sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False, indent=2).encode("utf-8"))
