# webcam

Local webcam CLI: capture still pictures from the local webcam via ffmpeg.

Adapted from the OpenPaw bot's webcam handling
(`bot/scr/core/tools/webcam_grab.py` + `webcam.py` tool wrapper), re-shaped as a
standalone CLI for this folder. That source folder is reference-only — do not
write to it.

Dependency-free: requires only `ffmpeg` on PATH and a V4L2 device
(`/dev/video*`).

## Usage

```bash
./webcam_cli.py                              # captures/webcam_<timestamp>.jpg
./webcam_cli.py -o shot.png                  # explicit path/format (.jpg/.png)
./webcam_cli.py -o ./snapshots               # directory -> timestamped JPEG
./webcam_cli.py -s 1280x720 -w 15 -q 3      # size + warmup + quality
./webcam_cli.py -l                           # list device capabilities
./webcam_cli.py -d /dev/video1 -o s.jpg     # explicit device
./webcam_cli.py devices                      # list usable /dev/video* nodes
./webcam_cli.py capture --json               # machine-readable output
```

Actions: `capture` (default), `list` (formats/sizes), `devices`.

Exit codes: `0` success, `1` capture/environment error, `2` usage error.

Captures land in `./captures/` (gitignored) unless `-o` is given.

## Notes

- Warm-up frames (`-w`) are discarded before the shot so auto-exposure settles
  — without them pictures tend to be too dark.
- If a requested `-s` size is rejected by the driver, the capture automatically
  retries with the device default.
- Permission problems: `sudo usermod -aG video $USER`, then log in again.
