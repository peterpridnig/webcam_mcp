# Copilot instructions

## Project

`webcam_cli.py` — a standalone, dependency-free Python CLI that captures still
images from the local webcam (V4L2 `/dev/video*`) by delegating to `ffmpeg`.
Adapted from the OpenPaw bot's webcam tools (reference implementation:
`~/openpaw/bot/scr/core/tools/webcam_grab.py` and `webcam.py`).

## Hard constraints

- **Never write to, modify, or delete anything under `~/openpaw/`.** That
  folder is read-only reference material. All work happens in this folder.

## Commands

```bash
python3 webcam_cli.py devices   # list usable devices
python3 webcam_cli.py -l        # device capabilities
python3 webcam_cli.py           # capture -> captures/webcam_<timestamp>.jpg
python3 webcam_cli.py --json    # machine-readable output
python3 -m py_compile webcam_cli.py
```

## Conventions

- Python 3.12, stdlib only (`argparse`, `re`, `shutil`, `subprocess`, `json`).
  Do not add runtime dependencies; ffmpeg does the actual device work.
- No test framework — verify behavior by running the CLI against the real
  device (`devices`, then a capture) and `python3 -m py_compile`.
- Captures go to `./captures/` by default; never commit capture artifacts.
- The V4L2 probing/grep logic (`FORMAT_LINE_RE`), warm-up frame selection
  (`select=gte(n,N)`), and size-fallback retry mirror the proven OpenPaw
  implementation. Keep them in sync with it if behavior changes.
