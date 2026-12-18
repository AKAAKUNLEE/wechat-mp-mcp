"""离线测试：所有网络请求均被 monkeypatch，不触碰真实公众号。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wechat_mp_mcp import cover, render, workflow  # noqa: E402
from wechat_mp_mcp.config import Config, ConfigError  # noqa: E402
from wechat_mp_mcp.wechat_api import WeChatAPIError, WeChatClient, diagnose_error  # noqa: E402


# ------------------------------------------------------------------ 配置
def test_config_requires_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)
    monkeypatch.delenv("WECHAT_APP_SECRET", raising=False)
    cfg = Config.load(tmp_path)
    with pytest.raises(ConfigError) as ei:
        cfg.require_credentials()
    assert "开发接口管理" in str(ei.value)


def test_config_roundtrip_and_mask(tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)
    monkeypatch.delenv("WECHAT_APP_SECRET", raising=False)
    cfg = Config.load(tmp_path)
    cfg.app_id = "wx_TEST_0000000000"
    cfg.app_secret = "TEST_SECRET_0000000000000000000000"
    cfg.save()

    reloaded = Config.load(tmp_path)
    assert reloaded.app_id == "wx_TEST_0000000000"
    pub = reloaded.public()
    assert pub["app_secret"] != reloaded.app_secret
    assert pub["app_secret"].startswith("TE") and pub["app_secret"].endswith("00")
    assert "*" in pub["app_secret"]


def test_env_overrides_file(tmp_path, monkeypatch):
    cfg = Config.load(tmp_path)
    cfg.app_id = "from-file"
    cfg.save()
    monkeypatch.setenv("WECHAT_APP_ID", "from-env")
    assert Config.load(tmp_path).app_id == "from-env"


def test_corrupt_config_raises(tmp_path):
    (tmp_path / "config.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        Config.load(tmp_path)


# ------------------------------------------------------------------ API
class FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        return FakeResp(self.responses.pop(0))

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return FakeResp(self.responses.pop(0))


def make_client(tmp_path, responses):
    c = WeChatClient("wxid", "secret", cache_dir=tmp_path)
    c.session = FakeSession(responses)
    return c


def test_token_is_cached_to_disk(tmp_path):
    c = make_client(tmp_path, [{"access_token": "TOKEN1", "expires_in": 7200}])
    assert c.get_access_token() == "TOKEN1"

    fresh = WeChatClient("wxid", "secret", cache_dir=tmp_path)
    fresh.session = FakeSession([])  # 有任何网络请求都会 IndexError
    assert fresh.get_access_token() == "TOKEN1"


def test_token_cache_ignores_other_appid(tmp_path):
    c = make_client(tmp_path, [{"access_token": "TOKEN-A", "expires_in": 7200}])
    c.get_access_token()
    other = make_client(tmp_path, [{"access_token": "TOKEN-B", "expires_in": 7200}])
    other.app_id = "wx-other"
    assert other.get_access_token() == "TOKEN-B"


def test_ip_whitelist_error_is_diagnosed(tmp_path):
    c = make_client(tmp_path, [{"errcode": 40164, "errmsg": "invalid ip 203.0.113.7 ipv6 ::ffff:203.0.113.7, not in whitelist"}])
    with pytest.raises(WeChatAPIError) as ei:
        c.get_access_token()
    info = diagnose_error(ei.value)
    assert info["need_ip_whitelist"] is True
    assert info["current_ip"] == "203.0.113.7"
    assert "IP 白名单" in info["next_step"]


def test_token_expired_retries_once(tmp_path):
    c = make_client(
        tmp_path,
        [
            {"access_token": "T1", "expires_in": 7200},
            {"errcode": 42001, "errmsg": "access_token expired"},
            {"access_token": "T2", "expires_in": 7200},
            {"errcode": 0, "errmsg": "ok", "media_id": "MID"},
        ],
    )
    res = c.add_draft([{"title": "t", "thumb_media_id": "TH", "content": "<p>x</p>"}])
    assert res["media_id"] == "MID"


def test_no_publish_permission_maps_to_fallback_code():
    err = WeChatAPIError(48001, "api unauthorized")
    assert err.to_dict()["meaning"].startswith("接口未授权")


def test_unknown_errcode_still_returns_dict():
    info = WeChatAPIError(-1, "boom").to_dict()
    assert info["ok"] is False and info["errcode"] == -1


# ------------------------------------------------------------------ 排版
def test_render_inlines_styles():
    res = render.markdown_to_html("# 标题\n\n正文 **加粗**\n\n- a\n- b\n")
    assert res["ok"] if "ok" in res else True
    assert 'style="' in res["html"]
    assert "<h1 style=" in res["html"]
    assert "<strong style=" in res["html"]
    assert "<li style=" in res["html"]


def test_render_uploads_local_images():
    seen = []

    def resolver(src):
        seen.append(src)
        return {"path": src, "url": "https://mmbiz.qpic.cn/abc"}

    res = render.markdown_to_html("![](images/a.png)\n", image_resolver=resolver)
    assert seen == ["images/a.png"]
    assert "mmbiz.qpic.cn" in res["html"]
    assert res["unresolved_images"] == []


def test_render_reports_unresolved_images():
    res = render.markdown_to_html("![](images/b.png)\n")
    assert res["unresolved_images"] == ["images/b.png"]


def test_build_article_truncates_digest():
    built = render.build_article(title="t", html="<p>x</p>", digest="字" * 200, thumb_media_id="TH")
    assert len(built["article"]["digest"]) <= 120
    assert any("摘要" in w for w in built["warnings"])


def test_build_article_requires_thumb():
    built = render.build_article(title="t", html="<p>x</p>", digest="d")
    assert built["ok"] is False
    assert any("thumb_media_id" in w for w in built["warnings"])


# ------------------------------------------------------------------ 封面
def test_cover_size_and_format(tmp_path):
    out = tmp_path / "c.jpg"
    res = cover.make_cover("测试标题，用于验证封面尺寸是否符合公众号要求", out, subtitle="副标题", tag="教程")
    assert res["ok"]
    assert res["size"] == {"width": 900, "height": 500}
    assert out.exists() and out.stat().st_size > 5000


def test_cover_unknown_palette_falls_back(tmp_path):
    res = cover.make_cover("标题", tmp_path / "d.jpg", palette="nope")
    assert res["ok"]


def test_check_image_flags_oversize(tmp_path):
    from PIL import Image

    p = tmp_path / "big.png"
    Image.new("RGB", (2400, 1200), "white").save(p)
    info = cover.check_image(p)
    assert info["ok"] is False and info["warnings"]


def test_sanitize_filename():
    assert cover.sanitize_filename('a/b:c*?"<>|d') == "a_b_c______d"


# ------------------------------------------------------------------ 工作流抽取
SAMPLE = """# 示例教程

