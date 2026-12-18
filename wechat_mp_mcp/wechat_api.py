"""微信公众平台 API 客户端。

覆盖发布链路所需的最小接口集合：access_token、素材上传、草稿箱、发布/群发、IP 白名单提示。
所有失败统一抛 WeChatAPIError，并带上微信原始 errcode / errmsg 与可执行处置建议。
"""

from __future__ import annotations

import json
import mimetypes
import time
import uuid
from pathlib import Path
from typing import Any

import requests

from .http_session import make_session

API_BASE = "https://api.weixin.qq.com"
UPLOAD_BASE = "https://api.weixin.qq.com/cgi-bin"

# access_token 提前 5 分钟过期，规避边界失败
TOKEN_SAFETY_WINDOW = 300

# 常见错误码 → (含义, 处置建议)
ERROR_HINTS: dict[int, tuple[str, str]] = {
    40001: ("AppSecret 错误或 access_token 无效", "核对 AppSecret；确认未在其他地方重置过密钥，必要时重新出票。"),
    40002: ("grant_type 不合法", "使用 client_credential。"),
    40013: ("AppID 不合法", "核对 AppID 是否为公众号（订阅号/服务号）AppID，不要用小程序或开放平台 AppID。"),
    40125: ("AppSecret 无效", "重置 AppSecret 后更新本地配置。"),
    40164: ("调用接口的 IP 不在白名单", "把报错中的 IP 加入 微信公众平台 → 设置与开发 → 基本配置 → IP 白名单。"),
    41001: ("缺少 access_token", "重新获取 access_token。"),
    42001: ("access_token 已过期", "刷新 access_token（客户端会自动重试一次）。"),
    45009: ("接口调用频率超限", "降低频率，等待配额恢复。"),
    45028: ("没有群发权限", "账号无 API 群发权限，只能创建草稿后到后台手动发布。"),
    45064: ("创建菜单/草稿时素材不存在", "确认 thumb_media_id 来自本账号永久素材库。"),
    45110: ("内容校验失败（疑似含敏感/违规词）", "删改正文后重试。"),
    48001: ("接口未授权（账号无此接口权限）", "订阅号通常无发布接口权限，改用草稿箱 + 人工群发。"),
    48021: ("自动保存的草稿不能预览/群发", "API 新建的草稿属于自动保存内容，需到后台打开并以小编身份手动保存后才可群发；这是平台限制，接口无法绕过。"),
    53404: ("账号已被限制", "登录后台查看违规/限制通知。"),
    53503: ("该公众号已开启仅自己可见/未认证", "完成微信认证后再试。"),
    89501: ("该账号为个人主体/未认证，无法使用发布接口", "改用草稿箱路径。"),
    40007: ("media_id 不合法", "重新上传素材获取新的 media_id。"),
    40009: ("图片大小超出限制", "封面图压缩到 2MB 以内（建议 900x500 JPEG）。"),
    40005: ("文件类型不合法", "封面用 image/jpeg 或 image/png。"),
    45003: ("标题超出长度限制", "标题压缩到 64 字以内。"),
    45004: ("摘要超出长度限制", "摘要压缩到 120 字以内。"),
    45002: ("内容超出长度限制", "正文压缩（公众号正文上限 2 万字符）。"),
}

IP_WHITELIST_CODES = {40164}


class WeChatAPIError(RuntimeError):
    def __init__(self, errcode: int, errmsg: str, *, endpoint: str = "", payload: Any = None):
        self.errcode = errcode
        self.errmsg = errmsg
        self.endpoint = endpoint
        self.payload = payload
        meaning, hint = ERROR_HINTS.get(errcode, ("未收录的错误码", "对照微信官方文档错误码排查。"))
        super().__init__(f"[{errcode}] {meaning} | 原文：{errmsg} | 建议：{hint}")

    @property
    def is_ip_whitelist(self) -> bool:
        return self.errcode in IP_WHITELIST_CODES

    def to_dict(self) -> dict[str, Any]:
        meaning, hint = ERROR_HINTS.get(self.errcode, ("未收录的错误码", "对照微信官方文档错误码排查。"))
        return {
            "ok": False,
            "errcode": self.errcode,
            "errmsg": self.errmsg,
            "meaning": meaning,
            "hint": hint,
            "endpoint": self.endpoint,
            "need_ip_whitelist": self.is_ip_whitelist,
        }


