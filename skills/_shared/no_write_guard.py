"""Machine-checkable proof that a connector cannot move money.

A docstring saying "read-only" is not a check; this is. Both reference PrivatBank
libraries ship `proxy/payment/create`, and every Binance MCP server on the market
exposes orders and withdrawals — the whole point of writing our own clients is that
trading is UNREACHABLE, not merely uncalled.

Three independent checks:
  1. No string literal (excluding docstrings, so a comment ABOUT read-only does not
     trip it) matches a write verb or a known write endpoint.
  2. Every urllib Request(...) call is a GET: no `data=` kwarg (which silently turns a
     urllib request into a POST) and no `method=` other than "GET".
  3. Every urlopen(...) call is a GET too. `urlopen(url, body)` takes `data` as its
     SECOND POSITIONAL argument and needs no Request object at all — a check that only
     looks at Request() calls walks straight past a working POST.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

BANNED = re.compile(
    r"\b(POST|PUT|PATCH|DELETE)\b"
    r"|payment/create|/order\b|/withdraw/apply|/transfers/\d|/simulate",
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


def code_strings(path: Path) -> list[str]:
    """Every string literal in the module EXCEPT docstrings."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    skip = _docstring_ids(tree)
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


def _calls_named(path: Path, name: str) -> list[ast.Call]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fname = node.func.attr if isinstance(node.func, ast.Attribute) else \
                getattr(node.func, "id", "")
            if fname == name:
                out.append(node)
    return out


def request_calls(path: Path) -> list[ast.Call]:
    return _calls_named(Path(path), "Request")


def urlopen_calls(path: Path) -> list[ast.Call]:
    return _calls_named(Path(path), "urlopen")


def assert_read_only(path: Path) -> None:
    path = Path(path)
    for s in code_strings(path):
        assert not BANNED.search(s), f"{path.name}: write-capable literal {s!r}"
    for call in request_calls(path):
        kwargs = {k.arg: k.value for k in call.keywords}
        assert "data" not in kwargs, (
            f"{path.name}:{call.lineno}: urllib Request(data=...) sends a POST")
        method = kwargs.get("method")
        if method is not None:
            assert isinstance(method, ast.Constant) and method.value == "GET", (
                f"{path.name}:{call.lineno}: Request(method=...) must be a literal \"GET\"")
    for call in urlopen_calls(path):
        kwargs = {k.arg: k.value for k in call.keywords}
        assert "data" not in kwargs, (
            f"{path.name}:{call.lineno}: urlopen(data=...) sends a POST")
        # urlopen(url, data, timeout) — the second positional IS the body.
        assert len(call.args) < 2, (
            f"{path.name}:{call.lineno}: urlopen()'s second positional argument is the "
            f"request body and turns the call into a POST")
