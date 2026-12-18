"""配置引导：一步步把「解压后的压缩包」带到「Agent 能正常调用公众号工具」。

设计原则
--------
1. **只报事实，不说废话**：每一步都真实检测（Python 版本、依赖、包是否可导入、
   MCP 注册文件里有没有本服务、凭证是否齐全、token 能否拿到），不靠猜。
2. **永远返回「下一步」**：哪怕失败，也给出可直接复制执行的命令或明确的点击路径，
   让 Agent（或用户本人）照着做就能推进，不需要读源码。
3. **分阶段可断点续跑**：任意时刻重复调用都安全（幂等），只补没完成的步骤。
4. **写入 MCP 配置需显式授权**：默认只生成配置片段给人看，写盘要传 write_mcp=True，
   避免 Agent 背着你改用户全局配置。

阶段划分（stage）：
  python      → Python 版本 ≥ 3.9
  deps        → mcp / requests / markdown-it-py / Pillow 可导入
  package     → wechat_mp_mcp 可导入（pip install -e . 是否已做）
  mcp_config  → 用户级 mcp.json 里有 wechat-mp 段（Claude Code / CodeBuddy / Cursor 都兼容）
  credentials → AppID + AppSecret 已保存
  connectivity→ access_token 取到，IP 白名单通过
  ready       → 上面全过，可开始建草稿
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG_DIR, Config

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIN_PY = (3, 9)
REQUIRED_MODULES = {
    "mcp": "mcp",
    "requests": "requests",
    "markdown_it": "markdown-it-py",
    "PIL": "Pillow",
}

STAGE_ORDER = ["python", "deps", "package", "mcp_config", "credentials", "connectivity", "ready"]

STAGE_TITLE = {
    "python": "Python 版本",
    "deps": "依赖包",
    "package": "本项目安装",
    "mcp_config": "MCP 注册",
    "credentials": "公众号凭证",
    "connectivity": "连通性与 IP 白名单",
    "ready": "就绪",
}


# ------------------------------------------------------------------ 各步检测
def _check_python() -> dict[str, Any]:
    ok = sys.version_info[:2] >= MIN_PY
    return {
        "stage": "python",
        "title": STAGE_TITLE["python"],
        "ok": ok,
        "detail": f"当前 {sys.version.split()[0]}，需要 ≥ {MIN_PY[0]}.{MIN_PY[1]}",
        "executable": sys.executable,
        "next": "" if ok else f"安装 Python {MIN_PY[0]}.{MIN_PY[1]}+ 后重跑（https://www.python.org/downloads/）",
    }


def _check_deps() -> dict[str, Any]:
    import importlib.util

    missing = [pkg for mod, pkg in REQUIRED_MODULES.items() if importlib.util.find_spec(mod) is None]
    ok = not missing
    return {
        "stage": "deps",
        "title": STAGE_TITLE["deps"],
        "ok": ok,
        "missing": missing,
        "next": "" if ok else f"{_pip()} install {' '.join(missing)}",
    }


def _pip() -> str:
    return f'"{sys.executable}" -m pip'


def _check_package() -> dict[str, Any]:
    """本项目能否以 `python -m wechat_mp_mcp` 启动。

    注意：这里刻意**不启动子进程**。MCP 服务本身跑在 asyncio 事件循环里，
    再同步起子进程在管道 stdio 环境下会卡住甚至超时误判。改成看两件事：
      1) 包是否已被 pip 装进 site-packages（真正的 `install -e .` 会留下 .pth/egg-link）；
      2) 包解析路径是否落在本项目目录（说明可通过 PYTHONPATH 启动）。
    任一成立即可认为 `-m wechat_mp_mcp` 可用。
    """
    pkg_dir = PROJECT_ROOT / "wechat_mp_mcp"
    installed_path = str(pkg_dir)
    in_site_packages = any(
        str(p).endswith(("site-packages", "dist-packages"))
        for p in map(Path, sys.path)
        if p.exists()
    )
    try:
        import importlib.util

        spec = importlib.util.find_spec("wechat_mp_mcp")
        resolved = Path(spec.origin).resolve().parent if spec and spec.origin else None
    except Exception:  # noqa: BLE001
        resolved = None
    in_project = bool(resolved) and resolved == pkg_dir.resolve()
    py_path_has_root = str(PROJECT_ROOT) in [str(Path(p)) for p in sys.path if p]

    ok = bool(resolved) and (in_project or in_site_packages or py_path_has_root)
    if resolved:
        installed_path = str(resolved)
    return {
        "stage": "package",
        "title": STAGE_TITLE["package"],
        "ok": ok,
        "project_root": str(PROJECT_ROOT),
        "installed_path": installed_path,
        "executable": sys.executable,
        "next": "" if ok else (
            f'cd "{PROJECT_ROOT}" && {_pip()} install -e .'
            "（装完若 MCP 仍找不到包，在 mcp.json 的 env 里加 "
            f'"PYTHONPATH": "{PROJECT_ROOT}"）'
        ),
    }


def mcp_config_targets() -> list[Path]:
    """候选的 MCP 配置文件（存在优先，不存在给出建议路径）。"""
    home = Path.home()
    candidates = [
        home / ".codebuddy" / "mcp.json",
        home / ".claude" / "claude_desktop_config.json",
        home / ".cursor" / "mcp.json",
        home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json",
    ]
    return candidates


def build_mcp_entry() -> dict[str, Any]:
    """生成与本机路径匹配的 wechat-mp 服务条目。"""
    return {
        "type": "stdio",
        "command": sys.executable or "python",
        "args": ["-m", "wechat_mp_mcp", "serve"],
        "env": {
            "PYTHONPATH": str(PROJECT_ROOT),
            "PYTHONIOENCODING": "utf-8",
            "WECHAT_MP_DIR": str(DEFAULT_CONFIG_DIR),
        },
    }


def _entry_matches(entry: dict[str, Any]) -> bool:
    if not isinstance(entry, dict):
        return False
    args = entry.get("args") or []
    return "-m" in args and "wechat_mp_mcp" in args


def _check_mcp_config() -> dict[str, Any]:
    found: list[str] = []
    for path in mcp_config_targets():
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            found.append(f"{path}（存在但无法解析）")
            continue
        servers = data.get("mcpServers") or data.get("mcp_servers") or {}
        if any(_entry_matches(v) for v in servers.values()):
            found.append(str(path))
    ok = bool(found)
    return {
        "stage": "mcp_config",
        "title": STAGE_TITLE["mcp_config"],
        "ok": ok,
        "registered_in": found,
        "next": "" if ok else (
            "把下面这份配置合并进你的 MCP 配置文件（CodeBuddy/Claude/Cursor 均可），"
            "或直接调用 mp_setup(write_mcp=True) 让我写入：\n"
            + json.dumps({"mcpServers": {"wechat-mp": build_mcp_entry()}}, ensure_ascii=False, indent=2)
            + "\n写好后重启 IDE，新会话里应能看到 mp_* 工具。"
        ),
    }


def _check_credentials() -> dict[str, Any]:
    cfg = Config.load()
    info = cfg.public()
    ok = bool(info["app_id_set"] and info["app_secret_set"])
    data = {
        "stage": "credentials",
        "title": STAGE_TITLE["credentials"],
        "ok": ok,
        "app_id": info["app_id"],
        "app_secret_set": info["app_secret_set"],
        "config_file": info["config_file"],
        "next": "" if ok else (
            "1) 打开 https://mp.weixin.qq.com → 设置与开发 → 开发接口管理，"
            "复制 AppID，重置/启用 AppSecret（只完整显示一次，立刻保存）\n"
            "2) 调用 mp_config(app_id=..., app_secret=...) 保存"
        ),
    }
    return data


def _check_connectivity() -> dict[str, Any]:
    from . import service

    res = service.health(probe=False)
    ok = bool(res.get("connected"))
    out: dict[str, Any] = {
        "stage": "connectivity",
        "title": STAGE_TITLE["connectivity"],
        "ok": ok,
        "latency_ms": res.get("latency_ms"),
    }
    if not ok:
        out["errcode"] = res.get("errcode")
        out["current_ip"] = res.get("current_ip")
        out["how_to_fix"] = res.get("how_to_fix") or [
            f"检查 AppID/AppSecret 是否正确；errcode={res.get('errcode')}（{res.get('detail') or res.get('error')}）"
        ]
        out["next"] = (
            "把 current_ip 加入 IP 白名单：https://mp.weixin.qq.com → 设置与开发 → 基本配置 → IP 白名单，"
            "保存后再执行 mp_health"
            if res.get("need_ip_whitelist")
            else "根据 how_to_fix 处理后重试 mp_health"
        )
    return out


# ------------------------------------------------------------------ 写入 MCP 配置
def register_mcp(path: str | Path | None = None) -> dict[str, Any]:
    """把 wechat-mp 段合并进指定（或第一个存在的）MCP 配置文件。"""
    target = Path(path) if path else _pick_existing_config()
    if target is None:
        return {
            "ok": False,
            "error": "no_target",
            "detail": "没找到现成的 MCP 配置文件，请先用 path 参数指定",
            "candidates": [str(p) for p in mcp_config_targets()],
        }
    data: dict[str, Any] = {}
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"ok": False, "error": "bad_json", "detail": f"{target} 不是合法 JSON，未改动"}
    key = "mcpServers" if "mcpServers" in data or "mcp_servers" not in data else "mcp_servers"
    servers = data.setdefault(key, {})
    existed = "wechat-mp" in servers
    servers["wechat-mp"] = build_mcp_entry()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "written_to": str(target),
        "overwrote": existed,
        "restart_required": True,
        "next": "重启 IDE / MCP 客户端后，新会话即可看到 mp_* 工具。",
    }


def _pick_existing_config() -> Path | None:
    for path in mcp_config_targets():
        if path.exists():
            return path
    return None


# ------------------------------------------------------------------ 主入口
def _first_blocking(results: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in results:
        if not item["ok"]:
            return item
    return None


def run(*, write_mcp: bool = False, mcp_path: str = "", verify: bool = True) -> dict[str, Any]:
    """跑全量自检并返回结构化引导结果。

    write_mcp=True 时会顺带把 wechat-mp 段写进 MCP 配置（这就是「配置好连接」那一步）。
    """
    results = [_check_python(), _check_deps(), _check_package(), _check_mcp_config(), _check_credentials()]
    if verify:
        results.append(_check_connectivity())

    write_result: dict[str, Any] | None = None
    if write_mcp:
        write_result = register_mcp(mcp_path or None)
        # 写完重新评估 mcp_config 这一步，保证返回的状态是写后的真实状态
        results[3] = _check_mcp_config()

    blocking = _first_blocking(results)
    done_count = sum(1 for r in results if r["ok"])

    out: dict[str, Any] = {
        "ok": blocking is None,
        "progress": f"{done_count}/{len(results)} 步已就绪",
        "current_stage": blocking["stage"] if blocking else "ready",
        "steps": results,
        "next": blocking["next"] if blocking else (
            "全部就绪。可以开始：先看老规矩（mp_rules），把文章语料交给 Agent，"
            "调用 mp_create_draft 建草稿并用 mp_list_drafts 回查；本工作流默认到草稿箱为止，不发表、不群发。"
        ),
        "config_dir": str(DEFAULT_CONFIG_DIR),
        "project_root": str(PROJECT_ROOT),
        "agents": _agent_hints(blocking),
    }
    if write_result is not None:
        out["mcp_write"] = write_result
    return out


def _agent_hints(blocking: dict[str, Any] | None) -> str:
    """给 Agent 看的「接下来怎么说/怎么调」提示词。"""
    if blocking is None:
        return (
            "用户已完成配置。先看老规矩 mp_rules（草稿箱即终点，不发表不群发）。收到语料后执行："
            "mp_create_draft(title=..., markdown=...) 建草稿，再用 mp_list_drafts 回查即止；"
            "需要封面先 mp_generate_cover；正文配图先 mp_upload_image 换 mmbiz 链接。"
        )
    stage = blocking["stage"]
    table = {
        "python": "请用户安装 Python 3.9+ 并重开终端，然后重新执行 setup。",
        "deps": "直接执行 blocking 的 next 命令安装依赖（需用户同意联网）。",
        "package": "执行 blocking 的 next 命令（pip install -e .）。",
        "mcp_config": "调用 mp_setup(write_mcp=True) 写配置，写完后让用户重启 IDE 并开新会话。",
        "credentials": "请用户按 next 的路径取 AppID/AppSecret，拿到后调用 mp_config 保存。",
        "connectivity": "把 current_ip 告诉用户去后台加白名单，保存后重跑 mp_setup。",
    }
    hint = table.get(stage, "按 blocking.next 处理。")
    return hint + " 完成后先看老规矩 mp_rules（草稿箱即终点，不发表不群发）。"
