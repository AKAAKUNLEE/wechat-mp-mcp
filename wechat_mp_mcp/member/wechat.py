"""微信公众号服务器消息协议：签名校验、XML 解析、客服消息回复。

签名规则（官方）：
  signature = sha1(sort([token, timestamp, nonce]))
推送使用安全模式（AES）时另行解密；本模块默认明文模式，若开启安全模式请在
WECHAT_MP_ENCODING_AES_KEY 中配置密钥（仅解出明文，回复仍走客服消息接口）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import requests

CUSTOM_SEND_URL = "https://api.weixin.qq.com/cgi-bin/message/custom/send"
MAX_TEXT_BYTES = 600  # 客服消息 text.content 上限（字节），留余量给签名链接
MAX_MESSAGES_PER_REQUEST = 5


def check_signature(token: str, signature: str, timestamp: str, nonce: str) -> bool:
    raw = "".join(sorted([token or "", timestamp or "", nonce or ""]))
    expect = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return bool(signature) and hmac.compare_digest(expect, signature.lower())


@dataclass
class IncomingMessage:
    msg_type: str
    from_user: str
    to_user: str
    msg_id: str
    create_time: str
    content: str = ""
    event: str = ""
    event_key: str = ""
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def is_event(self) -> bool:
        return self.msg_type == "event"


def parse_message(xml_text: str) -> IncomingMessage:
    root = ET.fromstring(xml_text)
    data = {child.tag: (child.text or "") for child in root}
    return IncomingMessage(
        msg_type=data.get("MsgType", ""),
        from_user=data.get("FromUserName", ""),
        to_user=data.get("ToUserName", ""),
        msg_id=data.get("MsgId", ""),
        create_time=data.get("CreateTime", ""),
        content=data.get("Content", ""),
        event=data.get("Event", ""),
        event_key=data.get("EventKey", ""),
        raw=data,
    )


# ---------------- 安全模式解密（可选） ----------------


def decrypt_message(encrypted: str, aes_key: str, app_id: str = "") -> str:
    key = base64.b64decode(aes_key + "=")
    data = base64.b64decode(encrypted)
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:  # pragma: no cover - 依赖可选
        raise RuntimeError("安全模式需要安装 cryptography：pip install cryptography") from exc
    iv, payload = data[:16], data[16:]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(payload) + dec.finalize()
    pad = plain[-1]
    plain = plain[pad:]
    msg_len = struct.unpack("!I", plain[16:20])[0]
    msg = plain[20:20 + msg_len].decode("utf-8")
    tail = plain[20 + msg_len:].decode("utf-8", errors="ignore")
    if app_id and tail and tail != app_id:
        raise ValueError("AppID 校验失败，请确认 EncryptKey 与本公众号匹配")
    return msg


def unwrap_message(xml_text: str, aes_key: str, app_id: str = "") -> str:
    if "<Encrypt>" not in xml_text:
        return xml_text
    root = ET.fromstring(xml_text)
    enc = root.findtext("Encrypt") or ""
    return decrypt_message(enc, aes_key, app_id)


# ---------------- 回复发送 ----------------


def split_text(text: str, max_bytes: int = MAX_TEXT_BYTES) -> list[str]:
    """按行累积切分，保证每条不超过 max_bytes（单行超长时按字符硬切）。"""
    text = (text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    buf = ""

    def flush() -> None:
        nonlocal buf
        if buf.strip():
            chunks.append(buf.rstrip())
        buf = ""

    for line in text.split("\n"):
        candidate = line + "\n"
        if buf and _bytes(buf + candidate) > max_bytes:
            flush()
        if _bytes(candidate) > max_bytes:
            for ch in line:
                if buf and _bytes(buf + ch) > max_bytes:
                    flush()
                buf += ch
            buf += "\n"
            continue
        buf += candidate
    flush()
    return chunks


def _bytes(s: str) -> int:
    return len(s.encode("utf-8"))


class CustomMessageSender:
    """客服消息（48 小时内可主动回复，用户发消息后 5 秒内响应可触发一次）。"""

    def __init__(self, client: Any, *, session: requests.Session | None = None):
        self.client = client
        self.session = session or requests.Session()

    def send_text(self, openid: str, text: str) -> list[dict[str, Any]]:
        results = []
        for chunk in split_text(text)[:MAX_MESSAGES_PER_REQUEST]:
            results.append(self._send(openid, chunk))
        return results

    def _send(self, openid: str, content: str) -> dict[str, Any]:
        token = self.client.get_access_token()
        resp = self.session.post(
            CUSTOM_SEND_URL,
            params={"access_token": token},
            json={"touser": openid, "msgtype": "text", "text": {"content": content}},
            timeout=15,
        )
        try:
            data = resp.json()
        except ValueError:
            return {"ok": False, "errcode": -1, "error": f"HTTP {resp.status_code}"}
        if data.get("errcode", 0) == 0:
            return {"ok": True}
        if data.get("errcode") in (40001, 42001):
            # token 失效：强制刷新后重试一次
            self.client.get_access_token(force_refresh=True)
            resp = self.session.post(
                CUSTOM_SEND_URL,
                params={"access_token": self.client.get_access_token()},
                json={"touser": openid, "msgtype": "text", "text": {"content": content}},
                timeout=15,
            )
            data = resp.json()
        return {"ok": data.get("errcode", 0) == 0, "errcode": data.get("errcode"),
                "error": data.get("errmsg", "")}


def passive_text_reply(msg: IncomingMessage, content: str) -> str:
    """被动回复 XML（HTTP 直出，最快，但上限 5 秒）。"""
    return (
        f"<xml><ToUserName><![CDATA[{msg.from_user}]]></ToUserName>"
        f"<FromUserName><![CDATA[{msg.to_user}]]></FromUserName>"
        f"<CreateTime>{int(time.time())}</CreateTime><MsgType><![CDATA[text]]></MsgType>"
        f"<Content><![CDATA[{content}]]></Content></xml>"
    )


def inbound_ip_allowed(remote: str, allowed: tuple[str, ...]) -> bool:
    return not allowed or remote in allowed


def allowed_ips_from_env() -> tuple[str, ...]:
    raw = os.environ.get("WECHAT_MP_INBOUND_IPS", "")
    return tuple(x.strip() for x in raw.split(",") if x.strip())
