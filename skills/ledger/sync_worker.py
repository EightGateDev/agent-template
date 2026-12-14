#!/usr/bin/env python3
"""Hourly sync of every CONNECTED bank into the ledger.

WHY a worker and not a call inside the agent's turn:
  • Monobank allows 1 request / 60 s per endpoint. Syncing mid-conversation means the client
    waits for a 429 exactly when they asked about money.
  • The statement window is <= 31 days, so years of history only accumulate gradually.
  • A morning briefing needs fresh data BEFORE the agent wakes up, not while it is answering.

Two rules make the logs usable:
  1. A connector the client never wired is SKIPPED, not attempted. Otherwise every hour writes
     a pile of auth failures and a real breakage drowns in them.
  2. A rate-limited connector backs off instead of hammering. Monobank's limit is per endpoint,
     so a tight retry loop keeps the whole hour poisoned.

Fetching rows is only half the job. Freshly imported transactions arrive un-priced and
un-paired, and NOTHING else would fix that on its own: `fx sync`, `fx backfill` and
`transfers --pair` are manual CLI commands. Both are therefore part of every sync pass,
in the only place that runs on its own: post_process().

Run: python3 sync_worker.py [--once] [--json]
Systemd runs it hourly; --once is the same thing, kept for a manual poke while debugging.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# A connector is "configured" only when EVERY credential it needs is present and non-empty.
# Half-filled credentials are the same as none: the call cannot succeed, so attempting it just
# produces noise the operator has to read past.
@dataclass(frozen=True)
class Connector:
    name: str
    script: str
    needs: tuple[str, ...]


CONNECTORS: tuple[Connector, ...] = (
    Connector("monobank", "monobank/monobank_client.py", ("MONOBANK_TOKEN",)),
    Connector("privatbank", "privatbank/privatbank_client.py",
              ("PRIVATBANK_ID", "PRIVATBANK_TOKEN")),
    Connector("binance", "binance/binance_client.py",
              ("BINANCE_API_KEY", "BINANCE_API_SECRET")),
    Connector("wise", "wise/wise_client.py", ("WISE_API_TOKEN",)),
)

SKILLS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_TIMEOUT = 300           # a 31-day statement over a slow link still fits
BACKOFF_RATE_LIMIT = 3600       # 429 → wait a full hour; the limit is per-endpoint anyway
BACKOFF_ERROR = 900             # anything else → 15 min, enough to ride out a blip
FX_MIN_DAYS = 7                 # always re-check the last week: NBU gaps on holidays
PAIR_WINDOW_DAYS = 45           # re-pair a window, not the whole book, every hour

# ledgerlib lives beside this file; the connectors are subprocesses, this is in-process.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def agent_dir() -> Path:
    return Path(os.environ.get("AGENT_DIR") or os.environ.get("HOME") or ".")


def state_path(state_dir: Path | None = None) -> Path:
    d = state_dir or (agent_dir() / ".config" / "ledger")
    d.mkdir(parents=True, exist_ok=True)
    return d / "sync_state.json"


def _load_state(state_dir: Path | None) -> dict:
    p = state_path(state_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state: dict, state_dir: Path | None) -> None:
    state_path(state_dir).write_text(json.dumps(state, indent=2), encoding="utf-8")


# Where a client's bank tokens actually live. The connectors read this file themselves
# (monobank_client.py: "env MONOBANK_TOKEN, or ~/.claude/channels/telegram/.env"), but the
# systemd unit only loads <AGENT_DIR>/.env — so without reading both files here,
# `configured_connectors` would see an empty environment and skip every bank as
# "never wired".
CRED_FILES = (".env", ".claude/channels/telegram/.env")


def _parse_env_file(path: Path) -> dict:
    out: dict = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def credentials(base: dict | None = None) -> dict:
    """Process env plus every credential file, later file wins over earlier.

    Values are never logged — only the NAMES are ever compared here.
    """
    merged = dict(os.environ if base is None else base)
    for rel in CRED_FILES:
        merged.update(_parse_env_file(agent_dir() / rel))
    return merged


def configured_connectors(env: dict | None = None) -> list[Connector]:
    """Connectors whose credentials are ALL present. Order follows CONNECTORS."""
    e = credentials() if env is None else env
    return [c for c in CONNECTORS if all((e.get(k) or "").strip() for k in c.needs)]


def run_sync(conn: Connector, timeout: int = DEFAULT_TIMEOUT,
             env: dict | None = None) -> tuple[int, str]:
    """Invoke one connector's `sync`. Returns (returncode, output).

    The merged credentials are passed down explicitly: a connector that reads the channels
    file itself works either way, but one that only looks at the environment would fail
    under the unit while succeeding by hand — the hardest kind of difference to notice.
    """
    proc = subprocess.run(
        [sys.executable, str(SKILLS_DIR / conn.script), "sync"],
        capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
        env={k: v for k, v in (env or credentials()).items() if isinstance(v, str)},
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _backoff_for(output: str) -> int:
    return BACKOFF_RATE_LIMIT if ("429" in output or "Too Many Requests" in output) else BACKOFF_ERROR


def sync_all(env: dict | None = None, state_dir: Path | None = None,
             timeout: int = DEFAULT_TIMEOUT) -> dict:
    """Sync every configured connector. One failure never stops the rest."""
    state = _load_state(state_dir)
    now = time.time()
    ok: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    creds = credentials(env)

    for conn in configured_connectors(creds):
        until = float(state.get(conn.name, {}).get("backoff_until", 0) or 0)
        if until > now:
            skipped.append(conn.name)
            continue
        try:
            rc, out = run_sync(conn, timeout, creds)
        except subprocess.TimeoutExpired:
            rc, out = 1, f"timeout after {timeout}s"
        except Exception as exc:                      # a broken connector must not kill the loop
            rc, out = 1, f"{type(exc).__name__}: {exc}"

        entry = state.setdefault(conn.name, {})
        entry["last_run"] = now
        if rc == 0:
            entry["backoff_until"] = 0
            entry["last_ok"] = now
            entry.pop("last_error", None)
            ok.append(conn.name)
        else:
            entry["backoff_until"] = now + _backoff_for(out)
            entry["last_error"] = out[-500:]
            failed.append(conn.name)
            print(f"[sync] {conn.name}: FAILED rc={rc} {out[-300:]}", file=sys.stderr)

    _save_state(state, state_dir)
    return {"ok": ok, "failed": failed, "skipped": skipped}


def post_process(conn=None) -> dict:
    """NBU rates → base amounts → own-transfer detection. Never raises.

    Order matters: a row cannot be converted before the rate exists, and pairing runs last
    so it also sees whatever this pass imported. A dead NBU or a locked book degrades to a
    reported error — the sync itself has already succeeded and must not be marked failed.
    """
    from ledgerlib import db, fx, transfers          # imported late: --help must not need them

    out: dict = {"fx_days": 0, "fx_converted": 0, "pairs": 0, "internal_marked": 0,
                 "errors": []}
    own = conn is None
    try:
        conn = db.open_ledger() if own else conn
    except Exception as exc:
        out["errors"].append(f"open: {type(exc).__name__}: {exc}")
        return out
    try:
        today = datetime.date.today()
        # The earliest day still missing a base amount, so a first sync backfills its whole
        # window instead of only the last week. sync_days skips days already stored, so the
        # cost is one HTTP call per genuinely new day.
        row = conn.execute(
            "SELECT MIN(booked_on) FROM tx WHERE amount_base_minor IS NULL").fetchone()
        floor = (today - datetime.timedelta(days=FX_MIN_DAYS)).isoformat()
        frm = min(row[0], floor) if row and row[0] else floor
        try:
            out["fx_days"] = fx.sync_days(conn, frm, today.isoformat())["fetched"]
        except Exception as exc:
            out["errors"].append(f"fx sync: {exc}")
        try:
            out["fx_converted"] = fx.backfill(conn)["converted"]
        except Exception as exc:
            out["errors"].append(f"fx backfill: {exc}")
        try:
            since = (today - datetime.timedelta(days=PAIR_WINDOW_DAYS)).isoformat()
            res = transfers.pair_internal(conn, since=since)
            out["pairs"] = res["pairs"]
            out["internal_marked"] = res["rows_marked"]
        except Exception as exc:
            out["errors"].append(f"transfers: {exc}")
    finally:
        if own:
            conn.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync connected banks into the ledger")
    ap.add_argument("--once", action="store_true", help="no-op; the worker is always one pass")
    ap.add_argument("--json", action="store_true", help="machine-readable result")
    args = ap.parse_args()

    res = sync_all()
    res["post"] = post_process()
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        if not (res["ok"] or res["failed"] or res["skipped"]):
            print("Жоден банк ще не підключено — синхронізувати нічого.")
        else:
            print(f"Синк: ок {res['ok'] or '—'} · помилки {res['failed'] or '—'} "
                  f"· пропущено (backoff) {res['skipped'] or '—'}")
        p = res["post"]
        print(f"Після синку: курсів за {p['fx_days']} дн. · переведено {p['fx_converted']} "
              f"· переказів собі {p['internal_marked']}"
              + (f" · помилки: {'; '.join(p['errors'])}" if p["errors"] else ""))
    # A failed connector is not a failed RUN: systemd should not mark the unit broken because a
    # client's token expired. The state file and stderr carry that; exit 0 keeps the timer clean.
    return 0


if __name__ == "__main__":
    sys.exit(main())
