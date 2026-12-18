"""Markdown → 公众号兼容 HTML。

公众号编辑器只接受内联样式（丢 <style>/class），因此这里全部输出 style="..."。
同时把本地图片替换为 mmbiz 链接（由调用方传入 uploader 完成上传），
否则正文图片在公众号里无法显示。
"""

from __future__ import annotations

import html as html_lib
import re
from pathlib import Path
from typing import Any, Callable

from markdown_it import MarkdownIt

ACCENT = "#1E6FD9"

# 公众号正文常用排版：字号 15-16px、行高 1.75、段间距 1em
THEMES: dict[str, dict[str, str]] = {
    "default": {
        "p": "margin:0 0 1.2em;font-size:16px;line-height:1.75;color:#333;letter-spacing:0.3px;",
        "h1": f"margin:1.4em 0 0.7em;font-size:22px;font-weight:bold;color:#111;border-left:4px solid {ACCENT};padding-left:10px;line-height:1.4;",
        "h2": "margin:1.3em 0 0.6em;font-size:19px;font-weight:bold;color:#111;line-height:1.5;",
        "h3": "margin:1.1em 0 0.5em;font-size:17px;font-weight:bold;color:#222;line-height:1.5;",
        "blockquote": f"margin:1em 0;padding:12px 16px;background:#F6F8FB;border-left:3px solid {ACCENT};color:#555;font-size:15px;line-height:1.7;",
        "ul": "margin:0 0 1.2em;padding-left:1.4em;font-size:16px;line-height:1.75;color:#333;",
        "ol": "margin:0 0 1.2em;padding-left:1.6em;font-size:16px;line-height:1.75;color:#333;",
        "li": "margin:0.35em 0;line-height:1.75;",
        "code": "background:#F2F4F7;color:#C7254E;padding:2px 5px;border-radius:3px;font-size:14px;",
        "pre": "margin:1.2em 0;padding:14px 16px;background:#1F2430;border-radius:6px;overflow-x:auto;",
        "pre_code": "color:#E6E6E6;font-size:13px;line-height:1.7;font-family:Consolas,Menlo,monospace;",
        "img": "max-width:100%;height:auto;display:block;margin:1.2em auto;border-radius:4px;",
        "hr": "border:none;border-top:1px solid #E5E7EB;margin:2em 0;",
        "a": f"color:{ACCENT};text-decoration:none;",
        "strong": "font-weight:bold;color:#111;",
        "table": "width:100%;border-collapse:collapse;margin:1.2em 0;font-size:14px;",
        "th": "border:1px solid #E3E6EB;padding:8px 10px;background:#F6F8FB;text-align:left;",
        "td": "border:1px solid #E3E6EB;padding:8px 10px;",
    },
    "deep_tech": {
        "p": "margin:0 0 1.2em;font-size:16px;line-height:1.8;color:#333;letter-spacing:0.3px;",
        "h1": "margin:1.4em 0 0.7em;font-size:22px;font-weight:bold;color:#0B1220;border-left:4px solid #00C8FF;padding-left:10px;line-height:1.4;",
        "h2": "margin:1.3em 0 0.6em;font-size:19px;font-weight:bold;color:#0B1220;line-height:1.5;",
        "h3": "margin:1.1em 0 0.5em;font-size:17px;font-weight:bold;color:#18242F;line-height:1.5;",
        "blockquote": "margin:1em 0;padding:12px 16px;background:#F2FBFF;border-left:3px solid #00C8FF;color:#3A4A57;font-size:15px;line-height:1.7;",
        "ul": "margin:0 0 1.2em;padding-left:1.4em;font-size:16px;line-height:1.8;color:#333;",
        "ol": "margin:0 0 1.2em;padding-left:1.6em;font-size:16px;line-height:1.8;color:#333;",
        "li": "margin:0.35em 0;line-height:1.8;",
        "code": "background:#EDF2F7;color:#0B69C7;padding:2px 5px;border-radius:3px;font-size:14px;",
        "pre": "margin:1.2em 0;padding:14px 16px;background:#0B1220;border-radius:6px;overflow-x:auto;",
        "pre_code": "color:#D7E3EF;font-size:13px;line-height:1.7;font-family:Consolas,Menlo,monospace;",
        "img": "max-width:100%;height:auto;display:block;margin:1.2em auto;border-radius:4px;",
        "hr": "border:none;border-top:1px solid #DDE5EE;margin:2em 0;",
        "a": "color:#0B69C7;text-decoration:none;",
        "strong": "font-weight:bold;color:#0B1220;",
        "table": "width:100%;border-collapse:collapse;margin:1.2em 0;font-size:14px;",
        "th": "border:1px solid #DDE5EE;padding:8px 10px;background:#F2FBFF;text-align:left;",
        "td": "border:1px solid #DDE5EE;padding:8px 10px;",
    },
}

