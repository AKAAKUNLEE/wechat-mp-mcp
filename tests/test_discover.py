"""多来源抓取 + 交叉核对 + 发布日志的离线单测（fetcher 全部注入，不联网）。"""

from __future__ import annotations

from datetime import date

from wechat_mp_mcp import daily, discover, evidence, publish_log

TODAY = date(2026, 12, 12)

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
  <item>
    <title>智谱 GLM 新用户注册送 100 万 tokens，截止 12 月 31 日</title>
    <link>https://example.com/glm</link>
    <description>&lt;p&gt;注册即可领取 100 万 tokens 额度&lt;/p&gt;</description>
  </item>
  <item>
    <title>某公司发布新一代推理芯片</title>
    <link>https://example.com/chip</link>
    <description>与福利无关的行业新闻</description>
  </item>
</channel></rss>"""

RSS2 = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
  <item>
    <title>GLM 新用户注册 送 100万 tokens</title>
    <link>https://example.com/glm-2</link>
    <description>另一家媒体的同一条福利</description>
  </item>
</channel></rss>"""

V2EX = """[{"title": "Kimi 开放注册免费送 50 元代金券", "url": "https://example.com/kimi",
 "content": "新用户注册即可获得 50 元代金券，截止 12 月 20 日"}]"""

# 「16 元」这种带货币单位的数字 livecheck 能对上账，「100 万 tokens」不在其比对口径里
PAGE_OK = {"ok": True,
           "text": "智谱 GLM 活动说明。" + "新用户注册即可领取 16 元通用代金券，活动有效期至 12 月 31 日。" * 12,
           "title": "GLM 活动页", "method": "requests"}


def _fetcher(pages: dict[str, dict], calls: list[str] | None = None):
    """模仿 discover._fetch 的签名：返回 (ok, body, err)。"""
    def fetch(url: str):
        if calls is not None:
            calls.append(url)
        page = pages.get(url)
        if page is None:
            return False, "", "not_found"
        return True, page.get("text", ""), ""
    return fetch


def _page_fetcher(pages: dict[str, dict], calls: list[str] | None = None):
    """模仿 livecheck.fetch 的签名：直接返回 page dict。"""
    def fetch(url: str):
        if calls is not None:
            calls.append(url)
        return pages.get(url, {"ok": False, "error": "not_found"})
    return fetch


# ---------------------------------------------------------------- 抓取
def test_parse_feed_and_v2ex():
    items = discover.parse_feed(RSS)
    assert len(items) == 2 and items[0]["link"] == "https://example.com/glm"
    assert "100 万 tokens" in items[0]["summary"]
    v = discover.parse_v2ex(V2EX)
    assert v and v[0]["title"].startswith("Kimi")


def test_is_deal_requires_benefit_and_ai():
    assert discover.is_deal("智谱 GLM 新用户注册送 100 万 tokens")
    assert not discover.is_deal("某公司发布新一代推理芯片")
    assert not discover.is_deal("免费领鸡蛋")          # 只有福利词、没有 AI 词


def test_news_with_benefit_words_is_not_a_deal():
    """真实抓取里混进来的噪音：新闻标题带「额度/免费/发布」，但没东西可领。"""
    assert not discover.is_deal("刚刚，GPT-6.3 Astra 深夜掀桌！审美在线、额度爆涨")
    assert not discover.is_deal("QuotaPanel v0.5.0 额度快满时自动提醒")
    assert not discover.is_deal("Claude 免费电子书网站「古腾堡」恢复访问")
    assert not discover.is_deal("GPT-6.3 发布，额度翻三倍")
    # 同一批源里的真福利仍然要收
    assert discover.is_deal("Kimi 开放注册免费送 50 元代金券")
    assert discover.is_deal("智谱 GLM 新用户注册送 100 万 tokens，截止 12 月 31 日")


def test_platform_and_deadline():
    assert discover.platform_of("GLM 新用户注册") == "智谱"
    assert discover.extract_deadline("活动截止 12 月 31 日", TODAY) == "2026-12-31"
    # 没有截止语境的日期不当截止日
    assert discover.extract_deadline("2026-12-01 发布新版本", TODAY) == ""


def test_title_signature_merges_same_event_only():
    a = discover.title_signature("智谱 GLM 新用户注册送 100 万 tokens，截止 12 月 31 日")
    b = discover.title_signature("GLM 新用户注册 送 100万 tokens")
    c = discover.title_signature("智谱 GLM 新用户注册送 200 万 tokens")
    assert a == b
    assert a != c


