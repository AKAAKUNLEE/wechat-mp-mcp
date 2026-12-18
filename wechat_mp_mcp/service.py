"""四步工作流编排。

步骤1 取凭证 → 步骤2 连接 + 白名单 → 步骤3 生成文章写草稿 → 步骤4 定时发布。
每个函数返回可直接展示给用户的 dict，失败时带 next_step 而非抛栈。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from . import cover as cover_mod
from . import render, workflow
from .config import Config, ConfigError
from .wechat_api import WeChatAPIError, WeChatClient, diagnose_error

MEDIA_DIR = Path.home() / ".wechat-mp" / "media"


def _client(cfg: Config) -> WeChatClient:
    app_id, app_secret = cfg.require_credentials()
    return WeChatClient(app_id, app_secret, cache_dir=cfg.config_dir)


def _err(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, WeChatAPIError):
        return diagnose_error(exc)
    if isinstance(exc, ConfigError):
        return {"ok": False, "error": "config", "detail": str(exc)}
    return {"ok": False, "error": type(exc).__name__, "detail": str(exc)}


# ---------------------------------------------------------------- 步骤 1
def config_status() -> dict[str, Any]:
    cfg = Config.load()
    info = cfg.public()
    info["ok"] = bool(info["app_id_set"] and info["app_secret_set"])
    info["next_step"] = (
        "凭证已就绪，下一步执行 mp_health 检测连通性。"
        if info["ok"]
        else "微信公众平台 → 设置与开发 → 开发接口管理 → 重置/启用 AppSecret（只显示一次），"
             "然后执行 python -m wechat_mp_mcp config --app-id ... --app-secret ..."
    )
    return info


def save_config(app_id: str, app_secret: str, *, author: str = "", source_url: str = "") -> dict[str, Any]:
    cfg = Config.load()
    if app_id:
        cfg.app_id = app_id.strip()
    if app_secret:
        cfg.app_secret = app_secret.strip()
    if author:
        cfg.author = author
    if source_url:
        cfg.source_url = source_url
    path = cfg.save()
    info = cfg.public()
    info["ok"] = True
    info["saved_to"] = str(path)
    info["next_step"] = "执行 mp_health 检测连通性与 IP 白名单。"
    return info


# ---------------------------------------------------------------- 步骤 2
def health(*, probe: bool = True) -> dict[str, Any]:
    cfg = Config.load()
    try:
        client = _client(cfg)
        t0 = time.time()
        client.get_access_token()
        latency_ms = int((time.time() - t0) * 1000)
    except Exception as exc:  # 需要把 40164 转成“去加白名单”的可执行提示
        result = _err(exc)
        result["step"] = "connect"
        result["connected"] = False
        if result.get("need_ip_whitelist"):
            result["how_to_fix"] = [
                "1. 复制上面 current_ip",
                "2. 打开 https://mp.weixin.qq.com → 设置与开发 → 基本配置 → IP 白名单",
                "3. 粘贴 IP 并保存（注意需要管理员/开发者权限）",
                "4. 重新执行 mp_health 确认 connected=true",
            ]
        return result

    result: dict[str, Any] = {
        "ok": True,
        "connected": True,
        "step": "connect",
        "latency_ms": latency_ms,
        "app_id": cfg.public()["app_id"],
        "token_cached": (cfg.config_dir / "token_cache.json").exists(),
    }
    if probe:
        try:
            result["capabilities"] = client.probe_capabilities()
            result["can_publish_auto"] = bool(
                result["capabilities"].get("freepublish", {}).get("available")
            )
        except Exception as exc:
            result["capabilities_error"] = str(exc)
    result["next_step"] = (
        "可以自动发布（发布接口可用）。"
        if result.get("can_publish_auto")
        else "连接已成功；若发布接口未授权，只能写入草稿箱后到后台手动群发（步骤3→4 的权限分支）。"
    )
    return result


# ---------------------------------------------------------------- 步骤 3
def make_cover(title: str, *, subtitle: str = "", palette: str = "deep_tech", tag: str = "",
               out_path: str = "") -> dict[str, Any]:
    fname = out_path or str(MEDIA_DIR / f"cover_{int(time.time())}_{cover_mod.sanitize_filename(title, 20)}.jpg")
    try:
        return cover_mod.make_cover(title, fname, subtitle=subtitle, palette=palette, tag=tag)
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "detail": str(exc)}


def upload_image(path: str, *, as_cover: bool = False) -> dict[str, Any]:
    cfg = Config.load()
    try:
        client = _client(cfg)
        info = cover_mod.check_image(path)
        res = client.upload_thumb(path) if as_cover else client.upload_image(path)
        res["check"] = info
        return res
    except Exception as exc:
        return _err(exc)


def render_article(markdown_text: str, *, theme: str = "default") -> dict[str, Any]:
    """只做排版（不联网）。本地图片会被标记为待上传。"""
    try:
        res = render.markdown_to_html(render.read_source(markdown_text), theme=theme)
        res["ok"] = True
        res["next_step"] = (
            "存在未解析的本地图片，发布前用 mp_upload_image 上传并把返回 url 写回 Markdown，"
            "或直接调用 mp_create_draft（会自动上传）。"
            if res["unresolved_images"] else "可直接进入 mp_create_draft。"
        )
        return res
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "detail": str(exc)}


def create_draft(
    *,
    title: str,
    markdown_text: str = "",
    html: str = "",
    html_path: str = "",
    digest: str = "",
    cover_path: str = "",
    lead: str = "",
    palette: str = "deep_tech",
    theme: str = "default",
    author: str = "",
    content_source_url: str = "",
    base_dir: str = "",
    open_comment: bool = False,
) -> dict[str, Any]:
    """完整链路：本地图上传 → 排版 → 封面（缺省则生成）→ 上传封面 → 建草稿。

    html_path 用于传长正文：MCP 参数在长文本上会被传输层截断，
    这里改为服务端自己从文件读整篇 HTML，避免正文被吞。
    """
    cfg = Config.load()
    try:
        client = _client(cfg)
    except Exception as exc:
        return _err(exc)

    base = Path(base_dir) if base_dir else Path.cwd()

    if html_path:
        hp = Path(html_path)
        if not hp.is_absolute():
            hp = base / html_path
        if not hp.exists():
            return {"ok": False, "error": "html_path_missing", "detail": f"找不到正文文件：{hp}"}
        html = hp.read_text(encoding="utf-8")
        if not base_dir:
            base = hp.parent

    uploaded: list[dict] = []
    failed: list[dict] = []

    def resolver(src: str) -> dict:
        p = Path(src)
        if not p.is_absolute():
            p = base / src
        if not p.exists():
            return {"path": str(p), "url": "", "reason": "文件不存在"}
        try:
            res = client.upload_image(p, permanent=True)
            uploaded.append({"src": src, "url": res.get("url", ""), "media_id": res.get("media_id")})
            return {"path": str(p), "url": res.get("url", ""), "media_id": res.get("media_id")}
        except Exception as exc:
            failed.append({"src": src, "error": str(exc)})
            return {"path": str(p), "url": "", "reason": str(exc)}

    if markdown_text:
        md_src = render.read_source(markdown_text)
        if lead:
            md_src = f"{lead.strip()}\n\n{md_src}"
        rendered = render.markdown_to_html(md_src, theme=theme, image_resolver=resolver)
        body_html = rendered["html"]
    elif html and "<img" in html:
        # 直接给的 HTML（日报贴图稿这种）也要走图片解析，否则本地图会以原样提交成破图
        rendered = render.markdown_to_html(html, theme=theme, image_resolver=resolver)
        body_html = rendered["html"]
    else:
        body_html = html
        rendered = {"unresolved_images": [], "length": len(html)}

    if len(body_html.strip()) < 20:
        return {"ok": False, "error": "empty_content", "detail": "正文为空或过短，未提交草稿。"}

    # 封面：优先用户提供，否则按标题自动生成
    if cover_path:
        cov_path = str(Path(cover_path) if Path(cover_path).is_absolute() else base / cover_path)
        cover_info = {"ok": True, "path": cov_path, "source": "user"}
    else:
        cov_path = str(MEDIA_DIR / f"cover_{int(time.time())}.jpg")
        cover_info = cover_mod.make_cover(title, cov_path, palette=palette)
        cover_info["source"] = "generated"

    try:
        thumb = client.upload_thumb(cover_info["path"])
    except Exception as exc:
        out = _err(exc)
        out["cover"] = cover_info
        out["note"] = "封面上传失败，草稿未创建。"
        return out

    built = render.build_article(
        title=title,
        html=body_html,
        digest=digest or _auto_digest(body_html),
        thumb_media_id=thumb["media_id"],
        author=author or cfg.author,
        content_source_url=content_source_url or cfg.source_url,
        need_open_comment=1 if open_comment else 0,
    )
    if not built["ok"]:
        return {"ok": False, "error": "validation", "warnings": built["warnings"], "article_preview": {
            "title": title, "digest_len": len(built["article"]["digest"]), "html_len": len(body_html)}}

    try:
        res = client.add_draft([built["article"]])
    except Exception as exc:
        out = _err(exc)
        out["article"] = {"title": title, "html_len": len(body_html)}
        return out

    return {
        "ok": True,
        "step": "draft",
        "media_id": res["media_id"],
        "title": title,
        "html_len": len(body_html),
        "cover": {"path": cover_info["path"], "media_id": thumb["media_id"], "source": cover_info.get("source")},
        "images_uploaded": uploaded,
        "images_failed": failed,
        "unresolved_images": rendered.get("unresolved_images", []),
        "next_step": "默认到此为止：用 mp_list_drafts 回查草稿已在草稿箱，到公众号后台草稿箱预览即可；本流程不发表、不群发（仅当用户明确要求时才调用 mp_publish）；不满意则调整 Markdown 后重新 mp_create_draft，回查后再删旧稿。",
    }


def _auto_digest(html: str, limit: int = 100) -> str:
    import re

    text = re.sub(r"<[^>]+>", "", html)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


# ---------------------------------------------------------------- 步骤 4
def publish(media_id: str, *, mode: str = "auto", tag_id: int | None = None,
            confirm: bool = False, notify: bool = True, scan_wait: int = 0) -> dict[str, Any]:
    """发布草稿。**仅在用户明确要求时才调用**（默认终点是草稿箱，不发表）。**不走群发**：mass 通道在入口直接拒绝（本工具只用非群发通道）。

    mode:
      auto        —— 自动选择：优先 freepublish（不占群发次数），不可用则退到 ui（后台 UI 发表）
      freepublish —— 走发布接口（需要平台开放权限）
      ui          —— 浏览器打开后台编辑页点「发表」，绕过 48021（需已扫码登录过）
      preview     —— 只发预览（不占次数），需传 openid
      status      —— 查询群发/发布结果，media_id 位置传 msg_id / publish_id
    """
    if mode == "mass":
        return {"ok": False, "error": "channel_not_allowed",
                "detail": "本工具不走群发（mass）；可用 auto / freepublish / ui / preview / status。"}
    cfg = Config.load()
    try:
        if mode == "ui":
            from .ui_publish import publish_via_ui

            return publish_via_ui(media_id, confirm=confirm, notify=notify, scan_wait=scan_wait)
        client = _client(cfg)
        if mode == "status":
            return client.mass_status(media_id)
        if mode == "preview":
            if not tag_id:
                return {"ok": False, "error": "missing_openid",
                        "detail": "preview 模式需要传 openid（mp_publish 的 tag_id 参数位置填 openid）"}
            return client.mass_preview(media_id, str(tag_id))
        if mode == "freepublish":
            return client.publish(media_id)

        # auto：先试 freepublish，未授权再退后台 UI 发表
        try:
            res = client.publish(media_id)
            res["chosen"] = "freepublish"
            return res
        except WeChatAPIError as exc:
            if exc.errcode not in WeChatClient.NO_PERMISSION_CODES:
                raise
            from .ui_publish import publish_via_ui

            res = publish_via_ui(media_id, confirm=confirm, notify=notify, scan_wait=scan_wait)
            res["chosen"] = "ui"
            res["fallback_reason"] = f"freepublish 不可用（{exc.errcode}），已自动改用后台 UI 发表"
            return res
    except Exception as exc:
        out = _err(exc)
        out["mode"] = mode
        if out.get("errcode") in WeChatClient.NO_PERMISSION_CODES:
            out["fallback"] = (
                "该账号无发布接口权限：用 mode='ui' 走后台 UI 发表（需先登录一次），"
                "或完成微信认证后使用 freepublish。"
            )
        return out


def list_drafts(count: int = 20, offset: int = 0) -> dict[str, Any]:
    cfg = Config.load()
    try:
        return _client(cfg).list_drafts(offset=offset, count=count)
    except Exception as exc:
        return _err(exc)


def delete_draft(media_id: str) -> dict[str, Any]:
    cfg = Config.load()
    try:
        return _client(cfg).delete_draft(media_id)
    except Exception as exc:
        return _err(exc)


# ---------------------------------------------------------------- 辅助：文章 → 工作流
def article_to_workflow(raw_text: str, *, title: str = "", out_dir: str = "") -> dict[str, Any]:
    flow = workflow.extract_workflow(render.read_source(raw_text), title_hint=title)
    if out_dir:
        safe = cover_mod.sanitize_filename(flow["title"], 30)
        flow["artifacts"] = workflow.save(flow, out_dir, safe)
    flow["plain_text"] = workflow.to_plain_text(flow)
    flow["markdown"] = workflow.to_markdown(flow)
    return flow


# ---------------------------------------------------------------- 定时任务
def schedule(
    *,
    action: str = "publish",
    time_str: str = "09:00",
    task_name: str = "WeChatMP-AutoPublish",
    config_path: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """通过 Windows 计划任务注册每日自动执行。

    仅在用户明确要求定时发布时才调用；默认老规矩是草稿箱即终点（schedule-daily 默认 channel=draft）。

    action:
      - publish : 发布草稿箱中最新一篇草稿
      - run     : 执行一个 JSON 流水线文件（含语料/标题/封面等）
    """
    import subprocess
    import sys

    cfg_file = config_path or str(Path.cwd() / "pipeline.json")
    pkg_root = str(Path(__file__).resolve().parent.parent)
    if action == "run":
        cmd_line = (
            f'"{sys.executable}" -c "import sys;sys.path.insert(0,r\'{pkg_root}\');'
            f'from wechat_mp_mcp.cli import main;main([\'run\',r\'{cfg_file}\'])"'
        )
    else:
        cmd_line = (
            f'"{sys.executable}" -c "import sys;sys.path.insert(0,r\'{pkg_root}\');'
            f'from wechat_mp_mcp.cli import main;main([\'publish-latest\'])"'
        )

    if dry_run:
        return {"ok": True, "dry_run": True, "would_run": cmd_line, "time": time_str, "task_name": task_name}

    if sys.platform != "win32":
        return {"ok": False, "error": "unsupported", "detail": "自动注册目前仅实现 Windows 计划任务；其他系统请用 cron 调用 CLI 命令。", "command": cmd_line}

    # 用 XML 注册可避免 schtasks /TR 的引号被吞
    xml = _task_xml(task_name, time_str, cmd_line, pkg_root)
    xml_path = Path.home() / ".wechat-mp" / f"{task_name}.xml"
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_text(xml, encoding="utf-16")
    proc = subprocess.run(
        ["schtasks", "/Create", "/TN", task_name, "/XML", str(xml_path), "/F"],
        capture_output=True, text=True, encoding="utf-8", errors="ignore",
    )
    ok = proc.returncode == 0
    return {
        "ok": ok,
        "task_name": task_name,
        "time": time_str,
        "command": cmd_line,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
        "next_step": "用 schtasks /Query /TN <名称> 确认；删除用 schtasks /Delete /TN <名称> /F。",
    }


def _task_xml(name: str, time_str: str, command: str, workdir: str,
              *, exe: str = "") -> str:
    """生成任务 XML。

    exe 给定时直接 Exec 该程序（<Command> 是完整路径、<Arguments> 是其余参数），
    不再套 cmd.exe —— 程序路径含空格（如 D:\\Program Files\\...）时套 cmd 会把命令撕开。
    旧式调用（只传 command + workdir）保留 cmd.exe /c，兼容既有测试。
    """
    hh, mm = (time_str.split(":") + ["00"])[:2]
    escaped_cmd = (
        command.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )
    if exe:
        escaped_exe = exe.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    else:
        escaped_exe = "cmd.exe"
        escaped_cmd = "/c " + escaped_cmd
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>WeChat MP auto publish</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{int(hh):02d}:{int(mm):02d}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>{escaped_exe}</Command>
      <Arguments>{escaped_cmd}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
</Task>
"""


