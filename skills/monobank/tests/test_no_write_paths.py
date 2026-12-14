"""Спека §11: у коді конектора немає жодного write-ендпоінта."""
from pathlib import Path

import pytest

from no_write_guard import assert_read_only

MODULE = Path(__file__).resolve().parents[1] / "monobank_client.py"


def test_module_has_no_write_path():
    assert_read_only(MODULE)


# ── додано понад план: гард, що не ловить, — гірший за жоден ────────────────────

def _guard(tmp_path, src):
    p = tmp_path / "candidate.py"
    p.write_text(src, encoding="utf-8")
    return p


def test_the_guard_catches_a_post_endpoint(tmp_path):
    with pytest.raises(AssertionError):
        assert_read_only(_guard(tmp_path, 'URL = "/api/payment/create"\n'))


def test_the_guard_catches_a_request_with_a_body(tmp_path):
    src = ('import urllib.request\n'
           'urllib.request.Request("https://x", data=b"{}")\n')
    with pytest.raises(AssertionError):
        assert_read_only(_guard(tmp_path, src))


def test_the_guard_catches_a_positional_urlopen_body(tmp_path):
    """urlopen(url, body) is a POST with no Request object anywhere — a naive guard
    would only inspected Request() calls and walked straight past this one."""
    src = 'import urllib.request\nurllib.request.urlopen("https://x", b"{}")\n'
    with pytest.raises(AssertionError):
        assert_read_only(_guard(tmp_path, src))


def test_a_docstring_may_talk_about_POST(tmp_path):
    """A module explaining WHY it never POSTs must not trip its own guard."""
    assert_read_only(_guard(tmp_path, '"""Read-only: no POST, no DELETE."""\n'))


def test_the_only_http_call_in_the_module_is_a_get():
    import ast

    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    urlopens = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", "") == "urlopen"]
    assert len(urlopens) == 1