def test_crawl_with_injected_fetcher(tmp_path, monkeypatch):
    # 只留两个源，避免测试依赖内置源清单的条数
    sources = [
        {"name": "量子位", "url": "https://a.example/feed", "kind": "rss", "trust": 66},
        {"name": "36氪", "url": "https://b.example/feed", "kind": "rss", "trust": 60},
        {"name": "V2EX", "url": "https://c.example/v2ex", "kind": "v2ex", "trust": 45},
        {"name": "坏源", "url": "https://d.example/feed", "kind": "rss", "trust": 50},
    ]
    (tmp_path / "sources.json").write_text(
        __import__("json").dumps(sources, ensure_ascii=False), encoding="utf-8")
    bodies = {"https://a.example/feed": {"text": RSS}, "https://b.example/feed": {"text": RSS2},
              "https://c.example/v2ex": {"text": V2EX}}
    out = discover.crawl(today=TODAY, state_dir=tmp_path, workers=2,
                         fetcher=_fetcher(bodies))
    st = out["stats"]
    assert st["sources"] == 4
    assert st["sources_ok"] == 3           # 坏源失败不影响其他源
    assert st["candidates"] == 2           # GLM 合并成一条 + Kimi 一条
    assert st["multi_source"] == 1
    glm = [c for c in out["candidates"] if "GLM" in c["title"]][0]
    assert sorted(glm["sources"]) == ["36氪", "量子位"]
    assert glm["deadline"] == "2026-12-31"
    # 落盘可读回
    assert discover.load_raw(tmp_path, TODAY)["stats"]["candidates"] == 2


def test_media_entry_is_never_used_as_evidence():
    """线索是媒体文章（入口=文章页）时必须判待核实并且不联网抓，避免拿新闻页冒充官方页。"""
    calls: list[str] = []
    row = _row(入口="https://www.36kr.com/p/123456", 来源="线索来源：36氪")
    out = evidence.verify_rows([row], today=TODAY, cache_dir=None,
                               fetcher=_page_fetcher({"https://www.36kr.com/p/123456": PAGE_OK}, calls))
    assert calls == []
    assert out["rows"][0]["在线状态"] == "待核实"
    assert out["verified"] == 0


def test_extract_entry_prefers_landing_page():
    text = ("智谱 GLM 注册送额度。报名地址 https://open.bigmodel.cn/campaign/register ，"
            "详见 https://www.qbitai.com/2026/12/1.html")
    assert discover.extract_entry(text) == "https://open.bigmodel.cn/campaign/register"
    # 全是媒体/社交链接时宁可为空，也不拿文章页当入口
    assert discover.extract_entry("原文 https://www.qbitai.com/2026/12/1.html") == ""


def test_to_cards_marks_wiki_and_merges_mentions():
    cands = [
        {"platform": "智谱", "title": "GLM 送 100 万 tokens", "claim": "注册领额度",
         "url": "https://www.qbitai.com/1.html", "entry": "https://example.com/glm",
         "sources": ["量子位", "36氪"], "deadline": "2026-12-31"},
        {"platform": "Kimi", "title": "Kimi 送 50 元代金券", "claim": "注册领券",
         "url": "https://example.com/kimi", "entry": "https://example.com/kimi",
         "sources": ["V2EX"], "deadline": ""},
        # 只有媒体文章、找不到活动落地页 → 不收（收进来也只能永远待核实）
        {"platform": "可灵", "title": "可灵送 100 积分", "claim": "x",
         "url": "https://www.36kr.com/p/1", "sources": ["36氪"], "deadline": ""},
    ]
    cards = discover.to_cards(cands, [], TODAY, start_no=90)
    assert [c["序号"] for c in cards] == ["90", "91"]
    assert cards[0]["入口"] == "https://example.com/glm"
    assert cards[0]["核实方式"] == "wiki"
    assert cards[0]["来源"].startswith("线索来源：") and "量子位" in cards[0]["来源"]
    assert cards[1]["截止日期"] == "2099-12-31"     # 未标注按长期
    # 已经在库里的不再插一遍，但线索来源要并进旧行
    old = [{"序号": "1", "标题": "GLM 送 100 万 tokens", "参与平台": "智谱",
            "来源": "线索来源：工信部"}]
    again = discover.to_cards(cands, old, TODAY, start_no=90)
    # 已在库里的 GLM 不再插（旧行原样留在 cards 里），没见过的 Kimi 照常入列
    assert [c["参与平台"] for c in again] == ["Kimi"]


