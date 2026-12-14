#!/usr/bin/env python3
"""
Garmin briefing generator. Prints report text to stdout; caller sends to TG.

Usage:
  briefing.py morning   — Body Battery / resting HR / sleep / stress
  briefing.py evening   — steps / calories / intensity minutes

Exits silently (empty output, code 0) ONLY if not connected. Otherwise the
morning report always ends with a status line: today's night is synced / the
watch last uploaded at <time> / Garmin returned an error. Empty output never
means "no data". Only today's numbers are shown (owner rule: no stale values).
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

try:
    from garmin_client import GarminClient, NotAuthenticatedError
except ImportError:
    sys.exit(0)


def _num(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v:
            return v
    return 0


def _status(c: "GarminClient", night_synced: bool) -> list:
    out = []
    if not night_synced:
        ls = c.last_sync()
        when = f"{ls:%d.%m о %H:%M}" if ls else "невідомо коли"
        out.append(f"Сон за минулу ніч ще не синхронізувався — годинник востаннє передав дані {when}.")
    if c.last_error:
        out.append("⚠️ Частина даних Garmin не прийшла — помилка запиту (це не означає, що даних нема).")
    return out


def morning(c: "GarminClient") -> str:
    today = date.today().isoformat()
    s = c.daily_summary() or {}
    sleep = c.sleep() or {}
    hrv = c.hrv() or {}

    rhr = _num(s, "restingHeartRate")
    bb = _num(s, "bodyBatteryMostRecentValue", "bodyBatteryHighestValue")
    stress_avg = _num(s, "averageStressLevel")

    dto = sleep.get("dailySleepDTO") if isinstance(sleep, dict) else None
    dto = dto if isinstance(dto, dict) else {}
    if dto.get("calendarDate") not in (None, today):
        dto = {}
    sleep_secs = _num(dto, "sleepTimeSeconds")
    sleep_h = sleep_secs / 3600 if sleep_secs else 0

    hs = hrv.get("hrvSummary") if isinstance(hrv, dict) else None
    hs = hs if isinstance(hs, dict) and hs.get("calendarDate") in (None, today) else {}
    hrv_avg = _num(hs, "lastNightAvg")
    hrv_status = hs.get("status") or ""

    lines = ["⌚ Garmin — Ранковий звіт", ""]
    if sleep_h:
        lines.append(f"Сон: {sleep_h:.1f} год")
    if hrv_avg:
        lines.append(f"HRV (ніч): {hrv_avg} мс" + (f" · {hrv_status}" if hrv_status else ""))
    if bb:
        lines.append(f"Body Battery: {bb}")
    if rhr:
        lines.append(f"Пульс спокою: {rhr} уд/хв")
    if stress_avg:
        lines.append(f"Стрес (сер.): {stress_avg}")
    status = _status(c, night_synced=bool(sleep_h))
    if status:
        lines += ([""] if len(lines) > 2 else []) + status
    return "\n".join(lines)


def evening(c: "GarminClient") -> str:
    s = c.daily_summary() or {}

    steps = _num(s, "totalSteps")
    goal = _num(s, "dailyStepGoal")
    kcal = _num(s, "totalKilocalories")
    floors = _num(s, "floorsAscended")
    intense = (s.get("moderateIntensityMinutes") or 0) + (s.get("vigorousIntensityMinutes") or 0)

    lines = ["⌚ Garmin — Вечірній підсумок", ""]
    if steps:
        lines.append(f"Кроки: {steps}" + (f" / {goal}" if goal else ""))
    if kcal:
        lines.append(f"Калорії: {kcal:.0f}")
    if floors:
        lines.append(f"Поверхи: {floors}")
    if intense:
        lines.append(f"Інтенсивні хв: {intense}")
    if c.last_error:
        lines += ["", "⚠️ Дані Garmin не прийшли — помилка запиту (це не означає, що даних нема)."]
    elif len(lines) == 2:
        lines.append("За сьогодні Garmin ще не має даних про активність.")
    return "\n".join(lines)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("morning", "evening"):
        print("usage: briefing.py {morning|evening}", file=sys.stderr)
        sys.exit(2)

    try:
        c = GarminClient()
        text = morning(c) if sys.argv[1] == "morning" else evening(c)
        if text:
            print(text)
        if c.last_error:
            print(f"[garmin error] {c.last_error}", file=sys.stderr)
    except NotAuthenticatedError:
        pass  # silent — credentials pending
    except Exception as e:
        print("⚠️ Garmin: звіт не зібрався — помилка запиту (це не означає, що даних нема).")
        print(f"[garmin error] {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
