"""在线核实（livecheck）离线单测：只喂页面原文，不联网。"""

from datetime import date

from wechat_mp_mcp import ai_deal_daily as dd
from wechat_mp_mcp import livecheck as lc

TODAY = date(2026, 12, 11)


def page(text: str, title: str = "活动页") -> dict:
    return {"ok": True, "text": text, "title": title, "method": "requests"}


def card(**kw) -> dict:
    base = {"序号": "t", "标题": "测试活动", "优惠内容": "注册领 16 元通用代金券",
            "截止日期": "2026-12-31", "入口": "https://example.com", "来源": "官方活动页"}
    base.update(kw)
    return base


def test_claim_hit_is_valid():
    r = lc.judge(card(), page("新用户注册即可领取 16 元通用代金券，有效期 30 天。" * 3), TODAY)
    assert r["在线状态"] == "有效"
    assert "16元" in r["证据"] or "16 元" in r["证据"]


def test_claim_miss_is_pending():
    r = lc.judge(card(), page("硅基流动统一登录 手机号登录 验证码登录 " * 8), TODAY)
    assert r["在线状态"] == "待核实"
    assert "未在页面出现" in r["证据"]


def test_end_word_is_expired():
    r = lc.judge(card(), page("本活动已结束，感谢参与。" + "说明文字" * 40), TODAY)
    assert r["在线状态"] == "失效"
    assert "已结束" in r["证据"]


def test_past_deadline_sentence_is_expired():
    r = lc.judge(card(), page("活动时间 2026年11月1日 - 2026年11月30日，截止 2026年11月30日。"
                              + "其他内容" * 40), TODAY)
    assert r["在线状态"] == "失效"


def test_rule_sentence_with_past_start_is_not_expired():
    """「2023年10月31日开始，结束时间以官网通知为准」是规则，不是已截止。"""
    text = ("三、活动时间 2023年10月31日开始，结束时间以活动官网通知为准（活动期间如有调整，"
            "以届时活动页面展示为准）。一、活动权益 可领取300元云工开物学生专属优惠券。")
    r = lc.judge(card(优惠内容="学生认证后领 300 元云资源无门槛券", 截止日期="2099-12-31"),
                 page(text + "补充" * 60), TODAY)
    assert r["在线状态"] == "有效"


def test_open_ended_range_is_not_expired():
    """「2026 年 11 月 13 日 00:00:00 - 官方通知结束时间」结束日未知，不能判失效。"""
    text = ("活动时间 2026 年 11 月 13 日 00:00:00 - 官方通知结束时间（本活动所有时间均以北京时间"
            "为准）。每邀请 1 人双方各得 500 积分，单账号最高 3500 积分。")
    r = lc.judge(card(优惠内容="每邀请 1 人双方各得 500 积分，单账号上限 3500 积分",
                      截止日期="2026-12-31"), page(text + "规则" * 40), TODAY)
    assert r["在线状态"] == "有效"


def test_past_library_deadline_is_expired():
    r = lc.judge(card(截止日期="2026-12-10"), page("16 元 代金券 " * 30), TODAY)
    assert r["在线状态"] == "失效"
    assert "已过" in r["原因"]


def test_fetch_failure_is_pending():
    r = lc.judge(card(), {"ok": False, "reason": "HTTP 403"}, TODAY)
    assert r["在线状态"] == "待核实"
    assert "403" in r["原因"]


def test_non_url_entry_does_not_fetch():
    r = lc.fetch("百炼 Token Plan 页")
    assert r["ok"] is False
    assert "不是链接" in r["reason"]


def test_merge_promotes_valid_and_drops_expired():
    cards = [card(序号="a", 核实方式="wiki"), card(序号="b", 核实方式="wiki"),
             card(序号="c", 核实方式="wiki")]
    live = {"items": {
        "a": {"在线状态": "有效", "在线核实时间": "2026-12-11 06:02", "证据": "16元"},
        "b": {"在线状态": "失效", "在线核实时间": "2026-12-11 06:02", "证据": "活动已结束"},
        "c": {"在线状态": "待核实", "在线核实时间": "2026-12-11 06:02", "证据": ""},
    }}
    out = {c["序号"]: c for c in lc.merge(cards, live)}
    assert out["a"]["核实方式"] == "live" and out["a"]["核实时间"] == "2026-12-11"
    assert out["a"]["来源"].startswith("官方活动页")
    assert out["b"]["截止日期"] == "2000-01-01"
    assert out["c"]["核实方式"] == "wiki"

    # 失效条目被选题自动剔除，有效条目能上版
    picked = dd.pick(list(out.values()), TODAY, used={}, limit=6)
    assert {c["序号"] for c in picked["chosen"]} == {"a", "c"}


def test_verify_phrase_marks_wiki_source():
    assert "知识库整理" in dd.verify_phrase({"核实方式": "wiki", "核实时间": "2026-12-11"})
    assert "已核对官方活动页" in dd.verify_phrase({"核实方式": "live", "在线状态": "有效",
                                                  "核实时间": "2026-12-11"})


def test_live_window_covering_today_is_valid():
    """「活动时间：2026.12.10 - 2027.1.31」覆盖今天，证明活动在跑。"""
    r = lc.judge(card(优惠内容="为全国老师送会员，限时免费"), page(
        "活动时间：2026.12.10 - 2027.1.31 按月发放，共计 6 个月。" + "权益说明" * 30), TODAY)
    assert r["在线状态"] == "有效"
    assert "活动时间覆盖今天" in r["证据"]


def test_live_window_ended_is_expired():
    r = lc.judge(card(), page("活动时间：2026.11.01 - 2026.11.30 期间领取 16 元代金券。"
                              + "说明" * 40), TODAY)
    assert r["在线状态"] == "失效"


def test_single_weak_hit_is_pending():
    """只命中一个数字，其余承诺全不沾边 → 待核实，不能算有效。"""
    text = ("有效期 30 天，可用于 ECS 与百炼。详细规则见活动页。") + "条款" * 60
    r = lc.judge(card(优惠内容="首月 300 元额度 + 500 积分 + 30 天试用"), page(text), TODAY)
    assert r["在线状态"] == "待核实"
    assert "仅命中" in r["证据"]