# ---------------------------------------------------------------- 核对
def _row(**kw) -> dict[str, str]:
    base = {"序号": "1", "标题": "GLM 送 16 元券", "优惠内容": "注册领 16 元通用代金券",
            "截止日期": "2026-12-31", "入口": "https://example.com/glm",
            "来源": "线索来源：量子位"}
    base.update(kw)
    return base


def test_score_needs_official_evidence():
    official = {"在线状态": "有效", "证据": "16元"}
    assert evidence.score(_row(), official)["结论"] == "已核实"
    assert evidence.score(_row(来源="线索来源：量子位、36氪"), official)["置信度"] == 100
    # 只有一家提及、页面证据不足 → 不许上版
    assert evidence.score(_row(), {"在线状态": "待核实"})["结论"] == "待核实"
    assert evidence.score(_row(), {"在线状态": "失效"})["结论"] == "失效"


def test_mentions_survive_annotate_rewrite():
    """核对通过后「来源」被改写成「官方活动页在线核实…（线索：…）」，共识分不能丢。"""
    row = evidence.annotate(_row(来源="线索来源：量子位、36氪"),
                            {"在线状态": "有效", "证据": "x", "页面标题": "GLM 活动页"})
    assert row["来源"].startswith("官方活动页在线核实")
    assert evidence.mentions_from(row) == ["量子位", "36氪"]
    assert evidence.score(row, {"在线状态": "有效"})["置信度"] == 100


def test_annotate_marks_expired():
    row = evidence.annotate(_row(), {"在线状态": "失效", "原因": "活动已结束"})
    assert row["截止日期"] == "2000-01-01"
    assert row["置信度"] == "0"


def test_freshness_blocks_before_fetch():
    past = evidence.freshness(_row(截止日期="2026-12-01"), TODAY)
    assert past["state"] == "失效" and "已过" in past["reason"]
    # 入口拿不到官方页 = 无法取证（待核实），不能反过来说活动已失效
    assert evidence.freshness(_row(入口=""), TODAY)["state"] == "待核实"
    media = evidence.freshness(_row(入口="https://www.qbitai.com/2026/12/123.html"), TODAY)
    assert media["state"] == "待核实" and "媒体" in media["reason"]
    assert evidence.freshness(_row(), TODAY) == {"state": "", "reason": ""}


def test_verify_rows_caches_and_skips(tmp_path):
    calls: list[str] = []
    rows = [_row(序号="1"), _row(序号="2", 截止日期="2020-01-01")]
    out = evidence.verify_rows(rows, today=TODAY, cache_dir=tmp_path,
                               fetcher=_page_fetcher({"https://example.com/glm": PAGE_OK}, calls))
    assert calls == ["https://example.com/glm"]      # 过期行根本不抓
    assert out["stats"]["skipped"] == 1
    assert out["stats"]["有效"] == 1
    by_no = {r["序号"]: r for r in out["rows"]}
    assert by_no["2"]["在线状态"] == "失效"
    # 第二次走缓存，不再抓
    calls.clear()
    out2 = evidence.verify_rows([_row(序号="1")], today=TODAY, cache_dir=tmp_path,
                                fetcher=_page_fetcher({"https://example.com/glm": PAGE_OK}, calls))
    assert calls == [] and out2["stats"]["cached"] == 1
    assert out2["rows"][0]["核实方式"] == "live"


def test_verify_rows_fetch_failure_is_pending(tmp_path):
    out = evidence.verify_rows([_row()], today=TODAY, cache_dir=tmp_path,
                               fetcher=_page_fetcher({}))
    assert out["rows"][0]["在线状态"] == "待核实"
    assert out["verified"] == 0


def test_merge_and_verify_limit_and_long_term(tmp_path):
    existing = [
        _row(序号="1", 截止日期="2099-12-31"),                  # 长期：不在这里核
        _row(序号="2", 截止日期="2026-12-30"),
    ]
    fresh = [_row(序号="7", 截止日期="2026-12-31", 来源="线索来源：36氪")]
    pages = {"https://example.com/glm": PAGE_OK}
    out = evidence.merge_and_verify(existing, fresh, today=TODAY, cache_dir=tmp_path,
                                    fetcher=_page_fetcher(pages), verify_limit=1)
    assert out["stats"]["checked"] == 1
    assert [r["序号"] for r in out["reused"]] == ["1"]
    assert out["deferred"] == 1                              # 旧条目 2 被配额挡下
    assert {r["序号"] for r in out["verified"]} == {"7"}
    # 序号撞车时以当天新抓的候选为准
    dup = evidence.merge_and_verify(existing, [_row(序号="2", 来源="线索来源：量子位、36氪")],
                                    today=TODAY, cache_dir=tmp_path, fetcher=_page_fetcher(pages))
    hit = [r for r in dup["verified"] if r["序号"] == "2"]
    assert hit and "36氪" in hit[0]["来源"]