def publish_latest_draft(*, mode: str = "auto", tag_id: int | None = None,
                         confirm: bool = False) -> dict[str, Any]:
    drafts = list_drafts(count=1)
    if not drafts.get("ok") or not drafts.get("items"):
        return {"ok": False, "error": "no_draft", "detail": "草稿箱为空，无法自动发布。", "raw": drafts}
    newest = drafts["items"][0]
    res = publish(newest["media_id"], mode=mode, tag_id=tag_id, confirm=confirm)
    res["draft_title"] = newest.get("title")
    return res


def publish_article(
    *,
    title: str,
    markdown_text: str = "",
    html: str = "",
    digest: str = "",
    cover_path: str = "",
    lead: str = "",
    palette: str = "deep_tech",
    theme: str = "default",
    author: str = "",
    content_source_url: str = "",
    base_dir: str = "",
    mode: str = "auto",
    require_mass: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """一步到位：写草稿 → 直接发布（不再需要人工去后台点群发）。

    仅在用户明确要求发表时才调用；默认老规矩是草稿箱即终点（用 mp_create_draft + mp_list_drafts）。
    安全设计：真正对外发送前必须 confirm=True，否则只建草稿并返回将要执行的动作，
    避免误把测试内容推送给全部粉丝。require_mass 已废弃：本工具不走群发，传 True 会被忽略。
    """
    if require_mass:
        return {"ok": False, "error": "channel_not_allowed",
                "detail": "本工具不走群发（require_mass 已废弃）；请用 mode=auto / freepublish / ui。"}
    draft = create_draft(
        title=title, markdown_text=markdown_text, html=html, digest=digest,
        cover_path=cover_path, lead=lead, palette=palette, theme=theme, author=author,
        content_source_url=content_source_url, base_dir=base_dir,
    )
    if not draft.get("ok"):
        return {"ok": False, "stage": "draft", "detail": draft}

    result: dict[str, Any] = {"ok": False, "stage": "draft", "media_id": draft["media_id"],
                              "title": title, "draft": {
                                  "media_id": draft["media_id"],
                                  "cover": draft.get("cover"),
                                  "html_len": draft.get("html_len"),
                              }}
    if not confirm:
        result["need_confirm"] = True
        result["next_step"] = (
            f"草稿已建好（media_id={draft['media_id']}）。确认要推送给粉丝后，"
            "用 confirm=True 重新调用，或执行 mp_publish（mode=ui / auto）。"
        )
        return result

    # 个人未认证号没有 freepublish 权限，auto 会自然回落到 ui（后台点发表）
    pub = publish(draft["media_id"], mode=mode, confirm=True)
    result["stage"] = "published" if pub.get("ok") else "publish_failed"
    result["ok"] = bool(pub.get("ok"))
    result["publish"] = pub
    if pub.get("ok"):
        result["next_step"] = (
            "已提交发表。到「发表记录」核对送达情况，或用 mp_mass_status 查询群发状态。"
        )
    return result


def mass_status(msg_id: str) -> dict[str, Any]:
    cfg = Config.load()
    try:
        return _client(cfg).mass_status(msg_id)
    except Exception as exc:
        return _err(exc)


def account_info() -> dict[str, Any]:
    cfg = Config.load()
    try:
        info = _client(cfg).account_info()
        verified = info.get("verified")
        info["can_mass_send"] = bool(verified)
        info["quota_hint"] = (
            "认证后群发额度按账号类型计算（订阅号每天 1 次，服务号每月 4 次）；"
            "未认证账号无法通过接口群发。"
        )
        if not verified:
            info["next_step"] = (
                "当前账号未认证（qualification_verify=false），接口群发会被拒。"
                "需在「设置与开发 → 微信认证」完成认证（每年 300 元审核费，个体/企业主体）。"
            )
        return info
    except Exception as exc:
        return _err(exc)


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)
