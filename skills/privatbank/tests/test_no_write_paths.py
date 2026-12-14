"""Обидві референсні бібліотеки ПриватБанку містять proxy/payment/create. Наша — ні."""
from pathlib import Path

from no_write_guard import assert_read_only


def test_module_has_no_write_path():
    assert_read_only(Path(__file__).resolve().parents[1] / "privatbank_client.py")
