#!/usr/bin/env bash
# Render docs/img/dashboard.html to docs/img/dashboard.png with headless Chrome/Chromium.
set -euo pipefail
cd "$(dirname "$0")/.."
CHROME=${CHROME:-$(command -v google-chrome || command -v chromium || command -v chromium-browser)}
"$CHROME" --headless=new --no-sandbox --disable-gpu --hide-scrollbars --window-size=1440,1250 \
  --screenshot=docs/img/dashboard.png "file://$PWD/docs/img/dashboard.html"
