#!/usr/bin/env python3
"""Google Fit (Google Health) REST client with automatic token refresh.

Read-only. Pulls steps, calories, distance, active minutes, heart rate, weight
(aggregate API) and sleep (sessions API). It NEVER writes fitness data.

CLI:  python google_fit_client.py <steps|calories|distance|active|hr|weight|sleep> [days]
"""
import json
import os
import subprocess
import sys
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = "https://www.googleapis.com/fitness/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENS_FILE = Path.home() / ".config" / "google_fit" / "tokens.json"
CLIENT_JSON_CANDIDATES = [
    Path.home() / ".config" / "agent-mvp" / "google-client.json",
    Path.home() / ".config" / "gogcli" / "google-client.json",
]

DATA_TYPES = {
    "steps": "com.google.step_count.delta",
    "calories": "com.google.calories.expended",
    "distance": "com.google.distance.delta",
    "active_minutes": "com.google.active_minutes",
    "heart_rate": "com.google.heart_rate.bpm",
    "weight": "com.google.weight",
}
SLEEP_ACTIVITY_TYPE = 72  # Google Fit activity code for "Sleeping"


class NotAuthenticatedError(RuntimeError):
    pass


def _load_client() -> dict:
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and csec:
        return {"client_id": cid, "client_secret": csec}
    for path in CLIENT_JSON_CANDIDATES:
        if path.exists():
            raw = json.loads(path.read_text())
            node = raw.get("web") or raw.get("installed") or raw
            if node.get("client_id") and node.get("client_secret"):
                return {"client_id": node["client_id"], "client_secret": node["client_secret"]}
    return {}


def _split_status(stdout: str):
    lines = stdout.strip().splitlines()
    if not lines:
        return "", 0
    status = int(lines[-1]) if lines[-1].isdigit() else 0
    body = "\n".join(lines[:-1]) if lines[-1].isdigit() else "\n".join(lines)
    return body, status


def _curl_get(url: str, token: str) -> dict:
    result = subprocess.run(
        ["curl", "-s", "-w", "\n%{http_code}", "-H", f"Authorization: Bearer {token}", url],
        capture_output=True, text=True,
    )
    body, status = _split_status(result.stdout)
    data = json.loads(body) if body else {}
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"api_error:{status}:{data.get('error')}")
    return data


def _curl_post_json(url: str, token: str, body: dict) -> dict:
    result = subprocess.run(
        ["curl", "-s", "-w", "\n%{http_code}", "-X", "POST", url,
         "-H", f"Authorization: Bearer {token}",
         "-H", "Content-Type: application/json",
         "-d", json.dumps(body)],
        capture_output=True, text=True,
    )
    rbody, status = _split_status(result.stdout)
    data = json.loads(rbody) if rbody else {}
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"api_error:{status}:{data.get('error')}")
    return data


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _midnight_utc() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


