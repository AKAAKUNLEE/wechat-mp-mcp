"""urllib3 后端的极简 HTTP 会话。

为什么存在：Python 3.14 + urllib3 2.5 环境下，`requests` 的适配器路径在
api.weixin.qq.com 上会抛 SSLEOFError(Unexpected EOF)，而同样参数的
urllib3.PoolManager 直连正常。两者证书验证结果一致，问题在 requests 的
SSLContext 组装方式，不在网络。

本模块只实现发布链路用到的子集：get / request / 响应 .status_code /
.json() / .text，足以替换 requests.Session 而不改调用方代码。
"""

from __future__ import annotations

import json as _json
import uuid
from typing import Any
from urllib.parse import urlencode

import urllib3


class _Response:
    """requests.Response 的最小替身。"""

    def __init__(self, status: int, body: bytes):
        self.status_code = status
        self.content = body

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        # 与 requests 行为一致：非 JSON 抛 ValueError，由调用方转成业务错误
        return _json.loads(self.text)


class Urllib3Session:
    def __init__(self) -> None:
        # 注意：不要显式传 ca_certs=certifi.where()。实测该参数会让
        # api.weixin.qq.com 的握手被重置（SSLEOFError），而走 OpenSSL 默认
        # CA 存储（cert_reqs="CERT_REQUIRED" 不指定 cafile）握手正常。
        self._pm = urllib3.PoolManager(
            cert_reqs="CERT_REQUIRED",
            num_pools=8,
            retries=urllib3.Retry(total=2, backoff_factor=0.4, status_forcelist=(500, 502, 503, 504),
                                  raise_on_status=False),
            timeout=urllib3.Timeout(connect=20, read=60),
        )

    # ---- 公共入口 ----
    def get(self, url: str, **kw: Any) -> _Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> _Response:
        return self.request("POST", url, **kw)

    def request(self, method: str, url: str, *, params: dict | None = None,
                data: Any = None, headers: dict | None = None,
                files: dict | None = None, timeout: Any = None) -> _Response:
        if params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urlencode(params, doseq=True)}"

        hdrs = {k: v for k, v in (headers or {}).items()}
        body: Any = None

        if files:
            body, ctype = _encode_multipart(data, files)
            hdrs["Content-Type"] = ctype
        elif data is not None:
            body = data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")

        # timeout 可为 (connect, read) 元组或数字
        if isinstance(timeout, (tuple, list)) and len(timeout) == 2:
            to = urllib3.Timeout(connect=float(timeout[0]), read=float(timeout[1]))
        elif timeout is not None:
            to = urllib3.Timeout(connect=float(timeout), read=float(timeout))
        else:
            to = None

        resp = self._pm.request(method.upper(), url, body=body, headers=hdrs or None, timeout=to,
                                preload_content=True)
        return _Response(resp.status, resp.data)


def _encode_multipart(fields: dict | None, files: dict) -> tuple[bytes, str]:
    boundary = f"----WeChatMCP{uuid.uuid4().hex}"
    out: list[bytes] = []
    for k, v in (fields or {}).items():
        out.append(f"--{boundary}".encode())
        out.append(f'Content-Disposition: form-data; name="{k}"'.encode())
        out.append(b"")
        out.append(str(v).encode("utf-8"))
    for k, v in files.items():
        filename, payload, ctype = (v + (None,))[:3] if len(v) == 2 else v
        out.append(f"--{boundary}".encode())
        out.append(
            f'Content-Disposition: form-data; name="{k}"; filename="{filename}"'.encode("utf-8")
        )
        out.append(f"Content-Type: {ctype or 'application/octet-stream'}".encode())
        out.append(b"")
        out.append(payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode())
    out.append(f"--{boundary}--".encode())
    out.append(b"")
    return b"\r\n".join(out), f"multipart/form-data; boundary={boundary}"


def make_session() -> Urllib3Session:
    return Urllib3Session()
