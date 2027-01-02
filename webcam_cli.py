#!/usr/bin/env python3
"""webcam_cli.py — capture stills from the local webcam via v4l2-ctl/ffmpeg.

Adapted from the OpenPaw bot's webcam handling (bot/scr/core/tools/
webcam_grab.py + webcam.py), re-shaped as a local CLI tool.

By default the fast v4l2-ctl engine does the probe, streaming and JPEG
storage (~0.5 s per shot on a Pi Zero W vs ~14 s for ffmpeg); ffmpeg is
kept as fallback for PNG output, exotic codecs and missing v4l-utils.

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
import struct
import subprocess
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "captures"
DEFAULT_TIMEOUT = 15.0
DEFAULT_WARMUP = 10
DEFAULT_PROBE_TIMEOUT = 8.0

# ffmpeg -list_formats lines look like:
# [video4linux2,v4l2 @ 0x...] Compressed:       mjpeg : Motion-JPEG : 1920x1080 640x480
# [video4linux2,v4l2 @ 0x...] Raw       :     yuyv422 :           YUYV 4:2:2 : 640x480
# Descriptions may contain colons ("YUYV 4:2:2"), so the sizes list is
# anchored at the end of the line rather than split naively.
FORMAT_LINE_RE = re.compile(
    r"^\[[^\]]+\]\s+(Compressed|Raw)\s*:\s+(\S+)\s*:\s+(.+?)\s*:\s*([0-9xX ]+)$"
)
SIZE_RE = re.compile(r"^(\d+)[xX](\d+)$")


def jpeg_dimensions(path: Path) -> tuple[int, int] | None:
    """Return (width, height) from a JPEG's SOF marker, or None."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    i = 0
    while i + 4 < len(data):
        if data[i] != 0xFF:  # scan forward to the next marker
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
        else:
            if i + 4 > len(data):
                return None
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None

# v4l2-ctl --list-formats-ext lines:
#   [0]: 'MJPG' (Motion-JPEG, compressed)
#   [1]: 'YUYV' (YUYV 4:2:2)
#   Size: Discrete 1920x1080
V4L2_FMT_LINE_RE = re.compile(
    r"^\s*\[\d+\]:\s+'(?P<codec>[^']+)'\s*\(\s*(?P<desc>[^,()]*)(?:,\s*(?P<tag>\w+))?\s*\)"
)
V4L2_SIZE_LINE_RE = re.compile(r"^\s*Size:\s*Discrete\s+(\d+x\d+)")

JPEG_SUFFIXES = (".jpg", ".jpeg")
VALID_SUFFIXES = JPEG_SUFFIXES + (".png",)

# Codec preference for auto pixel-format selection (first match wins).
CODEC_PREFERENCE = ("mjpeg", "yuyv422")

# v4l2-ctl pixelformat names for the codecs we can request.
V4L2_PIXEL_FORMAT = {"mjpeg": "MJPG", "yuyv422": "YUYV"}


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


def find_v4l2_ctl() -> str | None:
    return shutil.which("v4l2-ctl")


# ---------------------------------------------------------------------------
# v4l2-ctl fast path (probe ~50-220 ms/video node vs ~6 s for ffmpeg)
# ---------------------------------------------------------------------------

def v4l2_probe_formats(v4l2_ctl: str, device: Path, timeout: float = DEFAULT_PROBE_TIMEOUT) -> tuple[list[dict], str]:
    """Return the capture formats a device supports, plus raw probe stderr."""
    cmd = [v4l2_ctl, "-d", str(device), "--list-formats-ext"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], f"probe of {device} timed out after {timeout}s"
    formats: list[dict] = []
    current: dict | None = None
    for line in (proc.stdout or "").splitlines():
        fmt_match = V4L2_FMT_LINE_RE.match(line)
        if fmt_match:
            v4l2_code, desc, tag = fmt_match.group("codec"), fmt_match.group("desc"), fmt_match.group("tag")
            # MJPG/Motion-JPEG => mjpeg; YUYV/YUYV 4:2:2 => yuyv422; H264 => h264
            codec_map = {
                "MJPG": "mjpeg", "Motion-JPEG": "mjpeg",
                "YUYV": "yuyv422", "YUV422": "yuyv422",
                "H264": "h264", "H.264": "h264",
            }
            codec = codec_map.get(v4l2_code.strip(), codec_map.get(desc.strip(), v4l2_code.strip().lower()))
            compressed = tag is not None and tag == "compressed"
            if tag is None and v4l2_code.strip() in ("MJPG", "H264"):
                compressed = True
            current = {
                "kind": "Compressed" if compressed else "Raw",
                "codec": codec,
                "description": desc.strip() or v4l2_code.strip(),
                "sizes": [],
            }
            formats.append(current)
            continue
        size_match = V4L2_SIZE_LINE_RE.match(line)
        if size_match and current is not None:
            current["sizes"].append(size_match.group(1))
    # Drop formats with no discrete sizes (e.g. stepwise-only entries).
    return [fmt for fmt in formats if fmt["sizes"] or fmt["codec"] == "mjpeg"], proc.stderr or ""


