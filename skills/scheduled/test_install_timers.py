"""Користувач юнітів і --verify у install_timers.py (Linux: pwd, systemd)."""
import importlib.util
import os
from pathlib import Path

import pytest

pwd = pytest.importorskip("pwd")

_spec = importlib.util.spec_from_file_location("install_timers", Path(__file__).with_name("install_timers.py"))
it = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(it)

ME = pwd.getpwuid(os.getuid()).pw_name


def test_custom_box_user_is_dir_owner_not_home_basename(tmp_path, monkeypatch):
    # HOME=/opt/<slug>, AGENT_USER немає — не можна вгадувати User=<slug>
    agent_dir = tmp_path / "my-agent"
    agent_dir.mkdir()
    monkeypatch.delenv("AGENT_USER", raising=False)
    monkeypatch.setenv("HOME", str(agent_dir))
    monkeypatch.setattr(it, "AGENT_DIR", str(agent_dir))
    assert it.agent_user() == ME


def test_existing_agent_user_from_env_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USER", ME)
    monkeypatch.setattr(it, "AGENT_DIR", str(tmp_path))
    assert it.agent_user() == ME


def test_unknown_agent_user_falls_through_to_dir_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USER", "no-such-user-xyz")
    monkeypatch.setattr(it, "AGENT_DIR", str(tmp_path))
    assert it.agent_user() == ME


def test_verify_flags_service_user_that_does_not_exist(monkeypatch, capsys):
    cfg = {"tasks": {"fill": {"enabled": True, "calendar": ["*-*-* 12:00:00 Europe/Kyiv"]},
                     "stock": {"enabled": False, "calendar": ["*-*-* 13:00:00 Europe/Kyiv"]}}}
    answers = {"is-active": "active", "show": "my-agent-no-such-user"}
    monkeypatch.setattr(it, "_systemctl", lambda *a: answers[a[0]])
    assert it.verify(cfg) == 1
    assert "User=my-agent-no-such-user" in capsys.readouterr().out
    answers["show"] = ME
    assert it.verify(cfg) == 0
    assert capsys.readouterr().out.strip() == "OK"


def test_verify_flags_inactive_timer(monkeypatch, capsys):
    cfg = {"tasks": {"fill": {"enabled": True, "calendar": ["*-*-* 12:00:00 Europe/Kyiv"]}}}
    monkeypatch.setattr(it, "_systemctl", lambda *a: {"is-active": "inactive", "show": ME}[a[0]])
    assert it.verify(cfg) == 1
    assert "fill: таймер inactive" in capsys.readouterr().out
