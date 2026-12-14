"""parse.py: файл → JSON у stdout. Ніякої БД, ніякого запису."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import registry

PARSE = Path(__file__).resolve().parents[1] / "parse.py"

CLIENTBANK = (
    "ndoc;dt;acccli;namecli;okpocor;acccor;namecor;dk;summa;nazn;val\n"
    "17;01.03.2026;UA111;ФОП Іваненко;12345678;UA999;ТОВ Ромашка;1;5000,00;Оплата;UAH\n"
)


def run(path, *args, expect=0):
    proc = subprocess.run([sys.executable, str(PARSE), str(path), *args, "--json"],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == expect, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def test_parse_emits_rows_and_a_period(tmp_path):
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    out = run(f, "--tz", "Europe/Kyiv")
    assert out["ok"] is True
    assert out["profile"] == "oschad_clientbank"
    assert out["period"] == {"from": "2026-03-01", "to": "2026-03-01"}
    assert out["rows"][0]["amount_minor"] == 500000


def test_parse_never_writes_to_the_database(tmp_path):
    """The parser is a pure function on a file. If it ever imports the db layer, the
    'a broken pdfplumber must not take balance down with it' split is gone."""
    src = PARSE.read_text(encoding="utf-8")
    assert "ledgerlib.db" not in src and "open_ledger" not in src


def test_unknown_format_fails_loudly_with_candidates(tmp_path):
    f = tmp_path / "todo.csv"
    f.write_text("task,done\nbuy milk,no\n", encoding="utf-8")
    out = run(f, expect=3)
    assert out["ok"] is False and out["error"]["code"] == "UNKNOWN_FORMAT"
    assert "candidates" in out["error"]


def test_explicit_profile_overrides_detection(tmp_path):
    f = tmp_path / "vyp.csv"
    f.write_text("Дата;Сума;Опис\n01.03.2026;-249,00;Кава\n", encoding="utf-8")
    out = run(f, "--profile", "generic", "--tz", "Europe/Kyiv")
    assert out["profile"] == "generic_table" and out["rows"][0]["amount_minor"] == -24900


def test_missing_file_is_a_clean_error(tmp_path):
    out = run(tmp_path / "nope.csv", expect=3)
    assert out["error"]["code"] == "BAD_ARGS"


def test_file_sha256_is_reported_so_commit_can_verify_it(tmp_path):
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    out = run(f)
    assert len(out["file_sha256"]) == 64


def test_ukrainian_survives_the_pipe(tmp_path):
    """stdout is a PIPE here, so Python picks the locale encoding — cp1251 on a dev box.
    Without the utf-8 reconfigure the first Cyrillic counterparty dies with
    UnicodeEncodeError and `ledger import` sees an empty stdout it cannot explain."""
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    assert run(f)["rows"][0]["counterparty_raw"] == "ТОВ Ромашка"


def test_an_unknown_profile_name_lists_the_real_ones(tmp_path):
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    out = run(f, "--profile", "pryvat-bank-2019", expect=3)
    assert out["error"]["code"] == "BAD_ARGS"
    assert "oschad_clientbank" in out["error"]["message"]


# ------------------------------------------------------------------ registry, in-process

def test_every_alias_points_at_a_real_profile():
    """An alias for a profile that does not exist is an exit-3 the agent cannot fix."""
    assert not [a for a, target in registry.ALIASES.items()
                if target not in registry.PROFILES]


def test_aliases_are_case_folded(tmp_path):
    import probe
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    p = probe.probe(f)
    assert registry.choose(p, "Ощад").name == "oschad_clientbank"
    assert registry.choose(p, "WISE").name == "wise_csv"


def test_a_tie_above_the_threshold_is_refused_not_guessed(monkeypatch, tmp_path):
    """Two profiles at the same score means we do not know whose statement this is —
    and picking one would put a wrong source_family on the rows, which silently breaks
    dedup against that bank's API sync later."""
    import probe
    from ledgerlib.errors import LedgerError
    f = tmp_path / "vyp.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    p = probe.probe(f)
    monkeypatch.setattr(registry.mono_csv.PROFILE, "sniff", lambda _p: 100)
    with pytest.raises(LedgerError) as ei:
        registry.choose(p, "auto")
    assert ei.value.code == "AMBIGUOUS_FORMAT"


def test_generic_table_can_never_win_auto(tmp_path):
    """It is capped at 55 on purpose: a table that only has дата/сума must reach the
    client as «формат не впізнав», not as a confident import."""
    import probe
    from ledgerlib.errors import LedgerError
    f = tmp_path / "any.csv"
    f.write_text("Дата;Сума;Опис;Валюта;Залишок\n01.03.2026;-249,00;Кава;UAH;100,00\n",
                 encoding="utf-8")
    p = probe.probe(f)
    assert registry.generic_table.PROFILE.sniff(p) < registry.MIN_CONFIDENCE
    with pytest.raises(LedgerError) as ei:
        registry.choose(p, "auto")
    assert ei.value.code == "UNKNOWN_FORMAT"
