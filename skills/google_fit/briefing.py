#!/usr/bin/env python3
"""Google Fit morning/evening briefing.

  python skills/google_fit/briefing.py morning   # sleep / resting HR / steps yesterday
  python skills/google_fit/briefing.py evening    # steps / active min / calories / distance today
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google_fit_client import GoogleFitClient, NotAuthenticatedError  # noqa: E402


def _last(rows, default=0):
    return rows[-1][1] if rows else default


def morning() -> str:
    c = GoogleFitClient()
    steps = c.steps(2)
    sleep = c.sleep(1)
    hr = c.heart_rate(2)
    lines = ["🌅 Ранковий звіт (Google Fit):"]
    lines.append(f"  Сон: {sleep[-1][1]} год" if sleep else "  Сон: немає даних")
    if hr and hr[-1][1].get("min") is not None:
        s = hr[-1][1]
        lines.append(f"  Пульс: спокій {s['min']} bpm · середній {s['avg']} bpm")
    yday = steps[-2][1] if len(steps) >= 2 else _last(steps)
    lines.append(f"  Кроки вчора: {yday}")
    return "\n".join(lines)


def evening() -> str:
    c = GoogleFitClient()
    lines = ["🌙 Вечірній звіт (Google Fit):"]
    lines.append(f"  Кроки сьогодні: {_last(c.steps(1))}")
    lines.append(f"  Активні хвилини: {_last(c.active_minutes(1))}")
    lines.append(f"  Калорії: {_last(c.calories(1))} kcal")
    lines.append(f"  Дистанція: {_last(c.distance(1))} км")
    return "\n".join(lines)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "morning"
    try:
        print(evening() if mode == "evening" else morning())
    except NotAuthenticatedError as e:
        print(f"[-] {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
