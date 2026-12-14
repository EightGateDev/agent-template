"""Доставка готового файлу в чат. Шлях на диску — це НЕ відповідь клієнту.

Ці тести перевіряють саме зшивку `fin_reports` → `tg_file_out`, а не сам Telegram:
решта файлу мокає `subprocess`, тож без них ніщо не доводить, що процес узагалі
запускається і що аргументи доїжджають цілими.
"""
import subprocess
import sys

import report


def test_the_delivery_helper_points_at_a_skill_that_exists():
    """Друкарська помилка у шляху перетворюється на «НЕ ДОСТАВЛЕНО» тільки в рантаймі —
    і тільки тоді, коли клієнт уже чекає на звіт."""
    assert report.TG_FILE_OUT.is_file(), report.TG_FILE_OUT


def test_no_chat_id_means_a_terminal_run_not_a_failure(tmp_path, monkeypatch, capsys):
    called = []
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: called.append(a))
    report.deliver(tmp_path / "r.pdf", None, "Звіт")
    assert called == []
    assert capsys.readouterr().err == ""


def test_the_caption_and_path_reach_the_sender_intact(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd

        class R:
            returncode = 0
            stdout = "{}"
            stderr = ""
        return R()

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    report.deliver(tmp_path / "звіт.pdf", "777", "Операції 2026-03-01 — 2026-03-31")
    assert seen["cmd"][0] == sys.executable
    assert seen["cmd"][1] == str(report.TG_FILE_OUT)
    assert seen["cmd"][2] == "777"
    assert seen["cmd"][3].endswith("звіт.pdf")
    assert seen["cmd"][4:] == ["--caption", "Операції 2026-03-01 — 2026-03-31"]


def test_a_refusal_from_the_sender_is_relayed_loudly(tmp_path, monkeypatch, capsys):
    """Справжній підпроцес, без мережі: без токена tg_file_out виходить із 3 і своїм
    українським рядком. Перевіряє і зшивку, і те, що utf-8 переживає межу процесів."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    target = tmp_path / "r.pdf"
    target.write_bytes(b"%PDF-1.4\n")
    report.deliver(target, "777", "Звіт")
    err = capsys.readouterr().err
    assert "НЕ ДОСТАВЛЕНО в Telegram" in err
    assert "TELEGRAM_BOT_TOKEN" in err


def test_the_sender_runs_as_a_standalone_script(tmp_path):
    """`handler.py` без аргументів мусить пояснити себе й вийти з 2, а не впасти."""
    proc = subprocess.run([sys.executable, str(report.TG_FILE_OUT)],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 2
    assert "Usage:" in proc.stderr


def test_pdf_money_is_ukrainian_but_the_sheet_stays_dotted():
    """Дві протилежні вимоги в одному скілі: «1 902,34» на папері і «1902.34» для gog,
    де кома розділяє РЯДКИ."""
    assert report._money_ua(-190234) == "1 902,34"
    assert report.sanitize_cell(report._major(-190234)) == "-1902.34"
