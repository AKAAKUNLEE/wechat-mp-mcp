"""网页授权 + 会员中心落地页（标准库 html，不引入模板引擎）。

路由：
  /oauth?<state>           发起授权（state 中带 openid，返回时比对）
  /oauth/callback?code&state  换 openid → 写会员资料 → 跳转会员中心
  /member/<openid>         会员中心：今日额度 + 资源列表 + 操作说明
"""

from __future__ import annotations

import base64
import html
import json
import secrets
import time
from typing import Any
from urllib.parse import quote, urlencode

import requests

AUTHORIZE_URL = "https://open.weixin.qq.com/connect/oauth2/authorize"
TOKEN_URL = "https://api.weixin.qq.com/sns/oauth2/access_token"
USERINFO_URL = "https://api.weixin.qq.com/sns/userinfo"

STATE_TTL = 600


class OAuthError(RuntimeError):
    pass


class OAuthClient:
    def __init__(self, app_id: str, app_secret: str, public_base_url: str, *, session: requests.Session | None = None):
        self.app_id = app_id
        self.app_secret = app_secret
        self.base = public_base_url.rstrip("/")
        self.session = session or requests.Session()
        self._states: dict[str, float] = {}

    def authorize_url(self, openid: str, return_to: str = "") -> str:
        state = self._issue_state(openid, return_to)
        params = {
            "appid": self.app_id,
            "redirect_uri": f"{self.base}/oauth/callback",
            "response_type": "code",
            "scope": "snsapi_userinfo",
            "state": state,
        }
        return f"{AUTHORIZE_URL}?{urlencode(params)}#wechat_redirect"

    def _issue_state(self, openid: str, return_to: str) -> str:
        nonce = secrets.token_urlsafe(16)
        self._states[nonce] = time.time()
        self._gc()
        return base64url(json.dumps({"n": nonce, "o": openid, "r": return_to}))

    def parse_state(self, state: str) -> tuple[str, str]:
        try:
            data = json.loads(base64url_decode(state))
        except Exception as exc:
            raise OAuthError("授权状态无效，请重新进入") from exc
        nonce = data.get("n", "")
        if nonce not in self._states:
            raise OAuthError("授权已过期，请重新进入会员中心")
        if time.time() - self._states[nonce] > STATE_TTL:
            self._states.pop(nonce, None)
            raise OAuthError("授权已过期，请重新进入会员中心")
        self._states.pop(nonce, None)
        return data.get("o", ""), data.get("r", "")

    def fetch_userinfo(self, code: str) -> dict[str, Any]:
        resp = self.session.get(TOKEN_URL, params={
            "appid": self.app_id, "secret": self.app_secret, "code": code, "grant_type": "authorization_code",
        }, timeout=15)
        data = resp.json()
        if "openid" not in data:
            raise OAuthError(f"换取 openid 失败：{data.get('errcode')} {data.get('errmsg', '')}")
        info = {
            "openid": data["openid"],
            "unionid": data.get("unionid", ""),
            "nickname": "",
            "avatar": "",
        }
        if "snsapi_userinfo" in (data.get("scope") or ""):
            u = self.session.get(USERINFO_URL, params={
                "access_token": data.get("access_token", ""), "openid": data["openid"], "lang": "zh_CN",
            }, timeout=15).json()
            info["nickname"] = u.get("nickname", "")
            info["avatar"] = u.get("headimgurl", "")
            info["unionid"] = u.get("unionid", "") or info["unionid"]
        return info

    def _gc(self) -> None:
        now = time.time()
        for k, ts in list(self._states.items()):
            if now - ts > STATE_TTL:
                self._states.pop(k, None)


def base64url(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def base64url_decode(value: str) -> str:
    pad = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + pad).decode("utf-8")


# ---------------- 页面 ----------------


def member_center_html(*, openid: str, member: dict[str, Any] | None, quota_view: dict[str, Any],
                       libraries: list[dict[str, Any]], limit: int, next_reset: str) -> str:
    e = html.escape
    name = (member or {}).get("nickname") or "会员"
    used = quota_view.get("used", 0)
    remaining = quota_view.get("remaining", limit)
    pct = 0 if limit <= 0 else min(100, int(used / limit * 100))
    items_html = "".join(
        f'<div class="card"><div class="t">{e(it["title"])}</div>'
        f'<div class="d">{e(it.get("intro") or "发送「下载 " + it["title"] + "」获取")}</div></div>'
        for it in libraries
    ) or '<div class="card"><div class="d">暂无可下载资源</div></div>'
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>会员中心</title><style>
*{{box-sizing:border-box;margin:0;padding:0}}body{{font:15px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f5f6f8;color:#1f2329;padding:16px;max-width:520px;margin:0 auto}}
.hd{{background:linear-gradient(135deg,#2f6bff,#5b8cff);color:#fff;border-radius:16px;padding:20px}}
.hd h1{{font-size:20px;font-weight:600}}.hd p{{opacity:.9;font-size:13px;margin-top:4px}}
.bar{{height:8px;background:rgba(255,255,255,.3);border-radius:4px;margin:14px 0 8px;overflow:hidden}}
.bar i{{display:block;height:100%;background:#fff;width:{pct}%;border-radius:4px}}
.st{{display:flex;justify-content:space-between;font-size:13px}}
.sec{{margin-top:18px}}.sec h2{{font-size:14px;color:#646a73;margin-bottom:8px;font-weight:500}}
.card{{background:#fff;border-radius:12px;padding:14px;margin-bottom:10px}}
.t{{font-weight:600}}.d{{color:#646a73;font-size:13px;margin-top:2px}}
.kv{{display:flex;justify-content:space-between;font-size:13px;color:#646a73;margin-top:6px}}
.note{{font-size:12px;color:#8f959e;margin-top:16px;text-align:center}}
</style></head><body>
<div class="hd"><h1>👤 {e(name)}，你好</h1><p>会员权益已生效 · 关注即注册</p>
<div class="bar"><i></i></div><div class="st"><span>今日直链已用 {used}/{limit}</span><span>剩余 {remaining} 次</span></div></div>
<div class="kv"><span>额度重置时间</span><span>{e(next_reset)}</span></div>
<div class="kv"><span>会员等级</span><span>{e((member or {}).get('level') or 'free')}</span></div>
<div class="sec"><h2>可下载资源</h2>{items_html}</div>
<div class="sec"><h2>如何使用</h2><div class="card"><div class="d">在公众号里发送「下载 资源名」获取直链；超过 {limit} 次后仍可通过网盘、回复关键词等方式获取。</div></div></div>
<div class="note">额度每天 0 点（北京时间）自动重置</div>
</body></html>"""


def error_page(title: str, message: str) -> str:
    e = html.escape
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>
<style>body{{font:15px/1.7 -apple-system,"PingFang SC",sans-serif;background:#f5f6f8;padding:48px 20px;max-width:520px;margin:0 auto;color:#1f2329}}
h1{{font-size:18px;margin-bottom:8px}}p{{color:#646a73}}</style></head><body><h1>{e(title)}</h1><p>{e(message)}</p></body></html>"""
