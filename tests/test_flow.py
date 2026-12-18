"""草稿编排链路的离线端到端测试（网络全部 mock）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wechat_mp_mcp import service, wechat_api  # noqa: E402
from wechat_mp_mcp.config import Config  # noqa: E402


class _Resp:
    def __init__(self, payload, status=200):
        self._p = payload
        self.status_code = status
        self.text = ""

    def json(self):
        return self._p


class _Session:
    def __init__(self, *, publish_errcode=0, fail_thumb=False, mass_errcode=0):
        self.publish_errcode = publish_errcode
        self.mass_errcode = mass_errcode
        self.fail_thumb = fail_thumb
        self.uploaded = []
        self.bodies = []
        self.calls = []

    def get(self, url, params=None, timeout=None):
        return _Resp({"access_token": "TK", "expires_in": 7200})

    def request(self, method, url, **kw):
        self.calls.append(url)
        if "add_material" in url:
            body = kw.get("files") or {}
            content = body["media"][1]
            size = len(content.read()) if hasattr(content, "read") else 0
            self.uploaded.append({"endpoint": url, "size": size})
            if self.fail_thumb and "cover_" in str(body["media"][0]):
                return _Resp({"errcode": 45009, "errmsg": "reach max api daily quota limit"})
            return _Resp({"media_id": f"M{len(self.uploaded)}", "url": f"https://mmbiz.qpic.cn/f{len(self.uploaded)}"})
        if "draft/add" in url:
            self.bodies.append(kw.get("data"))
            return _Resp({"media_id": "DRAFT_1"})
        if "draft/batchget" in url:
            return _Resp({"total_count": 1, "item": [{"media_id": "D1", "update_time": 1,
                                                      "content": {"news_item": [{"title": "最新草稿"}]}}]})
        if "freepublish/submit" in url:
            if self.publish_errcode:
                return _Resp({"errcode": self.publish_errcode, "errmsg": "api unauthorized"})
            return _Resp({"publish_id": "PUB_1"})
        if "mass/sendall" in url:
            if self.mass_errcode:
                return _Resp({"errcode": self.mass_errcode, "errmsg": "api unauthorized"})
            return _Resp({"msg_id": "MSG_1", "msg_data_id": "MD_1"})
        if "mass/preview" in url:
            return _Resp({"msg_id": "PV_1"})
        if "message/mass/get" in url:
            return _Resp({"msg_status": 0, "sent_count": 10, "error_count": 0, "total_count": 10})
        if "account/getaccountbasicinfo" in url:
            return _Resp({"errcode": 0, "account_type": 1, "principal_type": 0, "principal_name": "测试",
                          "wx_verify_info": {"qualification_verify": False}})
        return _Resp({"errcode": 0, "errmsg": "ok"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)
    monkeypatch.delenv("WECHAT_APP_SECRET", raising=False)

    def fake_load(cls, config_dir=None):
        cfg = Config(config_dir=tmp_path)
        cfg.app_id = "wxDEMO"
        cfg.app_secret = "demosecret"
        return cfg

    monkeypatch.setattr(Config, "load", classmethod(fake_load))
    # 媒体目录也重定向到临时目录，避免污染 ~/.wechat-mp
    monkeypatch.setattr(service, "MEDIA_DIR", tmp_path / "media")

    sessions = {}

    def fake_init(self, app_id, app_secret, **kw):
        real_init(self, app_id, app_secret, **kw)
        self.session = sessions.setdefault("cur", _Session())

    real_init = wechat_api.WeChatClient.__init__
    monkeypatch.setattr(wechat_api.WeChatClient, "__init__", fake_init)
    return tmp_path, sessions


def _article_md(tmp_path: Path) -> Path:
    (tmp_path / "images").mkdir(exist_ok=True)
    Image.new("RGB", (600, 300), "#eef").save(tmp_path / "images" / "fig.png")
    md = tmp_path / "a.md"
    md.write_text("# 标题\n\n正文段落。\n\n![图](images/fig.png)\n\n## 小节\n\n- 甲\n- 乙\n", encoding="utf-8")
    return md


def test_create_draft_full_chain(env):
    tmp_path, sessions = env
    md = _article_md(tmp_path)
    res = service.create_draft(title="测试文章", markdown_text=str(md), base_dir=str(tmp_path))

    assert res["ok"] is True
    assert res["media_id"] == "DRAFT_1"
    assert res["cover"]["source"] == "generated"
    # 正文图 + 封面 = 2 次素材上传
    assert len(sessions["cur"].uploaded) == 2
    assert res["images_uploaded"][0]["url"].startswith("https://mmbiz.qpic.cn")
    assert res["unresolved_images"] == []

    payload = sessions["cur"].bodies[0].decode("utf-8")
    assert "mmbiz.qpic.cn" in payload
    assert "images/fig.png" not in payload


def test_create_draft_rejects_empty_body(env):
    tmp_path, _ = env
    res = service.create_draft(title="空", markdown_text="   ")
    assert res["ok"] is False and res["error"] == "empty_content"


def test_create_draft_uses_user_cover(env):
    tmp_path, sessions = env
    cov = tmp_path / "my_cover.png"
    Image.new("RGB", (900, 500), "#2b6cb0").save(cov)
    md = tmp_path / "b.md"
    md.write_text("正文足够长的内容用于通过长度校验。", encoding="utf-8")
    res = service.create_draft(title="自定义封面", markdown_text=str(md), cover_path=str(cov))
    assert res["ok"] and res["cover"]["source"] == "user"


def test_create_draft_reports_thumb_failure(env):
    tmp_path, sessions = env
    sessions["cur"] = _Session(fail_thumb=True)
    md = tmp_path / "c.md"
    md.write_text("正文足够长的内容用于通过长度校验。", encoding="utf-8")
    res = service.create_draft(title="封面上传失败", markdown_text=str(md))
    assert res["ok"] is False
    assert res["errcode"] == 45009


def test_health_ok_when_token_and_probe_pass(env):
    tmp_path, _ = env
    res = service.health(probe=True)
    assert res["ok"] is True and res["connected"] is True
    assert "capabilities" in res


def test_health_maps_ip_whitelist(tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)
    monkeypatch.delenv("WECHAT_APP_SECRET", raising=False)

    def fake_load(cls, config_dir=None):
        cfg = Config(config_dir=tmp_path)
        cfg.app_id, cfg.app_secret = "wx", "sec"
        return cfg

    monkeypatch.setattr(Config, "load", classmethod(fake_load))

    class _BadSession(_Session):
        def get(self, url, params=None, timeout=None):
            return _Resp({"errcode": 40164, "errmsg": "invalid ip 198.51.100.23, not in whitelist"})

    real_init = wechat_api.WeChatClient.__init__

    def fake_init(self, app_id, app_secret, **kw):
        real_init(self, app_id, app_secret, **kw)
        self.session = _BadSession()

    monkeypatch.setattr(wechat_api.WeChatClient, "__init__", fake_init)
    res = service.health()
    assert res["connected"] is False
    assert res["current_ip"] == "198.51.100.23"
    assert res["how_to_fix"]


def test_publish_latest_draft_picks_newest(env):
    _, _ = env
    res = service.publish_latest_draft()
    assert res["ok"] and res["publish_id"] == "PUB_1"
    assert res["draft_title"] == "最新草稿"


def test_publish_without_permission_gives_fallback(env):
    _, sessions = env
    # 发布与群发都无权限时才该失败
    sessions["cur"] = _Session(publish_errcode=48001, mass_errcode=48001)
    res = service.publish("DRAFT_1", mode="freepublish")
    assert res["ok"] is False
    assert "认证" in res["fallback"]


def test_publish_auto_falls_back_to_ui(env, monkeypatch):
    """freepublish 无权限时 auto 自动改走后台 UI 发表——这才是「直接发布」的实际路径。"""
    _, sessions = env
    sessions["cur"] = _Session(publish_errcode=48001)
    calls = []

    def fake_ui(media_id, *, confirm=False, notify=True, headless=False, scan_wait=0):
        calls.append({"media_id": media_id, "confirm": confirm, "notify": notify})
        return {"ok": True, "stage": "submitted", "media_id": media_id}

    monkeypatch.setattr("wechat_mp_mcp.ui_publish.publish_via_ui", fake_ui)
    res = service.publish("DRAFT_1", mode="auto", confirm=True, scan_wait=180)
    assert res["ok"] is True
    assert res["chosen"] == "ui"
    assert calls and calls[0]["media_id"] == "DRAFT_1" and calls[0]["confirm"] is True
    assert "自动改用后台 UI 发表" in res["fallback_reason"]


def test_publish_auto_prefers_freepublish_when_available(env):
    _, sessions = env
    sessions["cur"] = _Session()
    res = service.publish("DRAFT_1", mode="auto")
    assert res["chosen"] == "freepublish"
    assert res["publish_id"] == "PUB_1"


def test_publish_mass_is_refused(env):
    """本工具不走群发：mass 在 service.publish 入口就要被拒，连客户端都不建。"""
    _, sessions = env
    res = service.publish("DRAFT_1", mode="mass", tag_id=2)
    assert res["ok"] is False and res["error"] == "channel_not_allowed"
    assert "cur" not in sessions                # 一个请求都没发出去


def test_publish_article_refuses_require_mass(env):
    tmp_path, sessions = env
    md = tmp_path / "m.md"
    md.write_text("这是一篇用于测试的文章正文，内容足够长。", encoding="utf-8")
    res = service.publish_article(title="T", markdown_text=str(md), require_mass=True, confirm=True)
    assert res["ok"] is False and res["error"] == "channel_not_allowed"
    assert "cur" not in sessions


def test_publish_preview_requires_openid(env):
    _, _ = env
    bad = service.publish("DRAFT_1", mode="preview")
    assert bad["ok"] is False and bad["error"] == "missing_openid"
    ok = service.publish("DRAFT_1", mode="preview", tag_id="oABC123")
    assert ok["ok"] is True and ok["touser"] == "oABC123"


def test_mass_status_maps_code(env):
    _, _ = env
    res = service.mass_status("MSG_1")
    assert res["status"] == "send_success"
    assert res["sent_count"] == 10


def test_account_info_flags_unverified(env):
    _, _ = env
    info = service.account_info()
    assert info["can_mass_send"] is False
    assert "微信认证" in info["next_step"]


def test_publish_article_needs_confirm(env):
    """核心安全设计：不 confirm 只建草稿，绝不对外发送。"""
    tmp_path, sessions = env
    md = tmp_path / "p.md"
    md.write_text("这是一篇用于测试直接发布的文章正文，内容足够长。", encoding="utf-8")
    res = service.publish_article(title="待发布文章", markdown_text=str(md))
    assert res["ok"] is False and res["need_confirm"] is True
    assert res["media_id"] == "DRAFT_1"
    # 没有发生任何群发调用
    assert not any("mass" in u or "freepublish" in u for u in sessions["cur"].calls)


def test_publish_article_confirmed_publishes(env, monkeypatch):
    tmp_path, sessions = env
    sessions["cur"] = _Session(publish_errcode=48001)
    seen = {}

    def fake_ui(media_id, *, confirm=False, notify=True, headless=False, scan_wait=0):
        seen.update(media_id=media_id, confirm=confirm)
        return {"ok": True, "stage": "submitted"}

    monkeypatch.setattr("wechat_mp_mcp.ui_publish.publish_via_ui", fake_ui)
    md = tmp_path / "q.md"
    md.write_text("确认发布路径：正文内容足够长，可以正常通过校验。", encoding="utf-8")
    res = service.publish_article(title="直接发布", markdown_text=str(md), confirm=True)
    assert res["ok"] is True
    assert res["stage"] == "published"
    assert res["publish"]["chosen"] == "ui"
    assert seen == {"media_id": "DRAFT_1", "confirm": True}


def test_schedule_dry_run(env):
    res = service.schedule(time_str="09:00", dry_run=True)
    assert res["dry_run"] and "09:00" in res["time"]
    assert "publish-latest" in res["would_run"]
