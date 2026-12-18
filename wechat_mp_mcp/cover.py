"""封面图生成与图片处理。

微信封面规范：900 x 500（比例 2.35:1 的封面图），支持 jpg/png，单张 ≤ 10MB。
不依赖外部素材：纯色渐变 + 标题排版，保证离线可生成。
"""

from __future__ import annotations

import os
import re
import textwrap
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

COVER_SIZE = (900, 500)
PALETTES = {
    "deep_tech": ((11, 18, 32), (24, 66, 120), (0, 200, 255)),      # 深色科技风
    "warm": ((58, 26, 18), (140, 60, 30), (255, 176, 92)),           # 暖橙
    "clean": ((245, 247, 250), (214, 224, 236), (32, 78, 140)),      # 浅色简洁
    "ink": ((18, 18, 20), (48, 46, 44), (222, 196, 140)),            # 墨黑金
}
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\Deng.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]


def _pick_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _gradient(size: tuple[int, int], start: tuple[int, int, int], end: tuple[int, int, int]) -> Image.Image:
    w, h = size
    base = Image.new("RGB", (1, h))
    px = base.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        px[0, y] = tuple(int(start[i] + (end[i] - start[i]) * t) for i in range(3))
    return base.resize(size, Image.BILINEAR)


def _wrap_cjk(text: str, font: ImageFont.FreeTypeFont, max_width: int, max_lines: int = 3) -> list[str]:
    """中文按字符宽度折行（textwrap 对中文不友好）。"""
    lines: list[str] = []
    current = ""
    for ch in text:
        trial = current + ch
        if font.getlength(trial) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = ch
            if len(lines) >= max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and font.getlength(lines[-1]) > max_width:
        while lines[-1] and font.getlength(lines[-1] + "…") > max_width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines


def _spaced(text: str, gap: float) -> str:
    """中文字距：在字符间插入半角空格，用来撑开字重感（ImageDraw 不支持 letter-spacing）。"""
    return (" " * max(1, int(gap))) .join(text) if gap >= 1 else text


def _draw_tracked(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str,
                  font: ImageFont.FreeTypeFont, fill: tuple[int, int, int], tracking: int = 2) -> int:
    """逐字绘制并增加字距，返回结束 x 坐标。"""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += int(font.getlength(ch)) + tracking
    return x


def make_cover(
    title: str,
    out_path: str | Path,
    *,
    subtitle: str = "",
    palette: str = "deep_tech",
    tag: str = "",
    size: tuple[int, int] = COVER_SIZE,
    headline: str = "",
    badges: list[str] | None = None,
) -> dict[str, Any]:
    style = PALETTES.get(palette, PALETTES["deep_tech"])
    start, end, accent = style
    w, h = size

    img = _gradient((w, h), start, end)
    draw = ImageDraw.Draw(img)

    # 右上角柔光
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w * 0.55, -h * 0.45, w * 1.25, h * 0.7], fill=tuple(int(c * 0.55) for c in accent))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    img = _screen(img, glow)
    draw = ImageDraw.Draw(img)

    # 左侧强调竖线
    draw.rectangle([56, 132, 64, h - 132], fill=accent)

    light_bg = palette == "clean"
    title_color = (24, 32, 44) if light_bg else (255, 255, 255)
    sub_color = (86, 98, 116) if light_bg else tuple(min(255, c + 30) for c in accent)

    if tag:
        tag_font = _pick_font(24, bold=False)
        tw = tag_font.getlength(tag)
        draw.rounded_rectangle([88, 92, 88 + tw + 32, 92 + 44], radius=22, fill=accent)
        draw.text((104, 102), tag, font=tag_font, fill=(10, 14, 22) if not light_bg else (255, 255, 255))

    # 主标题：优先用 headline（短句、大字），否则退回 title
    head = headline or title
    title_font = _pick_font(84 if len(head) <= 12 else (64 if len(head) <= 18 else 52))
    lines = _wrap_cjk(head, title_font, max_width=w - 190, max_lines=2)
    y = 158 if tag else 150
    for line in lines:
        _draw_tracked(draw, (92, y), line, title_font, title_color, tracking=3)
        y += int(title_font.size * 1.32)

    # 福利徽章：一排圆角标签
    if badges:
        bf = _pick_font(26, bold=False)
        bx, by = 94, y + 6
        for b in badges[:4]:
            bw = int(bf.getlength(b)) + 36
            if bx + bw > w - 90:
                break
            draw.rounded_rectangle([bx, by, bx + bw, by + 48], radius=24,
                                   fill=(255, 255, 255) if light_bg else tuple(int(c * 0.35) for c in accent),
                                   outline=accent, width=2)
            draw.text((bx + 18, by + 10), b, font=bf,
                      fill=accent if light_bg else (255, 255, 255))
            bx += bw + 14
        y = by + 66

    if subtitle:
        sub_font = _pick_font(30, bold=False)
        sub_lines = _wrap_cjk(subtitle, sub_font, max_width=w - 190, max_lines=2)
        y += 10
        for line in sub_lines:
            draw.text((94, y), line, font=sub_font, fill=sub_color)
            y += int(sub_font.size * 1.5)

    # 底部装饰条
    draw.rectangle([92, h - 92, 92 + 120, h - 86], fill=accent)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png"):
        out = out.with_suffix(".jpg")
    if out.suffix.lower() == ".png":
        img.save(out, "PNG", optimize=True)
    else:
        img.save(out, "JPEG", quality=90, optimize=True)

    return {
        "ok": True,
        "path": str(out.resolve()),
        "size": {"width": w, "height": h},
        "palette": palette,
        "bytes": out.stat().st_size,
        "title": title,
    }


def _screen(base: Image.Image, layer: Image.Image) -> Image.Image:
    """滤色混合，让光斑更自然。"""
    from PIL import ImageChops

    return ImageChops.screen(base, layer)


def check_image(path: str | Path) -> dict[str, Any]:
    """校验图片是否满足公众号素材要求，必要时给出建议。"""
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": f"文件不存在：{p}"}
    with Image.open(p) as im:
        w, h = im.size
        fmt = im.format
    size_kb = p.stat().st_size / 1024
    warnings = []
    if w > 1920 or h > 1920:
        warnings.append("图片边长超过 1920px，公众号会二次压缩，建议先缩小")
    if size_kb > 10240:
        warnings.append("超过 10MB 素材上限，必须压缩")
    if fmt not in ("JPEG", "PNG"):
        warnings.append(f"格式 {fmt} 不属于 jpg/png，建议转换")
    return {"ok": not warnings, "path": str(p.resolve()), "width": w, "height": h,
            "format": fmt, "size_kb": round(size_kb, 1), "warnings": warnings}


def suggest_cover_size_ratio(width: int, height: int) -> str:
    ratio = width / height if height else 0
    if abs(ratio - 2.35) < 0.1:
        return "2.35:1（公众号大图封面，推荐 900x500）"
    if abs(ratio - 1.0) < 0.1:
        return "1:1（公众号小图/次条封面）"
    return f"{ratio:.2f}:1（非标准比例，可能被裁剪）"


def sanitize_filename(text: str, limit: int = 40) -> str:
    text = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", text).strip()
    return text[:limit] or "untitled"