def find_default_device_v4l2(v4l2_ctl: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> Path:
    """Return the first /dev/video* node that reports capture formats.

    UVC webcams often expose extra metadata-only nodes (e.g. /dev/video1)
    which cannot produce frames; with v4l2-ctl's fast probing we can just
    check every node in milliseconds.
    """
    devices = sorted(Path("/dev").glob("video[0-9]*"))
    if not devices:
        raise WebcamError("no /dev/video* devices found. Is the webcam connected?")

    access_denied = False
    for device in devices:
        formats, stderr = v4l2_probe_formats(v4l2_ctl, device, timeout=timeout)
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


def v4l2_grab_frame(
    v4l2_ctl: str,
    device: Path,
    output: Path,
    size: str | None = None,
    input_format: str | None = None,
    warmup: int = DEFAULT_WARMUP,
    timeout: float | None = DEFAULT_TIMEOUT,
) -> subprocess.CompletedProcess:
    """Capture one frame via v4l2-ctl streaming mmap.

    Streams into a temp file, keeps the first frame after `warmup - 1`
    skipped buffers (giving auto-exposure the same settle time as the
    ffmpeg path), then stores it directly — MJPEG frames are already JPEG.
    Raw (yuyv) output and non-JPEG targets are converted via ffmpeg.
    """
    pix = V4L2_PIXEL_FORMAT.get((input_format or "").lower())
    if pix is None:
        raise WebcamError(f"v4l2-ctl engine needs mjpeg or yuyv422, got '{input_format}'")

    tmp = output.with_suffix(output.suffix + ".v4l2tmp")
    cmd = [v4l2_ctl, "-d", str(device), "--set-fmt-video"]
    if size:
        width, height = size.split("x", 1)
        cmd.append(f"width={width},height={height}")
    cmd.append(f"pixelformat={pix}")
    # --stream-skip=N keeps frame N+1; -w 10 means "discard 10 frames" in the
    # ffmpeg path, so the equivalent here is skip=9, count=1.
    cmd += ["--stream-mmap", f"--stream-skip={max(0, warmup - 1)}", "--stream-count=1"]
    cmd.append(f"--stream-to={tmp}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return subprocess.CompletedProcess(
            cmd, returncode=124, stdout="",
            stderr=f"capture timed out after {timeout}s\n{stderr}",
        )
    if proc.returncode != 0:
        return subprocess.CompletedProcess(cmd, proc.returncode, proc.stdout, proc.stderr)
    if not tmp.exists() or tmp.stat().st_size == 0:
        return subprocess.CompletedProcess(
            cmd, 1, proc.stdout, proc.stderr or "v4l2-ctl produced no data"
        )
    try:
        if output.suffix.lower() in JPEG_SUFFIXES:
            tmp.replace(output)  # MJPEG payload is a valid JPEG file
            return proc
        # Raw capture or PNG target: resize/convert via ffmpeg (slow path).
        ffmpeg = find_ffmpeg()
        width, height = (size.split("x", 1) if size else ("640", "480"))
        with tmp.open("rb") as src, output.open("wb") as dst:
            conv = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "rawvideo", "-pix_fmt", input_format,
                 "-video_size", f"{width}x{height}",
                 "-i", "pipe:0", "-update", "1", str(dst)],
                stdin=src, capture_output=True, timeout=timeout,
            )
        if conv.returncode != 0:
            return subprocess.CompletedProcess(
                conv.args, conv.returncode, "",
                (conv.stderr or b"").decode("utf-8", "replace"),
            )
        return proc
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# ffmpeg capture (slow fallback, mirrors the OpenPaw reference)
# ---------------------------------------------------------------------------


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
    """Pick the pixel format the camera should be set to."""
    if requested != "auto":
        return requested
    for codec in CODEC_PREFERENCE:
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
# Engine selection
# ---------------------------------------------------------------------------

