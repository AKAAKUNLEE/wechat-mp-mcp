"""老规矩：本工具默认工作约定（草稿箱即终点）。

每次规则变化随新版本固化；MCP 通过 mp_rules 工具、CLI 通过 `rules` 子命令输出，
运行时引导文案（next_step / _agent_hints / WORKFLOW_DOC）与本文件保持同一口径。
"""

from __future__ import annotations

from typing import Any

UPDATED = "2026-12-18"

RULES: list[dict[str, str]] = [
    {
        "id": "draft_only",
        "title": "草稿箱即终点",
        "detail": "所有微信任务默认以草稿箱为终点：新建草稿并用 mp_list_drafts 回查确认（标题/草稿在）即止；"
                  "不发表、不群发、不扫码。是否发表由用户自己在公众号后台决定。",
    },
    {
        "id": "publish_only_on_request",
        "title": "发布类工具仅在用户明确要求时调用",
        "detail": "mp_publish / mp_publish_article / mp_schedule 以及 daily --publish、--channel freepublish/ui/auto "
                  "默认都不用；只有用户明确说「发表 / 群发 / 定时」才用。本工具本身不走群发（mode=mass 会被拒）。",
    },
    {
        "id": "replace_old_draft",
        "title": "同日改稿：先建后删",
        "detail": "同一天内容更新时，先 mp_create_draft 建新稿并回查确认，再用 mp_delete_draft 删除旧稿，"
                  "避免出现「旧稿删了、新稿没建上」。",
    },
    {
        "id": "ai_deal",
        "title": "AI 羊毛日报流程",
        "detail": "联网核实 → 只收今天仍可领的 → 不确定的进「待核实」→ 新建今日草稿并回查后删掉旧稿 → 只存草稿不发布。",
    },
    {
        "id": "ui_only_fields",
        "title": "后台 UI 才能改的字段",
        "detail": "原创标记、广告开关等只能通过公众号后台操作（有头浏览器 + ~/.wechat-mp/.pw-profile 登录态），"
                  "MCP 没有对应 API；需要改时由用户在后台确认或明确要求在后台里改。",
    },
]


def full_text() -> str:
    lines = [f"老规矩（更新于 {UPDATED}）", ""]
    for i, r in enumerate(RULES, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   {r['detail']}")
    lines.append("")
    lines.append("默认终点工具：mp_create_draft（建草稿）+ mp_list_drafts（回查）→ 到此为止。")
    return "\n".join(lines)


def as_dict() -> dict[str, Any]:
    return {"ok": True, "updated": UPDATED, "rules": RULES, "text": full_text()}
