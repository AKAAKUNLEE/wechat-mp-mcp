"""会员服务 HTTP 入口（标准库 ThreadingHTTPServer，零额外依赖）。

  GET  /health                     存活探针
  GET  /wechat                    微信服务器配置 URL 校验（签名比对，原样回 echostr）
  POST /wechat                    接收消息/事件：注册会员 → 路由 → 回复
  GET  /oauth?<path>              网页授权入口（snsapi_userinfo）
  GET  /oauth/callback            授权回调 → 会员中心
  GET  /member/<openid>           会员中心落地页
  GET  /f/<token>                 直链下载（校验签名 + 会员 + 当日额度）

环境变量：
  WECHAT_MP_TOKEN                 服务器配置 Token（必填）
  WECHAT_MP_APP_ID / APP_SECRET   公众号凭证（网页授权、客服消息）
  WECHAT_MP_MEMBER_BASE_URL       对外访问地址，如 https://api.example.com
  WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT  每日直链上限（默认 5）
  WECHAT_MP_MEMBER_ADMIN_OPENIDS  管理员 openid（逗号分隔，不计次）
  WECHAT_MP_MEMBER_REPLY_MODE     custom（默认，客服消息）/ passive（被动回复 XML）
  WECHAT_MP_INBOUND_IPS           仅接受这些来源 IP（逗号分隔，微信推荐设置）
  WECHAT_MP_ENCODING_AES_KEY      安全模式密钥（可选）
  WECHAT_MP_DIR                   数据目录（默认 ~/.wechat-mp）
"""

from __future__ import annotations

import json
import mimetypes
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from ..config import Config
from . import app as member_app
from . import links, members, oauth, quota
from .router import Reply
from .wechat import (
    CustomMessageSender,
    allowed_ips_from_env,
    check_signature,
    inbound_ip_allowed,
    parse_message,
    passive_text_reply,
    unwrap_message,
)


class MemberServer:
    def __init__(self, *, data_dir: Path | None = None, public_base_url: str | None = None, host: str = "0.0.0.0",
                 port: int = 8890, reply_mode: str | None = None, sender: Any = None, client: Any = None):
        self.cfg = member_app.MemberConfig.load(data_dir)
        base = (public_base_url or os.environ.get("WECHAT_MP_MEMBER_BASE_URL") or f"http://127.0.0.1:{port}").rstrip("/")
        self.public_base_url = base
        self.service = member_app.build(config=self.cfg, public_base_url=base)
        self.reply_mode = (reply_mode or os.environ.get("WECHAT_MP_MEMBER_REPLY_MODE") or "custom").lower()
        self.allowed_ips = allowed_ips_from_env()
        self.aes_key = os.environ.get("WECHAT_MP_ENCODING_AES_KEY", "")
        self.host = host
        self.port = port
        self.oauth = None
        self.sender = sender
        self.client = client
        self._httpd: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()

    # ---------- 依赖懒加载 ----------

    def _wechat_client(self) -> Any:
        if self.client is None:
            from ..wechat_api import WeChatClient

            app_id, secret = Config.load(self.cfg.data_dir).require_credentials()
            self.client = WeChatClient(app_id, secret, cache_dir=self.cfg.data_dir)
        return self.client

    def _sender(self) -> Any:
        if self.sender is None:
            self.sender = CustomMessageSender(self._wechat_client())
        return self.sender

    def _oauth(self) -> Any:
        if self.oauth is None:
            cfg = Config.load(self.cfg.data_dir)
            app_id, secret = cfg.require_credentials()
            self.oauth = oauth.OAuthClient(app_id, secret, self.public_base_url)
        return self.oauth

    # ---------- 核心处理（可单测） ----------

    def handle_wechat_message(self, xml_text: str) -> Reply | None:
        if self.aes_key and "<Encrypt>" in xml_text:
            cfg = Config.load(self.cfg.data_dir)
            xml_text = unwrap_message(xml_text, self.aes_key, cfg.app_id)
        msg = parse_message(xml_text)
        if msg.is_event:
            return self.service.handle_event(msg.from_user, msg.event, msg_id=msg.msg_id or msg.create_time,
                                             raw=msg.event_key)
        if msg.msg_type != "text":
            return self.service.handle_text(msg.from_user, "帮助", msg_id=msg.msg_id)
        return self.service.handle_text(msg.from_user, msg.content, msg_id=msg.msg_id)

    def reply(self, openid: str, reply: Reply | None) -> None:
        if reply is None or not reply.text:
            return
        self._sender().send_text(openid, reply.text)

    def download(self, signed: str, openid: str) -> tuple[int, dict[str, str], bytes | Path]:
        """直链访问：校验签名 → 会员 → 当日额度 → 输出文件。"""
        info = links.verify(self.cfg.links_file, signed)
        if info is None:
            return 410, {"Content-Type": "text/plain; charset=utf-8"}, "链接已失效，请重新在公众号发送「下载 资源名」".encode()
        if not openid:
            return 401, {"Content-Type": "text/plain; charset=utf-8",
                         "X-Auth-Url": links.auth_url(self.public_base_url, signed)}, "需要登录".encode()
        if openid != info["openid"]:
            return 403, {"Content-Type": "text/plain; charset=utf-8"}, "该链接仅限本人使用，请在公众号内重新获取".encode()
        q = quota.status(self.cfg.db_file, openid, self.cfg.daily_direct_limit)
        # 下载本身不再扣次（发放时已扣 1 次），这里只拦「当日额度已用完」后继续用旧链接的情况
        if q.remaining <= 0 and openid not in self.cfg.admin_openids:
            text = f"今日直链次数已用完（{q.used}/{q.limit}），请使用非直链方式获取。"
            return 429, {"Content-Type": "text/plain; charset=utf-8"}, text.encode()
        path = Path(info["path"])
        if not path.is_file():
            return 404, {"Content-Type": "text/plain; charset=utf-8"}, "文件不存在".encode()
        name = info.get("file_name") or path.name
        headers = {
            "Content-Type": mimetypes.guess_type(name)[0] or "application/octet-stream",
            "Content-Disposition": f"attachment; filename*=UTF-8''{_quote(name)}",
            "Cache-Control": "private, no-store",
        }
        return 200, headers, path


