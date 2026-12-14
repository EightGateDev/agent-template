import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("tfr", Path(__file__).resolve().parents[1] / "handler.py")
tfr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tfr)


def test_render_pdf_marks_pages_and_names_empty_ones():
    out = tfr.render_pdf(["Market Research як оцінити ринок", "", "Spy-tools: SimilarWeb, Meta Ads Library"])
    assert out.startswith("[PDF: 3 стор.]")
    assert "--- стор. 1 ---" in out and "--- стор. 3 ---" in out
    assert "стор. 2 —" in out  # page without a text layer is named, not silently skipped


def test_path_mode_reads_local_file_and_writes_full_text(tmp_path, capsys):
    src = tmp_path / "notes.txt"
    src.write_text("х" * (tfr.STDOUT_CAP + 50), encoding="utf-8")
    out = tmp_path / "course" / "notes_full.txt"
    assert tfr.main(["--path", str(src), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert out.read_text(encoding="utf-8") == "х" * (tfr.STDOUT_CAP + 50)
    assert "обрізано" in printed and str(out) in printed


def test_venv_python_switches_once(tmp_path):
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python3").write_text("")
    assert tfr.venv_python(tmp_path, False, False) == tmp_path / ".venv/bin/python3"
    assert tfr.venv_python(tmp_path, False, True) is None
    assert tfr.venv_python(tmp_path, True, False) is None
