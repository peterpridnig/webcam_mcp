#!/usr/bin/env python3
"""webcam_mcp.py — MCP server exposing the webcam via v4l2-ctl/ffmpeg.

Wraps the capture helpers from webcam_cli.py as MCP tools and serves them
over streamable HTTP from raspi0-opeter so Copilot clients on elvwatt (and
anything else on the LAN) can take snapshots.

Run on the raspi:
    .venv/bin/python webcam_mcp.py --host 0.0.0.0 --port 8844

Optional bearer-token guard:
    WEBCAM_MCP_TOKEN=<secret> .venv/bin/python webcam_mcp.py ...
Clients then send "Authorization: Bearer <secret>".
"""

from __future__ import annotations

import argparse
import os
import threading
from datetime import datetime
from pathlib import Path

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.utilities.types import Image
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "The 'mcp' package is required. Run: .venv/bin/pip install -r requirements.txt"
    ) from exc

import webcam_cli

DEFAULT_PORT = 8844
REPO_DIR = Path(__file__).resolve().parent

mcp = FastMCP("webcam", host="0.0.0.0", port=DEFAULT_PORT)

# The camera is an exclusive resource; serialize captures.
_capture_lock = threading.Lock()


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
    return_image: bool = True,
) -> dict:
    """Capture one still frame from the raspi webcam.

    Args:
        device: V4L2 device path (default: first usable /dev/video*).
        size: Frame size as WIDTHxHEIGHT, e.g. 1280x720 (device default if empty).
        warmup: Frames to discard so auto-exposure settles (default 10).
        return_image: Also return the JPEG as image content in the response.

    Returns:
        JSON with engine, path, bytes, format, size and warmup info.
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
    if return_image:
        result["image"] = Image(path=str(output)).to_image_content()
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
    args = parser.parse_args()
    # FastMCP reads host/port set on the instance; keep them in sync with CLI args.
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
