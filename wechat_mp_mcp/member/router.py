"""命令路由：会员注册 → 资源匹配 → 配额判定 → 回复渲染。

处理流程（handle_text）
  1) 解析命令；未识别时在下载库里做模糊匹配，命中就当「下载 <资源>」。
  2) 命中资源 → 原子扣减一次直链额度：
       - 额度内：回复「直链 + 非直链备份」
       - 超限：回复中完全剔除直链，只保留非直链下载方式（内容不足时给明确的稍后再试提示）
       - 管理员：不计次
  3) 未命中 → 按默认库的引导文案回复。
所有分支都会写 command_log，便于排障与运营统计。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from . import members, quota
from .config import MemberConfig
from .db import connect
from .downloads import DownloadMethod, Library, LibraryItem, LibraryStore, LinkEngine
from .replies import (
    render_admin_quota,
    render_direct_denied,
    render_help,
    render_limits,
    render_list,
    render_over_limit,
    render_resource_ok,
    render_resource_unknown,
    render_status,
)

HELP_WORDS = {"帮助", "help", "菜单", "说明", "怎么用", "使用说明", "?", "？"}
LIST_WORDS = {"资源", "资源列表", "下载", "下载列表", "目录", "list", "全部", "都有什么"}
STATUS_WORDS = {"我的", "我的额度", "额度", "剩余", "次数", "me", "status"}
LIMIT_WORDS = {"规则", "会员规则", "会员", "vip", "权益", "规则说明", "会员权益"}
ADMIN_WORDS = {"管理", "运营", "admin"}
QUOTA_WORDS = {"额度管理", "设置额度", "改额度"}
DOWNLOAD_PREFIXES = ("下载", "获取", "download", "dl", "get")


@dataclass
class Reply:
    kind: str
    text: str
    extra: dict[str, Any] = field(default_factory=dict)


class Router:
    def __init__(self, cfg: MemberConfig, store: LibraryStore, engine: LinkEngine, public_base_url: str):
        self.cfg = cfg
        self.store = store
        self.engine = engine
        self.public_base_url = public_base_url.rstrip("/")

    # ---------------- 入口 ----------------

    def handle_text(self, openid: str, text: str, *, msg_id: str | None = None, subscribed: bool = True) -> Reply:
        openid = (openid or "").strip()
        if not openid:
            return self._log("", msg_id, text, "invalid_openid", "缺少 openid")
        members.ensure_member(self.cfg.db_file, openid, channel="keyword", msg_id=msg_id, subscribed=subscribed)
        return self._route(openid, text, msg_id=msg_id)

    def handle_event(self, openid: str, event: str, *, msg_id: str | None = None, raw: str = "") -> Reply | None:
        openid = (openid or "").strip()
        if not openid:
            return None
        if event == "subscribe":
            members.ensure_member(self.cfg.db_file, openid, channel="subscribe", msg_id=msg_id, subscribed=True)
            return self._log(openid, msg_id, f"subscribe {raw}".strip(), "welcome", self._welcome())
        if event == "unsubscribe":
            members.ensure_member(self.cfg.db_file, openid, subscribed=False)
            return self._log(openid, msg_id, "unsubscribe", "unsubscribe", "")
        if event == "CLICK":
            key = (raw or "").strip()
            if key in ("VIP", "RULE", "LIMIT"):
                return self._log(openid, msg_id, f"CLICK {key}", "limits", render_limits(self.cfg.daily_direct_limit))
            return self._route(openid, f"下载 {key}", msg_id=msg_id)
        return None

    # ---------------- 路由 ----------------

    def _route(self, openid: str, text: str, *, msg_id: str | None) -> Reply:
        text = (text or "").strip()
        norm = text.lower()
        admin = openid in self.cfg.admin_openids

        if norm in HELP_WORDS:
            return self._log(openid, msg_id, text, "help", render_help(self._help_text()))
        if norm in LIMIT_WORDS:
            return self._log(openid, msg_id, text, "limits", render_limits(self.cfg.daily_direct_limit))
        if norm in STATUS_WORDS:
            q = quota.status(self.cfg.db_file, openid, self.cfg.daily_direct_limit)
            return self._log(openid, msg_id, text, "status", render_status(q, admin=admin))
        if norm in QUOTA_WORDS and admin:
            q = quota.status(self.cfg.db_file, openid, self.cfg.daily_direct_limit)
            return self._log(openid, msg_id, text, "admin_quota", render_admin_quota(q))
        if norm in ADMIN_WORDS:
            return self._log(openid, msg_id, text, "admin" if admin else "help",
                             self._admin_summary(openid, admin) if admin else render_help(self._help_text()))
        if norm in LIST_WORDS:
            lib = self.store.resolve("")
            if lib is None:
                return self._log(openid, msg_id, text, "empty_library", render_help(self._help_text()))
            return self._log(openid, msg_id, text, "list", render_list(lib, self.cfg.daily_direct_limit))

        lib_alias, query = self._split_command(text)
        lib = self.store.resolve(lib_alias) if lib_alias else self.store.resolve("")
        if lib is not None and query:
            item = lib.find(query)
            if item is not None:
                return self._serve(openid, lib, item, msg_id=msg_id, admin=admin, raw=text)

        for candidate in self.store.load().values():
            item = candidate.find(text) if text else None
            if item is not None:
                return self._serve(openid, candidate, item, msg_id=msg_id, admin=admin, raw=text)

        return self._log(openid, msg_id, text, "unknown",
                         render_resource_unknown(text, self.store.resolve(""), self.cfg.daily_direct_limit))

    # ---------------- 核心：发放 ----------------

    def _serve(self, openid: str, lib: Library, item: LibraryItem, *, msg_id: str | None, admin: bool,
               raw: str) -> Reply:
        q = quota.consume(
            self.cfg.db_file,
            openid,
            limit=self.cfg.daily_direct_limit,
            msg_id=msg_id,
            library_key=lib.key,
            item_id=item.id,
            admin=admin,
        )
        direct = self._render(item, item.direct_methods(), openid, with_url=True)
        indirect = self._render(item, item.indirect_methods(), openid, with_url=True)

        if admin:
            return self._log(openid, msg_id, raw, "admin_grant",
                             render_resource_ok(item, direct + indirect, q, with_direct=bool(direct)),
                             extra={"unlimited": True, **q.to_dict()})
        if q.allowed:
            # 额度内：直链 + 非直链备份一并给出
            return self._log(openid, msg_id, raw, "grant",
                             render_resource_ok(item, direct + indirect, q, with_direct=bool(direct)),
                             extra=q.to_dict())
        # 超限：任何情况下都不下发直链
        text = render_over_limit(item, indirect, q) if indirect else render_direct_denied(item, q)
        return self._log(openid, msg_id, raw, "over_limit", text, extra=q.to_dict())

    def _render(self, item: LibraryItem, methods: list[DownloadMethod], openid: str, *,
                with_url: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in methods:
            data = m.render(with_url=with_url)
            if with_url and m.is_direct:
                if m.type == "local":
                    data["url"] = self.engine.direct_url({"id": item.id}, m, openid)
                elif m.type == "signed":
                    data["url"] = self.engine.harden_url(m.url, openid, item_id=item.id)
                # type == url：固定链接，render 已带上
            out.append(data)
        return out

    def _split_command(self, text: str) -> tuple[str, str]:
        for prefix in DOWNLOAD_PREFIXES:
            if text.lower().startswith(prefix):
                rest = text[len(prefix):].strip()
                if not rest:
                    return "", ""
                parts = rest.split(maxsplit=1)
                return (parts[0], parts[1]) if len(parts) == 2 else ("", parts[0])
        return "", text

    # ---------------- 辅助 ----------------

    def _welcome(self) -> str:
        lib = self.store.resolve("")
        title = lib.title if lib else "下载中心"
        limit = self.cfg.daily_direct_limit
        return (
            "🎉 欢迎加入会员！\n\n"
            f"在「{title}」里，你可以：\n"
            "1️⃣ 发送「资源」查看全部可下载内容\n"
            "2️⃣ 发送「下载 资源名」获取下载方式\n"
            "3️⃣ 发送「我的」查看今日剩余直链次数\n\n"
            f"每天可获取 {limit} 次直链下载；超出后仍可通过网盘、回复关键词等方式获取。"
            "（额度每天 0 点自动重置）"
        )

    def _help_text(self) -> str:
        lib = self.store.resolve("")
        hint = (lib.help_text if lib and lib.help_text else "发送「下载 <资源名>」获取下载方式。")
        return (
            "📖 使用说明\n\n"
            f"{hint}\n\n"
            "常用命令：\n"
            "· 资源 —— 查看全部资源\n"
            "· 下载 资源名 —— 获取下载方式\n"
            "· 我的 —— 今日剩余直链次数\n"
            "· 规则 —— 会员权益与限制"
        )

    def _admin_summary(self, openid: str, admin: bool) -> str:
        if not admin:
            return render_help(self._help_text())
        s = members.stats(self.cfg.db_file, days=1)
        q = quota.status(self.cfg.db_file, openid, self.cfg.daily_direct_limit)
        return (
            "🛠 运营概览\n\n"
            f"· 会员总数：{s['total_members']}\n"
            f"· 今日新增：{s['new_members']}\n"
            f"· 今日活跃：{s['active_members']}\n"
            f"· 今日直链发放：{s['direct_links_sent']}\n"
            f"· 今日命令数：{s['commands']}\n"
            f"· 你的今日计数：{q.used}（管理员不计次、不限次）\n"
            f"· 下次重置：{s['next_reset_at']}"
        )

    def _log(self, openid: str, msg_id: str | None, raw: str, outcome: str, text: str,
             *, extra: dict | None = None) -> Reply:
        conn = connect(self.cfg.db_file)
        try:
            conn.execute(
                "INSERT INTO command_log(openid, day, msg_id, command, raw, outcome, detail, created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    openid,
                    quota.today_key(),
                    msg_id,
                    (raw or "")[:120],
                    (raw or "")[:1000],
                    outcome,
                    (text or "")[:200],
                    quota.local_now().strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
        except sqlite3.Error:
            pass
        finally:
            conn.close()
        return Reply(kind=outcome, text=text or "", extra=extra or {})
