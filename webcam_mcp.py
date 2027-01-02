#!/usr/bin/env python3
"""webcam_mcp.py — MCP server exposing the webcam via v4l2-ctl/ffmpeg.

Wraps the capture helpers from webcam_cli.py as MCP tools and serves them
over streamable HTTP from raspi0-opeter so Copilot clients on elvwatt (and
anything else on the LAN) can take snapshots. Snapshots are stored on the
server only; tools return metadata with the file path (e.g. for scp).

Run on the raspi:
    .venv/bin/python webcam_mcp.py --host 0.0.0.0 --port 8844

Optional bearer-token guard:
    WEBCAM_MCP_TOKEN=<secret> .venv/bin/python webcam_mcp.py ...
Clients then send "Authorization: Bearer <secret>".
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import threading
from datetime import datetime
from pathlib import Path

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "The 'mcp' package is required. Run: .venv/bin/pip install -r requirements.txt"
    ) from exc

import webcam_cli

DEFAULT_PORT = 8844
REPO_DIR = Path(__file__).resolve().parent

# Server identity for Copilot's tool prefixes (mcp__<name>__snapshot ...).
# The hostname disambiguates several camera hosts, each serving one camera.
MCP_SERVER_NAME = "webcam-" + (socket.gethostname().split(".")[0] or "host")

mcp = FastMCP(MCP_SERVER_NAME, host="0.0.0.0", port=DEFAULT_PORT)

# The camera is an exclusive resource; serialize captures.
_capture_lock = threading.Lock()


@mcp.custom_route("/ping", methods=["GET"])
async def _ping(request) -> "Response":
    """Plain liveness probe (auth-exempt, see _auth_wrapper)."""
    from starlette.responses import PlainTextResponse

    return PlainTextResponse("pong")


@mcp.custom_route("/healthz", methods=["GET"])
async def _healthz(request) -> "Response":
    """Health probe with server + camera device summary (auth-exempt)."""
    from starlette.responses import JSONResponse

    try:
        engine = webcam_cli.pick_engine("auto")
        devices = webcam_cli.action_devices(
            engine, webcam_cli.DEFAULT_PROBE_TIMEOUT
        )["devices"]
        payload = {"ok": True, "engine": engine, "devices": devices,
                   "path": "/healthz"}
    except Exception as exc:  # camera trouble must not fail the health probe
        payload = {"ok": False, "error": str(exc)}
    return JSONResponse(payload)


def _auth_wrapper(app):
    """Wrap the ASGI app with an optional bearer-token check.

    Enabled when WEBCAM_MCP_TOKEN is set; health endpoint stays open so
    callers can probe the service without credentials.
    """
    token = os.environ.get("WEBCAM_MCP_TOKEN", "")
    if not token:
        return app

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and scope.get("path") not in ("/ping", "/healthz"):
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers", [])
            }
            supplied = headers.get("authorization", "")
            expected = f"Bearer {token}"
            if not secrets.compare_digest(supplied, expected):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await app(scope, receive, send)

    return guarded


def _capture(output: Path, device: str | None, size: str | None, warmup: int) -> dict:
    """Run one capture through webcam_cli with default (fast) engine."""
    engine = webcam_cli.pick_engine("auto")
    return webcam_cli.action_capture(
        engine, device or "", output, size or "",
        "auto", warmup, 2, webcam_cli.DEFAULT_TIMEOUT,
        webcam_cli.DEFAULT_PROBE_TIMEOUT,
    )


@mcp.tool()
def snapshot(
    device: str = "",
    size: str = "",
    warmup: int = 10,
) -> dict:
    """Capture one still frame from the raspi webcam.

    Args:
        device: V4L2 device path (default: first usable /dev/video*).
        size: Frame size as WIDTHxHEIGHT, e.g. 1280x720 (device default if empty).
        warmup: Frames to discard so auto-exposure settles (default 10).

    Returns:
        JSON with engine, device, path, bytes, format, size and warmup info.
        The JPEG is saved on the server only; fetch it with e.g.
        "scp opeter@raspi0-opeter:<path> ."
    """
    if warmup < 0:
        raise ValueError("warmup must be >= 0")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output = webcam_cli.DEFAULT_OUTPUT_DIR / f"webcam_{stamp}.jpg"
    if size and not webcam_cli.SIZE_RE.match(size):
        raise ValueError("size must look like WIDTHxHEIGHT, e.g. 1280x720")
    webcam_cli.validate_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with _capture_lock:
        result = _capture(output, device or None, size or None, int(warmup))
    return result


@mcp.tool()
def devices() -> list[str]:
    """List capture-capable /dev/video* nodes on the raspi."""
    engine = webcam_cli.pick_engine("auto")
    return webcam_cli.action_devices(engine, webcam_cli.DEFAULT_PROBE_TIMEOUT)["devices"]


@mcp.tool()
def formats(device: str = "") -> dict:
    """List a device's supported capture formats and sizes.

    Args:
        device: V4L2 device path (default: first usable /dev/video*).
    """
    engine = webcam_cli.pick_engine("auto")
    return webcam_cli.action_list(engine, device or "", webcam_cli.DEFAULT_PROBE_TIMEOUT)


def main() -> None:
    parser = argparse.ArgumentParser(description="Webcam MCP server (streamable HTTP)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--token",
        default="",
        help="Bearer token override (else WEBCAM_MCP_TOKEN env)",
    )
    args = parser.parse_args()
    if args.token:
        os.environ["WEBCAM_MCP_TOKEN"] = args.token
    # FastMCP reads host/port set on the instance; keep them in sync with CLI args.
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    if os.environ.get("WEBCAM_MCP_TOKEN"):
        app = _auth_wrapper(mcp.streamable_http_app())
        import uvicorn

        uvicorn.run(app, host=args.host, port=args.port)
        return
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
