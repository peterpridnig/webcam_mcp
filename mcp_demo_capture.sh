#!/usr/bin/env bash
# mcp_demo_capture.sh — raw-HTTP MCP demo: take a webcam snapshot on raspi0.
#
# Talks JSON-RPC directly to the webcam MCP server (no Copilot involved):
#   1. initialize           -> session id (mcp-session-id header)
#   2. initialized          -> notification
#   3. tools/call snapshot  -> SSE response with the capture result
#
# The base64 JPEG embedded in the response is decoded to a local file.
#
# Usage:
#   mcp_demo_capture.sh [--host 10.0.0.150] [--port 8844] [--size 640x480]
#                       [--warmup N] [--device /dev/videoN]
#                       [--out OUT.jpg] [--token SECRET] [--no-image]
#
# Examples:
#   mcp_demo_capture.sh                          # default size, image to /tmp
#   mcp_demo_capture.sh --size 640x480 --warmup 3
#   mcp_demo_capture.sh --no-image               # metadata only, fast
set -euo pipefail

HOST="10.0.0.150"
PORT="8844"
SIZE=""
WARMUP=""
DEVICE=""
TOKEN=""
OUT=""
NO_IMAGE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)     HOST="$2"; shift 2 ;;
    --port)     PORT="$2"; shift 2 ;;
    --size)     SIZE="$2"; shift 2 ;;
    --warmup)   WARMUP="$2"; shift 2 ;;
    --device)   DEVICE="$2"; shift 2 ;;
    --token)    TOKEN="$2"; shift 2 ;;
    --out)      OUT="$2"; shift 2 ;;
    --no-image) NO_IMAGE=1; shift ;;
    -h|--help)  grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

URL="http://${HOST}:${PORT}/mcp"
AUTH=()
[[ -n "$TOKEN" ]] && AUTH=(-H "Authorization: Bearer ${TOKEN}")

# FastMCP requires both Accept types and matches on the Host header.
post() {
  curl -s -X POST "$URL" \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -H "Host: ${HOST}:${PORT}" \
    "${AUTH[@]}" \
    "$@"
}

# --- 1. initialize -> session id from the mcp-session-id response header ----
SID=$(post -D /dev/stdout -o /dev/null -d '{
  "jsonrpc":"2.0","id":1,"method":"initialize",
  "params":{"protocolVersion":"2025-03-26","capabilities":{},
            "clientInfo":{"name":"mcp-demo","version":"1"}}}' \
  | tr -d '\r' | awk 'BEGIN{IGNORECASE=1}/^mcp-session-id:/{print $2}')
[[ -n "$SID" ]] || { echo "ERROR: no session id — server unreachable?" >&2; exit 1; }
echo "session: $SID"

# --- 2. initialized notification --------------------------------------------
post -H "mcp-session-id: $SID" -o /dev/null \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'

# --- 3. tool arguments (built by python for correct JSON) -------------------
ARGS=$(python3 - "$SIZE" "$WARMUP" "$DEVICE" "$NO_IMAGE" "$OUT" <<'PY'
import json, sys
size, warmup, device, no_image, out = sys.argv[1:6]
args = {"return_image": int(no_image) == 0}
if size:   args["size"] = size
if warmup: args["warmup"] = int(warmup)
if device: args["device"] = device
json.dump(args, sys.stdout)
PY
)
echo "args: $ARGS"

# --- 4. tools/call snapshot --------------------------------------------------
TMP=$(mktemp)
post -H "mcp-session-id: $SID" -d '{
  "jsonrpc":"2.0","id":2,"method":"tools/call",
  "params":{"name":"snapshot","arguments":'"${ARGS}"'}}' > "$TMP"

# --- 5. parse the SSE response, decode the image ----------------------------
OUT="$OUT" NO_IMAGE="$NO_IMAGE" python3 - "$TMP" <<'PY'
import base64, json, os, sys
s = open(sys.argv[1]).read()
i = s.find("data: ")
if i < 0:
    sys.exit("no data: line in response")
j = s.find("\n", i)
r = json.loads(s[i + 6:j if j > -1 else len(s)])
if r.get("error"):
    sys.exit(f"MCP error: {r['error']}")
content = r["result"]["content"]
meta = json.loads(content[0]["text"]) if content[0]["type"] == "text" else content[0]
if not isinstance(meta, dict) or not meta.get("ok"):
    sys.exit(f"capture failed: {meta}")
print(f"captured: {meta['path']} ({meta['bytes']} bytes, "
      f"engine={meta['engine']}, size={meta.get('size')})")
img = meta.get("image")
if img:
    out = os.environ.get("OUT") or "/tmp/raspi_snap.jpg"
    with open(out, "wb") as f:
        f.write(base64.b64decode(img["data"]))
    print(f"image saved: {out}")
elif int(os.environ["NO_IMAGE"]) == 0:
    print("(no image content in response)")
PY
rm -f "$TMP"
