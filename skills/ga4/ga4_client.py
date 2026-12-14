#!/usr/bin/env python3
"""
Google Analytics 4 client — read your OWN GA4 property (Data API v1beta).

Auth is a **service account**, not gog. This is deliberate, not an oversight:
`gog auth add --services` has no `analytics` entry at all (gmail, calendar, chat,
classroom, drive, docs, slides, contacts, tasks, sheets, people, forms, appscript),
so a gog token can NEVER carry `analytics.readonly`. An agent that "connects Google"
through gog and then calls analyticsdata is holding a Workspace-only token, and it
will keep getting 403 no matter how many times the API gets enabled — hence the
STATE= table below.

Commands (run `status` FIRST on any GA problem — branch on the STATE= line):
  status                    → STATE= line, says exactly whose move it is
  report [--metrics M,M] [--dimensions D,D] [--days N] [--json]
  demographics [--days N]   → age/gender, with the Google Signals caveat applied
  channels [--days N]       → sessions by default channel group
  behaviour [--days N]      → top pages by views + engagement

Credentials: $GA4_KEY_FILE, else ~/.config/ga-reader.json (service account JSON).
Property:    $GA4_PROPERTY_ID, else --property, else ~/.config/ga4.json
             {"property_id": "..."}.
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
API = "https://analyticsdata.googleapis.com/v1beta"
KEY_FILE = Path(os.environ.get("GA4_KEY_FILE") or Path.home() / ".config" / "ga-reader.json")
SIDECAR = Path.home() / ".config" / "ga4.json"

# Dimensions that come back EMPTY (not as an error) when Google Signals is off on the
# property. GA4 answers 200 with zero rows — byte-identical to "no traffic in this period".
SIGNALS_DIMS = {"userAgeBracket", "userGender", "brandingInterest"}


class GAError(RuntimeError):
    def __init__(self, status, reason, message):
        super().__init__("%s %s: %s" % (status, reason, message))
        self.status, self.reason, self.message = status, reason, message


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def access_token():
    """Mint an access token straight from the service-account key (JWT bearer flow).

    Deliberately stdlib + `cryptography` only: google-auth is not installed on the boxes,
    and pip-installing onto a live client agent to read one report is not worth it.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    if not KEY_FILE.exists():
        raise GAError(0, "no_key", "service account key not found at %s" % KEY_FILE)
    key = json.loads(KEY_FILE.read_text())
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claim = _b64(json.dumps({"iss": key["client_email"], "scope": SCOPE,
                             "aud": key["token_uri"], "iat": now, "exp": now + 3600}).encode())
    signing_input = head + b"." + claim
    pk = serialization.load_pem_private_key(key["private_key"].encode(), password=None)
    sig = _b64(pk.sign(signing_input, padding.PKCS1v15(), hashes.SHA256()))
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": (signing_input + b"." + sig).decode(),
    }).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(key["token_uri"], data=body), timeout=30) as r:
            return json.loads(r.read())["access_token"]
    except urllib.error.HTTPError as e:
        raise GAError(e.code, "bad_key", e.read().decode(errors="replace")[:300])


def property_id(explicit=None):
    if explicit:
        return str(explicit).replace("properties/", "").strip()
    env = os.environ.get("GA4_PROPERTY_ID", "").strip()
    if env:
        return env.replace("properties/", "")
    if SIDECAR.exists():
        try:
            return str(json.loads(SIDECAR.read_text()).get("property_id", "")).strip()
        except Exception:
            pass
    raise GAError(0, "no_property", "no GA4 property id (set GA4_PROPERTY_ID or ~/.config/ga4.json)")


def run_report(prop, metrics, dimensions, days, limit=50):
    payload = {
        "dateRanges": [{"startDate": "%ddaysAgo" % days, "endDate": "today"}],
        "metrics": [{"name": m} for m in metrics],
        "limit": limit,
    }
    if dimensions:
        payload["dimensions"] = [{"name": d} for d in dimensions]
    req = urllib.request.Request(
        "%s/properties/%s:runReport" % (API, prop), data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + access_token(), "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            err = json.loads(raw)["error"]
        except (KeyError, ValueError):
            raise GAError(e.code, "http_error", raw[:400])
        raise GAError(e.code, err.get("status", ""), err.get("message", "")[:400])


def state(prop):
    """(STATE, human explanation). The whole point: never guess from an error string."""
    try:
        p = property_id(prop)
    except GAError as e:
        return "no_property", e.message
    try:
        access_token()
    except GAError as e:
        return e.reason, e.message
    try:
        run_report(p, ["activeUsers"], [], 7, limit=1)
        return "ok", "property %s readable" % p
    except GAError as e:
        if e.reason == "PERMISSION_DENIED":
            return "no_access", (
                "the key is valid but the service account is NOT on property %s's access list - the "
                "property owner must add it (GA -> Admin -> Property Access Management, "
                "role Viewer). The key itself is fine." % p)
        if e.reason == "SERVICE_DISABLED" or "SERVICE_DISABLED" in e.message:
            return "api_disabled", "Analytics Data API is off in the service account's Cloud project"
        if e.status in (429, 500, 502, 503):
            return "transient", e.message
        if e.status == 404:
            return "no_property", "property %s does not exist or is not a GA4 property" % p
        return "error", e.message


def rows_of(resp):
    dims = [h["name"] for h in resp.get("dimensionHeaders", [])]
    mets = [h["name"] for h in resp.get("metricHeaders", [])]
    out = []
    for row in resp.get("rows", []):
        item = {}
        for i, d in enumerate(dims):
            item[d] = row["dimensionValues"][i]["value"]
        for i, m in enumerate(mets):
            item[m] = row["metricValues"][i]["value"]
        out.append(item)
    return out


def _print(resp, dimensions, as_json):
    rows = rows_of(resp)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if not rows:
        if set(dimensions) & SIGNALS_DIMS:
            print("EMPTY - this is NOT an access error. Age/gender need Google Signals ON "
                  "(GA -> Admin -> Data collection and modification -> Data collection). "
                  "Tell the owner that, do not report a failure.")
        else:
            print("EMPTY - no rows for this period. Access works; there is simply no data.")
        return
    cols = list(rows[0].keys())
    print(" | ".join(cols))
    for r in rows:
        print(" | ".join(str(r[c]) for c in cols))


def main():
    ap = argparse.ArgumentParser(description="GA4 Data API reader (service account)")
    ap.add_argument("command", choices=["status", "report", "demographics", "channels", "behaviour"])
    ap.add_argument("--property", default=None)
    ap.add_argument("--metrics", default="activeUsers,sessions")
    ap.add_argument("--dimensions", default="")
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.command == "status":
        st, why = state(a.property)
        print("STATE=%s" % st)
        print(why)
        return 0 if st == "ok" else 1

    presets = {
        "demographics": (["activeUsers"], ["userAgeBracket", "userGender"]),
        "channels": (["sessions", "activeUsers"], ["sessionDefaultChannelGroup"]),
        "behaviour": (["screenPageViews", "userEngagementDuration"], ["pagePath"]),
    }
    if a.command in presets:
        metrics, dimensions = presets[a.command]
    else:
        metrics = [m.strip() for m in a.metrics.split(",") if m.strip()]
        dimensions = [d.strip() for d in a.dimensions.split(",") if d.strip()]

    try:
        resp = run_report(property_id(a.property), metrics, dimensions, a.days, a.limit)
    except GAError:
        st, why = state(a.property)
        print("STATE=%s" % st, file=sys.stderr)
        print(why, file=sys.stderr)
        return 1
    _print(resp, dimensions, a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
