"""Keep test runs from writing dedup state into the repo's logs/ directory."""
import os
import tempfile

os.environ.setdefault("CTX_DEDUP_DIR", tempfile.mkdtemp(prefix="ctx_dedup_test_"))
