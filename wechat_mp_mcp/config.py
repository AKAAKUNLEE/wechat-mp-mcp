"""凭证与配置。

优先级：环境变量 > 用户配置文件 %USERPROFILE%\\.wechat-mp\\config.json。
配置文件权限收紧，且 AppSecret 只以掩码形式对外暴露。
"""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_DIR = Path.home() / ".wechat-mp"
CONFIG_FILE = DEFAULT_CONFIG_DIR / "config.json"
TOKEN_CACHE = DEFAULT_CONFIG_DIR / "token_cache.json"


class ConfigError(RuntimeError):
    """凭证缺失或非法。"""


def mask(value: str | None, keep: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * (len(value) - keep * 2)}{value[-keep:]}"


@dataclass
class Config:
    app_id: str = ""
    app_secret: str = ""
    author: str = ""
    source_url: str = ""
    config_dir: Path = field(default=DEFAULT_CONFIG_DIR)

    # ---- 加载 ----
    @classmethod
    def load(cls, config_dir: Path | None = None) -> "Config":
        cdir = Path(config_dir or os.environ.get("WECHAT_MP_DIR") or DEFAULT_CONFIG_DIR)
        cfg = cls(config_dir=cdir)
        file_data: dict[str, Any] = {}
        path = cdir / "config.json"
        if path.exists():
            try:
                file_data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:  # 配置损坏时不静默吞掉
                raise ConfigError(f"配置文件不是合法 JSON：{path}（{exc}）") from exc
            if path.exists() and os.name == "nt":
                _harden_windows(path)
        cfg.app_id = os.environ.get("WECHAT_APP_ID") or file_data.get("app_id", "") or ""
        cfg.app_secret = os.environ.get("WECHAT_APP_SECRET") or file_data.get("app_secret", "") or ""
        cfg.author = os.environ.get("WECHAT_MP_AUTHOR") or file_data.get("author", "") or ""
        cfg.source_url = file_data.get("source_url", "") or ""
        return cfg

    # ---- 保存 ----
    def save(self) -> Path:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / "config.json"
        payload = {
            "app_id": self.app_id,
            "app_secret": self.app_secret,
            "author": self.author,
            "source_url": self.source_url,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if os.name == "nt":
            _harden_windows(path)
        return path

    # ---- 校验 ----
    def require_credentials(self) -> tuple[str, str]:
        missing = [name for name, val in (("AppID", self.app_id), ("AppSecret", self.app_secret)) if not val]
        if missing:
            where = self.config_dir / "config.json"
            raise ConfigError(
                "缺少公众号凭证：" + "、".join(missing)
                + "\n获取方式：微信公众平台 → 设置与开发 → 开发接口管理 → 重置/启用 AppSecret"
                + "（AppSecret 只完整显示一次，务必立即保存）。"
                + f"\n写入方式：python -m wechat_mp_mcp config --app-id <APPID> --app-secret <SECRET>"
                + f"\n或设置环境变量 WECHAT_APP_ID / WECHAT_APP_SECRET（配置文件路径 {where}）。"
            )
        return self.app_id, self.app_secret

    def public(self) -> dict[str, Any]:
        return {
            "app_id": mask(self.app_id, 4),
            "app_secret": mask(self.app_secret, 2) if self.app_secret else "",
            "app_id_set": bool(self.app_id),
            "app_secret_set": bool(self.app_secret),
            "author": self.author,
            "source_url": self.source_url,
            "config_file": str(self.config_dir / "config.json"),
            "config_file_exists": (self.config_dir / "config.json").exists(),
            "token_cache": str(self.config_dir / "token_cache.json"),
        }


def _harden_windows(path: Path) -> None:
    """仅当前用户可读写（best effort，失败不影响主流程）。"""
    try:
        if path.exists():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


def write_token_cache(data: dict[str, Any], config_dir: Path | None = None) -> None:
    cdir = Path(config_dir or DEFAULT_CONFIG_DIR)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "token_cache.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read_token_cache(config_dir: Path | None = None) -> dict[str, Any]:
    cdir = Path(config_dir or DEFAULT_CONFIG_DIR)
    path = cdir / "token_cache.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def describe_env() -> dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "config_dir": str(DEFAULT_CONFIG_DIR),
        "platform": sys.platform,
    }