def _extract_ip(errmsg: str) -> str | None:
    """从 'invalid ip 1.2.3.4 ipv6 ::ffff:1.2.3.4, not in whitelist' 中抽取 IPv4。"""
    import re

    m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", errmsg or "")
    return m.group(1) if m else None


class WeChatClient:
    def __init__(self, app_id: str, app_secret: str, *, cache_dir: Path | None = None, timeout: int = 20):
        self.app_id = app_id
        self.app_secret = app_secret
        self.timeout = timeout
        self.cache_dir = Path(cache_dir) if cache_dir else Path.home() / ".wechat-mp"
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        # 用 urllib3 后端替代 requests.Session：Py3.14 + urllib3 2.5 下 requests
        # 访问 api.weixin.qq.com 会 TLS 握手 EOF，urllib3 池直连正常，见 http_session 模块注释。
        self.session = make_session()

    # ---------------- access_token ----------------
    def _cache_path(self) -> Path:
        return self.cache_dir / "token_cache.json"

    def _load_cached_token(self) -> str | None:
        path = self._cache_path()
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if data.get("app_id") != self.app_id:
            return None  # 换了公众号，旧 token 不可用
        token = data.get("access_token")
        expire_at = float(data.get("expires_at", 0))
        if token and expire_at - TOKEN_SAFETY_WINDOW > time.time():
            self._token_expires_at = expire_at
            return token
        return None

    def _save_cached_token(self, token: str, expires_in: int) -> None:
        path = self._cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "app_id": self.app_id,
                        "access_token": token,
                        "expires_at": time.time() + expires_in,
                        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass  # 缓存写不进去只影响性能，不阻断

    def get_access_token(self, force_refresh: bool = False) -> str:
        if not force_refresh:
            if self._token and self._token_expires_at - TOKEN_SAFETY_WINDOW > time.time():
                return self._token
            cached = self._load_cached_token()
            if cached:
                self._token = cached
                return cached

        url = f"{API_BASE}/cgi-bin/token"
        params = {"grant_type": "client_credential", "appid": self.app_id, "secret": self.app_secret}
        data = None
        for attempt in range(3):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                data = _json_or_raise(resp, "cgi-bin/token")
                break
            except Exception:
                # 网络抖动（SSLEOF/连接重置）不能直接判死：当日流水线会整篇建稿失败。
                # 自增 IP 白名单流控（40164）不受影响——那是正常 HTTP 响应，走下面的错误分支。
                if attempt >= 2:
                    raise
                time.sleep(2 * (attempt + 1))
        if "access_token" not in data:
            raise WeChatAPIError(int(data.get("errcode", -1)), str(data.get("errmsg", "")), endpoint="cgi-bin/token")

        token = data["access_token"]
        expires_in = int(data.get("expires_in", 7200))
        self._token = token
        self._token_expires_at = time.time() + expires_in
        self._save_cached_token(token, expires_in)
        return token

    def _call(self, method: str, endpoint: str, *, params: dict | None = None, json_body: dict | None = None,
              files: dict | None = None, data: dict | None = None, retry_on_token: bool = True) -> dict:
        """统一调用入口：自动带 token，token 失效自动刷新重试一次。"""
        url = f"{API_BASE}/{endpoint.lstrip('/')}"
        token = self.get_access_token()
        query = {"access_token": token}
        if params:
            query.update(params)

        kwargs: dict[str, Any] = {"params": query, "timeout": self.timeout}
        if json_body is not None:
            # ensure_ascii=False + utf-8 字节，避免中文标题被转义后长度异常
            kwargs["data"] = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            kwargs["headers"] = {"Content-Type": "application/json; charset=utf-8"}
        if files is not None:
            kwargs["files"] = files
        if data is not None:
            kwargs["data"] = data

        resp = self.session.request(method, url, **kwargs)
        payload = _json_or_raise(resp, endpoint)

        errcode = int(payload.get("errcode", 0) or 0)
        # 42001 过期 / 40001 被其他程序刷新失效：都强制重取一次
        if errcode in (42001, 40001) and retry_on_token:
            self.get_access_token(force_refresh=True)
            return self._call(method, endpoint, params=params, json_body=json_body, files=files,
                              data=data, retry_on_token=False)
        if errcode != 0:
            raise WeChatAPIError(errcode, str(payload.get("errmsg", "")), endpoint=endpoint, payload=payload)
        return payload

    # ---------------- 素材 ----------------
    def upload_image(self, path: str | Path, *, permanent: bool = True) -> dict[str, Any]:
        """上传图片素材。永久素材返回 media_id + url；临时素材返回 media_id。"""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"图片不存在：{p}")
        size_mb = p.stat().st_size / 1024 / 1024
        if size_mb > 10:
            raise ValueError(f"图片 {size_mb:.1f}MB 超过公众号素材上限（10MB）")

        mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
        endpoint = "cgi-bin/material/add_material" if permanent else "cgi-bin/media/upload"
        params = {"type": "image"} if permanent else {"type": "image"}
        # 必须传 bytes 而不是文件对象：文件对象在 urllib3 里走 chunked 传输（无
        # Content-Length），api.weixin.qq.com 对 chunked 上传直接回 412 或断连
        # （表现为 SSLEOFError）。读成 bytes 后带 Content-Length，实测稳定通过。
        payload_bytes = p.read_bytes()
        files = {"media": (p.name, payload_bytes, mime)}
        payload = self._call("POST", endpoint, params=params, files=files)

        result = {"ok": True, "media_id": payload.get("media_id"), "type": "permanent" if permanent else "temporary"}
        if permanent:
            result["url"] = payload.get("url", "")
        else:
            result["url"] = payload.get("url", "")
        return result

    def upload_thumb(self, path: str | Path) -> dict[str, Any]:
        """封面缩略图：永久图片素材，返回 thumb_media_id。"""
        res = self.upload_image(path, permanent=True)
        res["thumb_media_id"] = res["media_id"]
        return res

    # ---------------- 草稿箱 ----------------
    def add_draft(self, articles: list[dict[str, Any]]) -> dict[str, Any]:
        if not articles:
            raise ValueError("articles 不能为空")
        for a in articles:
            if not a.get("thumb_media_id"):
                raise ValueError("每篇文章都需要 thumb_media_id（先调用 upload_thumb 上传封面）")
        payload = self._call("POST", "cgi-bin/draft/add", json_body={"articles": articles})
        return {"ok": True, "media_id": payload.get("media_id")}

    def list_drafts(self, offset: int = 0, count: int = 20, no_content: int = 1) -> dict[str, Any]:
        payload = self._call(
            "POST", "cgi-bin/draft/batchget",
            json_body={"offset": offset, "count": min(count, 20), "no_content": no_content},
        )
        items = []
        for it in payload.get("item", []):
            news = (it.get("content", {}) or {}).get("news_item", [{}])[0]
            items.append(
                {
                    "media_id": it.get("media_id"),
                    "title": news.get("title"),
                    "digest": news.get("digest"),
                    "update_time": it.get("update_time"),
                    "url": news.get("url"),
                }
            )
        return {"ok": True, "total": payload.get("total_count", len(items)), "items": items}

    def get_draft(self, media_id: str) -> dict[str, Any]:
        payload = self._call("POST", "cgi-bin/draft/get", json_body={"media_id": media_id})
        news = payload.get("news_item", [])
        return {"ok": True, "media_id": media_id, "count": len(news), "articles": news}

    def delete_draft(self, media_id: str) -> dict[str, Any]:
        self._call("POST", "cgi-bin/draft/delete", json_body={"media_id": media_id})
        return {"ok": True, "media_id": media_id, "deleted": True}

    # ---------------- 发布 ----------------
    def publish(self, media_id: str) -> dict[str, Any]:
        """草稿发布（不占用群发次数，但需要账号具备发布接口权限）。"""
        payload = self._call("POST", "cgi-bin/freepublish/submit", json_body={"media_id": media_id})
        return {"ok": True, "publish_id": payload.get("publish_id"), "media_id": media_id, "mode": "freepublish"}

    def publish_status(self, publish_id: str) -> dict[str, Any]:
        payload = self._call("POST", "cgi-bin/freepublish/get", json_body={"publish_id": publish_id})
        return {
            "ok": True,
            "publish_id": publish_id,
            "status": payload.get("publish_status"),
            "article_id": payload.get("article_id"),
            "detail": payload.get("fail_idx", []),
        }

    def mass_send(self, media_id: str, *, to_all: bool = True, tag_id: int | None = None,
                  clientmsgid: str | None = None) -> dict[str, Any]:
        """群发图文（mass/sendall）：直接推送给全部粉丝或指定标签。

        - 占用群发次数（个人未认证订阅号每天 1 次，认证订阅号每天 1 次，认证服务号每月 4 次）
        - 需要已认证账号；未认证会返回 48001/45028
        - clientmsgid 用于防重（同一 id 24h 内只成功一次）
        """
        body: dict[str, Any] = {"is_to_all": to_all}
        if tag_id is not None:
            body["tag_id"] = tag_id
            body["is_to_all"] = False
        payload: dict[str, Any] = {
            "filter": body,
            "mpnews": {"media_id": media_id},
            "msgtype": "mpnews",
            "send_ignore_reprint": 1,
        }
        if clientmsgid:
            payload["clientmsgid"] = clientmsgid
        res = self._call("POST", "cgi-bin/message/mass/sendall", json_body=payload)
        return {
            "ok": True,
            "msg_id": res.get("msg_id"),
            "msg_data_id": res.get("msg_data_id"),
            "mode": "mass_sendall",
            "target": "all" if to_all else f"tag:{tag_id}",
            "note": "已提交群发，可用 mp_mass_status 查询送达结果（群发后有几分钟延迟）。",
        }

    def mass_preview(self, media_id: str, openid: str) -> dict[str, Any]:
        """群发预览：只发给指定 openid，不占群发次数，用于上线前自检。"""
        payload = self._call(
            "POST", "cgi-bin/message/mass/preview",
            json_body={"mpnews": {"media_id": media_id}, "msgtype": "mpnews", "touser": openid},
        )
        return {"ok": True, "mode": "mass_preview", "touser": openid, "msg_id": payload.get("msg_id"),
                "note": "预览已发送，不消耗群发次数。"}

    def mass_status(self, msg_id: str) -> dict[str, Any]:
        """查询群发送达状态：0 成功 / 1 发送中 / 2 失败。"""
        payload = self._call("POST", "cgi-bin/message/mass/get", json_body={"msg_id": msg_id})
        status_map = {0: "send_success", 1: "sending", 2: "send_fail"}
        code = payload.get("msg_status")
        return {
            "ok": True,
            "msg_id": msg_id,
            "status": status_map.get(code, code),
            "msg_status_code": code,
            "sent_count": payload.get("sent_count"),
            "error_count": payload.get("error_count"),
            "total_count": payload.get("total_count"),
            "article_url": payload.get("msg_data", {}).get("article_url") if isinstance(payload.get("msg_data"), dict) else None,
        }

    def mass_delete(self, msg_id: str) -> dict[str, Any]:
        """删除已群发内容（仅限已发出、未超时）。"""
        self._call("POST", "cgi-bin/message/mass/delete", json_body={"msg_id": msg_id})
        return {"ok": True, "msg_id": msg_id, "deleted": True}

    def account_info(self) -> dict[str, Any]:
        """账号主体信息，用于判断能否群发。"""
        payload = self._call("POST", "cgi-bin/account/getaccountbasicinfo", json_body={})
        verify = payload.get("wx_verify_info") or {}
        return {
            "ok": True,
            "account_type": payload.get("account_type"),
            "account_type_name": {0: "订阅号", 1: "订阅号", 2: "服务号"}.get(payload.get("account_type"), "未知"),
            "principal_type": payload.get("principal_type"),
            "principal_name": payload.get("principal_name"),
            "nickname": payload.get("nickname"),
            "verified": bool(verify.get("qualification_verify") or verify.get("naming_verify")),
            "qualification_verify": verify.get("qualification_verify"),
            "realname_status": payload.get("realname_status"),
        }

    # ---------------- 权限 / 诊断 ----------------
    # 这些错误码代表「没有权限」，其余错误码说明接口本身可达
    NO_PERMISSION_CODES = {48001, 45028, 89501, 53404}

    def probe_capabilities(self, *, with_account: bool = True) -> dict[str, Any]:
        """只读探测：草稿箱、发布接口(freepublish)、群发接口(mass) 可用性 + 账号主体。

        判定口径：用非法 media_id 打过去，
          - 返回 48001/45028/89501/53404 → 无权限
          - 返回 40007/40008 等参数类错误 → 有权限（接口可达）
        探针不会真的发送任何内容。
        """
        caps: dict[str, Any] = {}
        try:
            self.list_drafts(count=1)
            caps["draft"] = {"available": True, "note": "可写入/读取草稿箱"}
        except WeChatAPIError as exc:
            caps["draft"] = {"available": False, "errcode": exc.errcode,
                             "meaning": ERROR_HINTS.get(exc.errcode, ("", ""))[0]}

        probes = (
            ("freepublish", "cgi-bin/freepublish/submit", {"media_id": "__probe__"},
             "发布接口（不占群发次数，仅限平台开放权限的账号）"),
            ("mass", "cgi-bin/message/mass/sendall",
             {"filter": {"is_to_all": True}, "mpnews": {"media_id": "__probe__"}, "msgtype": "mpnews"},
             "群发接口（占用群发次数，需已认证账号）"),
            ("mass_preview", "cgi-bin/message/mass/preview",
             {"mpnews": {"media_id": "__probe__"}, "msgtype": "mpnews", "touser": "o_probe"},
             "群发预览（不占次数，用于自检）"),
        )
        for name, endpoint, body, desc in probes:
            try:
                self._call("POST", endpoint, json_body=body)
                caps[name] = {"available": True, "desc": desc, "note": "探针未报错（少见）"}
            except WeChatAPIError as exc:
                if exc.errcode in self.NO_PERMISSION_CODES:
                    caps[name] = {"available": False, "errcode": exc.errcode, "desc": desc,
                                  "meaning": ERROR_HINTS.get(exc.errcode, ("", ""))[0]}
                else:
                    caps[name] = {"available": True, "desc": desc, "errcode": exc.errcode,
                                  "note": f"接口可达（探针返回 {exc.errcode}，属参数类错误）"}

        if with_account:
            try:
                caps["account"] = self.account_info()
            except WeChatAPIError as exc:
                caps["account"] = {"ok": False, "errcode": exc.errcode, "detail": exc.errmsg}

        # 结论：如何实现「直接发布」
        can_mass = caps.get("mass", {}).get("available")
        can_free = caps.get("freepublish", {}).get("available")
        verified = (caps.get("account") or {}).get("verified")
        if can_free:
            caps["direct_publish_via"] = "freepublish（推荐：不占群发次数）"
        elif can_mass:
            caps["direct_publish_via"] = "mass（群发，占群发次数）" if verified else \
                "mass（群发，占群发次数；注意：账号未认证，实际发送可能被拒）"
        else:
            caps["direct_publish_via"] = ""
        caps["can_direct_publish"] = bool(can_free or can_mass)
        return caps


def _json_or_raise(resp: requests.Response, endpoint: str) -> dict:
    if resp.status_code >= 500:
        raise WeChatAPIError(-resp.status_code, f"微信服务端 {resp.status_code}", endpoint=endpoint)
    try:
        return resp.json()
    except ValueError as exc:
        snippet = (resp.text or "")[:200].replace("\n", " ")
        raise WeChatAPIError(-1, f"响应非 JSON（HTTP {resp.status_code}）：{snippet}", endpoint=endpoint) from exc


def diagnose_error(exc: WeChatAPIError) -> dict[str, Any]:
    info = exc.to_dict()
    if exc.is_ip_whitelist:
        ip = _extract_ip(exc.errmsg)
        info["current_ip"] = ip
        info["next_step"] = (
            f"登录微信公众平台 → 设置与开发 → 基本配置 → IP 白名单，添加 {ip or '<报错中的 IP>'}，"
            "保存后重试 mp_health。"
        )
    return info
