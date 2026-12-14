"""sync_worker — годинний синк усіх ПІДКЛЮЧЕНИХ банків у книгу.

Чому це воркер, а не виклик у турні агента:
  • monobank дає 1 запит / 60 с на ендпоінт. Якщо синк живе в турні, довга розмова про
    гроші впирається в 429 саме тоді, коли клієнт чекає відповідь.
  • вікно виписки ≤ 31 день, тож історія за роки набирається лише поступово.
  • «щоранковий звіт» мусить мати свіжі дані ДО того, як агент прокинеться.

Головна поведінка, яку пінять тести: воркер НЕ ходить у банк, якого клієнт не підключив.
Інакше кожна година дає купу помилок авторизації в логах, і справжня поломка в них тоне.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync_worker  # noqa: E402


def test_connector_is_skipped_without_credentials():
    env = {}
    assert sync_worker.configured_connectors(env) == []


def test_only_the_configured_connectors_run():
    env = {"MONOBANK_TOKEN": "x", "BINANCE_API_KEY": "k", "BINANCE_API_SECRET": "s"}
    got = [c.name for c in sync_worker.configured_connectors(env)]
    assert got == ["monobank", "binance"], got


def test_privatbank_needs_both_id_and_token():
    half = {"PRIVATBANK_ID": "only-id"}
    assert sync_worker.configured_connectors(half) == []
    full = {"PRIVATBANK_ID": "i", "PRIVATBANK_TOKEN": "t"}
    assert [c.name for c in sync_worker.configured_connectors(full)] == ["privatbank"]


def test_binance_needs_both_key_and_secret():
    assert sync_worker.configured_connectors({"BINANCE_API_KEY": "k"}) == []


def test_every_connector_maps_to_a_real_script():
    skills = Path(__file__).resolve().parents[2]
    for c in sync_worker.CONNECTORS:
        assert (skills / c.script).exists(), f"{c.name} points at missing {c.script}"


def test_a_failing_connector_does_not_stop_the_others(monkeypatch, tmp_path):
    calls = []

    def fake_run(conn, timeout, env=None):
        calls.append(conn.name)
        if conn.name == "monobank":
            return 1, "boom"
        return 0, "ok"

    monkeypatch.setattr(sync_worker, "run_sync", fake_run)
    env = {"MONOBANK_TOKEN": "x", "BINANCE_API_KEY": "k", "BINANCE_API_SECRET": "s"}
    res = sync_worker.sync_all(env, state_dir=tmp_path)
    assert calls == ["monobank", "binance"], "second connector was skipped after the first failed"
    assert res["failed"] == ["monobank"] and res["ok"] == ["binance"]


def test_rate_limited_connector_is_backed_off(monkeypatch, tmp_path):
    def fake_run(conn, timeout, env=None):
        return 1, "HTTP 429 Too Many Requests"

    monkeypatch.setattr(sync_worker, "run_sync", fake_run)
    env = {"MONOBANK_TOKEN": "x"}
    sync_worker.sync_all(env, state_dir=tmp_path)
    state = json.loads((tmp_path / "sync_state.json").read_text(encoding="utf-8"))
    assert state["monobank"]["backoff_until"] > 0, "429 must set a backoff, not retry next minute"


def test_backoff_is_respected_on_the_next_run(monkeypatch, tmp_path):
    (tmp_path / "sync_state.json").write_text(
        json.dumps({"monobank": {"backoff_until": 9e18}}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(sync_worker, "run_sync",
                        lambda c, timeout: (calls.append(c.name), (0, "ok"))[1])
    res = sync_worker.sync_all({"MONOBANK_TOKEN": "x"}, state_dir=tmp_path)
    assert calls == [], "connector inside its backoff window was called anyway"
    assert res["skipped"] == ["monobank"]


def test_nothing_configured_is_not_an_error(tmp_path):
    res = sync_worker.sync_all({}, state_dir=tmp_path)
    assert res == {"ok": [], "failed": [], "skipped": []}


# ── credentials: де НАСПРАВДІ лежать токени банків ────────────────────────────────────────

def test_tokens_in_the_channels_file_count_as_configured(tmp_path, monkeypatch):
    """Головне з цього файлу. Юніт вантажить лише <AGENT_DIR>/.env, а клієнтські токени
    конектори кладуть у .claude/channels/telegram/.env — тому воркер бачив порожнє оточення
    і пропускав КОЖЕН банк як «не підключений»: таймер працював і не робив нічого."""
    ch = tmp_path / ".claude" / "channels" / "telegram"
    ch.mkdir(parents=True)
    (ch / ".env").write_text('MONOBANK_TOKEN="tok-from-channels"\n', encoding="utf-8")
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert [c.name for c in sync_worker.configured_connectors()] == ["monobank"]


def test_the_agent_env_file_is_read_too(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("WISE_API_TOKEN=w\n# коментар\nEMPTY=\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    creds = sync_worker.credentials({})
    assert creds["WISE_API_TOKEN"] == "w" and creds.get("EMPTY") == ""
    assert [c.name for c in sync_worker.configured_connectors()] == ["wise"]


def test_the_channels_file_wins_over_the_agent_env(tmp_path, monkeypatch):
    """Клієнт переприв'язує токен через SETUP-протокол скіла, тобто у channels-файл."""
    (tmp_path / ".env").write_text("MONOBANK_TOKEN=stale\n", encoding="utf-8")
    ch = tmp_path / ".claude" / "channels" / "telegram"
    ch.mkdir(parents=True)
    (ch / ".env").write_text("MONOBANK_TOKEN=fresh\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert sync_worker.credentials({})["MONOBANK_TOKEN"] == "fresh"


def test_a_missing_credential_file_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert sync_worker.configured_connectors() == []
