#!/usr/bin/env python3
"""webcam_cli.py — capture stills from the local webcam via ffmpeg.

Adapted from the OpenPaw bot's webcam handling (bot/scr/core/tools/
webcam_grab.py + webcam.py), re-shaped as a local CLI tool.

Dependency-free: only needs ffmpeg on PATH.

Actions:
    capture (default)  grab one frame and save it as JPEG/PNG
    list               show a device's supported formats and sizes
    devices            list /dev/video* nodes that report capture formats

Exit codes: 0 success, 1 capture error, 2 usage/environment error.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "captures"
DEFAULT_TIMEOUT = 15.0

# ffmpeg -list_formats lines look like:
# [video4linux2,v4l2 @ 0x...] Compressed:       mjpeg : Motion-JPEG : 1920x1080 640x480
# [video4linux2,v4l2 @ 0x...] Raw       :     yuyv422 :           YUYV 4:2:2 : 640x480
# Descriptions may contain colons ("YUYV 4:2:2"), so the sizes list is
# anchored at the end of the line rather than split naively.
FORMAT_LINE_RE = re.compile(
    r"^\[[^\]]+\]\s+(Compressed|Raw)\s*:\s+(\S+)\s*:\s+(.+?)\s*:\s*([0-9xX ]+)$"
)
SIZE_RE = re.compile(r"^(\d+)[xX](\d+)$")

JPEG_SUFFIXES = (".jpg", ".jpeg")
VALID_SUFFIXES = JPEG_SUFFIXES + (".png",)


class WebcamError(RuntimeError):
    """Environment or capture problem."""


# ---------------------------------------------------------------------------
# ffmpeg helpers (from webcam_grab.py)
# ---------------------------------------------------------------------------

def find_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise WebcamError("ffmpeg not found on PATH. Install it: sudo apt install ffmpeg")
    return ffmpeg


def probe_formats(ffmpeg: str, device: Path, timeout: float = 8.0) -> tuple[list[dict], str]:
    """Return the capture formats a device supports, plus raw probe stderr."""
    cmd = [ffmpeg, "-hide_banner", "-f", "v4l2", "-list_formats", "all", "-i", str(device)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], f"probe of {device} timed out after {timeout}s"
    formats: list[dict] = []
    for line in (proc.stderr or "").splitlines():
        match = FORMAT_LINE_RE.match(line.strip())
        if not match:
            continue
        kind, codec, desc, sizes = match.groups()
        formats.append({
            "kind": kind,
            "codec": codec,
            "description": desc.strip(),
            "sizes": sizes.split(),
        })
    return formats, proc.stderr or ""


def find_default_device(ffmpeg: str, timeout: float = 8.0) -> Path:
    """Return the first /dev/video* node that reports capture formats.

    UVC webcams often expose extra metadata-only nodes (e.g. /dev/video1)
    which cannot produce frames; those are skipped.
    """
    devices = sorted(Path("/dev").glob("video[0-9]*"))
    if not devices:
        raise WebcamError("no /dev/video* devices found. Is the webcam connected?")

    access_denied = False
    for device in devices:
        formats, stderr = probe_formats(ffmpeg, device, timeout=timeout)
        if formats:
            return device
        if "permission denied" in stderr.lower():
            access_denied = True

    if access_denied:
        raise WebcamError(
            "permission denied on the video device.\n"
            "The 'video' group membership only applies to NEW login sessions:\n"
            "  sudo usermod -aG video $USER   (then log out and back in)"
        )
    raise WebcamError(
        f"none of {', '.join(str(d) for d in devices)} reported capture "
        "formats (metadata-only nodes?)."
    )


def supported_sizes(formats: list[dict]) -> set[str]:
    return {s for fmt in formats for s in fmt["sizes"]}


def choose_input_format(formats: list[dict], requested: str = "auto") -> str | None:
    """Pick the pixel format ffmpeg should request from the device."""
    if requested != "auto":
        return requested
    for codec in ("mjpeg", "yuyv422"):
        if any(fmt["codec"] == codec for fmt in formats):
            return codec
    return None  # let the driver pick its default


def explain_failure(stderr: str) -> list[str]:
    """Turn common ffmpeg failures into actionable hints."""
    low = stderr.lower()
    hints: list[str] = []
    if "permission denied" in low:
        hints.append("no permission on the device: run 'sudo usermod -aG video $USER' and log in again")
    if "busy" in low:
        hints.append("device is in use by another process")
    if "no such file or directory" in low:
        hints.append("device path does not exist")
    if "not contain video" in low or "ioctl" in low:
        hints.append("device does not support video capture (metadata-only node?)")
    return hints


def grab_frame(
    ffmpeg: str,
    device: Path,
    output: Path,
    size: str | None = None,
    input_format: str | None = None,
    warmup: int = 10,
    quality: int = 2,
    timeout: float | None = DEFAULT_TIMEOUT,
) -> subprocess.CompletedProcess:
    """Run ffmpeg to capture one frame, discarding `warmup` frames first.

    The warm-up lets auto-exposure settle, so pictures are not dark. A
    timeout aborts a hung capture and is reported as a synthetic
    CompletedProcess with returncode 124.
    """
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "v4l2"]
    if input_format:
        cmd += ["-input_format", input_format]
    if size:
        cmd += ["-video_size", size]
    cmd += ["-i", str(device)]
    if warmup > 0:
        # Keep only frame number >= warmup, so auto-exposure has time to settle.
        cmd += ["-vf", f"select=gte(n\\,{warmup})"]
    if output.suffix.lower() in JPEG_SUFFIXES:
        cmd += ["-q:v", str(quality)]
    cmd += ["-frames:v", "1", "-update", "1", str(output)]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return subprocess.CompletedProcess(
            cmd, returncode=124, stdout="",
            stderr=f"capture timed out after {timeout}s\n{stderr}",
        )


# ---------------------------------------------------------------------------
# Output naming
# ---------------------------------------------------------------------------

def resolve_output(raw_output: str | None) -> Path:
    """Default to a timestamped JPEG in ./captures; -o picks file or dir."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if raw_output is None:
        return DEFAULT_OUTPUT_DIR / f"webcam_{stamp}.jpg"
    out = Path(raw_output).expanduser()
    if str(out).endswith(("/", "/.")) or out.is_dir():
        return out / f"webcam_{stamp}.jpg"
    return out


