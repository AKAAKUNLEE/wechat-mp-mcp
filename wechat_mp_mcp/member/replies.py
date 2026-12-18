"""回复文案渲染。

设计约束（重要）：
  - 额度内（render_resource_ok with_direct=True）才允许出现直链。
  - 超限分支（render_over_limit / render_direct_denied）在类型上只接收非直链方式，
    从源头保证「超过 5 次后回复中不再出现直链下载链接」。
  - 文案集中在此文件，运营改话术不需要动业务逻辑。
"""

from __future__ import annotations

from typing import Any

from .downloads import DownloadMethod, Library, LibraryItem
from .quota import QuotaResult, next_reset_at

_ICONS = {"local": "⬇️", "signed": "⬇️", "url": "⬇️", "pan": "🗂", "keyword": "💬", "page": "🔎"}


def _limit_line(q: QuotaResult) -> str:
    return f"（今日直链 {q.used}/{q.limit}，剩余 {q.remaining} 次）"


def _method_block(index: int, m: dict[str, Any], *, allow_url: bool) -> str:
    """allow_url=False 时剔除所有直链类型；网盘/说明页链接不是直链，始终保留。"""
    icon = _ICONS.get(m.get("type", "url"), "⬇️")
    lines = [f"{index}. {icon} {m.get('label') or '下载'}"]
    is_direct = m.get("type") in ("local", "signed", "url")
    if m.get("url") and (allow_url or not is_direct):
        lines.append(m["url"])
    if m.get("code"):
        lines.append(f"提取码：{m['code']}")
    if m.get("keyword"):
        lines.append(f"在公众号回复「{m['keyword']}」获取")
    if m.get("note"):
        lines.append(f"说明：{m['note']}")
    return "\n".join(lines)


def render_resource_ok(item: LibraryItem, methods: list[dict[str, Any]], q: QuotaResult, *,
                       with_direct: bool) -> str:
    """额度内：直链 + 非直链备份。"""
    parts = [f"📦 {item.title}"]
    if item.intro:
        parts.append(item.intro)
    if with_direct:
        parts.append(_limit_line(q))
    else:
        parts.append("（该资源暂无可用的直链，以下方式可直接获取）")
    body = [_method_block(i, m, allow_url=with_direct) for i, m in enumerate(methods, 1)]
    if not body:
        body = ["当前资源暂未配置下载方式，请稍后再试或联系管理员。"]
    parts.append("\n\n".join(body))
    if with_direct and q.remaining <= 1:
        parts.append(f"⚠️ 今日直链只剩 {q.remaining} 次，{next_reset_at()} 自动重置。")
    return "\n\n".join(parts)


def render_over_limit(item: LibraryItem, methods: list[dict[str, Any]], q: QuotaResult) -> str:
    """超限但仍有非直链方式：不下发任何直链，只给替代路径。"""
    parts = [
        f"📦 {item.title}",
        f"今日直链下载次数已用完（{q.used}/{q.limit}），{next_reset_at()} 自动重置。",
        "仍可通过以下方式获取：",
    ]
    parts.append("\n\n".join(_method_block(i, m, allow_url=False) for i, m in enumerate(methods, 1)))
    parts.append("发送「我的」可查看今日剩余次数，发送「规则」了解会员权益。")
    return "\n\n".join(parts)


def render_direct_denied(item: LibraryItem, q: QuotaResult) -> str:
    """超限且没有非直链兜底：给出明确的时间与操作提示，绝不下发直链。"""
    return (
        f"📦 {item.title}\n\n"
        f"今日直链下载次数已用完（{q.used}/{q.limit}），{next_reset_at()} 自动重置。\n"
        "发送「我的」查看剩余次数，或稍后再发送一次「下载 " + item.title + "」获取。"
    )


def render_list(lib: Library, limit: int) -> str:
    items = lib.enabled_items()
    if not items:
        return f"「{lib.title}」暂时还没有可下载的资源。"
    lines = [f"📚 {lib.title}（共 {len(items)} 项）\n"]
    for i, it in enumerate(items, 1):
        tags = f"  〔{' / '.join(it.tags)}〕" if it.tags else ""
        lines.append(f"{i}. {it.title}{tags}")
    lines.append(f"\n发送「下载 资源名」获取，每天可直链下载 {limit} 次。")
    return "\n".join(lines)


def render_resource_unknown(query: str, lib: Library | None, limit: int) -> str:
    if lib is None:
        return "没有找到对应的资源，发送「帮助」查看可用命令。"
    candidates = lib.enabled_items()[:8]
    lines = [f"没有找到与「{query[:20]}」相关的资源。\n"]
    if candidates:
        lines.append("可下载的资源：")
        lines.extend(f"· {it.title}" for it in candidates)
    lines.append("\n发送「下载 资源名」获取，每天可直链下载 " + str(limit) + " 次。")
    return "\n".join(lines)


def render_help(text: str) -> str:
    return text


def render_limits(limit: int) -> str:
    return (
        "💎 会员权益\n\n"
        "· 关注公众号即自动注册为会员，无需填写资料\n"
        f"· 每天可获取 {limit} 次直链下载（点击即下载）\n"
        "· 额度每天 0 点（北京时间）自动重置，不累积、不跨天转移\n"
        "· 超出后仍可通过网盘链接（附提取码）、公众号回复关键词等方式获取\n\n"
        "发送「我的」查看今日剩余次数。"
    )


def render_status(q: QuotaResult, *, admin: bool) -> str:
    head = "👤 我的会员信息\n\n"
    if admin:
        return head + f"今日已用直链：{q.used} 次（管理员不计次、不限次）\n下次重置：{next_reset_at()}"
    return (
        head
        + f"今日已用直链：{q.used}/{q.limit}\n"
        + f"剩余直链次数：{q.remaining}\n"
        + f"重置时间：{next_reset_at()}"
    )


def render_quota_ok(q: QuotaResult) -> str:
    return render_status(q, admin=False)


def render_admin_quota(q: QuotaResult) -> str:
    return (
        "🛠 额度管理\n\n"
        "· 修改每日直链上限：设置环境变量 WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT 后重启服务\n"
        "· 配置管理员：WECHAT_MP_MEMBER_ADMIN_OPENIDS（逗号分隔 openid）\n"
        f"· 你当前的计数：{q.used}/{q.limit}（管理员不受限）\n"
        f"· 下次统一重置：{next_reset_at()}"
    )