# ---------------------------------------------------------------- 发布日志
def test_publish_log_roundtrip(tmp_path):
    assert publish_log.read(tmp_path) == []
    assert publish_log.append(tmp_path, {"date": TODAY.isoformat(), "stage": "publish", "ok": True,
                                         "channel": "draft", "title": "t"})["ok"]
    publish_log.append(tmp_path, {"date": TODAY.isoformat(), "stage": "publish", "ok": False,
                                  "channel": "ui", "error": "ui_failed"})
    (tmp_path / "publish-log.jsonl").open("a", encoding="utf-8").write("{坏行\n")
    recs = publish_log.read(tmp_path)
    assert len(recs) == 2                      # 坏行被跳过
    s = publish_log.summary(tmp_path)["by_day"][TODAY.isoformat()]
    assert s["records"] == 2 and s["ok"] == 1 and s["fail"] == 1
    assert s["channels"] == {"draft": 1, "ui": 1}
    assert s["failures"][0]["error"] == "ui_failed"


def test_publish_log_survives_unwritable_dir(tmp_path):
    bad = tmp_path / "f" / "publish-log.jsonl"
    bad.parent.write_text("i am a file", encoding="utf-8")  # 目录位置被文件占了
    res = publish_log.append(tmp_path / "f", {"stage": "draft"})
    assert res["error"] in ("OSError", "FileExistsError")


def test_publish_log_fills_missing_date(tmp_path):
    """没传 date 要补今天，否则 by_day 会出现空键、--days 过滤也失效。"""
    publish_log.append(tmp_path, {"stage": "publish", "ok": False, "error": "network"})
    rec = publish_log.read(tmp_path, days=1)[0]
    assert rec["date"] == date.today().isoformat()


# ---------------------------------------------------------------- 通道
def _state(media="MID"):
    return {"steps": {"drafts": {"main": {"ok": True, "media_id": media},
                                 "poster": {"ok": True, "media_id": "PID"}}}}


def test_publish_pair_rejects_mass(monkeypatch, tmp_path):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    res = daily.publish_pair(_state(), TODAY, channel="mass")
    assert res["ok"] is False and res["error"] == "channel_not_allowed"


def test_publish_pair_draft_sends_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    called = []
    monkeypatch.setattr(daily.service, "publish", lambda *a, **k: called.append(k) or {"ok": True})
    res = daily.publish_pair(_state(), TODAY, channel="draft", only="all")
    assert res["ok"] is True and res["pending"] == []
    assert called == []
    assert res["main"]["media_id"] == "MID"


def test_publish_pair_auto_maps_to_freepublish(monkeypatch, tmp_path):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    seen = []

    def fake_publish(media_id, mode="auto", **kw):
        seen.append(mode)
        return {"ok": mode == "freepublish", "errcode": 0 if mode == "freepublish" else 48001}

    monkeypatch.setattr(daily.service, "publish", fake_publish)
    res = daily.publish_pair(_state(), TODAY, channel="auto")
    assert seen == ["freepublish"]             # auto 先打官方发布接口，不直接炸白名单
    assert res["ok"] is True and res["channel"] == "freepublish"


def test_publish_pair_locks_after_success(monkeypatch, tmp_path):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(daily.service, "publish",
                        lambda *a, **k: calls.append(a) or {"ok": True})
    assert daily.publish_pair(_state(), TODAY, channel="freepublish")["ok"]
    again = daily.publish_pair(_state(), TODAY, channel="freepublish")
    assert len(calls) == 1                     # 同一个 media_id 不重复发
    assert again["main"]["skipped"] == "already_published"


def test_next_channel_only_downgrades_on_no_permission():
    assert daily._next_channel("auto", {"errcode": 48001, "channel": "freepublish"}) == "ui"
    assert daily._next_channel("auto", {"error": "network", "channel": "freepublish"}) is None
    assert daily._next_channel("auto", {"errcode": 48001, "channel": "ui"}) is None
    assert daily._next_channel("ui", {"errcode": 48001}) is None


