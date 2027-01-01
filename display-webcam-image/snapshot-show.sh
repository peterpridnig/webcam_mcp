#!/usr/bin/env bash
# snapshot-show.sh - decode a mobile-webcam-snapshot MCP tool output file and
# display the image on the local desktop (elvwatt).
#
# Usage:
#   snapshot-show.sh <mcp-output-file.txt>   # output of mobile-webcam-snapshot
#   snapshot-show.sh <image.jpg>             # plain image file, skips decoding
#
# The mobile-webcam-snapshot MCP tool returns JSON like
#   {"ok":true,"path":"/home/opeter/webcam_mcp/captures/x.jpg","image":{"data":"<base64>"}}
# The base64 must be decoded before the image can be shown; this script wraps
# that plus the desktop display in one command.
set -euo pipefail

usage() { echo "usage: snapshot-show.sh <mcp-output.txt | image.jpg>" >&2; exit 2; }
[ $# -eq 1 ] || usage
in=$1

# Output dir for decoded snapshots: keep them out of the repo working tree.
files_dir="${COPILOT_SESSION_FILES:-$HOME/.copilot/session-state/current/files}"
mkdir -p "$files_dir"

case "$in" in
  *.jpg|*.jpeg|*.png|*.bmp|*.gif)
    img=$in ;;
  *)
    # MCP output file: extract base64 via python (jq may not be installed).
    img=$(python3 - "$in" "$files_dir" <<'PY'
import json, sys, os
with open(sys.argv[1]) as f:
    d = json.load(f)
if d.get("ok") is not True:
    sys.exit("snapshot failed: ok=%r" % d.get("ok"))
base = os.path.basename(d.get("path", "webcam_snap.jpg"))
img = os.path.join(sys.argv[2], base)
with open(img, "wb") as out:
    out.write(__import__("base64").b64decode(d["image"]["data"]))
print(img)
PY
) ;;
esac

file "$img" | grep -qiE 'image|bitmap' || { echo "ERROR: not an image: $img" >&2; exit 1; }

DISPLAY=${DISPLAY:-:0}
xdg-open "$img" >/dev/null 2>&1 &
sleep 2

# Verify: xviewer is the MATE image viewer on elvwatt; eog on others.
viewer=$(basename "$(xdg-mime query default image/jpeg 2>/dev/null || echo xviewer)" .desktop 2>/dev/null || echo xviewer)
if ! wmctrl -l 2>/dev/null | grep -Fq "$(basename "$img")"; then
  # xdg-open dispatch may have failed - try viewers directly.
  for v in "$viewer" xviewer eog display feh; do
    command -v "$v" >/dev/null 2>&1 || continue
    "$v" "$img" >/dev/null 2>&1 &
    sleep 1
    wmctrl -l 2>/dev/null | grep -Fq "$(basename "$img")" && viewer=$v && break
  done
fi

wmctrl -l 2>/dev/null | grep -Fq "$(basename "$img")" \
  || { echo "ERROR: no window for $(basename "$img") appeared; image is at $img" >&2; exit 1; }
echo "displayed: $img"
