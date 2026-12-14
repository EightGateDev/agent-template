"""google_ads: what reaches Google, and what the agent is told when it cannot."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import ads_client as ads  # noqa: E402


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(ads, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(ads, "STATE_FILE", tmp_path / "data" / "state.json")
    monkeypatch.setattr(ads, "TOKEN_CACHE", tmp_path / "data" / "token.json")
    monkeypatch.setattr(ads, "AGENT_DIR", tmp_path)
    monkeypatch.setenv("GOOGLE_ADS_DEVELOPER_TOKEN", "test-dev-token")
    monkeypatch.delenv("GOOGLE_ADS_BASE_URL", raising=False)
    monkeypatch.setattr(ads, "google_account", lambda explicit=None: "shop@example.com")
    monkeypatch.setattr(ads, "access_token", lambda account: "ya29.client")
    monkeypatch.setattr(ads, "token_has_adwords", lambda at: True)

    def no_gog(*a):
        raise ads.AdsError("STATE=no_google", 2)
    monkeypatch.setattr(ads, "_gog_json", no_gog)
    return tmp_path


class Google:
    """Stands in for ads._call: v26 is gone, v25 answers; records every request."""

    def __init__(self, customers=("1234567890",), search_rows=None, fail=None):
        self.customers, self.search_rows, self.fail = customers, search_rows or {}, fail
        self.calls = []

    def __call__(self, method, path, at, body=None, login_customer=None):
        self.calls.append((method, path, body, login_customer))
        if path.startswith("v26/"):
            return 404, '{"error": {"code": 404}}'
        if self.fail:
            return self.fail
        if path.endswith("customers:listAccessibleCustomers"):
            return 200, {"resourceNames": [f"customers/{c}" for c in self.customers]}
        q = (body or {}).get("query", "")
        for key, rows in self.search_rows.items():
            if key in q:
                return 200, {"results": rows}
        return 200, {"results": []}


INFO = [{"customer": {"id": "1234567890", "descriptiveName": "Demo Shop", "currencyCode": "UAH",
                      "timeZone": "Europe/Kyiv", "manager": False}}]
CAMPAIGNS = [
    {"campaign": {"name": "Пошук — картини", "status": "ENABLED"},
     "metrics": {"costMicros": "1500000000", "impressions": "10000", "clicks": "300", "conversions": 12}},
    {"campaign": {"name": "PMax", "status": "ENABLED"},
     "metrics": {"costMicros": "2500500000", "impressions": "40000", "clicks": "500", "conversions": 20}},
]


def test_endpoint_uses_the_users_developer_token(box):
    assert ads.endpoint() == ("https://googleads.googleapis.com", "test-dev-token")


def test_endpoint_without_developer_token_names_the_state(box, monkeypatch):
    monkeypatch.delenv("GOOGLE_ADS_DEVELOPER_TOKEN")
    monkeypatch.setattr(ads, "AGENT_DIR", box)
    with pytest.raises(ads.AdsError) as e:
        ads.endpoint()
    assert "STATE=no_dev_token" in str(e.value) and "use-ga4" in str(e.value)


def test_version_is_probed_once_and_remembered(box, monkeypatch):
    g = Google()
    monkeypatch.setattr(ads, "_call", g)
    assert ads.api_version("t") == "v25"
    assert json.loads(ads.STATE_FILE.read_text(encoding="utf-8"))["api_version"] == "v25"
    n = len(g.calls)
    assert ads.api_version("t") == "v25" and len(g.calls) == n + 1     # straight to v25


def test_spend_by_campaign_converts_micros_and_totals(box, monkeypatch, capsys):
    g = Google(search_rows={"FROM customer": INFO, "FROM campaign": CAMPAIGNS})
    monkeypatch.setattr(ads, "_call", g)
    assert ads.main(["spend", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "витрачено 4,000.50 UAH" in out and "кліки 800" in out
    assert out.index("PMax") < out.index("Пошук")                  # biggest spend first
    q = [c[2]["query"] for c in g.calls if c[2] and "FROM campaign" in c[2]["query"]][0]
    assert "segments.date BETWEEN" in q


def test_several_accounts_ask_instead_of_guessing(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "_call", Google(customers=("111", "222")))
    assert ads.main(["spend"]) == 2
    assert "Кабінетів кілька" in capsys.readouterr().out
    assert ads.main(["use", "222", "--via", "999"]) == 0
    st = json.loads(ads.STATE_FILE.read_text(encoding="utf-8"))
    assert st["customer"] == "222" and st["login_customer"] == "999"


def test_manager_route_sends_login_customer_id(box, monkeypatch):
    g = Google(customers=("999",), search_rows={"FROM customer": INFO})
    monkeypatch.setattr(ads, "_call", g)
    ads.main(["use", "1234567890", "--via", "999"])
    ads.main(["spend", "--by", "total"])
    assert all(c[3] == "999" for c in g.calls if c[0] == "POST")


@pytest.mark.parametrize("fail,state", [
    ((403, '{"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}}'), "api_disabled"),
    ((403, '{"error": {"details": [{"errors": [{"errorCode": {"authorizationError": "DEVELOPER_TOKEN_NOT_APPROVED"}}]}]}}'), "dev_token"),
    ((401, '{"error": {"code": 401, "status": "UNAUTHENTICATED"}}'), "no_ads_scope"),
])
def test_failures_are_named_for_the_agent(box, monkeypatch, capsys, fail, state):
    monkeypatch.setattr(ads, "_call", Google(fail=fail))
    assert ads.main(["status"]) != 0
    assert f"STATE={state}" in capsys.readouterr().out


def test_query_is_select_only(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "_call", Google())
    assert ads.main(["query", "UPDATE campaign SET status = PAUSED"]) == 2


def test_status_without_ads_scope(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "token_has_adwords", lambda at: False)
    assert ads.main(["status"]) == 2
    assert "STATE=no_ads_scope" in capsys.readouterr().out


# ── no-developer-token sources (owner 06.10: same Google app, just a scope) ───────────────────

GA4_REPORT = {"dimensionHeaders": [{"name": "date"}, {"name": "sessionGoogleAdsCampaignName"}],
              "metricHeaders": [{"name": "advertiserAdCost"}, {"name": "advertiserAdImpressions"},
                                {"name": "advertiserAdClicks"}],
              "rows": [{"dimensionValues": [{"value": "20261001"}, {"value": "Пошук"}],
                        "metricValues": [{"value": "150.5"}, {"value": "1000"}, {"value": "30"}]},
                       {"dimensionValues": [{"value": "20261002"}, {"value": "PMax"}],
                        "metricValues": [{"value": "250"}, {"value": "4000"}, {"value": "50"}]}]}
SHEET = {"values": [["date", "campaign_id", "campaign", "cost", "impressions", "clicks", "conversions",
                     "conversions_value", "currency"],
                    ["2026-10-01", "1", "Пошук", "150.5", "1000", "30", "2", "900", "UAH"],
                    ["2026-10-02", "2", "PMax", "250", "4000", "50", "3", "1500", "UAH"],
                    ["2026-08-01", "2", "PMax", "999", "1", "1", "0", "0", "UAH"]]}


class GogGA4:
    """Stands in for ads._gog_json with gog v0.31's real shapes (`account_summaries`, snake case)."""

    def __init__(self, report=GA4_REPORT):
        self.report, self.reports = report, []

    def __call__(self, *a):
        if a[:2] == ("analytics", "report"):
            self.reports.append(a)
            dims = a[a.index("--dimensions") + 1]
            if "sessionGoogleAdsCampaignName" not in dims and "sessionCampaignName" not in dims:
                raise ads.AdsError("gog analytics report: Google API error (400 badRequest): Please add "
                                   "sessionCampaignName to make the request compatible")
            return self.report
        return {"account_summaries": [{"displayName": "Demo Shop", "propertySummaries": [
            {"property": "properties/987654", "displayName": "ume.in.ua"}]}], "nextPageToken": ""}


