"""每日「AI 羊毛」流水线：出稿 → 建草稿（正刊 + 贴图稿）→ 发布。

为什么单独一个模块而不是塞进 service.py：
  - 这个流程是「业务编排」（选题/去重/双稿/重试），service 是「接口封装」；
  - 计划任务要能在进程外直接 `python -m wechat_mp_mcp.cli daily` 跑，
    不能依赖 MCP 的 asyncio 循环（Playwright Sync API 在 asyncio 里会直接炸）。

状态全部落在 ~/.wechat-mp/daily/ 下：
  picks.json        跨天去重（3 天 / 7 天两套窗口）
  state-YYYY-MM-DD.json  当日工序状态（生成/建稿/发布 的每一步结果）
  daily.log         追加日志（每次被计划任务拉起都写一行）
  lock.json         发布一次性锁，防止 6:00 和 7:00 任务互相踩
"""

from __future__ import annotations

import csv
import json
import os
import time
import traceback
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from . import ai_deal_daily as dd
from . import discover
from . import evidence as ev
from . import livecheck as lc
from . import publish_log
from . import service


# ---------------------------------------------------------------- 状态目录
def state_dir() -> Path:
    d = Path(os.environ.get("WECHAT_MP_DIR") or (Path.home() / ".wechat-mp")) / "daily"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(msg: str) -> None:
    line = f"[{dd.now_str()}] {msg}"
    p = state_dir() / "daily.log"
    try:
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def _day_file(d: date) -> Path:
    return state_dir() / f"state-{d.isoformat()}.json"


def load_state(d: date) -> dict[str, Any]:
    p = _day_file(d)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"date": d.isoformat(), "steps": {}}


def _save_state(d: date, st: dict[str, Any]) -> None:
    st["updated_at"] = dd.now_str()
    _day_file(d).write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def _step_ok(res: dict[str, Any]) -> bool:
    """判断一步是否成功。多数步骤返回 {... , "ok": bool}；
    make_drafts 例外——它返回 {main:..., poster:...} 的按篇结构，任意一篇成功即算成功。"""
    if "ok" in res:
        return bool(res["ok"])
    parts = [v for k, v in res.items() if k in ("main", "poster") and isinstance(v, dict)]
    return bool(parts) and any(v.get("ok") for v in parts)


