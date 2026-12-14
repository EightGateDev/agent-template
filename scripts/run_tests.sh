#!/bin/bash
# Offline tests, one pytest run per directory (several skills have a test_handler.py of their own,
# so a single run over skills/ fails on duplicate module names).
#   bash scripts/run_tests.sh            # everything
#   bash scripts/run_tests.sh vikunja    # one skill
# Needs: pip install pytest pyyaml  (tests that need bun/node skip themselves when it is missing).
cd "$(dirname "$0")/.." || exit 1
PY="${PYTHON:-python3}"; [ -x .venv/bin/python ] && PY=.venv/bin/python
if [ -n "$1" ]; then DIRS="skills/$1"; else DIRS="hooks scripts patches skills/_shared $(ls -d skills/*/ | grep -v '/_shared/')"; fi
fail=0
for d in $DIRS; do
  d="${d%/}"
  [ -n "$(find "$d" -name 'test_*.py' -print -quit 2>/dev/null)" ] || continue
  out=$($PY -m pytest "$d" -q -p no:cacheprovider 2>&1); rc=$?
  # rc 5 = nothing collected
  if [ $rc -ne 0 ] && [ $rc -ne 5 ]; then fail=1; echo "FAIL $d"; echo "$out" | tail -15; else echo "ok   $d: $(echo "$out" | tail -1)"; fi
done
$PY -m pytest test_mempalace_server.py -q -p no:cacheprovider 2>&1 | tail -1
find . -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null
exit $fail