class GoogleFitClient:
    def __init__(self):
        if not TOKENS_FILE.exists():
            raise NotAuthenticatedError(
                "Google Fit not connected. Run: python skills/google_fit/google_fit_auth.py url"
            )
        self._tokens = json.loads(TOKENS_FILE.read_text())
        self._client = _load_client()

    def _expired(self) -> bool:
        try:
            exp = datetime.fromisoformat(self._tokens["expires_at"])
            return datetime.now(timezone.utc) >= exp - timedelta(seconds=60)
        except Exception:
            return True

    def _refresh(self) -> None:
        if not self._client or not self._tokens.get("refresh_token"):
            raise NotAuthenticatedError(
                "No refresh token / client creds. Re-connect: google_fit_auth.py url"
            )
        args = ["curl", "-s", "-X", "POST", TOKEN_URL,
                "-H", "Content-Type: application/x-www-form-urlencoded",
                "--data-urlencode", f"refresh_token={self._tokens['refresh_token']}",
                "--data-urlencode", f"client_id={self._client['client_id']}",
                "--data-urlencode", f"client_secret={self._client['client_secret']}",
                "--data-urlencode", "grant_type=refresh_token"]
        new = json.loads(subprocess.run(args, capture_output=True, text=True).stdout)
        if "error" in new:
            raise RuntimeError(f"Refresh failed: {new}")
        new.setdefault("refresh_token", self._tokens["refresh_token"])
        new.setdefault("scope", self._tokens.get("scope", ""))
        new["expires_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=new.get("expires_in", 3600))
        ).isoformat()
        TOKENS_FILE.write_text(json.dumps(new, indent=2))
        TOKENS_FILE.chmod(0o600)
        self._tokens = new

    def _token(self) -> str:
        if self._expired():
            self._refresh()
        return self._tokens["access_token"]

    def _aggregate(self, data_type: str, start: datetime, end: datetime, bucket_ms: int) -> list:
        body = {
            "aggregateBy": [{"dataTypeName": data_type}],
            "bucketByTime": {"durationMillis": bucket_ms},
            "startTimeMillis": _ms(start),
            "endTimeMillis": _ms(end),
        }
        url = f"{BASE}/dataset:aggregate"
        try:
            resp = _curl_post_json(url, self._token(), body)
        except RuntimeError as e:
            if ":401:" in str(e):
                self._refresh()
                resp = _curl_post_json(url, self._token(), body)
            else:
                raise
        return resp.get("bucket", [])

    def _daily_sum(self, metric: str, days: int) -> list:
        """[(date_str, value), ...] one bucket per day, summed."""
        end = _midnight_utc() + timedelta(days=1)
        start = end - timedelta(days=days)
        buckets = self._aggregate(DATA_TYPES[metric], start, end, 86400000)
        out = []
        for b in buckets:
            day = datetime.fromtimestamp(int(b["startTimeMillis"]) / 1000, timezone.utc).strftime("%Y-%m-%d")
            val = 0.0
            for ds in b.get("dataset", []):
                for p in ds.get("point", []):
                    for v in p.get("value", []):
                        val += v.get("intVal", v.get("fpVal", 0) or 0)
            out.append((day, val))
        return out

    def steps(self, days: int = 7) -> list:
        return [(d, int(v)) for d, v in self._daily_sum("steps", days)]

    def calories(self, days: int = 7) -> list:
        return [(d, round(v)) for d, v in self._daily_sum("calories", days)]

    def distance(self, days: int = 7) -> list:
        # metres -> km
        return [(d, round(v / 1000.0, 2)) for d, v in self._daily_sum("distance", days)]

    def active_minutes(self, days: int = 7) -> list:
        return [(d, int(v)) for d, v in self._daily_sum("active_minutes", days)]

    def heart_rate(self, days: int = 7) -> list:
        """Daily {avg,max,min} bpm from the heart-rate summary aggregation."""
        end = _midnight_utc() + timedelta(days=1)
        start = end - timedelta(days=days)
        buckets = self._aggregate(DATA_TYPES["heart_rate"], start, end, 86400000)
        out = []
        for b in buckets:
            day = datetime.fromtimestamp(int(b["startTimeMillis"]) / 1000, timezone.utc).strftime("%Y-%m-%d")
            stats = {"avg": None, "max": None, "min": None}
            for ds in b.get("dataset", []):
                for p in ds.get("point", []):
                    vals = p.get("value", [])
                    if len(vals) >= 3:  # heart_rate.summary = [average, max, min]
                        stats = {
                            "avg": round(vals[0].get("fpVal", 0), 1),
                            "max": round(vals[1].get("fpVal", 0), 1),
                            "min": round(vals[2].get("fpVal", 0), 1),
                        }
            out.append((day, stats))
        return out

    def weight(self, days: int = 30):
        """Average weight (kg) over the window, or None. (weight.summary = [avg,max,min])"""
        end = datetime.now(timezone.utc) + timedelta(days=1)
        start = end - timedelta(days=days)
        buckets = self._aggregate(DATA_TYPES["weight"], start, end, 86400000 * max(days, 1))
        val = None
        for b in buckets:
            for ds in b.get("dataset", []):
                for p in ds.get("point", []):
                    vals = p.get("value", [])
                    if vals:
                        val = round(vals[0].get("fpVal", 0), 1)
        return val

    def sleep(self, days: int = 1) -> list:
        """Sleep sessions -> [(date, hours), ...]."""
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=days)
        params = {
            "startTime": start.isoformat().replace("+00:00", "Z"),
            "endTime": end.isoformat().replace("+00:00", "Z"),
        }
        url = f"{BASE}/sessions?" + urllib.parse.urlencode(params)
        try:
            resp = _curl_get(url, self._token())
        except RuntimeError as e:
            if ":401:" in str(e):
                self._refresh()
                resp = _curl_get(url, self._token())
            else:
                raise
        out = []
        for s in resp.get("session", []):
            if int(s.get("activityType", -1)) != SLEEP_ACTIVITY_TYPE:
                continue
            dur_h = (int(s["endTimeMillis"]) - int(s["startTimeMillis"])) / 3600000.0
            day = datetime.fromtimestamp(int(s["endTimeMillis"]) / 1000, timezone.utc).strftime("%Y-%m-%d")
            out.append((day, round(dur_h, 1)))
        return out


def _fmt(rows: list) -> str:
    return "\n".join(f"  {d}: {v}" for d, v in rows) if rows else "  (no data)"


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: google_fit_client.py <steps|calories|distance|active|hr|weight|sleep> [days]")
        sys.exit(2)
    metric = sys.argv[1]
    days = int(sys.argv[2]) if len(sys.argv) > 2 else 7
    c = GoogleFitClient()
    if metric == "steps":
        print("Steps:\n" + _fmt(c.steps(days)))
    elif metric == "calories":
        print("Calories (kcal):\n" + _fmt(c.calories(days)))
    elif metric == "distance":
        print("Distance (km):\n" + _fmt(c.distance(days)))
    elif metric == "active":
        print("Active minutes:\n" + _fmt(c.active_minutes(days)))
    elif metric == "hr":
        rows = [(d, f"avg {s['avg']} / max {s['max']} / min {s['min']} bpm") for d, s in c.heart_rate(days)]
        print("Heart rate:\n" + _fmt(rows))
    elif metric == "weight":
        w = c.weight(days)
        print(f"Weight (avg over {days}d): {w} kg" if w else "No weight data.")
    elif metric == "sleep":
        print("Sleep (h):\n" + _fmt(c.sleep(days)))
    else:
        print(f"Unknown metric: {metric}")
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except NotAuthenticatedError as e:
        print(f"[-] {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