广告：扫码入群领资料

## 第一步：获取密钥

1. 打开后台
2. 点击启用

## 第二步：连接

1. 填入 AppID
2. 如果提示 IP 不在白名单，把 IP 加入白名单

## 第三步：生成

1. 提供语料
2. 创建草稿
"""


def test_workflow_extracts_steps_and_strips_ads():
    flow = workflow.extract_workflow(SAMPLE)
    assert flow["step_count"] == 3
    assert all("扫码" not in s["description"] for s in flow["steps"])
    assert flow["branches"], "应识别出白名单分支"
    assert "IP 白名单" in "".join(flow["inputs_total"])


def test_workflow_plain_text_is_copy_ready():
    text = workflow.to_plain_text(workflow.extract_workflow(SAMPLE))
    assert "步骤 1" in text and "输入：" in text and "输出：" in text


def test_workflow_markdown_has_headings():
    md = workflow.to_markdown(workflow.extract_workflow(SAMPLE))
    assert md.startswith("# ")
    assert md.count("## ") >= 3


def test_workflow_save_writes_both_files(tmp_path):
    flow = workflow.extract_workflow(SAMPLE)
    paths = workflow.save(flow, tmp_path, "demo")
    assert Path(paths["txt"]).exists() and Path(paths["md"]).exists()
