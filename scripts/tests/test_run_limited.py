import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_limited as rl  # noqa: E402


def test_passes_exit_code():
    assert rl.run([sys.executable, "-c", "raise SystemExit(3)"], 700, 30) == 3


def test_memory_ceiling_fails_fast():
    err = io.StringIO()
    rc = rl.run([sys.executable, "-c", "b = bytearray(900 * 1024 * 1024)"], 300, 30, err=err)
    assert rc != 0
    assert "ceiling" in err.getvalue()


def test_timeout_kills():
    err = io.StringIO()
    assert rl.run([sys.executable, "-c", "import time; time.sleep(30)"], 700, 1, err=err) == 124
    assert "killed" in err.getvalue()
