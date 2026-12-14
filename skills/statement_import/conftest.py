import sys
from pathlib import Path

# Skill root (so `from profiles import ...` works) + the ledger skill (money/dedup/errors
# are shared with the book — one implementation of parse_amount, not two).
_here = Path(__file__).parent
sys.path.insert(0, str(_here))
sys.path.insert(0, str(_here.parent / "ledger"))
