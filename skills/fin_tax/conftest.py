import sys
from pathlib import Path

# Make the skill root importable so `import tax` (and `from test_tax_rates import BASE_2026`)
# resolves regardless of pytest's invocation cwd — a bare `pytest` from the repo root collects
# these files without putting their directory first.
sys.path.insert(0, str(Path(__file__).parent))
