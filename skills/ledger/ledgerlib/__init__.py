"""Ledger internals — pure stdlib, no third-party imports anywhere in this package.

The agent's numbers come from here, so this package must run on the system python3
even when the per-agent .venv is broken. Heavy parsers live in
skills/statement_import/ and are reached by subprocess, never by import.

Submodules are imported explicitly by callers (``from ledgerlib import db``) rather
than re-exported here — a connector that only needs money.py must not drag in
sqlite3-touching modules.
"""
