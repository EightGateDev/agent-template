import sys
from pathlib import Path

_here = Path(__file__).parent
sys.path.insert(0, str(_here))                     # wise_client, wise_sign
sys.path.insert(0, str(_here.parent / "_shared"))  # no_write_guard, http_err
sys.path.insert(0, str(_here.parent / "ledger"))   # ledgerlib (dedup, money, errors)
