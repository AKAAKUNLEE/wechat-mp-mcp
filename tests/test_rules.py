"""老规矩固化相关的离线测试：MCP 工具、CLI 子命令、引导文案与默认终点语义。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wechat_mp_mcp import cli, rules, service, wechat_api  # noqa: E402
from wechat_mp_mcp.config import Config  # noqa: E402


class _Resp:
    def __init__(self, payload, status=200):
        self._p = payload
        self.status_code = status
        self.text = ""

    def json(self):
        return self._p


class _Session:
    def get(self, url, params=None, timeout=None):
        return _Resp({"access_token": "TK", "expires_in": 7200})

    def request(self, method, url, **kw):
        if "add_material" in url:
            return _Resp({"media_id": "M1", "url": "https://mmbiz.qpic.cn/m1"})
        if "draft/add" in url:
            return _Resp({"media_id": "DRAFT_R1"})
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
    monkeypatch.setattr(service, "MEDIA_DIR", tmp_path / "media")

    real_init = wechat_api.WeChatClient.__init__

    def fake_init(self, app_id, app_secret, **kw):
        real_init(self, app_id, app_secret, **kw)
        self.session = _Session()

    monkeypatch.setattr(wechat_api.WeChatClient, "__init__", fake_init)
    return tmp_path


def test_rules_module_has_old_rules():
    assert rules.UPDATED
    ids = {r["id"] for r in rules.RULES}
    assert {"draft_only", "publish_only_on_request", "replace_old_draft", "ai_deal", "ui_only_fields"} <= ids
    text = rules.full_text()
    for kw in ("草稿箱", "不发表", "不群发", "mp_list_drafts", "mp_delete_draft", "待核实"):
        assert kw in text
    data = rules.as_dict()
    assert data["ok"] is True and data["text"] == text and data["rules"] == rules.RULES


def test_mp_rules_tool(monkeypatch):
    import wechat_mp_mcp.server as srv

    plain = srv.mp_rules()
    assert "草稿箱即终点" in plain and "mp_create_draft" in plain
    data = json.loads(srv.mp_rules(full=True))
    assert data["ok"] is True and data["rules"] == rules.RULES


def test_workflow_doc_mentions_old_rules(monkeypatch):
    from wechat_mp_mcp import server as srv

    monkeypatch.setattr(srv, "WORKFLOW_DOC", srv.WORKFLOW_DOC)
    doc = srv.WORKFLOW_DOC
    for kw in ("老规矩", "草稿箱即终点", "不发表", "mp_rules"):
        assert kw in doc


def test_cli_rules_subcommand(capsys):
    assert cli.main(["rules"]) == 0
    out = capsys.readouterr().out
    assert "草稿箱即终点" in out and "mp_list_drafts" in out

    assert cli.main(["rules", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and len(data["rules"]) == len(rules.RULES)


def test_create_draft_next_step_ends_at_draftbox(env):
    res = service.create_draft(title="规则测试", markdown_text="# 规则测试\n\n正文。\n")
    assert res["ok"] is True
    ns = res["next_step"]
    assert "mp_list_drafts" in ns
    assert "不发表" in ns and "不群发" in ns
    assert "仅当用户明确要求" in ns


def test_setup_agent_hints_mention_rules():
    from wechat_mp_mcp import setup as setup_mod

    ready = setup_mod._agent_hints(None)
    assert "mp_rules" in ready and "mp_list_drafts" in ready
    assert "mp_rules" in setup_mod._agent_hints({"stage": "credentials", "next": "取 AppID"})
