#!/usr/bin/env python3
"""
WHOOP briefing generator. Prints report text to stdout; caller sends to TG.

Usage:
  briefing.py morning   — Recovery/sleep report + day verdict
  briefing.py evening   — Strain summary + bedtime recommendation

Exits silently (empty output, code 0) if not authenticated.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

try:
    from whoop_client import WhoopClient, NotAuthenticatedError
except ImportError as e:
    sys.exit(0)


def recovery_zone(score: float) -> str:
    if score >= 67:
        return "зелена"
    if score >= 34:
        return "жовта"
    return "червона"


def strain_label(strain: float) -> str:
    if strain >= 18:
        return "максимальний"
    if strain >= 14:
        return "важкий"
    if strain >= 10:
        return "помірний"
    return "легкий"


def morning(client: WhoopClient) -> str:
    from datetime import datetime, timezone, timedelta

    recs = client.recovery(2)
    sleeps = client.sleep(1)

    if not recs:
        return ""

    # WHOOP generates recovery for the current morning — pick today's record.
    # Kyiv is UTC+3; compare dates in local time.
    kyiv_now = datetime.now(timezone.utc) + timedelta(hours=3)
    today_str = kyiv_now.strftime("%Y-%m-%d")

    rec = recs[0]
    rec_date = rec.get("created_at", "")[:10]
    if rec_date != today_str and len(recs) > 1:
        rec_date2 = recs[1].get("created_at", "")[:10]
        if rec_date2 == today_str:
            rec = recs[1]
            rec_date = rec_date2

    s = rec.get("score", {})
    recovery = s.get("recovery_score", 0)
    hrv = s.get("hrv_rmssd_milli", 0)
    rhr = s.get("resting_heart_rate", 0)
    spo2 = s.get("spo2_percentage", 0)
    zone = recovery_zone(recovery)

    sleep_perf = 0
    if sleeps:
        sleep_perf = sleeps[0].get("score", {}).get("sleep_performance_percentage", 0)

    if recovery >= 67:
        verdict = "Повноцінний день. Тренування і навантаження — без обмежень."
    elif recovery >= 34:
        verdict = "Помірний темп. Тренування ок, але без нових рекордів."
    else:
        verdict = "День відновлення. Уникай важкого навантаження."

    stale_note = "" if rec_date == today_str else f" (дані за {rec_date})"

    lines = [
        "💊 WHOOP — Ранковий звіт",
        "",
        f"Відновлення: {recovery:.0f}% ({zone} зона){stale_note}",
        f"HRV: {hrv:.0f} мс",
        f"Пульс спокою: {rhr:.0f} уд/хв",
    ]
    if spo2:
        lines.append(f"SpO2: {spo2:.1f}%")
    if sleep_perf:
        lines.append(f"Якість сну: {sleep_perf:.0f}%")
    lines += ["", verdict]
    return "\n".join(lines)


def evening(client: WhoopClient) -> str:
    cycles = client.cycle(1)
    wkts = client.workouts(3)

    if not cycles:
        return ""

    s = cycles[0].get("score", {})
    strain = s.get("strain", 0)
    avg_hr = s.get("average_heart_rate", 0)
    kcal = s.get("kilojoule", 0) * 0.239

    workout_parts = []
    for w in wkts:
        ws = w.get("score", {}).get("strain", 0)
        sport = w.get("sport_name", "workout")
        if ws > 0:
            workout_parts.append(f"{sport} {ws:.1f}")

    lines = [
        "💊 WHOOP — Вечірній чек",
        "",
        f"Strain за день: {strain:.1f} ({strain_label(strain)})",
    ]
    if avg_hr:
        lines.append(f"Середній пульс: {avg_hr:.0f} уд/хв")
    if kcal:
        lines.append(f"Витрати: {kcal:.0f} ккал")
    if workout_parts:
        lines.append(f"Тренування: {', '.join(workout_parts)}")

    lines.append("")
    if strain >= 18:
        lines.append("Висока активність. Рекомендую 8-9 год сну. Лягай до 22:30.")
    elif strain >= 14:
        lines.append("Хороший день. 7.5-8 год сну. Лягай до 23:00.")
    elif strain >= 10:
        lines.append("Помірний день. 7-7.5 год вистачить. Лягай до 23:30.")
    else:
        lines.append("Легкий день. 7 год сну достатньо.")

    return "\n".join(lines)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("morning", "evening"):
        print("usage: briefing.py {morning|evening}", file=sys.stderr)
        sys.exit(2)

    try:
        client = WhoopClient()
        text = morning(client) if sys.argv[1] == "morning" else evening(client)
        if text:
            print(text)
    except NotAuthenticatedError:
        pass  # silent — credentials pending
    except Exception as e:
        print(f"[whoop error] {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
