#!/usr/bin/env bash
# stick_scene: installs the renderer once: playwright + its headless Chromium into STICK_RENDER_HOME
# (default: <agent dir>/.stick-render). node (>= 18), npm and ffmpeg come from the OS.
#   bash skills/stick_scene/install_runtime.sh            # idempotent; no root needed except for system libraries
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RT="${STICK_RENDER_HOME:-$(cd "$HERE/../.." && pwd)/.stick-render}"
PW_VERSION="1.56.1"
command -v node >/dev/null || { echo "node is missing"; exit 1; }
command -v npm >/dev/null || { echo "npm is missing"; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg is missing"; exit 1; }
mkdir -p "$RT"
cd "$RT"
[ -f package.json ] || printf '{"name":"stick-render","private":true}\n' > package.json
if [ "$(node -p "require('./node_modules/playwright/package.json').version" 2>/dev/null)" != "$PW_VERSION" ]; then
  npm install --no-audit --no-fund --loglevel=error "playwright@$PW_VERSION"
fi
export PLAYWRIGHT_BROWSERS_PATH="$RT/browsers"
npx --no-install playwright install --only-shell chromium
# System libraries for the headless shell (needs root or sudo; a no-op when they are already there).
if [ "$(id -u)" = "0" ]; then
  npx --no-install playwright install-deps chromium-headless-shell >/dev/null 2>&1 || npx --no-install playwright install-deps chromium || true
else
  sudo -n npx --no-install playwright install-deps chromium-headless-shell >/dev/null 2>&1 || \
    echo "note: if Chromium fails to start, run once as root: npx playwright install-deps chromium"
fi
du -sh "$RT"
echo "stick-render ready in $RT"
