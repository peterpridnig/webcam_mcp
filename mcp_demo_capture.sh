#!/usr/bin/env bash
# mcp_demo_capture.sh — raw-HTTP MCP demo: take a webcam snapshot on raspi0.
#
# Talks JSON-RPC directly to the webcam MCP server (no Copilot involved):
#   1. initialize           -> session id (mcp-session-id header)
#   2. initialized          -> notification
#   3. tools/call snapshot  -> SSE response with the capture result
#
# The response carries only metadata; the JPEG stays on the raspi and must
# be fetched with scp.
#
# Usage:
#   mcp_demo_capture.sh [--host 10.0.0.150] [--port 8844] [--size 640x480]
#                       [--warmup N] [--device /dev/videoN] [--token SECRET]
set -euo pipefail

HOST="10.0.0.150"
PORT="8844"
SIZE=""
WARMUP=""
DEVICE=""
TOKEN=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)     HOST="$2"; shift 2 ;;
    --port)     PORT="$2"; shift 2 ;;
    --size)     SIZE="$2"; shift 2 ;;
    --warmup)   WARMUP="$2"; shift 2 ;;
    --device)   DEVICE="$2"; shift 2 ;;
    --token)    TOKEN="$2"; shift 2 ;;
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
ARGS=$(python3 - "$SIZE" "$WARMUP" "$DEVICE" <<'PY'
import json, sys
size, warmup, device = sys.argv[1:4]
args = {}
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

# --- 5. parse the SSE response ----------------------------------------------
python3 - "$TMP" <<'PY'
import json, sys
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
PY
rm -f "$TMP"
