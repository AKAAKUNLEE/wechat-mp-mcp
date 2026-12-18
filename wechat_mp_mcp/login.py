"""登录向导：你只负责扫码，其余自动。

实测要点（2026-12 公众平台）：
  - 登录态由 cookie 中 slave_sid / data_ticket 判定，持久化在 ~/.wechat-mp/.pw-profile，一次登录可复用
  - 登录后 URL 带 token：/cgi-bin/home?t=home/index&token=<数字>；所有后台页都必须带它
  - 开发接口管理：/advanced/advanced?action=dev&t=advanced/dev&token=<token>
      · 开发者ID(AppID)：明文 wx[0-9a-f]{16}
      · 开发者密码(AppSecret)：默认只显示「重置」，重置是三步向导（身份确认→密码验证→查看开发者密码），
        必须人工扫码；页面里那 30+ 个 32 位串绝大多数是 wiki 链接哈希，**不能盲抓**
      · IP白名单：「查看」→ 弹层「修改」→ textarea.frm_textarea（回车分隔）→「确认修改」，
        保存后约 30 秒服务端生效
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from .config import Config

PROFILE_DIR = Path.home() / ".wechat-mp" / ".pw-profile"
LOGIN_URL = "https://mp.weixin.qq.com/"
APPID_RE = re.compile(r"wx[0-9a-f]{16}")
TOKEN_RE = re.compile(r"[?&]token=(\d+)")
# 只认「查看开发者密码」步骤之后出现的、且不像 wiki 链接的一部分的 32 位串
SECRET_RE = re.compile(r"(?<![0-9a-f/])[0-9a-f]{32}(?![0-9a-f])")


def _log(msg: str) -> None:
    print(msg, flush=True)


def _launch(p, headless: bool = False):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = {
        "user_data_dir": str(PROFILE_DIR),
        "headless": headless,
        "viewport": {"width": 1440, "height": 900},
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    for channel in ("msedge", "chrome"):
        try:
            return p.chromium.launch_persistent_context(channel=channel, **args)
        except Exception:
            continue
    raise RuntimeError("未找到可用的 Edge/Chrome，请安装其一后重试。")


def is_logged_in(ctx) -> bool:
    names = {c.get("name") for c in ctx.cookies()}
    return "slave_sid" in names and "data_ticket" in names


def wait_login(ctx, timeout: int = 300) -> bool:
    if is_logged_in(ctx):
        _log("复用已保存的登录态。")
        return True
    _log("请用「公众号管理员」微信扫码登录（最多等 5 分钟）…")
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if is_logged_in(ctx):
                _log("登录成功。")
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def token_from(page) -> str:
    for _ in range(15):
        m = TOKEN_RE.search(page.url)
        if m:
            return m.group(1)
        try:
            for c in page.context.pages:
                m = TOKEN_RE.search(c.url)
                if m:
                    return m.group(1)
        except Exception:
            pass
        page.wait_for_timeout(800)
    return ""


def dev_url(token: str) -> str:
    return f"https://mp.weixin.qq.com/advanced/advanced?action=dev&t=advanced/dev&token={token}&lang=zh_CN"


def _whitelist_ta(page):
    """IP 白名单 textarea（弹层内，多行，回车分隔）。"""
    ta = page.locator("textarea.frm_textarea")
    return ta.first if ta.count() else None


def open_whitelist_dialog(page) -> bool:
    try:
        row = page.locator("xpath=//*[contains(text(),'IP白名单')]/ancestor::*[1]")
        btn = row.first.get_by_text("查看", exact=True) if row.count() else page.get_by_text("查看", exact=True).first
        btn.click()
        page.wait_for_timeout(1200)
        return _whitelist_ta(page) is not None
    except Exception:
        return False


def add_whitelist_ip(page, ip: str) -> dict:
    res: dict = {"ok": False, "ip": ip}
    if not open_whitelist_dialog(page):
        res["error"] = "dialog_not_found"
        return res
    ta = _whitelist_ta(page)
    # 进入编辑态：弹层里按钮从「修改」变「确认修改」
    edit = page.locator("button.js_btn:has-text('修改')")
    if edit.count():
        try:
            edit.first.click()
            page.wait_for_timeout(900)
        except Exception:
            pass
    box = _whitelist_ta(page)
    value = box.input_value() or ""
    res["before"] = value
    if ip in value:
        res.update(ok=True, already=True)
        return res
    box.fill(f"{value}\n{ip}".strip() if value.strip() else ip)
    confirm = page.locator("button.js_btn:has-text('确认修改')")
    if confirm.count():
        try:
            confirm.first.click()
            page.wait_for_timeout(1800)
            res["confirmed"] = True
        except Exception as exc:
            res["confirm_error"] = str(exc)
    # 复核：关闭后重开，读服务端值
    try:
        page.locator("button.js_btn:has-text('关闭')").first.click()
        page.wait_for_timeout(800)
        if open_whitelist_dialog(page):
            res["after"] = (_whitelist_ta(page).input_value() or "").strip()
            res["ok"] = ip in res["after"].replace("\n", " ")
    except Exception:
        res["after"] = ""
    res.setdefault("note", "保存后需约 30 秒服务端生效，用 mp_health 验证")
    return res


def public_ip(timeout: int = 8) -> str:
    import requests

    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://ipinfo.io/ip"):
        try:
            ip = (requests.get(url, timeout=timeout).text or "").strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ip):
                return ip
        except Exception:
            continue
    return ""


def run(*, headless: bool = False, auto_whitelist: bool = True, skip_health: bool = False,
        timeout: int = 300) -> dict:
    """扫码 → 抓 AppID → 加白名单 → 存配置 → 验连通性。

    注意：不会自动重置 AppSecret（重置是三步向导，必须管理员扫码，
    且盲抓页面 32 位串会拿到 wiki 链接哈希，历史版本因此写入过无效密钥）。
    """
    out: dict = {"ok": False, "steps": []}
    my_ip = public_ip()
    if my_ip:
        out["public_ip"] = my_ip

    with sync_playwright() as p:
        ctx = _launch(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        if not headless:
            page.bring_to_front()
        if not wait_login(ctx, timeout):
            ctx.close()
            return {**out, "error": "login_timeout", "detail": f"{timeout} 秒内未检测到登录态。"}
        out["steps"].append("login")

        token = token_from(page)
        if not token:
            ctx.close()
            return {**out, "error": "no_token", "detail": "未能解析后台 token，页面结构可能变化。"}
        out["steps"].append("token")

        page.goto(dev_url(token), wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        m = APPID_RE.search(page.content())
        if not m:
            ctx.close()
            return {**out, "error": "no_app_id", "detail": "开发接口页未找到 AppID。"}
        out["app_id"] = m.group(0)
        out["steps"].append("app_id")

        if auto_whitelist and my_ip:
            out["whitelist"] = add_whitelist_ip(page, my_ip)
            if out["whitelist"].get("ok"):
                out["steps"].append("whitelist")

        try:
            name = page.locator(".weui-desktop-account__nickname").first.inner_text(timeout=1500).strip()
            if name:
                out["account_name"] = name
        except Exception:
            pass
        ctx.close()

    cfg = Config.load()
    cfg.app_id = out["app_id"]
    if out.get("account_name") and not cfg.author:
        cfg.author = out["account_name"]
    cfg.save()
    out["config_saved"] = True
    out["app_secret_set"] = bool(cfg.app_secret)

    if not skip_health:
        from . import service
        import time as _t

        _t.sleep(5)  # 白名单生效窗口
        out["health"] = service.health(probe=True)
        h = out["health"]
        if h.get("connected"):
            out["ok"] = True
            out["next_step"] = "凭证与连通性正常，可以直接发文。"
        elif h.get("need_ip_whitelist"):
            out["next_step"] = ("白名单刚保存，服务端约 30 秒生效：稍后执行 python -m wechat_mp_mcp health 复查。")
        elif h.get("errcode") == 40125:
            out["next_step"] = (
                "AppSecret 无效。请手动重置：开发接口管理 → 重置 → 确定重置 → 管理员扫码 → "
                "第 3 步「查看开发者密码」复制那串 32 位密钥，然后执行 "
                "python -m wechat_mp_mcp config --app-id <APPID> --app-secret <SECRET>"
            )
    return out


if __name__ == "__main__":
    print(json.dumps(run(headless="--headless" in __import__("sys").argv), ensure_ascii=False, indent=2))
