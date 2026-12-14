"""Connection, pragmas and migrations — the ONE way anything opens the ledger.

PRAGMA foreign_keys is OFF by default and is per-connection, so a second code path
that opens sqlite3 directly silently loses referential integrity. Everything goes
through open_ledger().
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from ledgerlib.errors import LedgerError
from ledgerlib.schema import MIGRATIONS


def ledger_home() -> Path:
    """Root under which .config/ledger lives.

    AGENT_DIR wins over HOME on purpose. The sync worker runs as the tenant Linux
    user (fin_<slug>) whose passwd HOME is /home/fin_<slug>, while the agent's own
    shell has HOME=/opt/<slug>. Trusting HOME would give two different ledger files
    and no error anywhere — the worker would fill one, the agent would read the other
    and report an empty book.
    """
    agent_dir = os.environ.get("AGENT_DIR")
    return Path(agent_dir) if agent_dir else Path.home()


def db_path(override: str | None = None) -> Path:
    """--db > $LEDGER_DB > <ledger_home>/.config/ledger/ledger.db."""
    if override:
        return Path(override).expanduser()
    env = os.environ.get("LEDGER_DB")
    if env:
        return Path(env).expanduser()
    return ledger_home() / ".config" / "ledger" / "ledger.db"


def connect(path: Path) -> sqlite3.Connection:
    """Open the ledger with the pragmas every code path depends on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None → autocommit; we drive BEGIN/COMMIT ourselves so that
    # executescript() (which force-commits any implicit transaction) cannot leave a
    # migration half-applied.
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL is mandatory, not an optimisation: the hourly sync worker WRITES while the
    # agent's interactive `ledger tx` READS. Under the default rollback journal one
    # blocks the other and the client gets "database is locked" mid-conversation.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")   # safe under WAL
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; return the resulting user_version.

    foreign_keys is switched OFF for the duration, as SQLite's own table-rebuild recipe
    requires (V3 rebuilds `tx`): with it ON, DROP TABLE runs an implicit DELETE and a
    rename re-points references mid-flight. The pragma is a no-op inside a transaction,
    which is why it is flipped here, between the scripts, and not inside them.
    """
    cur = conn.execute("PRAGMA user_version").fetchone()[0]
    pending = [(ver, sql) for ver, sql in MIGRATIONS if ver > cur]
    if not pending:
        return cur
    fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        for ver, sql in pending:
            # executescript() implicitly COMMITs before running, so `with conn:` around it
            # buys nothing — the BEGIN/COMMIT live inside the migration string instead.
            try:
                conn.executescript(sql)
            except Exception:
                # A script that died between its BEGIN and COMMIT leaves the transaction
                # open; roll it back here rather than trusting the close to do it.
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            # PRAGMA does not accept a bound parameter; ver is our own int constant.
            conn.execute(f"PRAGMA user_version = {int(ver)}")
    finally:
        if fk_on:
            conn.execute("PRAGMA foreign_keys=ON")
    return conn.execute("PRAGMA user_version").fetchone()[0]


def open_ledger(override: str | None = None) -> sqlite3.Connection:
    """connect() + migrate(). Every entry point (CLI, worker, tests) calls this."""
    try:
        conn = connect(db_path(override))
        migrate(conn)
        return conn
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower() or "busy" in str(e).lower():
            raise LedgerError(
                "DB_LOCKED",
                "Книга зайнята іншим процесом (ймовірно, фоновий синк). Спробуй ще раз за хвилину.",
            ) from e
        raise