def validate_output(output: Path) -> None:
    if output.suffix.lower() not in VALID_SUFFIXES:
        raise WebcamError(
            f"unsupported output extension '{output.suffix}'. Use .jpg or .png."
        )


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def action_devices(ffmpeg: str, timeout: float = 8.0) -> dict:
    usable: list[str] = []
    for dev in sorted(Path("/dev").glob("video[0-9]*")):
        formats, _stderr = probe_formats(ffmpeg, dev, timeout=timeout)
        if formats:
            usable.append(str(dev))
    return {"devices": usable, "note": "empty list = no usable capture devices found"}


def action_list(ffmpeg: str, device: str, timeout: float = 8.0) -> dict:
    dev_path = Path(device) if device else find_default_device(ffmpeg, timeout=timeout)
    formats, _stderr = probe_formats(ffmpeg, dev_path, timeout=timeout)
    return {"device": str(dev_path), "formats": formats}


def action_capture(
    ffmpeg: str, device: str, output: Path, size: str, input_fmt: str,
    warmup: int, quality: int, timeout: float,
    probe_timeout: float = 8.0,
) -> dict:
    dev_path = Path(device) if device else find_default_device(ffmpeg, timeout=probe_timeout)
    formats, _stderr = probe_formats(ffmpeg, dev_path, timeout=probe_timeout)
    if not formats:
        raise WebcamError(
            f"{dev_path} reports no capture formats (metadata-only node?). Try another device."
        )

    if size:
        if not SIZE_RE.match(size):
            raise WebcamError(f"invalid size '{size}'. Use WIDTHxHEIGHT, e.g. '1280x720'.")
        supported = supported_sizes(formats)
        if size not in supported:
            raise WebcamError(
                f"size {size} not supported by {dev_path}. Supported: {', '.join(sorted(supported))}"
            )

    input_format = choose_input_format(formats, input_fmt)
    output.parent.mkdir(parents=True, exist_ok=True)

    proc = grab_frame(
        ffmpeg, dev_path, output,
        size=size or None, input_format=input_format,
        warmup=warmup, quality=quality, timeout=timeout,
    )
    # A requested size may not be supported by the device (probed formats can
    # lie at the driver level); retry once with the device's default size.
    if proc.returncode != 0 and size:
        proc = grab_frame(
            ffmpeg, dev_path, output,
            size=None, input_format=input_format,
            warmup=warmup, quality=quality, timeout=timeout,
        )

    if proc.returncode != 0 or not output.exists():
        msg = f"capture failed on {dev_path} (exit {proc.returncode})."
        if proc.stderr:
            msg += f"\n{proc.stderr.strip()}"
        hints = explain_failure(proc.stderr or "")
        if hints:
            msg += "\npossible causes:\n" + "\n".join(f"  - {h}" for h in hints)
        raise WebcamError(msg)

    return {
        "ok": True,
        "device": str(dev_path),
        "path": str(output.resolve()),
        "bytes": output.stat().st_size,
        "format": input_format or "default",
        "size": size or "device default",
        "warmup": warmup,
        "quality": quality,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="webcam_cli",
        description=(
            "Webcam CLI: capture still pictures from the local webcam via "
            "ffmpeg, or inspect device capabilities."
        ),
        epilog="examples:\n"
               "  %(prog)s                                # captures/webcam_<timestamp>.jpg\n"
               "  %(prog)s -o shot.png                    # explicit path/format\n"
               "  %(prog)s -o ./snapshots                 # directory -> timestamped JPEG\n"
               "  %(prog)s -s 1280x720 -w 15 -q 3        # size + warmup + quality\n"
               "  %(prog)s -l                             # list device capabilities\n"
               "  %(prog)s -d /dev/video1 -o s.jpg        # explicit device\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("action", nargs="?", default="capture",
                        choices=["capture", "list", "devices"],
                        help="what to do (default: capture)")
    parser.add_argument("-o", "--output",
                        help="output file (JPEG/PNG by extension) or directory "
                             "for a timestamped JPEG (default: ./captures/)")
    parser.add_argument("-d", "--device",
                        help="video device to use (default: first usable /dev/video*)")
    parser.add_argument("-s", "--size",
                        help="frame size as WIDTHxHEIGHT, e.g. 1280x720 (default: device default)")
    parser.add_argument("-f", "--input-format", choices=["auto", "mjpeg", "yuyv422"],
                        default="auto",
                        help="pixel format requested from the device (default: auto)")
    parser.add_argument("-w", "--warmup", type=int, default=10,
                        help="frames to discard first so auto-exposure settles (default: 10)")
    parser.add_argument("-q", "--quality", type=int, choices=range(1, 11), metavar="{1..10}",
                        default=2, help="JPEG quality, 1=best..10=worst (default: 2)")
    parser.add_argument("-t", "--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"seconds to wait for ffmpeg before aborting (default: {DEFAULT_TIMEOUT})")
    parser.add_argument("--probe-timeout", type=float, default=None,
                        help="seconds to wait for each device format probe (default: 8)")
    parser.add_argument("--json", action="store_true",
                        help="print the result as JSON (machine-readable)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if int(args.warmup) < 0:
        parser.error("--warmup must be >= 0.")
    if args.size and not SIZE_RE.match(args.size):
        parser.error("--size must look like WIDTHxHEIGHT, e.g. 1280x720.")

    probe_timeout = float(args.probe_timeout or 8.0)

    print_json = args.json
    try:
        ffmpeg = find_ffmpeg()

        if args.action == "devices":
            result = action_devices(ffmpeg, timeout=probe_timeout)
        elif args.action == "list":
            result = action_list(ffmpeg, args.device or "", timeout=probe_timeout)
        else:
            output = resolve_output(args.output)
            validate_output(output)
            result = action_capture(
                ffmpeg, args.device or "", output, args.size or "",
                args.input_format, int(args.warmup), int(args.quality),
                float(args.timeout), probe_timeout=probe_timeout,
            )
    except WebcamError as exc:
        if print_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    if print_json:
        print(json.dumps(result, indent=2))
        return 0

    if args.action == "devices":
        print("usable devices:")
        for dev in result["devices"]:
            print(f"  {dev}")
        if not result["devices"]:
            print("  (none found)")
    elif args.action == "list":
        print(f"{result['device']}:")
        if not result["formats"]:
            print("  no capture formats reported")
        for fmt in result["formats"]:
            sizes = " ".join(fmt["sizes"]) or "(device default)"
            print(f"  {fmt['kind']:<10} {fmt['codec']:<10} {sizes}")
    else:
        r = result
        print(
            f"Captured {r['path']} from {r['device']} "
            f"(format={r['format']}, size={r['size']}, warmup={r['warmup']}, "
            f"quality={r['quality']}, {r['bytes']} bytes)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
