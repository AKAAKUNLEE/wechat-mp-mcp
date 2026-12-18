"""会员体系离线测试：注册 / 限次 / 超限移除直链 / 跨日重置 / 幂等 / 并发 / 授权 / 直链 / Webhook。"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import timedelta

import pytest

from wechat_mp_mcp.member import app as member_app
from wechat_mp_mcp.member import links, members, quota
from wechat_mp_mcp.member.config import MemberConfig
from wechat_mp_mcp.member.downloads import StaticUrlEngine, validate_library_file
from wechat_mp_mcp.member.oauth import OAuthClient
from wechat_mp_mcp.member.wechat import check_signature, parse_message, split_text
from wechat_mp_mcp.member.web import MemberServer

DIRECT_URL = "https://dl.example.com/report.pdf"
PAN_URL = "https://pan.example.com/s/abc"

LIBRARY = {
    "libraries": {
        "default": {
            "title": "测试下载中心",
            "aliases": ["资源", "下载"],
            "items": [
                {
                    "id": "report",
                    "title": "年度报告.pdf",
                    "aliases": ["报告"],
                    "methods": [
                        {"type": "url", "label": "直接下载", "url": DIRECT_URL},
                        {"type": "pan", "label": "网盘下载", "url": PAN_URL, "code": "abcd"},
                        {"type": "keyword", "label": "回复关键词", "keyword": "报告"},
                    ],
                },
                {
                    "id": "only-pan",
                    "title": "仅网盘.zip",
                    "methods": [{"type": "pan", "label": "网盘下载", "url": PAN_URL, "code": "x1"}],
                },
            ],
        }
    }
}


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    for env in ("WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT", "WECHAT_MP_MEMBER_ADMIN_OPENIDS", "WECHAT_MP_TOKEN",
                "WECHAT_MP_MEMBER_LINK_ENGINE"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path))
    tmp_path.joinpath("member").mkdir(parents=True, exist_ok=True)
    tmp_path.joinpath("member", "library.json").write_text(json.dumps(LIBRARY, ensure_ascii=False), encoding="utf-8")
    return MemberConfig.load()


@pytest.fixture()
def svc(cfg):
    return member_app.build(config=cfg, public_base_url="https://m.example.com")


@pytest.fixture()
def db(cfg):
    """只建库不走路由，供纯配额测试使用。"""
    from wechat_mp_mcp.member.db import init_db

    init_db(cfg.db_file)
    return cfg.db_file


# ---------------- 注册 ----------------


def test_first_message_registers_member(svc, cfg):
    r = svc.handle_text("openid-A", "帮助", msg_id="1")
    m = members.get_member(cfg.db_file, "openid-A")
    assert m is not None and m["reg_channel"] == "keyword" and m["subscribe"] == 1
    assert r.kind == "help"


def test_subscribe_event_registers_and_welcomes(svc, cfg):
    r = svc.handle_event("openid-B", "subscribe")
    assert r is not None and "欢迎加入会员" in r.text
    assert members.get_member(cfg.db_file, "openid-B")["reg_channel"] == "subscribe"


def test_unsubscribe_then_resubscribe(svc, cfg):
    svc.handle_event("openid-C", "subscribe")
    unsub = svc.handle_event("openid-C", "unsubscribe")
    assert unsub is None or unsub.text == ""  # 取消关注不回消息
    assert members.get_member(cfg.db_file, "openid-C")["subscribe"] == 0
    svc.handle_event("openid-C", "subscribe")
    m = members.get_member(cfg.db_file, "openid-C")
    assert m["subscribe"] == 1 and m["reg_channel"] == "subscribe"


def test_menu_click_routes_to_download(svc):
    r = svc.handle_event("openid-D", "CLICK", raw="report")
    assert r.kind == "grant" and DIRECT_URL in r.text


# ---------------- 每日次数 ----------------


def test_five_direct_then_removed(svc, cfg):
    for i in range(5):
        r = svc.handle_text("u1", "下载 报告", msg_id=f"m{i}")
        assert r.kind == "grant" and DIRECT_URL in r.text
        assert f"（今日直链 {i + 1}/5" in r.text
    for i in range(5, 9):
        r = svc.handle_text("u1", "下载 报告", msg_id=f"m{i}")
        assert r.kind == "over_limit"
        assert DIRECT_URL not in r.text, "超限后回复中不得出现直链"
        assert "http" not in r.text.replace(PAN_URL, ""), "除网盘外不应有其他链接"
        assert PAN_URL in r.text and "abcd" in r.text
    assert quota.used_today(cfg.db_file, "u1") == 5


def test_daily_limit_counts_commands_not_resources(svc, cfg):
    svc.handle_text("u2", "下载 报告", msg_id="a")
    svc.handle_text("u2", "下载 仅网盘", msg_id="b")
    assert quota.used_today(cfg.db_file, "u2") == 2


def test_over_limit_without_indirect_gives_clear_message(svc, cfg):
    cfg.daily_direct_limit = 0
    r = svc.handle_text("u3", "下载 报告", msg_id="x")
    assert r.kind == "over_limit"
    assert DIRECT_URL not in r.text
    assert "次数已用完" in r.text and "00:00" in r.text


def test_reset_next_day(cfg, db):
    tomorrow = quota.local_now() + timedelta(days=1)
    for i in range(5):
        quota.consume(cfg.db_file, "u4", limit=5, msg_id=f"d{i}")
    q = quota.consume(cfg.db_file, "u4", limit=5, msg_id="d5")
    assert not q.allowed and q.used == 5
    q = quota.consume(cfg.db_file, "u4", limit=5, msg_id="d6", now=tomorrow)
    assert q.allowed and q.used == 1 and q.remaining == 4
    assert quota.used_today(cfg.db_file, "u4") == 5  # 今天仍是 5，不跨日串号


def test_idempotent_on_same_msg_id(svc, cfg):
    for _ in range(3):
        svc.handle_text("u5", "下载 报告", msg_id="same")
    assert quota.used_today(cfg.db_file, "u5") == 1


def test_admin_unlimited(svc, cfg):
    cfg.admin_openids = ("boss",)
    for i in range(8):
        r = svc.handle_text("boss", "下载 报告", msg_id=f"b{i}")
        assert DIRECT_URL in r.text
    assert quota.used_today(cfg.db_file, "boss") == 0


def test_concurrent_consume_never_exceeds_limit(cfg, db):
    results: list[bool] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        q = quota.consume(cfg.db_file, "race", limit=5, msg_id=f"c{i}")
        with lock:
            results.append(q.allowed)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 5
    assert quota.used_today(cfg.db_file, "race") == 5


# ---------------- 其他命令 ----------------


def test_status_and_rules(svc):
    assert "剩余直链次数：5" in svc.handle_text("u6", "我的", msg_id="s").text
    assert "每天 0 点" in svc.handle_text("u6", "规则", msg_id="r").text
    assert "年度报告.pdf" in svc.handle_text("u6", "资源", msg_id="l").text


def test_unknown_resource_falls_back_to_guide(svc):
    r = svc.handle_text("u7", "不存在的资源", msg_id="k")
    assert r.kind == "unknown" and "没有找到" in r.text


def test_bare_resource_name_works(svc):
    r = svc.handle_text("u8", "报告", msg_id="n")
    assert r.kind == "grant"


# ---------------- 直链与授权 ----------------


def test_local_direct_link_is_signed_and_bound(cfg, tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"hello")
    engine = member_app.make_engine(cfg, "https://m.example.com")
    url = engine.direct_url({"id": "report"}, {"type": "local", "path": str(f)}, "openid-X")
    signed = url.rsplit("/f/", 1)[1]
    info = links.verify(cfg.links_file, signed)
    assert info and info["openid"] == "openid-X"
    token = signed.split(".")[0]
    assert links.verify(cfg.links_file, token + ".deadbeef") is None
    assert links.verify(cfg.links_file, token) is None


def test_static_engine_passes_url():
    engine = StaticUrlEngine()
    assert engine.direct_url({"id": "r"}, {"type": "url", "url": DIRECT_URL}, "x") == DIRECT_URL


def test_oauth_state_roundtrip():
    from urllib.parse import unquote

    c = OAuthClient("appid", "secret", "https://m.example.com")
    url = c.authorize_url("openid-Z", "/member/openid-Z")
    assert "snsapi_userinfo" in url and "state=" in url
    state = url.split("state=", 1)[1].split("#")[0]
    assert c.parse_state(unquote(state)) == ("openid-Z", "/member/openid-Z")
    with pytest.raises(Exception):
        c.parse_state(state)  # 已消费


# ---------------- Webhook ----------------


def _xml(openid: str, content: str, msg_id: str, msg_type: str = "text", **extra) -> str:
    parts = [
        "<ToUserName><![CDATA[gh_test]]></ToUserName>",
        f"<FromUserName><![CDATA[{openid}]]></FromUserName>",
        f"<CreateTime>{int(time.time())}</CreateTime>",
        f"<MsgType><![CDATA[{msg_type}]]></MsgType>",
    ]
    if msg_type == "text":
        parts.append(f"<Content><![CDATA[{content}]]></Content>")
        parts.append(f"<MsgId>{msg_id}</MsgId>")
    for k, v in extra.items():
        parts.append(f"<{k}><![CDATA[{v}]]></{k}>")
    return "<xml>" + "".join(parts) + "</xml>"


def test_signature_check():
    token, ts, nonce = "tk", "1700000000", "abc"
    sig = hashlib.sha1("".join(sorted([token, ts, nonce])).encode()).hexdigest()
    assert check_signature(token, sig, ts, nonce)
    assert not check_signature(token, "0" * 40, ts, nonce)


def test_parse_event_message():
    msg = parse_message(_xml("o1", "", "", msg_type="event", Event="subscribe"))
    assert msg.is_event and msg.event == "subscribe" and msg.from_user == "o1"


def test_server_handles_message_and_removes_direct_after_limit(cfg, db):
    sent: list[str] = []

    class Sender:
        def send_text(self, openid, text):
            sent.append(text)
            return [{"ok": True}]

    app = MemberServer(data_dir=cfg.data_dir, public_base_url="https://m.example.com", sender=Sender())
    for i in range(6):
        reply = app.handle_wechat_message(_xml("o2", "下载 报告", f"w{i}"))
        app.reply("o2", reply)
    assert DIRECT_URL in sent[4] and DIRECT_URL not in sent[5]


def test_download_guard(cfg, db, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    app = MemberServer(data_dir=cfg.data_dir, public_base_url="https://m.example.com", sender=object())
    signed = links.issue(cfg.links_file, openid="o3", item_id="report", path=str(f), ttl_seconds=60)
    assert app.download(signed, "")[0] == 401
    assert app.download(signed, "someone-else")[0] == 403
    status, headers, body = app.download(signed, "o3")
    assert status == 200 and headers["Content-Type"].startswith("text/plain") and body == f
    for i in range(5):
        quota.consume(cfg.db_file, "o3", limit=5, msg_id=f"z{i}")
    assert app.download(signed, "o3")[0] == 429


def test_split_text_respects_byte_limit():
    text = "\n".join(f"第{i}行 https://example.com/{i}" for i in range(200))
    chunks = split_text(text, max_bytes=300)
    assert all(len(c.encode()) <= 300 for c in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")


def test_library_validation_reports_missing_file(tmp_path):
    lib = {
        "libraries": {
            "default": {"items": [
                {"id": "a", "methods": [{"type": "local", "path": "not-exist.pdf"}]},
                {"id": "a", "methods": [{"type": "pan", "url": "https://p"}]},
            ]}
        }
    }
    p = tmp_path / "library.json"
    p.write_text(json.dumps(lib), encoding="utf-8")
    res = validate_library_file(p)
    assert not res["ok"]
    assert any("本地文件不存在" in e for e in res["errors"])
    assert any("id 重复" in e for e in res["errors"])
    assert any("提取码" in w for w in res["warnings"])
