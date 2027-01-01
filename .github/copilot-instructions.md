# Copilot instructions

## Project

`webcam_cli.py` — a standalone, dependency-free Python CLI that captures still
images from the local webcam (V4L2 `/dev/video*`) by delegating to `ffmpeg`.
Adapted from the OpenPaw bot's webcam tools (reference implementation:
`~/openpaw/bot/scr/core/tools/webcam_grab.py` and `webcam.py`).

The whole tool is a single ~390-line file; there is no package, build system,
or test framework. Python 3.12, stdlib only (`argparse`, `re`, `shutil`,
`subprocess`, `json`). Do not add runtime dependencies — ffmpeg does all the
device work.

## Hard constraints

- **Never write to, modify, or delete anything under `~/openpaw/`**. That
  folder is read-only reference material. All work happens in this folder.

## Commands

```bash
python3 -m py_compile webcam_cli.py     # syntax check (the only "build" step)
python3 webcam_cli.py devices           # list usable devices
python3 webcam_cli.py -l                # device capabilities
python3 webcam_cli.py                   # capture -> captures/webcam_<timestamp>.jpg
python3 webcam_cli.py capture --json    # machine-readable output
python3 webcam_cli.py --help            # full flag reference
```

There is no test suite. Verify changes by running `py_compile` plus a real
`devices` and a real capture against the connected webcam; `--json` output is
the interface for scripting, so exercise it in JSON mode when changing actions.

## Engines

Two capture engines behind `--engine {auto,v4l2,ffmpeg}`:

- **v4l2-ctl** (default when installed, `v4l-utils`): probe/format/capture in
  one fast tool — ~0.2-0.5 s per frame on the Pi, ~2 s full CLI including
  Python startup and warm-up. Stores MJPEG frames directly (no re-encode, so
  `-q` is ignored); converts raw formats or PNG targets via ffmpeg. Warm-up
  maps `-w N` to `--stream-skip=N-1` + one kept frame, mirroring the ffmpeg
  warm-up (auto-exposure settle; first frames after a format change are dark).
- **ffmpeg**: the original path (~14 s per shot on the Pi Zero W — its V4L2
  device init alone costs ~5.8 s; measurement, not the JPEG encode). Used
  automatically for PNG output, unsupported codecs, or when v4l2-ctl is
  missing; force it with `--engine ffmpeg`.

## Architecture

Single-file flow, all pure functions over `subprocess` calls to ffmpeg:

- `main()` dispatches `capture` (default) / `list` / `devices` to
  `action_capture()` / `action_list()` / `action_devices()`.
- Device discovery: `find_default_device()` probes each `/dev/video*` node
  with `probe_formats()` and skips metadata-only nodes (UVC cameras expose a
  second non-capture node; this tripped up real hardware).
- Capture: `grab_frame()` builds the ffmpeg command — warm-up frames are
  discarded via `-vf select=gte(n,N)` so auto-exposure settles (pictures are
  dark without it), then `-frames:v 1 -update 1` writes the shot.
- Failure recovery in `action_capture()`: when a requested `-s` size is
  rejected by the driver even though it appeared in the probe, retry once with
  the device default size. Do not remove this fallback; probed formats can
  lie at driver level.
- Errors are raised as `WebcamError` and funneled through `main()` into exit
  codes: `0` success, `1` capture/environment error, `2` usage error.
  `--json` mode must keep emitting `{"ok": false, "error": ...}` on failure.
- `explain_failure()` maps common ffmpeg stderr strings to actionable hints —
  extend it when adding handling for new failure modes.

## Conventions

- Keep regex/probing logic in sync with the OpenPaw reference
  (`webcam_grab.py`): `FORMAT_LINE_RE` parses `-list_formats` lines whose
  descriptions may contain colons (e.g. `YUYV 4:2:2`), hence the end-anchored
  sizes match. If capture behavior changes, re-check against that source.
- All CLI results that actions return are plain dicts; human-readable printing
  happens only in `main()`. Keep `--json` output stable — it is used by the
  assistant tooling.
- Captures go to `./captures/` by default (gitignored). Never commit capture
  artifacts or add `captures/` files to git. Exception: `capture_matrix/`
  (the committed capture-mode comparison for the raspi camera) — new image
  artifacts belong in `captures/`, not there.
- Git: single `master` branch, pushed to `origin` (GitHub
  `peterpridnig/webcam_mcp`).
- The MCP server (`webcam_mcp.py`) wraps `webcam_cli` action functions; keep
  its tool wrappers thin and put capture logic in `webcam_cli.py`.
- Operational scripts live in `./scr` (control script, demo, unit file); the
  committed capture-quality comparison lives in `./capture_matrix` — see
  README "Capture quality matrix" and `capture_matrix/REPORT.md` for the
  camera's real limits (notably: YUYV silently clamps above 640×480).

## MCP server (webcam_mcp.py)

FastMCP (mcp SDK v1.x, pinned `mcp<2` — v2 renamed FastMCP) server exposing
three tools over streamable HTTP: `snapshot` (with `_capture_lock`, optional
base64 image content), `devices`, `formats`. Server name: `mobile-webcam`.
Default bind 0.0.0.0:8844.

- Optional auth: `WEBCAM_MCP_TOKEN=<secret>` env (or `--token`) enables a
  bearer-token ASGI guard on the whole app; `/ping` and `/healthz` stay open.
  Without the env var the server is open to the LAN.
- Elvwatt-side client config: endpoint `http://10.0.0.150:8844/mcp`
  (hostname `raspi0-opeter` does not resolve from elvwatt; use the IP or add
  a hosts entry). Send `Accept: application/json, text/event-stream`.

## Deployment (raspi0-opeter)

The raspi tracks `master` of this repo with a plain git clone at
`opeter@raspi0-opeter:~/webcam_mcp` (HTTPS remote, deployed via git — not
by scp). To deploy after pushing:

```bash
ssh raspi0-opeter 'git -C ~/webcam_mcp pull --ff-only && \
  cd ~/webcam_mcp && python3 -m py_compile webcam_cli.py webcam_mcp.py && \
  python3 webcam_cli.py --json'   # live capture to verify
```

The MCP server runs as the systemd user service `webcam-mcp.service` on the
raspi (unit file `scr/webcam-mcp.service` in this repo, installed to
`~/.config/systemd/user/`, user linger is enabled). Manage it with
`scr/webcam-mcp-ctl.sh` — from a workstation over ssh (no `--local` flag),
or directly on the raspi with `scr/webcam-mcp-ctl.sh --local status|ping|...`.
After deploying server changes:

```bash
./scr/webcam-mcp-ctl.sh restart        # from a workstation, or:
ssh raspi0-opeter 'systemctl --user restart webcam-mcp.service'
```

After changing the script, verify capture still works on the raspi (the
primary deployment target) — its camera hardware behaves differently from a
desktop webcam (it is what motivated the v4l2-ctl engine and the 8s probe
timeout).