def test_ga4_source_reads_ads_cost_without_any_token(box, monkeypatch, capsys):
    gog = GogGA4()
    monkeypatch.setattr(ads, "_gog_json", gog)
    monkeypatch.setattr(ads, "_call", lambda *a, **k: pytest.fail("the Ads API must not be called"))
    assert ads.main(["use-ga4"]) == 0
    assert json.loads(ads.STATE_FILE.read_text(encoding="utf-8"))["ga4_property"] == "987654"
    capsys.readouterr()
    assert ads.main(["spend", "--from", "2026-10-01", "--to", "2026-10-06"]) == 0
    out = capsys.readouterr().out
    assert "витрачено 400.50" in out and out.index("PMax") < out.index("Пошук")
    assert ads.main(["spend", "--from", "2026-10-01", "--to", "2026-10-06", "--by", "day"]) == 0
    out = capsys.readouterr().out
    assert "• 2026-10-01: 150.50" in out and "• 2026-10-02: 250.00" in out
    assert all("--max" in r for r in gog.reports)  # gog's default 100 rows cut a month of campaigns


def test_status_without_a_source_picks_the_only_ga4_with_ads_cost(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "_gog_json", GogGA4())
    monkeypatch.setattr(ads, "_call", lambda *a, **k: pytest.fail("the Ads API must not be called"))
    assert ads.main(["status"]) == 0
    assert "STATE=ok" in capsys.readouterr().out
    assert json.loads(ads.STATE_FILE.read_text(encoding="utf-8"))["source"] == "ga4"


def test_status_with_zero_ga4_cost_does_not_pick_it(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "_gog_json", GogGA4(report={**GA4_REPORT, "rows": []}))
    monkeypatch.delenv("GOOGLE_ADS_DEVELOPER_TOKEN")
    assert ads.main(["status"]) != 0
    out = capsys.readouterr().out
    assert "STATE=no_dev_token" in out and "use-ga4" in out
    assert not ads.STATE_FILE.exists()


def test_sheet_source_keeps_only_the_period(box, monkeypatch, capsys):
    monkeypatch.setattr(ads, "_gog_json", lambda *a: SHEET)
    monkeypatch.setattr(ads, "_call", lambda *a, **k: pytest.fail("the Ads API must not be called"))
    assert ads.main(["use-sheet", "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit"]) == 0
    capsys.readouterr()
    assert ads.main(["spend", "--from", "2026-10-01", "--to", "2026-10-06", "--by", "day"]) == 0
    out = capsys.readouterr().out
    assert "витрачено 400.50 UAH" in out and "конверсії 5" in out and "999" not in out
    assert "• 2026-10-01: 150.50 UAH" in out


def test_script_gets_the_sheet_url(box, capsys):
    assert ads.main(["script", "--sheet", "https://docs.google.com/spreadsheets/d/XYZ/edit"]) == 0
    out = capsys.readouterr().out
    assert "var SHEET_URL = 'https://docs.google.com/spreadsheets/d/XYZ/edit';" in out and "AdsApp.search" in out
