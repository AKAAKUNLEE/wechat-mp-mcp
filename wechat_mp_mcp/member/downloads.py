"""下载库：资源清单、关键词匹配、直链与非直链下载方式的产出。

直链（direct）    用户点一下直接下载：本地文件 / 对象存储签名链接 / 固定 CDN 链接。
非直链（indirect）需要再走一步：网盘分享 + 提取码、公众号自动回复关键词、说明页等。
超限后只下发 indirect 部分，直链一律剔除。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

DIRECT_TYPES = {"local", "signed", "url"}
INDIRECT_TYPES = {"pan", "keyword", "page"}

TYPE_LABELS = {
    "local": "直接下载",
    "signed": "限时直链",
    "url": "直链下载",
    "pan": "网盘下载（需提取码）",
    "keyword": "公众号回复关键词获取",
    "page": "查看获取说明",
}


class LinkEngine(Protocol):
    """直链引擎：把资源转成「可下发的链接」。生产环境可换成对象存储私有桶 + 签名。"""

    def direct_url(self, item: dict[str, Any], method: dict[str, Any], openid: str) -> str: ...

    def harden_url(self, url: str, openid: str, *, item_id: str = "") -> str: ...


class SqliteLinkEngine:
    """本地文件引擎：直链指向本服务 /f/<token>，访问时二次校验会员身份与当日额度。"""

    def __init__(self, public_base_url: str, links_file: Path, ttl_seconds: int = 86400):
        self.public_base_url = public_base_url.rstrip("/")
        self.links_file = Path(links_file)
        self.ttl_seconds = ttl_seconds

    def direct_url(self, item: dict[str, Any], method: dict[str, Any], openid: str) -> str:
        from .links import issue

        token = issue(self.links_file, openid=openid, item_id=item["id"], path=method.get("path", ""),
                      ttl_seconds=self.ttl_seconds)
        return f"{self.public_base_url}/f/{token}"

    def harden_url(self, url: str, openid: str, *, item_id: str = "") -> str:
        """本地引擎没有对象存储签名能力，固定链接原样下发。"""
        return url


class StaticUrlEngine:
    """固定链接引擎：method.url 直接透传（对象存储/CDN 公开或长期签名链接）。"""

    def direct_url(self, item: dict[str, Any], method: dict[str, Any], openid: str) -> str:
        return str(method.get("url") or "")

    def harden_url(self, url: str, openid: str, *, item_id: str = "") -> str:
        return url


@dataclass
class DownloadMethod:
    type: str
    label: str
    url: str = ""
    path: str = ""
    code: str = ""
    keyword: str = ""
    note: str = ""
    file_name: str = ""

    @property
    def is_direct(self) -> bool:
        return self.type in DIRECT_TYPES

    def render(self, *, with_url: bool) -> dict[str, Any]:
        data = {"type": self.type, "label": self.label, "note": self.note, "file_name": self.file_name}
        if not with_url:
            return data
        if self.is_direct:
            data["url"] = self.url
        else:
            if self.url:
                data["url"] = self.url
            if self.code:
                data["code"] = self.code
            if self.keyword:
                data["keyword"] = self.keyword
        return data


@dataclass
class LibraryItem:
    id: str
    title: str
    aliases: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    intro: str = ""
    methods: list[DownloadMethod] = field(default_factory=list)
    enabled: bool = True

    def direct_methods(self) -> list[DownloadMethod]:
        return [m for m in self.methods if m.is_direct]

    def indirect_methods(self) -> list[DownloadMethod]:
        return [m for m in self.methods if not m.is_direct]

    def to_public(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "intro": self.intro, "tags": list(self.tags)}


@dataclass
class Library:
    key: str
    title: str
    help_text: str
    aliases: tuple[str, ...] = ()
    items: list[LibraryItem] = field(default_factory=list)

    def enabled_items(self) -> list[LibraryItem]:
        return [i for i in self.items if i.enabled]

    def find(self, query: str) -> LibraryItem | None:
        q = _norm(query)
        if not q:
            return None
        for item in self.enabled_items():
            if q == _norm(item.id) or q == _norm(item.title):
                return item
        for item in self.enabled_items():
            if any(q == _norm(a) for a in item.aliases):
                return item
        for item in self.enabled_items():
            if q in _norm(item.title) or any(q in _norm(a) for a in item.aliases) or q in _norm(item.id):
                return item
        return None


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").lower())


class LibraryStore:
    def __init__(self, file: Path):
        self.file = Path(file)

    def load(self) -> dict[str, Library]:
        if not self.file.exists():
            return {}
        data = json.loads(self.file.read_text(encoding="utf-8"))
        libraries: dict[str, Library] = {}
        for key, raw in (data.get("libraries") or {}).items():
            items = []
            for it in raw.get("items", []):
                methods = [
                    DownloadMethod(
                        type=m.get("type", "url"),
                        label=m.get("label") or TYPE_LABELS.get(m.get("type", "url"), "下载"),
                        url=m.get("url", ""),
                        path=m.get("path", ""),
                        code=m.get("code", ""),
                        keyword=m.get("keyword", ""),
                        note=m.get("note", ""),
                        file_name=m.get("file_name") or Path(m.get("path", "")).name,
                    )
                    for m in it.get("methods", [])
                ]
                items.append(
                    LibraryItem(
                        id=str(it["id"]),
                        title=it.get("title") or it["id"],
                        aliases=tuple(it.get("aliases", [])),
                        tags=tuple(it.get("tags", [])),
                        intro=it.get("intro", ""),
                        methods=methods,
                        enabled=bool(it.get("enabled", True)),
                    )
                )
            libraries[key] = Library(
                key=key,
                title=raw.get("title", key),
                help_text=raw.get("help_text", ""),
                aliases=tuple(raw.get("aliases", [])),
                items=items,
            )
        return libraries

    def get(self, key: str) -> Library | None:
        return self.load().get(key)

    def default_key(self) -> str:
        libs = self.load()
        if not libs:
            return ""
        return "default" if "default" in libs else next(iter(libs))

    def resolve(self, alias: str) -> Library | None:
        alias_n = _norm(alias)
        libs = self.load()
        if not alias_n:
            return libs.get("default") or (next(iter(libs.values())) if libs else None)
        for key, lib in libs.items():
            if alias_n == _norm(key) or alias_n in {_norm(a) for a in lib.aliases}:
                return lib
        return None


def make_engine(cfg: Any, public_base_url: str) -> LinkEngine:
    if cfg.link_engine == "static":
        return StaticUrlEngine()
    return SqliteLinkEngine(public_base_url, cfg.links_file)


def validate_library_file(file: Path) -> dict[str, Any]:
    """CLI 用：检查清单合法性（id 唯一、method 类型合法、本地文件存在）。"""
    store = LibraryStore(file)
    libs = store.load()
    errors: list[str] = []
    warnings: list[str] = []
    ids: set[str] = set()
    for key, lib in libs.items():
        for item in lib.items:
            if item.id in ids:
                errors.append(f"资源 id 重复：{item.id}")
            ids.add(item.id)
            if not item.methods:
                warnings.append(f"{key}/{item.id} 没有任何下载方式")
            for m in item.methods:
                if m.type not in DIRECT_TYPES | INDIRECT_TYPES:
                    errors.append(f"{key}/{item.id} 下载方式类型非法：{m.type}")
                if m.type == "local":
                    p = Path(m.path)
                    if not p.is_absolute():
                        p = file.parent / p
                    if not p.exists():
                        errors.append(f"{key}/{item.id} 本地文件不存在：{p}")
                if m.type in ("signed", "url", "pan", "page") and not m.url:
                    errors.append(f"{key}/{item.id} 缺少 url（type={m.type}）")
                if m.type == "pan" and not m.code:
                    warnings.append(f"{key}/{item.id} 网盘链接没有提取码，超限时用户会卡住")
                if m.type == "keyword" and not m.keyword:
                    errors.append(f"{key}/{item.id} 缺少 keyword")
    if not libs:
        errors.append(f"清单为空或不存在：{file}")
    return {"ok": not errors, "libraries": list(libs), "items": len(ids), "errors": errors, "warnings": warnings}


def library_template() -> dict[str, Any]:
    return {
        "libraries": {
            "default": {
                "title": "会员下载中心",
                "help_text": "发送「下载 <资源名>」获取下载方式，发送「资源」查看全部。",
                "aliases": ["资源", "下载", "dl"],
                "items": [
                    {
                        "id": "demo-report",
                        "title": "示例报告.pdf",
                        "aliases": ["示例报告", "report"],
                        "tags": ["报告"],
                        "intro": "演示用的资源条目。",
                        "methods": [
                            {"type": "url", "label": "直接下载", "url": "https://example.com/demo-report.pdf"},
                            {"type": "pan", "label": "网盘下载", "url": "https://pan.example.com/s/abc",
                             "code": "abcd"},
                            {"type": "keyword", "label": "回复关键词获取", "keyword": "报告"},
                        ],
                    }
                ],
            }
        }
    }


def ensure_library_file(file: Path, *, create: bool = True) -> bool:
    """清单不存在时写入示例模板；返回是否已存在。"""
    if file.exists():
        return True
    if not create:
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(library_template(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, file)
    return True