def _quote(name: str) -> str:
    from urllib.parse import quote

    return quote(name)


class _Handler(BaseHTTPRequestHandler):
    server_version = "MemberService/1.0"
    app: MemberServer  # 由 make_server 注入

    def log_message(self, fmt: str, *args: Any) -> None:  # 精简日志
        sys.stderr.write("[member] %s - %s\n" % (self.address_string(), fmt % args))

    # ---------------- GET ----------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        path = unquote(parsed.path)
        app = self.app

        if path == "/health":
            return self._send(200, {"Content-Type": "application/json; charset=utf-8"},
                              json.dumps({"ok": True, "base_url": app.public_base_url,
                                          "daily_direct_limit": app.cfg.daily_direct_limit}).encode())
        if path == "/wechat":
            ok = check_signature(app.cfg.require_token(), _one(qs, "signature"), _one(qs, "timestamp"),
                                 _one(qs, "nonce"))
            if not ok:
                return self._send(403, {}, b"signature mismatch")
            return self._send(200, {"Content-Type": "text/plain"}, _one(qs, "echostr").encode())

        if path == "/oauth":
            target = unquote(parsed.query) if "?" in parsed.query else "/member"
            openid = _one(qs, "openid") or ""
            if openid:
                return self._redirect(app._oauth().authorize_url(openid, target))
            if not app.public_base_url.startswith("https://"):
                return self._html(400, oauth.error_page("需要 HTTPS", "网页授权仅支持 https 回调地址，请配置 WECHAT_MP_MEMBER_BASE_URL。"))
            return self._html(200, oauth.error_page(
                "请在公众号内打开", "会员中心需要微信授权。请关注公众号后发送「我的」获取入口，或在菜单中点击「会员中心」。"))
        if path == "/oauth/callback":
            return self._oauth_callback(qs)

        if path.startswith("/member/"):
            openid = path[len("/member/"):]
            return self._member_center(openid)

        if path.startswith("/f/"):
            signed = path[len("/f/"):]
            cookie = _cookie(self.headers.get("Cookie", ""))
            openid = cookie.get("m_openid", "")
            status, headers, body = app.download(signed, openid)
            if status == 401:
                if cookie.get("m_openid"):
                    # 已登录但非本人：直接拒绝，避免循环授权
                    return self._send(403, {"Content-Type": "text/plain; charset=utf-8"},
                                      "该链接仅限本人使用".encode())
                return self._redirect(headers["X-Auth-Url"])
            if isinstance(body, Path):
                return self._file(status, headers, body)
            return self._send(status, headers, body)

        return self._send(404, {"Content-Type": "text/plain; charset=utf-8"}, b"not found")

    # ---------------- POST ----------------
    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/wechat":
            return self._send(404, {}, b"not found")
        app = self.app
        qs = parse_qs(parsed.query)
        if not check_signature(app.cfg.require_token(), _one(qs, "signature"), _one(qs, "timestamp"), _one(qs, "nonce")):
            return self._send(403, {}, b"signature mismatch")
        if not inbound_ip_allowed(self.client_address[0], app.allowed_ips):
            return self._send(403, {}, b"ip not allowed")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return self._send(400, {}, b"bad body")
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            msg = parse_message(body) if "<Encrypt>" not in body else None
            reply = app.handle_wechat_message(body)
        except Exception as exc:  # 微信要求 5 秒内回 "success"，异常也要回 200 避免重推风暴
            sys.stderr.write(f"[member] handle error: {exc}\n")
            return self._send(200, {"Content-Type": "text/plain"}, b"success")
        if app.reply_mode == "passive":
            if reply is None or not reply.text or msg is None:
                return self._send(200, {"Content-Type": "text/plain"}, b"success")
            xml = passive_text_reply(msg, reply.text)
            return self._send(200, {"Content-Type": "application/xml; charset=utf-8"}, xml.encode())
        # 默认：立刻回 success，客服消息在后台发送，避免超过 5 秒被微信判超时
        self._send(200, {"Content-Type": "text/plain"}, b"success")
        if reply is not None and reply.text and msg is not None:
            threading.Thread(target=self._safe_send, args=(msg.from_user, reply), daemon=True).start()

    def _safe_send(self, openid: str, reply: Reply) -> None:
        try:
            self.app.reply(openid, reply)
        except Exception as exc:
            sys.stderr.write(f"[member] send error to {openid[:6]}***: {exc}\n")

    # ---------------- 页面 ----------------
    def _oauth_callback(self, qs: dict[str, list[str]]) -> None:
        app = self.app
        try:
            openid, return_to = app._oauth().parse_state(_one(qs, "state"))
            info = app._oauth().fetch_userinfo(_one(qs, "code"))
        except Exception as exc:
            return self._html(400, oauth.error_page("授权失败", str(exc)))
        real_openid = info.get("openid") or ""
        if openid and real_openid and openid != real_openid:
            return self._html(403, oauth.error_page("授权异常", "授权账号与入口不一致，请从公众号重新进入。"))
        openid = real_openid or openid
        members.update_profile(app.cfg.db_file, openid, nickname=info.get("nickname") or None,
                               avatar=info.get("avatar") or None, unionid=info.get("unionid") or None)
        target = return_to if return_to.startswith("/") and not return_to.startswith("//") else f"/member/{openid}"
        cookie = f"m_openid={openid}; Path=/; Max-Age=2592000; SameSite=Lax"
        self._redirect(target, extra_headers={"Set-Cookie": cookie})

    def _member_center(self, openid: str) -> None:
        app = self.app
        if not openid or not openid.replace("-", "").replace("_", "").isalnum():
            return self._html(400, oauth.error_page("参数错误", "会员入口无效，请在公众号内发送「我的」重新进入。"))
        cookie = _cookie(self.headers.get("Cookie", ""))
        if cookie.get("m_openid") != openid:
            return self._redirect(app._oauth().authorize_url(openid, f"/member/{openid}"))
        member = members.get_member(app.cfg.db_file, openid)
        q = quota.status(app.cfg.db_file, openid, app.cfg.daily_direct_limit)
        lib = app.service.store.resolve("")
        items = [i.to_public() for i in lib.enabled_items()] if lib else []
        html_text = oauth.member_center_html(
            openid=openid, member=member, quota_view=q.to_dict(), libraries=items,
            limit=app.cfg.daily_direct_limit, next_reset=quota.next_reset_at(),
        )
        self._html(200, html_text)

    # ---------------- 输出 ----------------
    def _send(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, status: int, text: str) -> None:
        self._send(status, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"},
                   text.encode("utf-8"))

    def _redirect(self, location: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _file(self, status: int, headers: dict[str, str], path: Path) -> None:
        size = path.stat().st_size
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with path.open("rb") as fh:
            while chunk := fh.read(256 * 1024):
                self.wfile.write(chunk)


def _one(qs: dict[str, list[str]], key: str) -> str:
    vals = qs.get(key) or [""]
    return vals[0]


def _cookie(raw: str) -> dict[str, str]:
    out = {}
    for part in (raw or "").split(";"):
        if "=" in part:
            k, _, v = part.partition("=")
            out[k.strip()] = v.strip()
    return out


def make_server(app: MemberServer) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (_Handler,), {"app": app})
    httpd = ThreadingHTTPServer((app.host, app.port), handler)
    app._httpd = httpd
    return httpd


def serve(*, host: str = "0.0.0.0", port: int = 8890, data_dir: Path | None = None,
          public_base_url: str | None = None, reply_mode: str | None = None) -> None:
    app = MemberServer(data_dir=data_dir, public_base_url=public_base_url, host=host, port=port,
                       reply_mode=reply_mode)
    httpd = make_server(app)
    print(f"[member] listening on http://{host}:{port}  base={app.public_base_url}  "
          f"limit={app.cfg.daily_direct_limit}/day  reply={app.reply_mode}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    serve(port=int(os.environ.get("PORT", "8890")))