def test_run_daily_rejects_unknown_channel(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    res = daily.run_daily(TODAY, publish=True, channel="mass")
    assert res["ok"] is False and res["error"] == "channel_not_allowed"


def test_register_tasks_rejects_mass():
    res = daily.register_tasks(channel="mass", dry_run=True)
    assert res["ok"] is False and res["error"] == "channel_not_allowed"
    ok = daily.register_tasks(channel="draft", dry_run=True)
    assert ok["ok"] and "--channel" in ok["pub_cmd"] and "draft" in ok["pub_cmd"]


def _fake_gen(monkeypatch):
    """离线跑通 generate / make_drafts：只让发布这一段是真的。"""
    monkeypatch.setattr(daily, "generate", lambda *a, **k: {"ok": True, "main": {"title": "T"}})
    monkeypatch.setattr(daily, "make_drafts",
                        lambda gen, **k: {"main": {"ok": True, "media_id": "MID"},
                                          "poster": {"ok": True, "media_id": "PID"}})


def test_run_daily_auto_downgrades_to_ui(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    _fake_gen(monkeypatch)
    seen = []

    def fake_publish(media_id, mode="auto", **kw):
        seen.append(mode)
        if mode == "freepublish":
            return {"ok": False, "errcode": 48001, "error": "api unauthorized"}
        return {"ok": True, "channel": "ui", "publish_id": "P1"}

    monkeypatch.setattr(daily.service, "publish", fake_publish)
    res = daily.run_daily(TODAY, publish=True, channel="auto")
    assert res["ok"] is True and res["stage"] == "publish"
    assert res["channel"] == "ui"                # 无发布权限自动退 UI 发表
    assert seen == ["freepublish", "ui"]
    assert res["log"]["channel"] == "ui"
    # 降级成功不走重试：日志里只该有 draft + publish 两条
    stages = [r["stage"] for r in publish_log.read(daily.state_dir(), days=9999)]
    assert stages.count("publish") == 1


def test_run_daily_retries_then_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    _fake_gen(monkeypatch)
    monkeypatch.setattr(daily.time, "sleep", lambda s: None)
    calls = []

    def fake_publish(media_id, mode="auto", **kw):
        calls.append(mode)
        return {"ok": False, "error": "network", "detail": "timeout"}

    monkeypatch.setattr(daily.service, "publish", fake_publish)
    res = daily.run_daily(TODAY, publish=True, channel="freepublish", retries=2, backoff=1)
    assert res["ok"] is False and res["stage"] == "publish"
    assert calls == ["freepublish"] * 3          # 首次 + 2 次重试
    assert res["pending"] == ["main"]
    assert "network" in res["log"]["error"]


def test_run_daily_draft_only_reports_ok(tmp_path, monkeypatch):
    """make_drafts 返回按篇结构、没有顶层 ok，不能因此把成功记成失败。"""
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    _fake_gen(monkeypatch)
    res = daily.run_daily(TODAY, publish=False)
    assert res["ok"] is True and res["stage"] == "draft"
    assert res["log"]["media_id"] == "MID"
    assert res["log"]["error"] is None


def test_step_reuses_successful_drafts(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    calls = []
    st = {"steps": {}, "_date": TODAY.isoformat()}

    def fn():
        calls.append(1)
        return {"main": {"ok": True, "media_id": "MID"}, "poster": {"ok": False}}

    daily._step(st, "drafts", fn)
    daily._step(st, "drafts", fn)
    assert len(calls) == 1                        # 已有成功草稿就复用，不重复建


def test_run_daily_only_poster_downgrades_poster(tmp_path, monkeypatch):
    """only=poster 时降级链只看贴图稿，别把没参与的 main 当成失败原因。"""
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    _fake_gen(monkeypatch)
    seen = []

    def fake_publish(media_id, mode="auto", **kw):
        seen.append((media_id, mode))
        if mode == "freepublish":
            return {"ok": False, "errcode": 48001}
        return {"ok": True, "publish_id": "P2"}

    monkeypatch.setattr(daily.service, "publish", fake_publish)
    res = daily.run_daily(TODAY, publish=True, only="poster", channel="auto")
    assert res["ok"] is True and res["channel"] == "ui"
    assert seen == [("PID", "freepublish"), ("PID", "ui")]   # 只碰贴图稿
    assert daily._why({"poster": {"ok": False, "error": "network"}}, "poster") == "poster: network"


def test_publish_pair_draft_without_media_fails(monkeypatch, tmp_path):
    """draft 通道不是「永远 ok」：草稿压根没建成时要如实报错。"""
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    st = {"steps": {"drafts": {"main": {"ok": False, "error": "cover_invalid"}}}}
    res = daily.publish_pair(st, TODAY, channel="draft")
    assert res["ok"] is False and res["pending"] == ["main"]
