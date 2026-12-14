#!/usr/bin/env python3
"""Health data tracking — log and query personal health records.

Usage: python handler.py <action> [args...]
Actions:
  log <metric> <value> [unit] [note]   — log a health entry
  get <metric> [days=7]                — show recent entries for metric
  summary [days=7]                     — summary of all tracked metrics
Storage: ~/.agent_health.db (SQLite)
"""
import sys
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path.home() / ".agent_health.db"


def _get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS health_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            metric TEXT NOT NULL,
            value TEXT NOT NULL,
            unit TEXT DEFAULT '',
            note TEXT DEFAULT '',
            ts DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def log_entry(metric: str, value: str, unit: str = "", note: str = "") -> str:
    conn = _get_db()
    conn.execute("INSERT INTO health_log (metric, value, unit, note) VALUES (?,?,?,?)", (metric, value, unit, note))
    conn.commit()
    conn.close()
    return f"Logged: {metric} = {value} {unit}".strip() + (f" ({note})" if note else "")


def get_metric(metric: str, days: int = 7) -> str:
    conn = _get_db()
    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = conn.execute(
        "SELECT ts, value, unit, note FROM health_log WHERE metric=? AND ts>=? ORDER BY ts DESC",
        (metric, since)
    ).fetchall()
    conn.close()
    if not rows:
        return f"No {metric} data in last {days} days."
    lines = [f"[{r[0][:16]}] {r[1]} {r[2]}".strip() + (f" — {r[3]}" if r[3] else "") for r in rows]
    return f"{metric} (last {days}d):\n" + "\n".join(lines)


def summary(days: int = 7) -> str:
    conn = _get_db()
    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = conn.execute(
        "SELECT metric, COUNT(*) as cnt, MAX(ts) FROM health_log WHERE ts>=? GROUP BY metric ORDER BY MAX(ts) DESC",
        (since,)
    ).fetchall()
    conn.close()
    if not rows:
        return f"No health data in last {days} days."
    lines = [f"- {r[0]}: {r[1]} entries (last: {r[2][:16]})" for r in rows]
    return f"Health summary (last {days}d):\n" + "\n".join(lines)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "summary"
    try:
        if action == "log" and len(sys.argv) >= 4:
            unit = sys.argv[4] if len(sys.argv) > 4 else ""
            note = " ".join(sys.argv[5:]) if len(sys.argv) > 5 else ""
            print(log_entry(sys.argv[2], sys.argv[3], unit, note))
        elif action == "get" and len(sys.argv) >= 3:
            days = int(sys.argv[3]) if len(sys.argv) > 3 else 7
            print(get_metric(sys.argv[2], days))
        elif action == "summary":
            days = int(sys.argv[2]) if len(sys.argv) > 2 else 7
            print(summary(days))
        else:
            print("Actions: log <metric> <value> [unit] [note] | get <metric> [days] | summary [days]")
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
