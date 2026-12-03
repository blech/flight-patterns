#!/bin/bash
# Build the browser player into build/web and deploy it to Netlify.
#
#   scripts/deploy_web.sh            # build, then a draft deploy (preview URL)
#   scripts/deploy_web.sh --prod     # build, then deploy to the live site
#   scripts/deploy_web.sh --build    # build only
#
# build/web is web/ with symlinks (fonts) resolved and dev-only files left out,
# plus every export listed in web/data/index.json. The Netlify CLI uploads only
# files whose hash changed, so adding a day sends just that day's chunks.
# Link the folder to a site once with `netlify link` (or `netlify sites:create`),
# or set NETLIFY_SITE_ID.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/build/web"
mode="${1:-draft}"

# Every export the index names must exist, or the menus offer a day that 404s.
python3 - "$root/web/data" <<'EOF'
import json, sys
from pathlib import Path
data = Path(sys.argv[1])
names = json.loads((data / "index.json").read_text())
names = names["datasets"] if isinstance(names, dict) else names
names = [n if isinstance(n, str) else n["name"] for n in names]
missing = [n for n in names if not (data / n / "meta.json").exists()]
if missing:
    sys.exit(f"index.json lists exports that are missing: {', '.join(missing)}")
print(f"{len(names)} exports")
EOF

mkdir -p "$out"
rsync -aL --delete --delete-excluded \
    --exclude '.DS_Store' --exclude 'serve.py' --exclude '__pycache__' \
    "$root/web/" "$out/"
du -sh "$out"

case "$mode" in
    --build) ;;
    --prod) netlify deploy --dir "$out" --prod ;;
    draft) netlify deploy --dir "$out" ;;
    *) echo "unknown option: $mode" >&2; exit 2 ;;
esac
