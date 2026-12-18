"""MCP stdio 服务：把四步工作流暴露成工具。

工具命名与文章步骤一一对应（默认老规矩：草稿箱即终点，不发表、不群发）：
  mp_rules   → 老规矩（开始任务前先读；草稿箱即终点）
  mp_setup   → 配置引导（第一步先跑它，自检环境/注册/凭证/连通性）
  mp_config  → 步骤1
  mp_health  → 步骤2
  mp_generate_cover / mp_upload_image / mp_render / mp_create_draft → 步骤3（默认终点）
  mp_list_drafts → 回查草稿（默认终点）；mp_delete_draft → 清理旧稿
  mp_publish / mp_publish_article / mp_schedule → 仅用户明确要求发布/定时时调用
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import render as render_mod
from . import service

mcp = FastMCP("wechat-mp")


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


@mcp.tool()
def mp_rules(full: bool = False) -> str:
    """返回「老规矩」（默认工作约定）：草稿箱即终点，建草稿并回查验证即止，不发表、不群发、不扫码。

    每次开始微信任务前先读一遍。默认返回可读文本；full=True 返回结构化 JSON（含各条 id）。
    """
    from . import rules as rules_mod

    if full:
        return _dumps(rules_mod.as_dict())
    return rules_mod.full_text()


@mcp.tool()
def mp_setup(write_mcp: bool = False, mcp_path: str = "", verify: bool = True) -> str:
    """配置引导（建议作为第一个调用的工具）：逐步自检并告诉你「现在卡在哪、下一步做什么」。

    检查顺序：Python 版本 → 依赖包 → 本项目安装 → MCP 注册 → 公众号凭证 → 连通性/IP白名单。
    返回 ok / progress / current_stage / steps[] / next / agents。

    write_mcp=True 时会把 wechat-mp 段写进 MCP 配置文件（默认只返回片段不写盘）；
    mcp_path 可指定写入哪个配置文件（留空自动选已存在的 CodeBuddy/Claude/Cursor 配置）；
    verify=False 跳过联网连通性检测（离线排障用）。

    典型用法：
      1) 用户把压缩包发给你后，先调 mp_setup() 看还缺什么；
      2) 缺 MCP 注册就调 mp_setup(write_mcp=True)，然后让用户重启 IDE；
      3) 缺凭证就问用户要 AppID/AppSecret，调 mp_config 保存；
      4) 再调 mp_setup() 直到 ok=true。
    """
    from . import setup as setup_mod

    return _dumps(setup_mod.run(write_mcp=write_mcp, mcp_path=mcp_path, verify=verify))


@mcp.tool()
def mp_config(app_id: str = "", app_secret: str = "", author: str = "", source_url: str = "") -> str:
    """步骤1：保存或查看公众号凭证。留空则只返回当前状态（AppSecret 仅掩码显示）。

    获取 AppSecret：微信公众平台 → 设置与开发 → 开发接口管理 → 重置/启用（只完整显示一次）。
    """
    if not app_id and not app_secret:
        return _dumps(service.config_status())
    return _dumps(service.save_config(app_id, app_secret, author=author, source_url=source_url))


@mcp.tool()
def mp_login(auto_whitelist: bool = True, headless: bool = False) -> str:
    """一键登录向导：打开浏览器让你扫码，之后自动读取 AppID/AppSecret、写入配置、加 IP 白名单、检测连通性。

    会阻塞到流程结束（最长约 8 分钟），期间用户只需扫码。已登录过的会话会被复用（~/.wechat-mp/.pw-profile）。
    """
    from .login import run as login_run

    return _dumps(login_run(headless=headless, auto_whitelist=auto_whitelist))


@mcp.tool()
def mp_health(probe: bool = True) -> str:
    """步骤2：检测公众号连通性。返回 connected、latency、capabilities。

    若 access_token 获取失败且 errcode=40164，会返回 current_ip 与加白名单的具体路径。
    """
    return _dumps(service.health(probe=probe))


@mcp.tool()
def mp_generate_cover(title: str, subtitle: str = "", palette: str = "deep_tech", tag: str = "",
                      out_path: str = "") -> str:
    """步骤3a：生成 900x500 公众号封面图。palette 可选 deep_tech / warm / clean / ink。"""
    return _dumps(service.make_cover(title, subtitle=subtitle, palette=palette, tag=tag, out_path=out_path))


@mcp.tool()
def mp_render(markdown: str, theme: str = "default") -> str:
    """步骤3b：把 Markdown 转为公众号兼容的内联样式 HTML（离线，不联网）。

    markdown 可以是文件路径或纯文本。返回 html、长度、未解析的本地图片列表。
    """
    return _dumps(service.render_article(render_mod.read_source(markdown), theme=theme))


@mcp.tool()
def mp_upload_image(path: str, as_cover: bool = False) -> str:
    """步骤3c：上传图片到公众号素材库。

    正文配图必须上传后拿到 mmbiz url 才能插入正文，否则公众号内不显示。
    as_cover=True 时返回 thumb_media_id（用于草稿封面）。
    """
    return _dumps(service.upload_image(path, as_cover=as_cover))


@mcp.tool()
def mp_create_draft(
    title: str,
    markdown: str = "",
    html: str = "",
    html_path: str = "",
    digest: str = "",
    cover_path: str = "",
    lead: str = "",
    palette: str = "deep_tech",
    theme: str = "default",
    author: str = "",
    source_url: str = "",
    base_dir: str = "",
    open_comment: bool = False,
) -> str:
    """步骤3 主入口（默认终点）：一次完成 排版 → 本地图上传 → 封面生成/上传 → 创建草稿。

    老规矩：建草稿 + mp_list_drafts 回查即止，不发表、不群发（仅用户明确要求时再调 mp_publish）。
    markdown 可为文件路径或文本；html_path 指向本地 HTML 文件时由服务端直接读整篇，
    长正文务必用 html_path（直接传 html 字符串超长时会被传输层截断）。
    base_dir 用于解析相对图片路径。cover_path 留空则按标题自动生成 900x500 封面。返回 media_id。
    """
    return _dumps(
        service.create_draft(
            title=title, markdown_text=markdown, html=html, html_path=html_path, digest=digest,
            cover_path=cover_path, lead=lead, palette=palette, theme=theme, author=author,
            content_source_url=source_url, base_dir=base_dir, open_comment=open_comment,
        )
    )


@mcp.tool()
def mp_list_drafts(count: int = 20, offset: int = 0) -> str:
    """步骤4a：列出草稿箱（含 media_id / 标题 / 更新时间）。"""
    return _dumps(service.list_drafts(count=count, offset=offset))


@mcp.tool()
def mp_publish(media_id: str, mode: str = "auto", tag_id: int = 0, confirm: bool = False,
               scan_wait: int = 0) -> str:
    """步骤4b：发布草稿（可直接对外发送，不必再去后台点群发）。

    注意：默认老规矩以草稿箱为终点，仅在用户明确要求「发表」时才调用本工具。
    mode:
      auto        —— 自动：优先发布接口 freepublish（不占群发次数），不可用则退后台 UI 发表
      freepublish —— 仅走发布接口
      ui          —— 浏览器打开后台编辑页点「发表」（绕过 48021，个人未认证号可用）
      mass        —— 仅走群发接口（占群发次数；API 草稿会撞 48021）
      preview     —— 只发预览给一个人，不占次数（此时 tag_id 填对方 openid）
      status      —— 查询发送结果（此时 media_id 填 msg_id）

    mode=ui 时用 confirm 控制：False 只开到群发面板并截图（安全），True 才真正推送。
    scan_wait：出现「微信验证」扫码弹层时保持浏览器不关并等待的秒数（0 表示立即返回）。
    """
    return _dumps(service.publish(media_id, mode=mode, tag_id=tag_id or None,
                                  confirm=confirm, scan_wait=scan_wait))


@mcp.tool()
def mp_publish_article(
    title: str,
    markdown: str = "",
    html: str = "",
    digest: str = "",
    cover_path: str = "",
    lead: str = "",
    palette: str = "deep_tech",
    theme: str = "default",
    author: str = "",
    source_url: str = "",
    base_dir: str = "",
    mode: str = "auto",
    require_mass: bool = False,
    confirm: bool = False,
) -> str:
    """一步到位：生成文章 → 建草稿 → 直接发布给粉丝（非群发通道）。

    注意：默认老规矩以草稿箱为终点，仅在用户明确要求「发表」时才调用本工具；
    只要草稿请用 mp_create_draft。安全门槛：confirm=False（默认）时只建草稿并回答将执行的动作，不会发给任何人；
    确认无误后用 confirm=True 才会真正对外发送。
    require_mass 已废弃：本工具不走群发，传 True 会直接返回 channel_not_allowed。
    """
    return _dumps(
        service.publish_article(
            title=title, markdown_text=markdown, html=html, digest=digest, cover_path=cover_path,
            lead=lead, palette=palette, theme=theme, author=author, content_source_url=source_url,
            base_dir=base_dir, mode=mode, require_mass=require_mass, confirm=confirm,
        )
    )


@mcp.tool()
def mp_mass_status(msg_id: str) -> str:
    """查询群发送达结果：sent_count / error_count / status(sending|send_success|send_fail)。"""
    return _dumps(service.mass_status(msg_id))


@mcp.tool()
def mp_account_info() -> str:
    """查看账号主体类型与认证状态，判断能否直接群发（未认证账号接口群发会被拒）。"""
    return _dumps(service.account_info())


@mcp.tool()
def mp_delete_draft(media_id: str) -> str:
    """删除指定草稿（清理测试草稿用）。"""
    return _dumps(service.delete_draft(media_id))


@mcp.tool()
def mp_article_to_workflow(source: str, title: str = "", out_dir: str = "") -> str:
    """把文章原文整理成结构化工作流：编号步骤 + 输入/输出 + 分支标注，输出纯文本与 Markdown。

    source 可为文件路径或原文文本；out_dir 非空则同时落盘 .txt/.md。
    """
    res = service.article_to_workflow(source, title=title, out_dir=out_dir)
    plain = res.pop("plain_text")
    return plain + "\n\n--- JSON ---\n" + _dumps(res)


@mcp.tool()
def mp_schedule(time: str = "09:00", action: str = "publish", task_name: str = "WeChatMP-AutoPublish",
                pipeline: str = "", dry_run: bool = True) -> str:
    """步骤4c：注册每日定时任务（Windows 计划任务）。

    注意：涉及自动发布/定时跑，仅在用户明确要求时调用（默认流程到草稿箱为止）。
    action=publish 发布草稿箱最新一篇；action=run 执行 pipeline JSON（含语料/标题）。
    默认 dry_run=True 只回显将执行的命令，确认后再传 dry_run=False 真正注册。
    """
    return _dumps(service.schedule(action=action, time_str=time, task_name=task_name,
                                   config_path=pipeline, dry_run=dry_run))


@mcp.tool()
def mp_workflow_reference() -> str:
    """返回四步工作流的标准操作手册（开头含老规矩：草稿箱即终点，提示词模板、分支判定、排错要点）。"""
    return WORKFLOW_DOC


@mcp.tool()
def mp_member_init() -> str:
    """初始化会员体系（数据目录 + 下载库模板），返回 member 目录与后续步骤。"""
    from .member import cli as member_cli

    return _dumps(member_cli.cmd_init())


@mcp.tool()
def mp_member_check() -> str:
    """校验下载库清单 library.json（id 唯一、类型合法、本地文件存在、网盘提取码是否齐全）。"""
    from .member import cli as member_cli

    return _dumps(member_cli.cmd_check())


@mcp.tool()
def mp_member_stats(days: int = 7) -> str:
    """会员运营统计：总会员/区间新增/活跃/直链发放量/命令数/每日直链上限。"""
    from .member import cli as member_cli

    return _dumps(member_cli.cmd_stats(days=days))


@mcp.tool()
def mp_member_quota(openid: str, history: int = 0) -> str:
    """查询某会员今日直链额度（已用/上限/剩余/重置时间）；history>0 时附带最近 N 天记录。"""
    from .member import cli as member_cli

    return _dumps(member_cli.cmd_quota(openid, history=history))


@mcp.tool()
def mp_member_simulate(text: str, openid: str = "demo-openid") -> str:
    """本地回放一条用户消息，查看系统会回复什么（不调用微信，会真实计入配额）。

    常用：mp_member_simulate(text="我的") 看额度；text="下载 <资源名>" 连发 6 次可验证超限后直链被移除。
    """
    from .member import cli as member_cli

    return _dumps(member_cli.cmd_simulate(text, openid=openid))


WORKFLOW_DOC = """
微信自动化发文工作流（四步）

