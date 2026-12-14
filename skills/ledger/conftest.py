import sys
from pathlib import Path

# Make the skill root importable so `from ledgerlib import ...` resolves regardless
# of pytest's invocation cwd (bare `pytest`, CI, a connector's test run).
sys.path.insert(0, str(Path(__file__).parent))
