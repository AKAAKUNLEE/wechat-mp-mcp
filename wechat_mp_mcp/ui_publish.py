"""浏览器兜底发布：个人未认证订阅号（无 freepublish 权限、API 群发报 48021）的发表路径。

背景（2026-12 实测）：
  - API 建的草稿在后台属于「自动保存」状态，直接 mass/sendall 会被拦：
      48021 auto-save draft can not preview/send, please save manually
  - freepublish/submit 对该账号返回 48001，无可绕过的接口权限
  - 后台编辑页（?t=media/appmsg_edit&action=edit&appmsgid=...&isSend=1）里点「发表」会弹出
      「群发通知 / 分组通知 / 定时发表」面板，再点面板内的「发表」即完成推送
  - 这条链路由平台前端完成「保存 + 群发」，因此不受 48021 限制

实现要点：
  - 复用持久化登录态 ~/.wechat-mp/.pw-profile（与 login.py 共用，扫码一次可长期复用）
  - appmsgid 用 draft/batchget 的 update_time 对齐草稿箱卡片顺序取得（卡片按更新时间倒序）
  - confirm=False 只走到弹层为止并截图，绝不点最终按钮
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .config import Config
from .login import LOGIN_URL, _launch, is_logged_in, token_from

PROFILE_DIR = Path.home() / ".wechat-mp" / ".pw-profile"
SHOT_DIR = Path.home() / ".wechat-mp" / "shots"
LIST_URL = (
    "https://mp.weixin.qq.com/cgi-bin/appmsg?begin=0&count=10&type=77&action=list_card"
    "&token={token}&lang=zh_CN"
)
EDIT_URL = (
    "https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77"
    "&appmsgid={appmsgid}&isMul=1&replaceScene=0&isSend=1&isFreePublish=0&token={token}&lang=zh_CN"
)


def resolve_appmsgid(media_id: str) -> dict[str, Any]:
    """用「草稿箱卡片顺序（按更新时间倒序）」对齐 batchget 结果，求出卡片的 appmsgid。

    返回 {"ok": True, "appmsgid": "...", "order": 0, "title": "..."}
    这样做的原因：draft/get 不返回 appmsgid，只有列表卡片 URL 里才有。
    """
    from .service import _client, list_drafts

    cfg = Config.load()
    drafts = list_drafts(count=20)
    if not drafts.get("ok"):
        return {"ok": False, "error": "draft_list_failed", "detail": drafts}
    order = next((i for i, d in enumerate(drafts["items"]) if d["media_id"] == media_id), None)
    if order is None:
        return {"ok": False, "error": "draft_not_found",
                "detail": "草稿箱前 20 篇里没有该 media_id，可能刚发布（已移出草稿箱）或已被删除。"}
    info = _client(cfg).get_draft(media_id)
    title = ""
    try:
        title = info["articles"][0]["title"]
    except Exception:
        pass
    return {"ok": True, "order": order, "title": title}


def _open_edit_page(ctx, media_id: str, *, need_title: str = "") -> tuple[Any, dict]:
    """打开目标草稿的编辑页；返回 (page, meta)。"""
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    page.bring_to_front()
    if not is_logged_in(ctx):
        deadline = time.time() + 300
        while time.time() < deadline and not is_logged_in(ctx):
            time.sleep(2)
        if not is_logged_in(ctx):
            return page, {"ok": False, "error": "login_required",
                          "next_step": "执行 python -m wechat_mp_mcp login 扫码一次即可长期复用登录态。"}
    page.wait_for_timeout(2500)
    token = token_from(page)
    if not token:
        return page, {"ok": False, "error": "no_token"}

    resolved = resolve_appmsgid(media_id)
    if not resolved.get("ok"):
        return page, resolved
    order = resolved["order"]

    page.goto(LIST_URL.format(token=token), wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    cards = page.locator(".weui-desktop-card")
    if order >= cards.count():
        return page, {"ok": False, "error": "card_index_mismatch",
                      "detail": f"列表只有 {cards.count()} 张卡片，需找的是第 {order + 1} 张"}
    card = cards.nth(order)
    if need_title:
        txt = card.inner_text() or ""
        if need_title[:8] not in txt:
            return page, {"ok": False, "error": "title_mismatch",
                          "detail": f"卡片标题对不上：期望包含 {need_title[:8]!r}，实际 {txt[:40]!r}"}

    card.hover()
    page.wait_for_timeout(1000)
    icon = card.locator(".weui-desktop-link_send-multi")
    if not icon.count():
        icon = card.locator(".weui-desktop-link_send")
    if not icon.count():
        return page, {"ok": False, "error": "no_send_entry",
                      "detail": "卡片上找不到「发表/群发」入口，页面结构可能已变化。"}
    disabled = icon.first.evaluate(
        "el => !!el.closest('.publish_disable_button') || el.classList.contains('disabled')")
    if disabled:
        return page, {"ok": False, "error": "publish_disabled",
                      "detail": "该草稿的发表入口是灰的（后台判定内容不完整），需先补齐标题/正文/封面。"}

    with ctx.expect_page(timeout=20000) as new_page_info:
        icon.first.click(force=True)
    edit = new_page_info.value
    edit.wait_for_load_state("domcontentloaded")
    edit.wait_for_timeout(4000)
    return edit, {"ok": True, "url": edit.url, "order": order, "title": resolved.get("title", "")}


def publish_via_ui(media_id: str, *, confirm: bool = False, notify: bool = True,
                   headless: bool = False, scan_wait: int = 0) -> dict[str, Any]:
    """在后台点「发表」推送草稿。

    confirm=False：只打开编辑页并点出「群发通知」面板，截图后关闭，用来确认按钮链路；
    confirm=True ：真正点面板里的「发表」，消息会推送给粉丝（占用当天群发次数）。

    scan_wait>0：点发表后若出现「微信验证」扫码弹层，保持浏览器不关，
    轮询等待这么多秒直到你扫码完成（弹层自动消失），再继续走「继续发表 → 完成」。
    """
    from playwright.sync_api import sync_playwright

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = _launch(p, headless=headless)
        try:
            edit, meta = _open_edit_page(ctx, media_id)
            if not meta.get("ok"):
                return meta
            out: dict[str, Any] = {"ok": False, "stage": "edit_opened", "url": edit.url,
                                   "draft_title": meta.get("title"), "media_id": media_id}
            edit.screenshot(path=str(SHOT_DIR / "publish_edit.png"))

            issue = edit.locator("button.mass_send, button:has-text('发表')").first
            if not issue.count():
                out.update(error="no_publish_button", detail="编辑页找不到「发表」按钮。")
                return out
            issue.click(force=True)
            edit.wait_for_timeout(3500)
            edit.screenshot(path=str(SHOT_DIR / "publish_dialog.png"))

            # 「无需声明并发表」这类原创拦截弹层只认按钮文案，不能用页面文字判断（正文里也有“原创”）
            blockers = edit.locator("button:has-text('无需声明并发表')")
            if blockers.count() and blockers.first.is_visible():
                out.update(error="original_declare", detail="需要先处理原创声明弹层。")
                return out

            dialog = edit.locator(".weui-desktop-dialog").filter(has_text="定时发表")
            if not dialog.count():
                dialog = edit.locator(".weui-desktop-dialog").filter(has_text="群发通知")
            if not dialog.count():
                out.update(error="no_publish_dialog",
                           detail="点「发表」后没有出现群发面板，可能被内容校验拦截。")
                return out
            flag = dialog.first.inner_text().replace("\n", " / ")
            out["dialog"] = flag[:300]
            out["quota_hint"] = "no_quota_today" if "没有通知次数" in flag else "has_quota"
            # 「不群发」的完整条件：额度存在 + 开关处于关 + 露出「继续发表」确认层。
            # 额度耗尽时开关是 disabled，无法证明「是主动关的」，只能算半静默。
            out["silent_ready"] = bool(out.get("has_quota") and out.get("notify") is False)
            if out["quota_hint"] == "no_quota_today" and notify is False:
                out["silent_caveat"] = ("今天已无群发通知次数，开关为 disabled，无法确认「主动关闭」；"
                                        "此时的发表本身就是不推送的，但不要对外表述成「选择了不群发」")

            # 「群发通知」开关：开着才会给粉丝推通知；关掉则是仅发布（进主页，不打扰粉丝）
            # 注意：今天没有通知次数时该开关是 disabled，不能点（点了会一直等）
            try:
                # 面板刚弹出时 DOM 未就绪就点开关会报 "Element is not visible"；
                # 先等面板可见再操作（等价于 filter(has_text="定时发表") 的就绪条件）
                dialog.first.wait_for(state="visible", timeout=10000)
                edit.wait_for_timeout(800)
                notify_sw = dialog.first.locator(".mass_send__notify .weui-desktop-switch").first
                if notify_sw.count():
                    switch_input = notify_sw.locator("input[type='checkbox']").first
                    disabled = switch_input.is_disabled()
                    out["notify_switch_disabled"] = disabled
                    if disabled:
                        out["notify"] = False
                    else:
                        on = switch_input.is_checked()
                        if bool(on) != bool(notify):
                            notify_sw.click(force=True)
                            edit.wait_for_timeout(900)
                        out["notify"] = bool(notify)
                else:
                    out["notify"] = None
            except Exception as exc:
                out["notify_switch_error"] = str(exc)[:120]

            if not confirm:
                out.update(stage="dry_run", need_confirm=True,
                           next_step=("今天已无群发通知次数，面板显示「没有通知次数」："
                                      "此时点发表只做内容发表，不会给粉丝推送通知。"
                                      if "没有通知次数" in flag else
                                      "链路已打通（群发面板已弹出）。确认要推给粉丝后，用 confirm=True 重新调用。"))
                return out

            final = dialog.first.locator("button").filter(has_text="发表")
            if not final.count():
                out.update(error="no_confirm_button")
                return out
            # 教学浮层（education-dialog 等）会拦截点击：点“我知道了”或直接移除遮罩
            try:
                edu = edit.locator(".education-dialog")
                for i in range(edu.count()):
                    el = edu.nth(i)
                    if el.is_visible():
                        btn = el.locator("button").filter(has_text="我知道了")
                        if btn.count():
                            btn.first.click(force=True)
                        edit.wait_for_timeout(700)
                if edit.locator(".education-dialog").count():
                    edit.evaluate(
                        "() => document.querySelectorAll('.education-dialog').forEach(e => e.remove())")
                edit.wait_for_timeout(600)
                out["education_cleared"] = True
            except Exception as exc:
                out["education_clear_error"] = str(exc)[:120]

            try:
                final.last.click(timeout=10000)
            except Exception:
                # 兜底：直接在页面里触发按钮点击，绕过浮层拦截
                final.last.evaluate("el => el.click()")
            edit.wait_for_timeout(3000)

            # 未开启群发通知时会再弹一层确认：「继续发表 / 取消」
            cont = edit.locator("button").filter(has_text="继续发表")
            clicked = False
            for i in range(cont.count() - 1, -1, -1):
                btn = cont.nth(i)
                if btn.is_visible():
                    out["notify_confirm"] = "未开启群发通知"
                    if not confirm:
                        out.update(stage="dry_run", need_confirm=True,
                                   next_step="已到「未开启群发通知 → 继续发表」确认层；confirm=True 才会真正发表。")
                        return out
                    btn.click(force=True)
                    clicked = True
                    break
            if clicked:
                edit.wait_for_timeout(7000)
            else:
                edit.wait_for_timeout(4000)

            # 平台风控：扫码验证（当天通知次数已用完仍要发表时触发），只能人工扫码
            verify_sel = ".weui-desktop-dialog, [class*='dialog']"
            verify = edit.locator(verify_sel).filter(has_text="扫码后，请联系管理员进行验证")
            if verify.count() and scan_wait <= 0:
                edit.screenshot(path=str(SHOT_DIR / "publish_verify.png"))
                return {**out, "ok": False, "stage": "need_scan_verify",
                        "error": "scan_verify_required",
                        "detail": "平台要求管理员/运营者微信扫码验证（今天通知次数为 0 时发表会触发）。",
                        "next_step": "用管理员微信扫码完成验证后重试；或明天有通知次数时再发表（通常不再触发）。",
                        "screenshot": str(SHOT_DIR / "publish_verify.png")}

            if verify.count():
                # 等扫码：弹层关闭 = 验证通过（页面也可能直接跳走）
                edit.screenshot(path=str(SHOT_DIR / "publish_verify.png"))
                out["stage"] = "waiting_scan"
                out["scan_wait_s"] = scan_wait
                deadline = time.time() + scan_wait
                scanned = False
                while time.time() < deadline:
                    time.sleep(2)
                    try:
                        if "appmsg_edit" not in edit.url:
                            scanned = True
                            break
                        vis = edit.locator(verify_sel).filter(
                            has_text="扫码后，请联系管理员进行验证")
                        if not vis.count() or not vis.first.is_visible():
                            scanned = True
                            break
                    except Exception:
                        scanned = True
                        break
                if not scanned:
                    return {**out, "ok": False, "stage": "scan_timeout",
                            "error": "scan_verify_timeout",
                            "detail": f"已等待 {scan_wait} 秒仍未完成扫码验证，浏览器已关闭，草稿仍保留。",
                            "screenshot": str(SHOT_DIR / "publish_verify.png")}
                out["scan_ok"] = True
                edit.wait_for_timeout(2500)
                edit.screenshot(path=str(SHOT_DIR / "publish_after_scan.png"))

                # 扫码后平台会自己继续走「发表」，页面显示「正在发表...」；
                # 这里要等它出结果（跳走 = 成功），期间不要点按钮打扰它。
                settle_deadline = time.time() + 150
                while time.time() < settle_deadline:
                    if "appmsg_edit" not in edit.url:
                        break
                    try:
                        busy = edit.get_by_text("正在发表").count() and \
                            edit.get_by_text("正在发表").first.is_visible()
                    except Exception:
                        busy = False
                    if not busy:
                        break
                    time.sleep(2)
                edit.screenshot(path=str(SHOT_DIR / "publish_after_scan.png"))
                out["scan_settle_s"] = int(150 - max(0, settle_deadline - time.time()))

                # 若仍在编辑页，才尝试补点「继续发表 / 发表」
                if "appmsg_edit" in edit.url and not out.get("scan_settle_done"):
                    again = edit.locator("button").filter(has_text="继续发表")
                    if again.count():
                        for i in range(again.count() - 1, -1, -1):
                            if again.nth(i).is_visible():
                                again.nth(i).click(force=True)
                                out["scan_continue"] = True
                                edit.wait_for_timeout(8000)
                                break
                    else:
                        republish = edit.locator(".weui-desktop-dialog").filter(has_text="群发通知")
                        if republish.count():
                            btn = republish.first.locator("button").filter(has_text="发表")
                            if btn.count():
                                try:
                                    btn.last.click(timeout=8000)
                                except Exception:
                                    btn.last.evaluate("el => el.click()")
                                out["scan_republish"] = True
                                edit.wait_for_timeout(8000)

            edit.screenshot(path=str(SHOT_DIR / "publish_result.png"))
            # 换页/刷新即视为已提交；仍在编辑页且面板还在则失败
            left_editor = "appmsg_edit" not in edit.url
            still_open = (not left_editor) and (
                edit.locator(".weui-desktop-dialog").filter(has_text="定时发表").count() > 0
                or edit.locator(".weui-desktop-dialog").filter(has_text="群发通知").count() > 0)
            ok = left_editor or not still_open
            out.update(
                ok=ok,
                stage="submitted" if ok else "confirm_failed",
                panel_still_open=still_open,
                landed_url=edit.url,
                result_hint="已提交发表" if ok else "面板仍在，发表未提交",
                next_step=("到「发表记录」核对；也可用 mp_mass_status 查询状态。"
                           if ok else "检查是否有原创声明/引导层拦截。"),
            )
            return out
        finally:
            try:
                ctx.close()
            except Exception:
                pass
