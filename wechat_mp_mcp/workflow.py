"""把文章原文整理成「结构化工作流文档」。

典型场景：给定一篇方法论/教程文章（或本地文本），抽取可执行流程，输出：
  - 纯文本工作流（编号步骤 + 输入/输出 + 分支标注）
  - 一份可直接用于公众号排版的 Markdown

步骤抽取是规则式的（标题 + 列表 + 关键词套号），不依赖外部大模型；
需要更强的语义重构时，由 Skill 层调用对话模型产出 Markdown，再用本模块的 render 做公众号排版。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

STEP_KEYWORDS = [
    "步骤", "第一步", "第二步", "第三步", "第四步", "第五步", "流程", "操作", "配置", "安装",
    "设置", "打开", "点击", "进入", "输入", "运行", "执行", "上传", "创建", "保存", "登录",
    "获取", "填写", "选择", "下载", "启用", "重置", "检测", "发布", "复制", "粘贴",
]
BRANCH_KEYWORDS = ["如果", "若", "否则", "当", "取决于", "分支", "情况", "报错", "失败", "不满足", "满足"]
NOISE_PATTERNS = [
    r"广告", r"报名", r"扫码入群", r"加微信", r"课程", r"限时", r"优惠", r"购买", r"关注公众号",
    r"点赞", r"在看", r"转发", r"点击文末", r"客服", r"咨询",
]
HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
ORDERED_RE = re.compile(r"^\s*(\d+)[\.\)、]\s*(.+)$")
BULLET_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
INLINE_URL_RE = re.compile(r"https?://\S+")
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def _is_noise(line: str) -> bool:
    return any(re.search(p, line) for p in NOISE_PATTERNS)


def clean_text(raw: str, *, drop_urls: bool = False) -> str:
    """去广告/推广、去图片与链接语法，保留措辞。"""
    out = []
    for line in raw.splitlines():
        s = line.rstrip()
        if MD_IMG_RE.search(s):
            s = MD_IMG_RE.sub("", s).strip()
        s = MD_LINK_RE.sub(r"\1", s)
        if drop_urls:
            s = INLINE_URL_RE.sub("", s).strip()
        if _is_noise(s):
            continue
        out.append(s)
    # 压缩空行
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    return text.strip()


class _Section:
    def __init__(self, title: str, level: int):
        self.title = title
        self.level = level
        self.lines: list[str] = []
        self.children: list["_Section"] = []


def _parse_sections(text: str) -> tuple[str, list[_Section]]:
    """按 Markdown 标题切分；无标题时整篇作为单节，用固定顺序列表兜底。"""
    doc_title = ""
    roots: list[_Section] = []
    stack: list[_Section] = []
    current: _Section | None = None

    for line in text.splitlines():
        m = HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            title = m.group(2).strip()
            if not doc_title and level == 1:
                doc_title = title
                continue
            sec = _Section(title, level)
            while stack and stack[-1].level >= level:
                stack.pop()
            if stack:
                stack[-1].children.append(sec)
            else:
                roots.append(sec)
            stack.append(sec)
            current = sec
            continue
        if current is not None:
            current.lines.append(line)

    if not roots and text.strip():
        fallback = _Section("主体流程", 2)
        fallback.lines = text.splitlines()
        roots.append(fallback)
    return doc_title, roots


def _bullets(lines: list[str]) -> list[str]:
    items = []
    for line in lines:
        om = ORDERED_RE.match(line)
        bm = BULLET_RE.match(line)
        if om:
            items.append(om.group(2).strip())
        elif bm:
            items.append(bm.group(1).strip())
    return [i for i in items if i]


def _prose(lines: list[str]) -> str:
    kept = [l.strip() for l in lines if l.strip() and not ORDERED_RE.match(l) and not BULLET_RE.match(l)]
    return " ".join(kept)


def _looks_like_step(title: str) -> bool:
    return any(k in title for k in STEP_KEYWORDS)


def _split_branch(text: str) -> tuple[str, list[str]]:
    """把一段动作拆成主描述 + 条件分支说明。"""
    branches: list[str] = []
    parts = re.split(r"[；;。]\s*", text)
    main_parts = []
    for p in parts:
        if any(k in p for k in BRANCH_KEYWORDS) and len(p) < 90:
            branches.append(p.strip().rstrip("。"))
        else:
            main_parts.append(p)
    main = "。".join(main_parts).strip()
    if main and not main.endswith(("。", "；")):
        main += "。"
    return main, branches


def extract_workflow(raw: str, *, title_hint: str = "") -> dict[str, Any]:
    text = clean_text(raw)
    doc_title, sections = _parse_sections(text)

    steps: list[dict[str, Any]] = []
    branches: list[dict[str, Any]] = []

    def add_step(name: str, desc_lines: list[str], source_title: str) -> None:
        details = _bullets(desc_lines)
        prose = _prose(desc_lines)
        detail_text = "；".join(details) if details else prose
        main, cond = _split_branch(detail_text)
        idx = len(steps) + 1
        # 输入/输出提示需要同时看主描述与分支句（如“IP 不在白名单”只有分支里出现）
        hint_text = main + "；" + "；".join(cond) + "；" + "；".join(details)
        steps.append(
            {
                "no": idx,
                "name": name,
                "description": main or (prose[:160] if prose else "（原文未给出细节，按上下文执行）"),
                "inputs": _guess_inputs(hint_text),
                "outputs": _guess_outputs(hint_text),
                "condition": cond,
                "source_section": source_title,
            }
        )
        for c in cond:
            branches.append({"after_step": idx, "condition": c})

    for sec in sections:
        if _looks_like_step(sec.title) or not sec.children:
            # 自身就是一个步骤；若它带子节，则子节才是步骤
            if sec.children:
                for child in sec.children:
                    add_step(child.title, child.lines + _flatten(child), sec.title)
            else:
                add_step(sec.title, sec.lines, sec.title)
        else:
            for child in sec.children:
                add_step(child.title, child.lines + _flatten(child), sec.title)

    if not steps:
        # 无任何结构：按顺序列表兜底
        for i, item in enumerate(_bullets(text.splitlines()), 1):
            steps.append(
                {
                    "no": i,
                    "name": item[:24],
                    "description": item,
                    "inputs": "",
                    "outputs": "",
                    "condition": [],
                    "source_section": "",
                }
            )

    inputs_all = sorted({i for s in steps for i in s["inputs"]})
    outputs_all = sorted({o for s in steps for o in s["outputs"]})
    return {
        "ok": True,
        "title": title_hint or doc_title or "工作流",
        "step_count": len(steps),
        "steps": steps,
        "branches": branches,
        "inputs_total": inputs_all,
        "outputs_total": outputs_all,
        "char_count": len(text),
    }


def _flatten(sec: _Section) -> list[str]:
    lines: list[str] = []
    for child in sec.children:
        lines.append(f"【{child.title}】")
        lines.extend(child.lines)
        lines.extend(_flatten(child))
    return lines


INPUT_HINTS = {
    "AppID": ["appid", "app id"],
    "AppSecret": ["appsecret", "app secret", "密钥"],
    "IP 白名单": ["白名单", "ip"],
    "语料/素材": ["语料", "素材", "资料", "原文", "内容"],
    "提示词": ["提示词", "prompt"],
    "封面图": ["封面"],
    "账号凭证": ["登录", "扫码", "凭证", "token"],
    "定时频率": ["定时", "每天", "周期", "时间"],
}
OUTPUT_HINTS = {
    "access_token / 连接成功": ["连接", "token", "成功"],
    "草稿 media_id": ["草稿", "draft"],
    "发布结果 / 群发": ["发布", "群发"],
    "素材 media_id（mmbiz 链接）": ["上传", "素材", "mmbiz"],
    "定时任务": ["定时", "任务"],
}


def _guess_inputs(text: str) -> list[str]:
    low = text.lower()
    return [k for k, kws in INPUT_HINTS.items() if any(w in low for w in kws)]


def _guess_outputs(text: str) -> list[str]:
    low = text.lower()
    return [k for k, kws in OUTPUT_HINTS.items() if any(w in low for w in kws)]


def to_plain_text(flow: dict[str, Any]) -> str:
    """输出可直接复制粘贴的纯文本工作流。"""
    width = 58
    lines: list[str] = []
    lines.append("=" * width)
    lines.append(f"工作流：{flow['title']}")
    lines.append(f"步骤数：{flow['step_count']}    分支数：{len(flow['branches'])}")
    lines.append("=" * width)
    lines.append("")
    for s in flow["steps"]:
        lines.append("-" * width)
        lines.append(f"步骤 {s['no']}  {s['name']}")
        if s["source_section"]:
            lines.append(f"来源小节：{s['source_section']}")
        lines.append("-" * width)
        lines.append(f"说明：{s['description']}")
        lines.append(f"输入：{'、'.join(s['inputs']) if s['inputs'] else '按原文上下文'}")
        lines.append(f"输出：{'、'.join(s['outputs']) if s['outputs'] else '按原文上下文'}")
        if s["condition"]:
            lines.append("分支判断：")
            for c in s["condition"]:
                lines.append(f"  - {c}")
        lines.append("")
    if flow["branches"]:
        lines.append("-" * width)
        lines.append("分支汇总")
        lines.append("-" * width)
        for b in flow["branches"]:
            lines.append(f"B{b['after_step']}：步骤 {b['after_step']} 之后 → {b['condition']}")
        lines.append("")
    lines.append("-" * width)
    lines.append("全局输入：" + ("、".join(flow["inputs_total"]) or "—"))
    lines.append("全局输出：" + ("、".join(flow["outputs_total"]) or "—"))
    lines.append("=" * width)
    return "\n".join(lines)


def to_markdown(flow: dict[str, Any]) -> str:
    """输出可交给 render 转公众号排版的 Markdown。"""
    md: list[str] = [f"# {flow['title']}", ""]
    for s in flow["steps"]:
        md.append(f"## {s['no']}. {s['name']}")
        md.append("")
        md.append(s["description"])
        md.append("")
        md.append(f"**输入**：{'、'.join(s['inputs']) if s['inputs'] else '按原文上下文'}")
        md.append("")
        md.append(f"**输出**：{'、'.join(s['outputs']) if s['outputs'] else '按原文上下文'}")
        md.append("")
        if s["condition"]:
            md.append("**分支判断**：")
            md.append("")
            for c in s["condition"]:
                md.append(f"- {c}")
            md.append("")
    if flow["branches"]:
        md.append("---")
        md.append("")
        md.append("## 分支汇总")
        md.append("")
        for b in flow["branches"]:
            md.append(f"- 步骤 {b['after_step']} 之后：{b['condition']}")
        md.append("")
    return "\n".join(md)


def save(flow: dict[str, Any], out_dir: str | Path, basename: str) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    txt = out / f"{basename}.txt"
    md = out / f"{basename}.md"
    txt.write_text(to_plain_text(flow), encoding="utf-8")
    md.write_text(to_markdown(flow), encoding="utf-8")
    return {"txt": str(txt.resolve()), "md": str(md.resolve())}
