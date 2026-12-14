import os
import sys
from pathlib import Path

_here = Path(__file__).parent
os.environ.setdefault("AGENT_DIR", "/tmp/vikunja-test-agent")
sys.path.insert(0, str(_here))                     # reminder_worker
sys.path.insert(0, str(_here.parent / "_shared"))  # waker
