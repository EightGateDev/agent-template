import sys
from pathlib import Path

import pytest

_here = Path(__file__).parent
sys.path.insert(0, str(_here))                      # binance_client
sys.path.insert(0, str(_here / "tests"))            # vendored no_write_guard fallback
sys.path.insert(0, str(_here.parent / "_shared"))   # no_write_guard (shared copy)
sys.path.insert(0, str(_here.parent / "ledger"))    # ledgerlib (money/dedup, sync only)


@pytest.fixture(autouse=True)
def _clean_module_globals():
    """The client caches the clock offset, spent weight and the symbol map in module
    globals. Without this reset a test that fills them decides what the next test sees
    — the class of order-dependent green that hides a real bug.
    """
    import binance_client as bc

    def reset():
        bc._used_weight = 0
        bc._used_uid_weight = 0
        bc._clock_offset = None
        bc._symbol_info.clear()
        bc._process_state.clear()

    reset()
    yield
    reset()