def _step(st: dict[str, Any], name: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """执行一步并落盘；已有成功结果则直接复用（计划任务重跑幂等）。"""
    if _step_ok(st["steps"].get(name) or {}):
        return st["steps"][name]
    t0 = time.time()
    try:
        res = fn()
    except Exception as exc:  # 不吞栈，日志里要能看到
        res = {"ok": False, "error": type(exc).__name__, "detail": str(exc),
               "trace": traceback.format_exc()[-1500:]}
    res["seconds"] = round(time.time() - t0, 1)
    st["steps"][name] = res
    if st.get("_date"):
        _save_state(date.fromisoformat(st["_date"]), st)
    log(f"step {name}: {'ok' if _step_ok(res) else 'FAIL ' + str(res.get('error'))}")
    return res


# ---------------------------------------------------------------- 抓取 + 核对
def discover_and_verify(cards: list[dict[str, str]], d: date, *, discover_on: bool = True,
                        verify_limit: int = 24) -> dict[str, Any]:
    """实时抓多来源线索 → 交叉核对 → 回写福利库。

    两条数据来源汇合：
      ① 福利库里的存量条目（人工维护或往期抓取留下），核对官方活动页取证；
      ② 今天从各来源抓到的候选，先合并去重再核实（多来源提及 → 共识加分）。
    核完把结果写回 `福利库.csv`（新增「置信度 / 交叉核对 / 核实证据」三列），
    下次选题直接读，不用每次重新抓。
    """
    day = d.isoformat()
    raw = discover.load_raw(state_dir(), d)
    if discover_on:
        try:
            crawl = discover.crawl(today=d, state_dir=state_dir())
            raw = crawl
            log(f"discover {day}: 来源 {crawl['stats']['sources']}/"
                f"{crawl['stats']['sources_ok']} 可用，条目 {crawl['stats']['entries']}，"
                f"候选 {crawl['stats']['candidates']}（多来源 {crawl['stats']['multi_source']}）")
            for src in crawl["sources"]:
                if not src["ok"]:
                    log(f"discover 源失败 {src['name']}: {src['error']}")
                elif src["candidates"]:
                    log(f"discover 源 {src['name']}: {src['items']} 条 → {src['candidates']} 条候选")
        except Exception as exc:  # 抓取整体失败不阻断出稿：先用存量条目
            log(f"discover FAILED: {type(exc).__name__}: {exc}")
    else:
        # 不联网时用当天已落盘的结果（如果有），复用并集而不是从零开始
        log(f"discover {day}: 跳过联网（discover=False），复用已落盘 {len((raw or {}).get('candidates') or [])} 条候选")

    fresh = discover.to_cards((raw or {}).get("candidates") or [], cards, d,
                              start_no=_next_no(cards))
    merged = ev.merge_and_verify(cards, fresh, today=d, cache_dir=state_dir(),
                                 verify_limit=verify_limit)
    # 核对过的（含当天新候选）+ 未进核对的旧行（长期活动 2099 哨兵等）一起回写，
    # 否则 save_library 一写就把长期条目从福利库里抹掉了
    all_rows: dict[str, dict[str, str]] = {}
    for i, row in enumerate(merged["verified"] + merged["reused"]):
        all_rows[row.get("序号") or f"_{i}"] = row
    rows = list(all_rows.values())

    checked = merged["stats"]
    log(f"verify {day}: 核实 {checked.get('checked')} 条 / 复用 {checked.get('cached')} 条 / "
        f"过期过滤 {checked.get('skipped')} 条 → "
        f"有效 {checked.get('有效', 0)}、失效 {checked.get('失效', 0)}、待核实 {checked.get('待核实', 0)}")
    verified = [r for r in rows if r.get("核实方式") == "live"]
    out = {"ok": True, "discover": (raw or {}).get("stats") or {}, "fresh": len(fresh),
           "stats": checked, "verified": len(verified), "total": len(rows)}
    return {"rows": rows, "report": out}


def _next_no(cards: list[dict[str, str]]) -> int:
    nums = []
    for c in cards:
        try:
            nums.append(int(str(c.get("序号", "")).strip()))
        except ValueError:
            continue
    return (max(nums) + 1) if nums else 90


def save_library(path: str | Path, rows: list[dict[str, str]]) -> dict[str, Any]:
    """福利库落盘（带新列，BOM 保留，Excel 打开不乱码）。先写临时文件再替换。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = list(dd.CARD_COLS) + [c for c in ev.NEW_COLS if c not in dd.CARD_COLS]
    for r in rows:
        for c in r:
            if c not in cols:
                cols.append(c)
    tmp = p.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    tmp.replace(p)
    return {"ok": True, "path": str(p), "rows": len(rows), "cols": cols}


# ---------------------------------------------------------------- 出稿
def generate(d: date | None = None, *, cards_path: str = "", out_root: str = "",
             limit: int = 6, live: bool = True, discover_on: bool = True,
             verify_limit: int = 24) -> dict[str, Any]:
    """实时抓取 → 交叉核对 → 在线复检 → 选片 → 正文 HTML + 贴图长图 + 元数据落盘。

    三个开关（都在 CLI 上开着，方便断网时降级）：
      discover_on 是否联网抓多来源线索；
      live        是否对存量条目再抓一遍官方活动页（当天抓过就走缓存）；
      两者都关掉时等同「离线演练」，正文会照实标「未逐条打开活动页」。
    """
    d = d or date.today()
    cards_path = cards_path or default_cards_path()
    out_root = Path(out_root) if out_root else default_out_root(d)
    out_root.mkdir(parents=True, exist_ok=True)

    cards = dd.load_cards(cards_path)
    pipeline: dict[str, Any] = {"ok": False, "skipped": "discover=False & live=False"}
    if discover_on or live:
        try:
            t0 = time.time()
            got = discover_and_verify(cards, d, discover_on=discover_on, verify_limit=verify_limit)
            cards = got["rows"]
            pipeline = got["report"]
            pipeline["seconds"] = round(time.time() - t0, 1)
            saved = save_library(cards_path, cards)
            pipeline["library"] = {"path": saved["path"], "rows": saved["rows"]}
        except Exception as exc:
            log(f"discover/verify FAILED: {type(exc).__name__}: {exc}")
            pipeline = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}

    live_res: dict[str, Any] = {"ok": False, "skipped": "live=False"}
    if live:
        t0 = time.time()
        live_res = lc.verify_cards(cards, today=d, cache_dir=state_dir())
        cards = lc.merge(cards, live_res)
        log(f"livecheck {d.isoformat()}: {live_res.get('stats')} "
            f"抓取 {live_res.get('fetched')} 条 / 缓存 {live_res.get('cached')} 条 "
            f"({round(time.time() - t0, 1)}s)")
        for k, v in (live_res.get("items") or {}).items():
            if v.get("在线状态") == "失效":
                log(f"livecheck 判失效 #{k}：{v.get('原因')}")

    pack = dd.pick(cards, d, used=dd.used_recently(state_dir(), d), limit=limit)
    if not pack["chosen"]:
        return {"ok": False, "error": "no_candidate",
                "detail": f"福利库里没有 {d.isoformat()} 可选条目（全部过期/刚发过/核实超期/在线判失效）。",
                "skipped": pack["skipped"], "cards_path": str(cards_path), "live": live_res,
                "pipeline": pipeline}

    daily = dd.build_daily(d, pack)
    poster = dd.build_poster(d, pack)

    (out_root / f"{d.isoformat()}-正刊.html").write_text(daily["html"], encoding="utf-8")
    poster_img = out_root / f"{d.isoformat()}-长图.png"
    pimg = dd.render_poster(pack, d, poster_img)
    poster_html = poster["html"].replace(
        "<!--POSTER-->",
        f'<img src="{poster_img.resolve()}" style="width:100%;display:block;border-radius:8px;" />')
    (out_root / f"{d.isoformat()}-贴图稿.html").write_text(poster_html, encoding="utf-8")

    meta = {
        "date": d.isoformat(),
        "cards_path": str(cards_path),
        "out_dir": str(out_root.resolve()),
        "main": {"title": daily["title"], "digest": daily["digest"],
                 "html": str((out_root / f"{d.isoformat()}-正刊.html").resolve()),
                 "count": daily["count"], "urgent": daily["urgent"]},
        "poster": {"title": poster["title"], "digest": poster["digest"],
                   "html": str((out_root / f"{d.isoformat()}-贴图稿.html").resolve()),
                   "image": str(poster_img.resolve()), "size": pimg.get("size")},
        "chosen": [{"序号": c["序号"], "标题": c["标题"],
                    "核实方式": c.get("核实方式", ""), "在线状态": c.get("在线状态", ""),
                    "置信度": c.get("置信度", "")}
                   for c in pack["chosen"]],
        "skipped": pack["skipped"],
        "live": live_res,
        "pipeline": pipeline,
    }
    (out_root / f"{d.isoformat()}-meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    dd.save_picks(state_dir(), d, pack["chosen"])
    return {"ok": True, **meta}


def default_cards_path() -> str:
    env = os.environ.get("WECHAT_MP_CARDS", "")
    if env:
        return env
    for base in _bases():
        cand = base / "知识库" / "行业" / "2026-12" / "自动化" / "福利库.csv"
        if cand.exists():
            return str(cand)
    return str(Path.cwd() / "福利库.csv")


def _bases() -> list[Path]:
    """从 cwd 和包目录逐级向上找，兼容计划任务把工作目录设在包根或仓库根两种情况。"""
    roots = [Path.cwd(), Path(__file__).resolve().parent]
    out: list[Path] = []
    for r in roots:
        for p in [r, *r.parents][:4]:
            if p not in out:
                out.append(p)
    return out


def default_out_root(d: date) -> Path:
    env = os.environ.get("WECHAT_MP_DAILY_OUT", "")
    if env:
        return Path(env)
    for base in _bases():
        if (base / "知识库").exists():
            c = base / "知识库" / "行业" / f"{d.year}-{d.month:02d}" / "自动化"
            c.mkdir(parents=True, exist_ok=True)
            return c
    return state_dir() / f"out-{d.isoformat()}"


# ---------------------------------------------------------------- 建草稿
def make_drafts(meta: dict[str, Any], *, open_comment: bool = True,
                cover_path: str = "") -> dict[str, Any]:
    """正刊 + 贴图稿各建一条草稿。贴图稿的封面可用长图本身。"""
    out = {}
    main = service.create_draft(
        title=meta["main"]["title"], html_path=meta["main"]["html"], digest=meta["main"]["digest"],
        cover_path=cover_path, base_dir=meta["out_dir"], open_comment=open_comment)
    out["main"] = main
    poster = service.create_draft(
        title=meta["poster"]["title"], html_path=meta["poster"]["html"], digest=meta["poster"]["digest"],
        cover_path=_cover_from_poster(meta), base_dir=meta["out_dir"], open_comment=open_comment)
    out["poster"] = poster
    return {"ok": bool(main.get("ok")), "main": main, "poster": poster}


def _cover_from_poster(meta: dict[str, Any]) -> str:
    """长图当封面：裁顶部 900x500 比整张长图比例更接近官方推荐。"""
    src = meta["poster"]["image"]
    try:
        from PIL import Image

        dst = str(Path(src).with_name(Path(src).stem + "-cover.jpg"))
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            crop_h = min(h, int(w * 500 / 900))
            im.crop((0, 0, w, crop_h)).resize((900, 500), Image.LANCZOS).save(dst, quality=90)
        return dst
    except Exception:
        return src


# ---------------------------------------------------------------- 发布
# 本工具 **不走群发**（mass-send）：mass/sendall 既占群发次数、又要认证主体权限，
# 订阅号还会撞 48021。只允许下面三种通道：
#   draft       —— 只写草稿箱，人工在后台确认后再发（最保险，默认）
#   freepublish —— 官方「发布」接口（不占群发次数）
#   ui          —— 无 freepublish 权限时，用后台编辑页点「发表」（平台前端完成发送）
# 任何解析到的通道不在这个白名单里都直接拒绝，防止以后有人手滑传 mode="mass"。
PUBLISH_CHANNELS = ("draft", "freepublish", "ui")
# "auto" 不是真通道，只是「freepublish 优先、没权限退 ui」的调度策略，
# 真正下发前一律先映射成 PUBLISH_CHANNELS 里的具体通道。
CHANNEL_ALIASES = {"auto": "freepublish"}


def _publish_lock():
    """同一天同一稿只发一次；按 media_id 记，防止重试时重复发布。"""
    lp = state_dir() / "lock.json"
    data = {}
    if lp.exists():
        try:
            data = json.loads(lp.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    def check(key: str) -> dict[str, Any] | None:
        return data.get(key)

    def take(key: str) -> None:
        data[key] = dd.now_str()
        lp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    return check, take


def publish_pair(st: dict[str, Any], d: date, *, scan_wait: int = 0, only: str = "main",
                 confirm: bool = True, channel: str = "ui") -> dict[str, Any]:
    """按 media_id 逐个发布。正刊失败不阻塞贴图稿（用户要的是两篇都上）。

    通道白名单见 PUBLISH_CHANNELS；channel="draft" 时只确认草稿在，不发任何东西。
    channel="auto" 先按 freepublish 发一次，由调用方按 errcode 决定是否降级 ui。
    """
    channel = CHANNEL_ALIASES.get(channel, channel)
    if channel not in PUBLISH_CHANNELS:
        return {"ok": False, "error": "channel_not_allowed",
                "detail": f"通道 {channel!r} 不在白名单 {PUBLISH_CHANNELS} 内；本工具不走群发。"
                          f"可用：draft / freepublish / ui（auto = freepublish 不通退 ui）。"}
    check, take = _publish_lock()
    drafts = st["steps"].get("drafts", {})
    res: dict[str, Any] = {"channel": channel}
    keys = ("main", "poster") if only == "all" else ((only,) if only in ("main", "poster") else ("main",))
    for key in keys:
        did = (drafts.get(key) or {}).get("media_id", "")
        if channel == "draft":
            res[key] = {"ok": bool(did), "channel": "draft", "media_id": did,
                        "detail": "已留在草稿箱，等待后台确认" if did else f"{key} 没有草稿 media_id"}
            continue
        if not did:
            res[key] = {"ok": False, "error": "no_draft", "media_id": "", "detail": f"{key} 没有草稿 media_id"}
            continue
        hit = check(did)
        if hit:
            res[key] = {"ok": True, "skipped": "already_published", "published_at": hit,
                        "media_id": did}
            continue
        try:
            if channel == "freepublish":
                r = service.publish(did, mode="freepublish")
            else:
                r = service.publish(did, mode="ui", confirm=confirm, scan_wait=scan_wait)
        except Exception as exc:
            r = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
        r.setdefault("channel", channel)
        r.setdefault("media_id", did)
        res[key] = r
        if r.get("ok"):
            take(did)
    # 只发一篇时看那一篇；发两篇时要求两篇都成（至少一篇失败就算这次没做完）
    res["ok"] = all((res.get(k) or {}).get("ok") for k in keys)
    res["pending"] = [k for k in keys if not (res.get(k) or {}).get("ok")]
    return res


def _next_channel(channel: str, r: dict[str, Any]) -> str | None:
    """自动通道的降级链：freepublish 无权限 → ui；其余情况不降级（别自作主张发出去）。"""
    if channel != "auto":
        return None
    if r.get("channel") == "ui":
        return None
    code = r.get("errcode")
    if code in (45028, 48001, 48021, 89501, 53404) or code in service.WeChatClient.NO_PERMISSION_CODES:
        return "ui"
    if r.get("error") in ("no_permission", "forbidden", "unauthorized"):
        return "ui"
    return None


# ---------------------------------------------------------------- 主流程
def run_daily(
    d: date | None = None,
    *,
    publish: bool = False,
    scan_wait: int = 0,
    only: str = "main",
    retries: int = 0,
    backoff: int = 60,
    live: bool = True,
    discover_on: bool = True,
    verify_limit: int = 24,
    channel: str = "ui",
) -> dict[str, Any]:
    """一次完整工序。publish=False 只到草稿；publish=True 按 channel 发布。

    retries: 发布失败的额外重试次数，等待 backoff*2**n 秒（计划任务里用 1/2/4/8 分钟）。
    live / discover_on: 联网开关（都关掉才是离线演练）。
    channel: 发布通道，见 PUBLISH_CHANNELS；"auto" 表示 freepublish 不通再退 ui。
    """
    d = d or date.today()
    if only not in ("main", "poster", "all"):
        only = "main"
    t_start = time.time()
    st = load_state(d)
    st["_date"] = d.isoformat()
    log(f"=== daily start {d.isoformat()} publish={publish} only={only} "
        f"live={live} discover={discover_on} channel={channel} ===")

    def done(stage: str, ok: bool, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        rec = {"date": d.isoformat(), "stage": stage, "ok": ok, "channel": channel if publish else "draft",
               "took_seconds": round(time.time() - t_start, 1)}
        rec.update(extra or {})
        publish_log.append(state_dir(), rec)
        return {"ok": ok, "stage": stage, **(extra or {})}

    if publish and channel not in PUBLISH_CHANNELS + ("auto",):
        return {"ok": False, "stage": "invalid",
                "error": "channel_not_allowed",
                "detail": f"通道 {channel!r} 不允许（本工具不走群发）",
                "log": done("publish", False, {"error": "channel_not_allowed",
                                               "detail": f"通道 {channel!r} 不允许（本工具不走群发）"})}

    gen = _step(st, "generate", lambda: generate(d, live=live, discover_on=discover_on,
                                                 verify_limit=verify_limit))
    if not gen.get("ok"):
        err = gen.get("error") or "generate_failed"
        detail = str(gen.get("detail") or "")[:300]
        return {"ok": False, "stage": "generate", "generate": gen, "error": err, "detail": detail,
                "log": done("generate", False, {"error": err, "detail": detail})}

    if not publish:
        drafts = _step(st, "drafts", lambda: make_drafts(gen))
        ok = _step_ok(drafts)
        rec = {"media_id": (drafts.get("main") or {}).get("media_id"),
               "title": gen["main"]["title"],
               "drafts": {k: (v or {}).get("media_id") for k, v in drafts.items()
                          if isinstance(v, dict)},
               "error": None if ok else (drafts.get("main") or {}).get("error") or "draft_failed"}
        return {"ok": ok, "stage": "draft", "generate": gen, "drafts": drafts,
                "log": done("draft", ok, rec),
                "next": "草稿已建好，到此为止：用 mp_list_drafts 回查后到公众号后台草稿箱预览；老规矩不发表、不群发（仅当用户明确要求时才加 --publish）。"}

    drafts = _step(st, "drafts", lambda: make_drafts(gen))
    if not drafts.get("main", {}).get("ok") and not drafts.get("poster", {}).get("ok"):
        m = drafts.get("main") or {}
        err = m.get("error") or "draft_failed"
        detail = str(m.get("detail") or "")[:300]
        return {"ok": False, "stage": "drafts", "drafts": drafts, "error": err, "detail": detail,
                "log": done("drafts", False, {"error": err, "detail": detail})}

    attempt = 0
    cur_channel = channel
    ps: dict[str, Any] = {}
    while True:
        # 发布每次都重新尝试，不接受 _step 的缓存（上次失败不能当成这次的结果）
        ps = publish_pair(st, d, scan_wait=scan_wait, only=only,
                          confirm=(cur_channel != "draft"), channel=cur_channel)
        st["steps"]["publish"] = ps
        _save_state(d, st)
        if ps.get("ok"):
            break
        first = (ps.get("pending") or [only if only != "all" else "main"])[0]
        nxt = _next_channel(cur_channel, ps.get(first) or {})
        if nxt:
            log(f"publish 通道 {cur_channel} 不可用（{_why(ps, only)}），降级到 {nxt}")
            cur_channel = nxt
            continue
        if attempt >= retries:
            break
        attempt += 1
        wait = backoff * (2 ** (attempt - 1))
        log(f"publish failed ({_why(ps, only)}), retry {attempt}/{retries} in {wait}s")
        time.sleep(wait)

    left = [k for k, v in ps.items() if isinstance(v, dict) and not v.get("ok") and v.get("error")]
    main = ps.get("main") or {}
    ok = bool(ps.get("ok"))
    rec_extra = {
        "channel": cur_channel,
        "title": gen["main"]["title"],
        "media_id": main.get("media_id") or (st["steps"].get("drafts", {}).get("main") or {}).get("media_id"),
        "publish_id": main.get("publish_id"),
        "errcode": main.get("errcode"),
        "error": None if ok else (main.get("error") or f"publish_failed:{','.join(left) or 'unknown'}"),
        "detail": str(main.get("detail") or (ps.get("poster") or {}).get("detail") or "")[:300],
        "pending": left,
    }
    return {"ok": ok, "stage": "publish", "generate": gen, "drafts": drafts,
            "publish": ps, "pending": left, "channel": cur_channel,
            "log": done("publish", ok, rec_extra),
            "manual": ("到公众号后台「草稿箱」手动确认发表" if left else "")}


def _why(ps: dict[str, Any], only: str = "all") -> str:
    """失败原因描述。只按本次实际发布的稿件找，别把没参与的稿子报出来（only=poster 时说 main 会误导）。"""
    keys = ("main", "poster") if only == "all" else ((only,) if only in ("main", "poster") else ("main",))
    for k in keys:
        v = ps.get(k) or {}
        if not v.get("ok"):
            return f"{k}: {v.get('error') or v.get('stage') or '未提交'}"
    return "unknown"


# ---------------------------------------------------------------- 计划任务
def _task_exe_args(argv: list[str]) -> tuple[str, str]:
    """拆成「可执行文件 / 参数串」，分别写进 XML 的 <Command> / <Arguments>。

    不套 cmd.exe：本机 python 在 `D:\\Program Files\\...`，经 cmd.exe 时空格会把命令撕开
    （实测 "'D:\\Program' 不是内部或外部命令"）。Exec 直接写完整路径就不存在这个问题。
    """
    import sys

    pkg_root = str(Path(__file__).resolve().parent.parent)
    # -c 后面不能再跟 -m 模块名，直接拼成一个脚本字符串；反斜杠用 / 避免转义
    inner = (
        "import sys;sys.path.insert(0," + repr(pkg_root.replace(chr(92), "/")) + ");"
        "from wechat_mp_mcp.cli import main;"
        "sys.exit(main([" + ",".join(repr(a) for a in argv) + "]))"
    )
    exe = sys.executable
    args = f"-c {json.dumps(inner)}"
    log(f"task cmd: {exe} {args}")
    return exe, args


def _cmd_line(argv: list[str]) -> str:
    """单行展示（dry-run / 日志用）；真正注册走 `_task_exe_args`。"""
    exe, args = _task_exe_args(argv)
    return f'"{exe}" {args}'


def register_tasks(*, gen_time: str = "06:00", pub_time: str = "07:00",
                   prefix: str = "WeChatMP-Daily", scan_wait: int = 0,
                   channel: str = "draft", dry_run: bool = False) -> dict[str, Any]:
    """两个任务：06:00 出稿 + 建草稿；07:00 发布（正刊 + 贴图稿）。

    channel 默认 draft：**只落草稿箱，不对外发**。要上线再手动改 channel=freepublish/ui，
    本工具没有群发通道（见 PUBLISH_CHANNELS）。
    07:00 那个任务同时负责补漏：06:00 那次如果没跑成（关机/睡眠），
    07:00 会顺着把出稿和建草稿一起补上，不会因为没稿子而空跑。
    """
    import sys

    if channel not in PUBLISH_CHANNELS:
        return {"ok": False, "error": "channel_not_allowed",
                "detail": f"通道 {channel!r} 不在白名单 {PUBLISH_CHANNELS} 内"}

    gen_task = f"{prefix}-Generate"
    pub_task = f"{prefix}-Publish"
    cwd = str(Path(__file__).resolve().parent.parent)
    gen_argv = ["daily-gen"]
    pub_argv = ["daily", "--publish", "--only", "all", "--channel", channel,
                "--retries", "3", "--backoff", "60", "--scan-wait", str(scan_wait)]
    gen_cmd = _cmd_line(gen_argv)
    pub_cmd = _cmd_line(pub_argv)

    plan = {"gen_task": gen_task, "pub_task": pub_task, "gen_time": gen_time,
            "pub_time": pub_time, "gen_cmd": gen_cmd, "pub_cmd": pub_cmd, "channel": channel,
            "workdir": cwd}
    if dry_run:
        return {"ok": True, "dry_run": True, **plan}
    if sys.platform != "win32":
        return {"ok": False, "error": "unsupported", "detail": "仅支持 Windows 计划任务；其他系统请用 cron。", **plan}

    from .service import _task_xml  # 同一条 XML 模板，少一份漂移

    pairs = [
        (gen_task, gen_time, _task_exe_args(gen_argv)),
        (pub_task, pub_time, _task_exe_args(pub_argv)),
    ]
    results = []
    for name, time_str, (exe, args) in pairs:
        xml = _task_xml(name, time_str, args, cwd, exe=exe)
        xml_path = state_dir() / f"{name}.xml"
        xml_path.write_text(xml, encoding="utf-16")
        import subprocess

        proc = subprocess.run(["schtasks", "/Create", "/TN", name, "/XML", str(xml_path), "/F"],
                              capture_output=True, text=True, encoding="utf-8", errors="ignore")
        results.append({"task": name, "time": time_str, "ok": proc.returncode == 0,
                        "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip(), "xml": str(xml_path)})
        log(f"scheduled {name} at {time_str}: rc={proc.returncode}")
    ok = all(r["ok"] for r in results)
    return {"ok": ok, "tasks": results, **plan,
            "next": "schtasks /Query /TN WeChatMP-Daily-Generate /V /FO LIST 查看下次运行时间"}


def unregister_tasks(*, prefix: str = "WeChatMP-Daily") -> dict[str, Any]:
    import subprocess
    import sys

    if sys.platform != "win32":
        return {"ok": False, "error": "unsupported"}
    out = []
    for name in (f"{prefix}-Generate", f"{prefix}-Publish"):
        proc = subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"],
                              capture_output=True, text=True, encoding="utf-8", errors="ignore")
        out.append({"task": name, "ok": proc.returncode == 0, "stdout": proc.stdout.strip()})
    return {"ok": all(x["ok"] for x in out), "tasks": out}