老规矩（默认约定，先读）
  - 草稿箱即终点：建草稿 + mp_list_drafts 回查验证即止，不发表、不群发、不扫码
  - mp_publish / mp_publish_article / mp_schedule 仅在用户明确要求时调用
  - 同日改稿先建新稿并回查，再删旧稿；原创标记/广告开关只能后台 UI 操作
  - 完整版：mp_rules（或 python -m wechat_mp_mcp rules）

第0步 配置引导（环境没就绪时先跑这个）
  - mp_setup：返回 progress / current_stage / steps[] / next / agents
  - 缺 MCP 注册：mp_setup(write_mcp=True) 写入后重启 IDE
  - 缺凭证：mp_config 保存；连不通：看 current_ip 去后台加白名单
  - 循环调用直到 ok=true

步骤1 获取 AppSecret
  - 微信公众平台 → 设置与开发 → 开发接口管理 → 启用/重置
  - 需管理员微信扫码；AppSecret 仅显示一次
  - 调用 mp_config 保存

步骤2 连接 + 白名单
  - mp_health 检测
  - 分支A：errcode=40164 → 取 current_ip → 基本配置 → IP 白名单 → 保存 → 重测
  - 分支B：直接 connected=true → 进入步骤3

步骤3 生成文章并写入草稿箱
  - 提示词模板：以这段语料为基础，写一篇公众号文章，发布到草稿箱。需要包含：
    1）与内容强相关的封面图；2）适合手机端阅读的公众号排版；
    3）排版风格可以参考公众号上已有的文章；4）内容完整、逻辑清晰。
  - 内部链路：解析语料 → 标题/正文/分节 → 900x500 封面 → HTML 排版 → 上传封面 → 创建草稿
  - 正文本地配图必须先 mp_upload_image 拿到 mmbiz 链接
  - 不满意：直接改 Markdown 后重新 mp_create_draft

步骤4 草稿箱收尾（默认不发布）
  - 默认到此为止：mp_list_drafts 回查确认草稿在，即完成；不发表、不群发、不扫码
  - 分支C：仅当用户明确要求发布/定时 → mp_publish / mp_schedule(action=publish)
  - 分支D：无权限（48001/45028/89501）也不影响默认流程；要发布时只能后台手动处理
"""


def run() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run()