MAX_BODY_CHARS = 20000  # 公众号正文上限约 2 万字符（按可见文字计，不计 HTML 标签）
MAX_TITLE_CHARS = 64
MAX_DIGEST_CHARS = 120


def _style(theme: dict[str, str], key: str) -> str:
    return f' style="{theme.get(key, "")}"'


def markdown_to_html(md_text: str, theme: str = "default", *, image_resolver: Callable[[str], dict] | None = None) -> dict[str, Any]:
    th = THEMES.get(theme, THEMES["default"])
    md = MarkdownIt("commonmark", {"html": True, "linkify": True}).enable("table").enable("strikethrough")
    tokens = md.parse(md_text)

    uploaded: list[dict] = []
    missing: list[str] = []

    for tok in tokens:
        if tok.type != "inline":
            continue
        for child in tok.children or []:
            if child.type != "image":
                continue
            src = child.attrGet("src") or ""
            if src.startswith(("http://", "https://")):
                continue  # 外链图片（含已上传的 mmbiz 链接）保持原样
            if src.startswith("data:"):
                missing.append(src[:40])
                continue
            info = _resolve_local_image(src, image_resolver)
            if info.get("url"):
                child.attrSet("src", info["url"])
                uploaded.append(info)
            else:
                missing.append(src)

    html = md.renderer.render(tokens, md.options, {})
    # commonmark 的 image 类型只覆盖 Markdown ![]()；这里直接给的 <img> 还要单独解析，
    # 否则本地路径会原样提交，公众号里就是破图
    html, img_extra, img_missing = _resolve_inline_images(html, image_resolver)
    uploaded.extend(img_extra)
    for m in img_missing:
        if m not in missing:
            missing.append(m)

    # 逐个标签补内联样式（公众号会剥离 <style>/class，只能内联）
    html = _inline_styles(html, th)
    return {
        "html": html,
        "uploaded_images": uploaded,
        "unresolved_images": missing,
        "length": len(html),
        "over_limit": len(html) > MAX_BODY_CHARS,
    }


def _resolve_inline_images(html: str, resolver: Callable[[str], dict] | None) -> tuple[str, list[dict], list[str]]:
    """把 HTML 里的本地 <img src> 换成上传后的 URL；外链和 data: 保持原样/记为未解析。"""
    uploaded: list[dict] = []
    missing: list[str] = []

    def repl(m: re.Match) -> str:
        tag, src = m.group(0), m.group(2)
        if src.startswith(("http://", "https://")):
            return tag
        if src.startswith("data:"):
            missing.append(src[:40])
            return tag
        info = _resolve_local_image(src, resolver)
        if info.get("url"):
            uploaded.append(info)
            return tag.replace(src, info["url"])
        missing.append(src)
        return tag

    html = re.sub(r'(<img\b[^>]*?src=")([^"]+)("[^>]*>)', repl, html)
    return html, uploaded, missing


def _resolve_local_image(src: str, resolver: Callable[[str], dict] | None) -> dict:
    if not resolver:
        return {"path": src, "url": "", "reason": "未提供图片上传器"}
    try:
        return resolver(src)
    except Exception as exc:  # 单图失败不应中断整篇排版
        return {"path": src, "url": "", "reason": str(exc)}


