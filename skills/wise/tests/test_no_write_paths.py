"""Wise's API can move money. Ours cannot reach the endpoints that do.

Every Wise SDK on the market wraps `POST /v1/transfers` and `POST /v3/profiles/{id}/
quotes`. The point of writing our own client is that those are UNREACHABLE, not merely
uncalled — so this is a check, not a docstring.

`_shared/no_write_guard.py` is the shared version of the same idea. It is used here when
present; the local copy below adds the Wise payment paths by name and keeps the guarantee
testable without it.
"""
import ast
import re
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
MODULES = [SKILL / "wise_client.py", SKILL / "wise_sign.py"]

try:                                   # shared guard, optional
    from no_write_guard import assert_read_only as _shared_guard
except ImportError:                    # pragma: no cover
    _shared_guard = None

BANNED = re.compile(
    r"\b(POST|PUT|PATCH|DELETE)\b"
    r"|payment/create|/order\b|/withdraw/apply|/transfers|/quotes|/payments"
    r"|/simulate|/simulation|/card-orders|/pay\b",
    re.IGNORECASE)


def _docstring_ids(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            out.add(id(body[0].value))
    return out


def _code_strings(path: Path) -> list[str]:
    """Every string literal in the module EXCEPT docstrings — a comment ABOUT
    read-only must not trip the check."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = _docstring_ids(tree)
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


def _calls(path: Path, name: str) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            attr = node.func.attr if isinstance(node.func, ast.Attribute) else \
                getattr(node.func, "id", "")
            if attr == name:
                out.append(node)
    return out


def _check_literals(mod: Path) -> None:
    for s in _code_strings(mod):
        assert not BANNED.search(s), f"{mod.name}: write-capable literal {s!r}"


def _check_requests(mod: Path) -> None:
    """`data=` alone silently turns a urllib Request into a POST — no verb needed."""
    for call in _calls(mod, "Request"):
        kwargs = {k.arg: k.value for k in call.keywords}
        assert "data" not in kwargs, \
            f"{mod.name}:{call.lineno}: urllib Request(data=...) sends a POST"
        method = kwargs.get("method")
        assert method is not None, \
            f"{mod.name}:{call.lineno}: Request without an explicit method"
        assert isinstance(method, ast.Constant) and method.value == "GET", \
            f'{mod.name}:{call.lineno}: Request(method=...) must be a literal "GET"'


@pytest.mark.parametrize("mod", MODULES, ids=lambda p: p.name)
def test_no_write_capable_literal(mod):
    _check_literals(mod)


@pytest.mark.parametrize("mod", MODULES, ids=lambda p: p.name)
def test_every_urllib_request_is_a_get(mod):
    _check_requests(mod)


@pytest.mark.parametrize("mod", MODULES, ids=lambda p: p.name)
def test_the_shared_guard_also_passes(mod):
    if _shared_guard is None:
        pytest.skip("_shared/no_write_guard.py is not on disk")
    _shared_guard(mod)


def test_the_local_guard_would_actually_catch_something(tmp_path):
    """A guard that passes everything is worse than none — prove it bites."""
    bad = tmp_path / "bad.py"
    bad.write_text('import urllib.request\n'
                   'urllib.request.Request("https://api.wise.com/v1/transfers",\n'
                   '                       data=b"{}", method="POST")\n',
                   encoding="utf-8")
    with pytest.raises(AssertionError):
        _check_literals(bad)
    with pytest.raises(AssertionError):
        _check_requests(bad)
