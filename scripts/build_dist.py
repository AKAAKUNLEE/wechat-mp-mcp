"""打包脱敏分发包：scripts/build_dist.py

读取 pyproject.toml 的版本号，把运行所需源码、测试与文档打成
dist/wechat-mp-mcp-<version>.zip（顶层目录 wechat-mp-mcp/）。
排除：out/、缓存、.git、dist/、脚本自身以外的临时产物。
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "wechat-mp-mcp"

EXCLUDE_DIRS = {
    "__pycache__", ".pytest_cache", ".git", ".venv", "venv", "out", "dist",
    ".idea", ".vscode", "build", ".eggs",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".zwc"}
EXCLUDE_NAMES = {".DS_Store", "Thumbs.db", "nul"}

INCLUDE_TOP_FILES = [
    "README.md",
    "WORKFLOW.md",
    "MEMBER.md",
    "脱敏说明.md",
    "LICENSE",
    "pyproject.toml",
    "mcp.config.example.json",
    ".gitignore",
]


def read_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("pyproject.toml 中找不到 version")
    return m.group(1)


def collect_files() -> list[Path]:
    files: list[Path] = []
    for name in INCLUDE_TOP_FILES:
        p = ROOT / name
        if p.is_file():
            files.append(p)
        elif name != "LICENSE":
            print(f"[warn] 缺少顶层文件 {name}", file=sys.stderr)
    for sub in ("wechat_mp_mcp", "tests", "scripts"):
        base = ROOT / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(ROOT).parts
            if any(part in EXCLUDE_DIRS for part in rel_parts):
                continue
            if p.suffix in EXCLUDE_SUFFIXES or p.name in EXCLUDE_NAMES:
                continue
            files.append(p)
    return files


def build(version: str | None = None) -> Path:
    version = version or read_version()
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(exist_ok=True)
    out_zip = dist_dir / f"{TOP}-{version}.zip"
    files = collect_files()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in files:
            rel = p.relative_to(ROOT).as_posix()
            z.write(p, f"{TOP}/{rel}")
    print(f"{out_zip}  ({len(files)} files, {out_zip.stat().st_size} bytes)")
    return out_zip


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else None)