def pick_engine(requested: str) -> str:
    """Resolve --engine to a concrete backend ('v4l2-ctl' or 'ffmpeg')."""
    if requested == "v4l2":
        if not find_v4l2_ctl():
            raise WebcamError("v4l2-ctl not found on PATH. Install it: sudo apt install v4l-utils")
        return "v4l2-ctl"
    if requested == "ffmpeg":
        find_ffmpeg()
        return "ffmpeg"
    # auto: prefer v4l2-ctl, fall back to ffmpeg
    if find_v4l2_ctl():
        return "v4l2-ctl"
    find_ffmpeg()  # raises if neither tool exists
    return "ffmpeg"


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def action_devices(engine: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> dict:
    usable: list[str] = []
    if engine == "v4l2-ctl":
        v4l2_ctl = find_v4l2_ctl()
        for dev in sorted(Path("/dev").glob("video[0-9]*")):
            formats, _stderr = v4l2_probe_formats(v4l2_ctl, dev, timeout=timeout)
            if formats:
                usable.append(str(dev))
    else:
        ffmpeg = find_ffmpeg()
        for dev in sorted(Path("/dev").glob("video[0-9]*")):
            formats, _stderr = probe_formats(ffmpeg, dev, timeout=timeout)
            if formats:
                usable.append(str(dev))
    return {"devices": usable, "note": "empty list = no usable capture devices found"}


def action_list(engine: str, device: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> dict:
    if engine == "v4l2-ctl":
        v4l2_ctl = find_v4l2_ctl()
        dev_path = (Path(device) if device
                    else find_default_device_v4l2(v4l2_ctl, timeout=timeout))
        formats, _stderr = v4l2_probe_formats(v4l2_ctl, dev_path, timeout=timeout)
    else:
        ffmpeg = find_ffmpeg()
        dev_path = Path(device) if device else find_default_device(ffmpeg, timeout=timeout)
        formats, _stderr = probe_formats(ffmpeg, dev_path, timeout=timeout)
    return {"device": str(dev_path), "formats": formats}


def action_capture(
    engine: str, device: str, output: Path, size: str, input_fmt: str,
    warmup: int, quality: int, timeout: float,
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> dict:
    if engine == "v4l2-ctl":
        return _capture_v4l2(engine, device, output, size, input_fmt,
                             warmup, quality, timeout, probe_timeout)
    return _capture_ffmpeg(device, output, size, input_fmt,
                           warmup, quality, timeout, probe_timeout)


def _capture_ffmpeg(
    device: str, output: Path, size: str, input_fmt: str,
    warmup: int, quality: int, timeout: float,
    probe_timeout: float,
) -> dict:
    ffmpeg = find_ffmpeg()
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

    result = {
        "ok": True,
        "engine": "ffmpeg",
        "device": str(dev_path),
        "path": str(output.resolve()),
        "bytes": output.stat().st_size,
        "format": input_format or "default",
        "size": size or "device default",
        "warmup": warmup,
        "quality": quality,
    }
    # ffmpeg honours -s unless the driver overrode it; verify the JPEG so a
    # misleading "size" can never leave either engine.
    if size and output.suffix.lower() in JPEG_SUFFIXES:
        dims = jpeg_dimensions(output)
        expected = tuple(int(n) for n in size.split("x", 1))
        if dims is not None and dims != expected:
            result["size"] = size + f" (delivered {dims[0]}x{dims[1]})"
    return result


def _capture_v4l2(
    engine: str, device: str, output: Path, size: str, input_fmt: str,
    warmup: int, quality: int, timeout: float,
    probe_timeout: float,
) -> dict:
    v4l2_ctl = find_v4l2_ctl()
    dev_path = (Path(device) if device
                else find_default_device_v4l2(v4l2_ctl, timeout=probe_timeout))
    formats, _stderr = v4l2_probe_formats(v4l2_ctl, dev_path, timeout=probe_timeout)
    if not formats:
        raise WebcamError(
            f"{dev_path} reports no capture formats (metadata-only node?). Try another device."
        )

    if size and not SIZE_RE.match(size):
        raise WebcamError(f"invalid size '{size}'. Use WIDTHxHEIGHT, e.g. '1280x720'.")

    input_format = choose_input_format(formats, input_fmt)

    if input_format is None or input_format not in V4L2_PIXEL_FORMAT \
            or output.suffix.lower() not in JPEG_SUFFIXES:
        # Unsupported codec or non-JPEG target (PNG): use the ffmpeg path.
        return _capture_ffmpeg(device, output, size, input_fmt or "",
                               warmup, quality, timeout, probe_timeout)

    if size:
        supported = v4l2_supported_sizes(formats, input_format)
        if size not in supported:
            raise WebcamError(
                f"size {size} not supported by {dev_path} with {input_format}. "
                f"Supported: {', '.join(sorted(supported))}"
            )

    output.parent.mkdir(parents=True, exist_ok=True)

    proc = v4l2_grab_frame(
        v4l2_ctl, dev_path, output,
        size=size or None, input_format=input_format,
        warmup=warmup, timeout=timeout,
    )
    # A requested size may not be supported by the device (probed formats can
    # lie at the driver level); retry once with the device's default size.
    if proc.returncode != 0 and size:
        proc = v4l2_grab_frame(
            v4l2_ctl, dev_path, output,
            size=None, input_format=input_format,
            warmup=warmup, timeout=timeout,
        )

    if proc.returncode != 0 or not output.exists():
        msg = f"capture failed on {dev_path} (exit {proc.returncode})."
        if proc.stderr:
            msg += f"\n{proc.stderr.strip()}"
        hints = explain_failure(proc.stderr or "")
        if hints:
            msg += "\npossible causes:\n" + "\n".join(f"  - {h}" for h in hints)
        raise WebcamError(msg)

    # Drivers can accept the requested format yet keep streaming at the
    # previous size until the device is reinitialised (seen on a Pi webcam:
    # 1080p requested, driver default 176x144 delivered). Verify the JPEG
    # really has the requested dimensions; one fresh re-try usually applies
    # the new format. Never claim a size the frame does not have.
    if size and output.suffix.lower() in JPEG_SUFFIXES:
        dims = jpeg_dimensions(output)
        expected = tuple(int(n) for n in size.split("x", 1))
        if dims is not None and dims != expected:
            proc = v4l2_grab_frame(
                v4l2_ctl, dev_path, output,
                size=size, input_format=input_format,
                warmup=warmup, timeout=timeout,
            )
            if proc.returncode != 0 or not output.exists():
                raise WebcamError(
                    f"capture retry after size mismatch failed on {dev_path} "
                    f"(exit {proc.returncode})."
                )
            dims = jpeg_dimensions(output)
            if dims is not None and dims != expected:
                raise WebcamError(
                    f"{dev_path} keeps producing {dims[0]}x{dims[1]} images; "
                    f"requested {size} not available. Try again or use a "
                    f"supported size."
                )
            size_reported = size + " (after 1 retry)"
        else:
            size_reported = size
    else:
        size_reported = size

    return {
        "ok": True,
        "engine": "v4l2-ctl",
        "device": str(dev_path),
        "path": str(output.resolve()),
        "bytes": output.stat().st_size,
        "format": input_format or "default",
        "size": size_reported or "device default",
        "warmup": warmup,
    }


def v4l2_supported_sizes(formats: list[dict], codec: str) -> set[str]:
    return {s for fmt in formats if fmt["codec"] == codec for s in fmt["sizes"]}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="webcam_cli",
        description=(
            "Webcam CLI: capture still pictures from the local webcam via "
            "v4l2-ctl (default, fast) or ffmpeg, or inspect device capabilities."
        ),
        epilog="examples:\n"
               "  %(prog)s                                # captures/webcam_<timestamp>.jpg\n"
               "  %(prog)s -o shot.png                    # explicit path/format\n"
               "  %(prog)s -o ./snapshots                 # directory -> timestamped JPEG\n"
               "  %(prog)s -s 1280x720 -w 15 -q 3        # size + warmup + quality\n"
               "  %(prog)s -l                             # list device capabilities\n"
               "  %(prog)s -d /dev/video1 -o s.jpg        # explicit device\n"
               "  %(prog)s --engine ffmpeg -o s.jpg      # force the slower ffmpeg path\n",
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
    parser.add_argument("-w", "--warmup", type=int, default=DEFAULT_WARMUP,
                        help="frames to discard first so auto-exposure settles (default: 10)")
    parser.add_argument("-q", "--quality", type=int, choices=range(1, 11), metavar="{1..10}",
                        default=2, help="JPEG quality, 1=best..10=worst (default: 2; "
                                        "only used by the ffmpeg engine — the v4l2-ctl "
                                        "engine stores the camera's MJPG frame as-is)")
    parser.add_argument("-t", "--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"seconds to wait for capture before aborting (default: {DEFAULT_TIMEOUT})")
    parser.add_argument("--probe-timeout", type=float, default=None,
                        help="seconds to wait for each device format probe "
                             f"(default: {DEFAULT_PROBE_TIMEOUT})")
    parser.add_argument("--engine", choices=["auto", "v4l2", "ffmpeg"], default="auto",
                        help="capture engine (default: auto = v4l2-ctl if available, "
                             "else ffmpeg)")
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

    probe_timeout = float(args.probe_timeout or DEFAULT_PROBE_TIMEOUT)

    print_json = args.json
    try:
        engine = pick_engine(args.engine)

        if args.action == "devices":
            result = action_devices(engine, timeout=probe_timeout)
        elif args.action == "list":
            result = action_list(engine, args.device or "", timeout=probe_timeout)
        else:
            output = resolve_output(args.output)
            validate_output(output)
            result = action_capture(
                engine, args.device or "", output, args.size or "",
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
            f"(engine={r.get('engine', 'ffmpeg')}, format={r['format']}, "
            f"size={r['size']}, warmup={r['warmup']}, {r['bytes']} bytes)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
