import importlib
import json
import os
import urllib.parse

import pytest


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_NAME", "my-agent")
    import handler
    return importlib.reload(handler)


def test_redirect_defaults_to_localhost_and_tokens_live_outside_skills(h, tmp_path):
    assert h.REDIRECT == "http://localhost:8765/oauth2/callback"
    assert h.TOKENS == tmp_path / ".config" / "silpo" / "tokens.json"


def test_auth_start_registers_this_agent_and_prints_the_login_url(h, tmp_path, monkeypatch, capsys):
    sent = []

    def fake_http(url, data=None, **kw):
        sent.append((url, data))
        return 201, {}, json.dumps({"client_id": "c1"})

    monkeypatch.setattr(h, "_http", fake_http)
    h.auth_start()
    url = capsys.readouterr().out.strip()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://mcp.silpo.ua/authorize?") and q["redirect_uri"] == [h.REDIRECT]
    assert sent[0][1]["redirect_uris"] == [h.REDIRECT]
    assert sent[0][1]["client_name"] == "Agent my-agent"
    pending = tmp_path / ".config" / "silpo" / "pending.json"
    assert pending.exists()
    if os.name != "nt":
        assert pending.stat().st_mode & 0o777 == 0o600


def test_auth_finish_takes_the_copied_page_address_and_checks_state(h, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(h, "_http", lambda url, data=None, **kw: (201, {}, json.dumps({"client_id": "c1"})))
    h.auth_start()
    state = json.loads((tmp_path / ".config" / "silpo" / "pending.json").read_text())["state"]
    with pytest.raises(SystemExit):
        h.auth_finish("http://localhost:8765/oauth2/callback?code=abc&state=WRONG")
    token = json.dumps({"access_token": "A", "refresh_token": "R", "expires_in": 3600})
    monkeypatch.setattr(h, "_http", lambda url, data=None, **kw: (200, {}, token))
    h.auth_finish(f"http://localhost:8765/oauth2/callback?code=abc&state={state}")
    saved = json.loads(h.TOKENS.read_text())
    assert saved["access_token"] == "A" and saved["client"]["client_id"] == "c1"
    assert not (tmp_path / ".config" / "silpo" / "pending.json").exists()
    assert "Сільпо підключено" in capsys.readouterr().out


def test_history_counts_food_per_purchase_and_skips_nonfood_cancelled_removed(h, monkeypatch):
    online = [
        {"orderId": "1", "status": "received", "createdAt": "2026-11-20T10:00:00Z", "products": [
            {"name": "Молоко Яготинське 2,6% 900г"}, {"name": "Пакет-майка"}, {"name": "Банани", "removed": True}]},
        {"orderId": "2", "status": "received", "createdAt": "2026-11-10T10:00:00Z", "products": [
            {"name": "Молоко Яготинське 2,6% 1л"}, {"name": "Філе куряче охолоджене"}]},
        {"orderId": "3", "status": "cancelled", "createdAt": "2026-11-01T10:00:00Z", "products": [{"name": "Торт"}]},
    ]
    offline = [{"createdAt": "2026-10-05T18:00:00Z", "products": [
        {"name": "", "catalogProduct": {"name": "Гречка 1кг"}}, {"name": "Серветки паперові"}]}]

    class FakeSession:
        def call(self, name, args):
            sc = {
                "silpo_get_my_online_orders": {"orders": online},
                "silpo_get_my_shopping_cart": {"shoppingCartId": "c"},
                "silpo_get_shopping_cart_by_id": {"cart": {"deliveryType": "DeliveryHome", "timeslot": {
                    "start": "s", "end": "e"}, "shipments": [{"branchId": "b"}]}},
                "silpo_get_my_offline_orders": {"orders": offline if args.get("offset") == 0 else []},
                "silpo_get_my_food_restrictions": {"restrictions": [{"slug": "lactose", "name": "Без лактози"}]},
                "silpo_get_my_family": {"members": [{"phone": "+380000"}], "children": [{}], "pets": []},
            }[name]
            return {"structuredContent": sc}

    monkeypatch.setattr(h, "Session", FakeSession)
    out = h.history()
    names = {i["name"]: i for i in out["items"]}
    assert out["online_orders"] == 2 and out["offline_orders"] == 1
    milk = [i for i in out["items"] if i["name"].startswith("Молоко")]
    assert len(milk) == 1 and milk[0]["times"] == 2 and milk[0]["last"] == "2026-11-20"
    assert "Торт" not in names and "Банани" not in names and "Гречка 1кг" in names
    assert out["nonfood_skipped"] == 2
    assert out["restrictions"] == ["Без лактози"]
    assert out["household"] == {"members": 1, "children": 1, "pets": 0}
    assert "+380000" not in json.dumps(out, ensure_ascii=False)
    assert out["period"] == {"from": "2026-10-05", "to": "2026-11-20"}


def test_history_without_cart_slot_reads_online_only_with_a_note(h, monkeypatch):
    class FakeSession:
        def call(self, name, args):
            assert name != "silpo_get_my_offline_orders"
            return {"structuredContent": {"silpo_get_my_shopping_cart": {"exists": False}}.get(name, {})}

    monkeypatch.setattr(h, "Session", FakeSession)
    out = h.history()
    assert out["ok"] and out["offline_orders"] == 0 and "note" in out
