#!/usr/bin/env python3
"""Instagram Direct: which dialogs a manager (or the owner) has taken over — and handing them back.

When someone answers a customer from the Instagram account itself, the channel pauses the agent in
that dialog for INSTAGRAM_HUMAN_PAUSE_HOURS (24 by default) after their last message
(channel/handover.ts). This is the owner's handle on it:

  python skills/instagram/dm_pause.py status
  python skills/instagram/dm_pause.py pause <chat_id> [--hours N]   # no --hours: until resumed
  python skills/instagram/dm_pause.py resume <chat_id>

`resume` prints what the manager and the customer wrote during the pause: if the customer's last
message is still unanswered, answer it with `reply` (same chat_id).
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from utils import handover  # noqa: E402


def _when(value: str | None) -> str:
    return value[:16].replace("T", " ") + " UTC" if value else "доки власник не поверне"


def cmd_status(_args) -> int:
    paused = handover.load_paused()
    now = datetime.now(timezone.utc)
    live = {cid: e for cid, e in paused.items() if handover.active_pause(paused, cid, now)}
    if not live:
        print("Жоден діалог Instagram не на паузі — усі веде агент.")
    for cid, e in live.items():
        who = "власник" if e.get("by") == "owner" else "менеджер"
        held = sum(1 for line in e.get("context", []) if line.get("who") == "client")
        print(f"⏸ {cid} — на паузі ({who}) до {_when(e.get('until'))}; повідомлень клієнта без тебе: {held}")
    waiting = [cid for cid in paused if cid not in live]
    for cid in waiting:
        print(f"↩ {cid} — пауза скінчилась; що писали без тебе, прийде з наступним повідомленням клієнта")
    return 0


def cmd_pause(args) -> int:
    entry = handover.pause(args.chat_id, args.hours)
    print(f"⏸ Діалог {args.chat_id} на паузі до {_when(entry['until'])}: повідомлення клієнта не приходитимуть, "
          f"`reply` йому не піде.")
    return 0


def cmd_resume(args) -> int:
    entry = handover.resume(args.chat_id)
    if entry is None:
        print(f"Діалог {args.chat_id} не на паузі — його й так веде агент.")
        return 0
    print(f"▶ Діалог {args.chat_id} знову твій.")
    context = handover.format_context(entry.get("context", []))
    if context:
        print("Поки ти був на паузі:\n" + context)
        print("Якщо останнє — повідомлення клієнта без відповіді, відповідай йому через `reply` (chat_id "
              f"{args.chat_id}), продовжуючи з цього місця.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("pause")
    p.add_argument("chat_id")
    p.add_argument("--hours", type=float, default=None)
    r = sub.add_parser("resume")
    r.add_argument("chat_id")
    args = ap.parse_args(argv)
    return {"status": cmd_status, "pause": cmd_pause, "resume": cmd_resume}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
