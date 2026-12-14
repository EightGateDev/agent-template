#!/bin/bash
# Vikunja MCP server launcher — uses long-lived API token (tk_...) if available,
# falls back to login JWT. Long-lived token never expires; JWT lasts ~10 min.
# NOTE: @aimbitgmbh/vikunja-mcp reads VIKUNJA_URL (must include /api/v1).
#       It ignores VIKUNJA_API_URL — do NOT use that var.
AGENT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
# npx spawns the package bin inheriting this process's CWD. If that CWD is inaccessible to the
# non-sudo agent user (e.g. /root, as when probed via `claude mcp list`), Node's `spawn sh`
# fails EACCES and the MCP server never connects. The live agent session already cd's into
# AGENT_DIR, but anchor it here too so start_mcp.sh is robust however it's launched.
cd "$AGENT_DIR" || exit 1
set -a; source "$AGENT_DIR/.env"; set +a

# Ensure VIKUNJA_URL ends with /api/v1 (package requirement, README explicit)
case "$VIKUNJA_URL" in
  */api/v1|*/api/v1/) ;;
  *) VIKUNJA_URL="${VIKUNJA_URL%/}/api/v1" ;;
esac
export VIKUNJA_URL

if [ -n "$VIKUNJA_API_TOKEN" ]; then
    # Long-lived token already stored — use it directly (no login needed)
    export VIKUNJA_API_TOKEN
else
    # Fallback: get fresh login JWT (expires ~10 min, sufficient for setup)
    VIKUNJA_API_TOKEN=$(python3 -c "
import urllib.request, json, os, sys
url = os.environ.get('VIKUNJA_URL','').rstrip('/')
u = os.environ.get('VIKUNJA_USERNAME','')
p = os.environ.get('VIKUNJA_PASSWORD','')
if not u or not url:
    print(os.environ.get('VIKUNJA_TOKEN',''), end=''); sys.exit(0)
try:
    req = urllib.request.Request(url+'/api/v1/login',
        data=json.dumps({'username':u,'password':p}).encode(),
        headers={'Content-Type':'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=5) as r:
        print(json.loads(r.read())['token'], end='')
except:
    print(os.environ.get('VIKUNJA_TOKEN',''), end='')
" 2>/dev/null)
    export VIKUNJA_API_TOKEN
fi

# PIN 0.1.0 — do not float this to latest.
# 1.0.0 rewrites whatever URL it is given to /api/v2:
#     instancePath = pathname.replace(/\/api\/v(?:1|2)$/i, '');
#     url.pathname  = `${instancePath}/api/v2`;
# A Vikunja instance whose routes are still /api/v1 (its "v2.x" is a PRODUCT version) answers
# /api/v1/info with 200 and /api/v2/info with 404. So every task call the agent makes returns 404
# and the agent reports it has no task list, while the python reminder_worker — which talks
# /api/v1 directly — keeps firing and everything looks fine. There is no env workaround:
# the rewrite ignores the URL we pass.
# 0.1.0 prints due dates as YYYY-MM-DD only — the agent cannot see a reminder's hour.
# patch_mcp_due_time.py makes it print local time + UTC. stdout here is the MCP pipe:
# the patcher is silenced and never blocks the launch.
python3 "$AGENT_DIR/skills/vikunja/patch_mcp_due_time.py" --install </dev/null >/dev/null 2>&1 || true
# 0.1.0 task_update shipped only title/description/done/due_date/priority/percent_done, and Vikunja's POST
# replaces the task: ANY edit zeroed repeat_after (daily tasks went one-off and the worker closed
# them). patch_mcp_keep_recurrence.py re-sends recurrence/reminders.
[ -f "$AGENT_DIR/skills/vikunja/patch_mcp_keep_recurrence.py" ] && \
    python3 "$AGENT_DIR/skills/vikunja/patch_mcp_keep_recurrence.py" --install </dev/null >/dev/null 2>&1 || true
exec npx -y @aimbitgmbh/vikunja-mcp@0.1.0 "$@"
