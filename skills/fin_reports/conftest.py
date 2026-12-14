import sys
from pathlib import Path

# Make the skill root importable so `import report` resolves regardless of pytest's
# invocation cwd (bare `pytest`, CI, a run from the repo root).
sys.path.insert(0, str(Path(__file__).parent))
