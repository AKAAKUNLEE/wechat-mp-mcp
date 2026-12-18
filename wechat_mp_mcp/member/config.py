"""会员体系配置：路径、密钥、配额参数。

数据目录优先级：环境变量 WECHAT_MP_DIR > ~/.wechat-mp（与凭证同目录）。
会员相关文件都落在 <data_dir>/member/ 下，便于单独备份与迁移：
  member/member.db      SQLite 会员库
  member/library.json   下载库（资源清单，可由 CLI 写入）
  member/links.db       sqlite:// 链接引擎生成的已签直链
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..config import DEFAULT_CONFIG_DIR

DEFAULT_DAILY_DIRECT_LIMIT = 5


class MemberConfigError(RuntimeError):
    """会员体系配置缺失或非法。"""


@dataclass
class MemberConfig:
    data_dir: Path = field(default_factory=lambda: Path.home() / ".wechat-mp")
    daily_direct_limit: int = DEFAULT_DAILY_DIRECT_LIMIT
    admin_openids: tuple[str, ...] = ()
    subscribe_hint: str = (
        "如果刚才没有收到回复，请先点上方蓝字「关注」关注公众号，"
        "再发送一次命令即可。"
    )
    timezone: str = "Asia/Shanghai"
    wechat_token: str = ""
    library_file: str = ""
    link_engine: str = "sqlite"

    # ---- 加载 ----
    @classmethod
    def load(cls, data_dir: Path | None = None) -> "MemberConfig":
        base = Path(data_dir or os.environ.get("WECHAT_MP_DIR") or DEFAULT_CONFIG_DIR)
        cfg = cls(data_dir=base)
        cfg.daily_direct_limit = _int_env("WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT", DEFAULT_DAILY_DIRECT_LIMIT)
        if cfg.daily_direct_limit < 0:
            raise MemberConfigError("每日直链上限不能为负数")
        cfg.admin_openids = tuple(
            x.strip() for x in (os.environ.get("WECHAT_MP_MEMBER_ADMIN_OPENIDS") or "").split(",") if x.strip()
        )
        cfg.wechat_token = os.environ.get("WECHAT_MP_TOKEN") or ""
        cfg.library_file = os.environ.get("WECHAT_MP_MEMBER_LIBRARY") or ""
        cfg.link_engine = os.environ.get("WECHAT_MP_MEMBER_LINK_ENGINE") or "sqlite"
        return cfg

    # ---- 校验 ----
    def require_token(self) -> str:
        if not self.wechat_token:
            raise MemberConfigError(
                "缺少消息推送 Token：微信公众平台 → 设置与开发 → 开发接口管理 → 基本配置 → 服务器配置（Token 自行填写，需与本服务一致）。"
                "\n写入方式：设置环境变量 WECHAT_MP_TOKEN，或 python -m wechat_mp_mcp member config --token <TOKEN>"
            )
        return self.wechat_token

    def public(self) -> dict:
        from ..config import mask

        return {
            "data_dir": str(self.data_dir),
            "member_dir": str(self.member_dir),
            "db_file": str(self.db_file),
            "library_file": self.library_file or str(self.library_path),
            "daily_direct_limit": self.daily_direct_limit,
            "admin_openids": [mask(o, 4) for o in self.admin_openids],
            "admin_count": len(self.admin_openids),
            "wechat_token_set": bool(self.wechat_token),
            "link_engine": self.link_engine,
            "timezone": self.timezone,
        }

    @property
    def member_dir(self) -> Path:
        return self.data_dir / "member"

    @property
    def db_file(self) -> Path:
        return self.member_dir / "member.db"

    @property
    def library_path(self) -> Path:
        return self.member_dir / "library.json"

    @property
    def links_file(self) -> Path:
        return self.member_dir / "links.db"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise MemberConfigError(f"{name} 必须是整数，当前为 {raw!r}") from exc
