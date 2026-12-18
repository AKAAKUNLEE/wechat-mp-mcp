"""配置引导（setup）的离线测试：不联网、不碰真实用户配置。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wechat_mp_mcp import service, setup  # noqa: E402


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """把配置目录与凭证环境变量全部隔离，避免读到本机真实配置。"""
    monkeypatch.setenv("WECHAT_MP_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)
    monkeypatch.delenv("WECHAT_APP_SECRET", raising=False)
    return tmp_path


def test_steps_have_required_fields(isolated):
    res = setup.run(verify=False)
    assert set(res) >= {"ok", "progress", "current_stage", "steps", "next", "agents"}
    stages = [s["stage"] for s in res["steps"]]
    assert stages == ["python", "deps", "package", "mcp_config", "credentials"]
    for step in res["steps"]:
        assert {"stage", "title", "ok", "next"} <= set(step)
        if not step["ok"]:
            assert step["next"], f"{step['stage']} 失败时必须给下一步"


def test_blocks_on_credentials_when_missing(isolated):
    res = setup.run(verify=False)
    assert res["ok"] is False
    assert res["current_stage"] == "credentials"
    assert "AppID" in res["next"]
    assert "mp_config" in res["agents"]


def test_advances_to_ready_after_credentials(isolated):
    service.save_config("wx0000000000000000", "0" * 32)
    res = setup.run(verify=False)
    # package/mcp_config 在测试机上可能未注册，但只要凭证通过就不再卡在 credentials
    assert res["current_stage"] != "credentials"
    cred = next(s for s in res["steps"] if s["stage"] == "credentials")
    assert cred["ok"] is True
    assert cred["app_secret_set"] is True


def test_register_mcp_writes_entry_and_is_idempotent(isolated):
    target = isolated / "mcp.json"
    first = setup.register_mcp(target)
    assert first["ok"] is True and first["overwrote"] is False

    data = json.loads(target.read_text(encoding="utf-8"))
    entry = data["mcpServers"]["wechat-mp"]
    assert entry["args"] == ["-m", "wechat_mp_mcp", "serve"]
    assert entry["env"]["WECHAT_MP_DIR"] == str(setup.DEFAULT_CONFIG_DIR)

    second = setup.register_mcp(target)
    assert second["overwrote"] is True


def test_register_mcp_preserves_other_servers(isolated):
    target = isolated / "mcp.json"
    target.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    setup.register_mcp(target)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"]
    assert "wechat-mp" in data["mcpServers"]


def test_register_mcp_refuses_bad_json(isolated):
    target = isolated / "mcp.json"
    target.write_text("{not json", encoding="utf-8")
    res = setup.register_mcp(target)
    assert res["ok"] is False and res["error"] == "bad_json"
    assert target.read_text(encoding="utf-8") == "{not json"   # 原文件不被破坏


def test_write_mcp_flag_reflects_in_result(isolated, monkeypatch):
    target = isolated / "mcp.json"
    res = setup.run(write_mcp=True, mcp_path=str(target), verify=False)
    assert res["mcp_write"]["ok"] is True
    mcp_step = next(s for s in res["steps"] if s["stage"] == "mcp_config")
    assert mcp_step["ok"] is True or target.exists()


def test_entry_matches_helper():
    assert setup._entry_matches({"args": ["-m", "wechat_mp_mcp", "serve"]})
    assert not setup._entry_matches({"args": ["-m", "other"]})
    assert not setup._entry_matches("not a dict")