def _inline_styles(html: str, th: dict[str, str]) -> str:
    rules = [
        (r"<p>", f"<p{_style(th, 'p')}>"),
        (r"<h1>", f"<h1{_style(th, 'h1')}>"),
        (r"<h2>", f"<h2{_style(th, 'h2')}>"),
        (r"<h3>", f"<h3{_style(th, 'h3')}>"),
        (r"<h4>", f"<h4{_style(th, 'h3')}>"),
        (r"<blockquote>", f"<blockquote{_style(th, 'blockquote')}>"),
        (r"<ul>", f"<ul{_style(th, 'ul')}>"),
        (r"<ol>", f"<ol{_style(th, 'ol')}>"),
        (r"<li>", f"<li{_style(th, 'li')}>"),
        (r"<hr\s*/?>", f"<hr{_style(th, 'hr')} />"),
        (r"<table>", f"<table{_style(th, 'table')}>"),
        (r"<th>", f"<th{_style(th, 'th')}>"),
        (r"<td>", f"<td{_style(th, 'td')}>"),
        (r"<strong>", f"<strong{_style(th, 'strong')}>"),
        (r"<img\b([^>]*)>", None),  # 单独处理，需保留已有属性
    ]
    for pattern, repl in rules:
        if repl is None:
            continue
        html = re.sub(pattern, repl, html)

    html = re.sub(
        r"<a href=",
        f'<a{_style(th, "a")} href=',
        html,
    )
    html = re.sub(
        r"<code>",
        f"<code{_style(th, 'code')}>",
        html,
    )
    html = re.sub(
        r'<code style="[^"]*">\s*\n',
        f"<code{_style(th, 'code')}>\n",
        html,
    )
    # 代码块：<pre><code> → 深色块
    html = re.sub(r"<pre>", f"<pre{_style(th, 'pre')}>", html)
    html = re.sub(
        r'(<pre[^>]*>)\s*<code([^>]*)>',
        lambda m: f'{m.group(1)}<code{_style(th, "pre_code")}>',
        html,
    )
    # 表格表头（表体单元格已在上面统一内联）
    html = re.sub(
        r"<thead>(.*?)</thead>",
        lambda m: f"<thead{m.group(1)}</thead>",
        html,
        flags=re.S,
    )
    # 图片：合并属性 + 内联样式
    def _img(m: re.Match) -> str:
        attrs = m.group(1)
        if "style=" in attrs:
            return f"<img{attrs}>"
        return f'<img{attrs}{_style(th, "img")}>'

    html = re.sub(r"<img\b([^>]*?)/?>", _img, html)
    return html


def visible_len(html: str) -> int:
    """正文可见字符数：去掉标签、script/style 与多余空白后再数。

    公众号限制的是正文文字量，内联样式（动辄上万字符）不计入；
    只看 len(html) 会把美化版误判为超限。
    """
    text = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    return len(re.sub(r"\s+", "", text))


def build_article(
    *,
    title: str,
    html: str,
    digest: str = "",
    thumb_media_id: str = "",
    author: str = "",
    content_source_url: str = "",
    need_open_comment: int = 0,
    only_fans_can_comment: int = 0,
) -> dict[str, Any]:
    """组装草稿接口所需的 article 对象，并做长度校验。"""
    warnings = []
    if len(title) > MAX_TITLE_CHARS:
        warnings.append(f"标题 {len(title)} 字，超过 {MAX_TITLE_CHARS} 字上限，将被拒绝")
    if len(digest) > MAX_DIGEST_CHARS:
        warnings.append(f"摘要 {len(digest)} 字，超过 {MAX_DIGEST_CHARS} 字上限")
        digest = digest[: MAX_DIGEST_CHARS - 1] + "…"
    if len(html) > MAX_BODY_CHARS:
        vlen = visible_len(html)
        if vlen > MAX_BODY_CHARS:
            warnings.append(f"正文可见文字 {vlen} 字符，超过 {MAX_BODY_CHARS} 上限")
    if not thumb_media_id:
        warnings.append("缺少 thumb_media_id，草稿创建会失败（先上传封面）")
    if not title.strip():
        warnings.append("标题为空")

    return {
        "ok": not warnings,
        "warnings": warnings,
        "article": {
            "article_type": "news",
            "title": title,
            "author": author,
            "digest": digest,
            "content": html,
            "content_source_url": content_source_url,
            "thumb_media_id": thumb_media_id,
            "need_open_comment": need_open_comment,
            "only_fans_can_comment": only_fans_can_comment,
        },
    }


def read_source(path_or_text: str) -> str:
    """语料既可以是文件路径，也可以直接是文本。"""
    p = Path(path_or_text)
    if p.exists() and p.is_file():
        return p.read_text(encoding="utf-8", errors="ignore")
    return path_or_text
