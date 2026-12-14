"""One error type for the whole ledger, with a closed set of machine codes.

`ledger.py` turns a LedgerError into the JSON envelope's `error` object. The agent's
prompt keys off `error.code`: when `ok` is false it relays `error.message`
and stops — it never invents a number to fill the gap. That contract only works if
the codes are a fixed, documented set, so adding one means adding it HERE.
"""
from __future__ import annotations

ERROR_CODES = frozenset({
    # access / transport
    "TOKEN_INVALID",        # the bank rejected the credential — client must reconnect
    "AUTH_FAILED",          # credential present but refused (403 that is not a challenge)
    "RATE_LIMIT",           # generic upstream throttle
    "MONOBANK_RATE_LIMIT",  # monobank's documented 1 req / 60 s
    "SCA_REQUIRED",         # Wise 403 challenge could not be satisfied
    "NETWORK",              # DNS/timeout/connection reset
    # ledger state
    "EMPTY_LEDGER",         # nothing imported or synced yet
    "NO_ACCOUNTS",          # no accounts match the requested scope
    "ACCOUNT_NOT_FOUND",
    "NOT_FOUND",            # the row/id the caller named is not in the book
    "DB_LOCKED",            # sqlite busy beyond busy_timeout
    "FX_MISSING",           # no rate within the lookback window
    "UNKNOWN_CURRENCY",     # currency not in `currencies` and not auto-registrable
    "CURRENCY_MISMATCH",    # row denominated in something other than its account's currency
    # import
    "UNKNOWN_FORMAT",       # nothing scored above the confidence threshold
    "AMBIGUOUS_FORMAT",     # two profiles tied — the agent must pass --profile
    "PDF_NO_TEXT",          # scanned PDF; we do not OCR and do not guess
    "CHECKSUM_MISMATCH",    # parsed total != the total printed on the statement
    "PARSER_UNAVAILABLE",   # statement_import deps missing (broken .venv)
    "PARSE_FAILED",
    "FILE_TOO_LARGE",
    "BATCH_NOT_FOUND",
    # caller
    "BAD_ARGS",
})


class LedgerError(Exception):
    """A failure the agent is expected to relay verbatim, not work around."""

    def __init__(self, code: str, message: str, **extra):
        if code not in ERROR_CODES:
            raise ValueError(f"undeclared error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}
