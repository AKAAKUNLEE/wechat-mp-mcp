"""会员体系 CLI：python -m wechat_mp_mcp member <action> [options]

  serve     启动会员服务（Webhook + 授权页 + 会员中心 + 直链下载）
  init      初始化数据目录与下载库模板
  config    写入服务器配置 Token / 对外地址（写入 ~/.wechat-mp/member/config.json）
  check     校验下载库清单
  stats     运营统计
  quota     查询某会员今日额度
  simulate  本地回放一条消息，查看回复文案（不调微信）
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import members, quota
from .app import build, validate
from .config import MemberConfig
from .db import init_db
from .downloads import ensure_library_file, library_template

SETTINGS_FILE = "config.json"


def settings_path(cfg: MemberConfig) -> Path:
    return cfg.member_dir / SETTINGS_FILE


def load_settings(cfg: MemberConfig) -> dict[str, Any]:
    path = settings_path(cfg)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_settings(cfg: MemberConfig, updates: dict[str, Any]) -> Path:
    cfg.member_dir.mkdir(parents=True, exist_ok=True)
    data = load_settings(cfg)
    data.update({k: v for k, v in updates.items() if v not in (None, "")})
    path = settings_path(cfg)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def apply_settings_env(cfg: MemberConfig) -> None:
    """CLI 启动服务前把已保存的设置注入环境变量（环境变量优先，已存在则不覆盖）。"""
    data = load_settings(cfg)
    mapping = {
        "token": "WECHAT_MP_TOKEN",
        "base_url": "WECHAT_MP_MEMBER_BASE_URL",
        "daily_direct_limit": "WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT",
        "admin_openids": "WECHAT_MP_MEMBER_ADMIN_OPENIDS",
        "reply_mode": "WECHAT_MP_MEMBER_REPLY_MODE",
        "inbound_ips": "WECHAT_MP_INBOUND_IPS",
        "encoding_aes_key": "WECHAT_MP_ENCODING_AES_KEY",
    }
    for key, env in mapping.items():
        val = data.get(key)
        if val in (None, "", []):
            continue
        if env in os.environ and os.environ[env]:
            continue
        os.environ[env] = ",".join(val) if isinstance(val, list) else str(val)


def cmd_init(data_dir: Path | None = None) -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    init_db(cfg.db_file)
    ensure_library_file(cfg.library_path)
    cfg.member_dir.mkdir(parents=True, exist_ok=True)
    return {
        "ok": True,
        "member_dir": str(cfg.member_dir),
        "db_file": str(cfg.db_file),
        "library_file": str(cfg.library_path),
        "daily_direct_limit": cfg.daily_direct_limit,
        "next_steps": [
            "1) 编辑 library.json 填入真实资源（type: url / local / signed / pan / keyword）",
            "2) member config --token <服务器配置Token> --base-url https://你的域名",
            "3) 公网 HTTPS 反代到本机 8890 端口，微信后台「服务器配置」填 /wechat",
            "4) member serve 启动服务",
        ],
    }


def cmd_config(data_dir: Path | None = None, **kwargs: Any) -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    path = save_settings(cfg, kwargs)
    from ..config import mask

    data = load_settings(cfg)
    shown = {
        k: (mask(v, 3) if k in ("token", "encoding_aes_key") and isinstance(v, str) else v)
        for k, v in data.items()
    }
    return {"ok": True, "written_to": str(path), "settings": shown,
            "note": "环境变量优先级高于此文件；AppID/AppSecret 仍沿用 wechat-mp 的凭证配置。"}


def cmd_check(data_dir: Path | None = None) -> dict[str, Any]:
    return validate(data_dir)


def cmd_stats(data_dir: Path | None = None, days: int = 7) -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    init_db(cfg.db_file)
    out = members.stats(cfg.db_file, days=days)
    out["daily_direct_limit"] = cfg.daily_direct_limit
    return {"ok": True, **out}


def cmd_quota(openid: str, data_dir: Path | None = None, history: int = 0) -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    init_db(cfg.db_file)
    member = members.get_member(cfg.db_file, openid)
    q = quota.status(cfg.db_file, openid, cfg.daily_direct_limit)
    out = {
        "ok": True,
        "openid": openid,
        "registered": member is not None,
        "member": member,
        "quota": q.to_dict(),
        "next_reset_at": quota.next_reset_at(),
    }
    if history:
        out["history"] = quota.daily_summary(cfg.db_file, openid, days=history)
    return out


def cmd_simulate(text: str, openid: str = "demo-openid", data_dir: Path | None = None, msg_id: str = "") -> dict[str, Any]:
    cfg = MemberConfig.load(data_dir)
    svc = build(config=cfg, public_base_url="https://example.invalid")
    reply = svc.handle_text(openid, text, msg_id=msg_id or None)
    return {"ok": True, "kind": reply.kind, "reply": reply.text, "extra": reply.extra}


def cmd_serve(data_dir: Path | None = None, host: str = "0.0.0.0", port: int = 8890,
              base_url: str = "", reply_mode: str = "") -> None:
    cfg = MemberConfig.load(data_dir)
    apply_settings_env(cfg)
    from .web import serve

    serve(host=host, port=port, data_dir=data_dir, public_base_url=base_url or None,
          reply_mode=reply_mode or None)


def template() -> dict[str, Any]:
    return library_template()
