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

## Capture quality matrix (capture_matrix/)

`capture_matrix/` holds a measured comparison of all capture modes of the
Generalplus GENERAL WEBCAM (`1b3f:2247`, UVC) on raspi0's `/dev/video0`
(lit scene, 60 warm-up frames per mode, 2027-01-01):

- **Device limits:** MJPG up to 1920×1080 (hardware encoder, 8 sizes);
  YUYV (uncompressed) only up to 640×480 — larger YUYV requests are
  **silently clamped** to 640×480 by the driver.
- **Best snapshots:** MJPG 1920×1080 (~141 KB/frame, visually constant
  quality across all sizes incl. 176×144).
- **Fidelity ceiling:** YUYV 640×480 (~30–45 % more unique colors than
  MJPEG at the same size; raw frames are a lossless 16 bit/px).
- Small modes (176×144, 320×240) come from a different sensor crop/bin —
  they are *not* downscales of 1080p.
- MJPG and YUYV correlate ≈ 0.97–0.99 at equal size: MJPEG encode is
  conservative; both are the same scene.

Files: `REPORT.md` (method + full result tables + findings),
`index.html` (table + clickable thumbnails), `montage.png` (contact sheet
of all 12 frames), `stats.json` (raw metrics), `matrix_mjpg_*.jpg` and
`yuyv_*.jpg` (the captures themselves).

## MCP server (webcam_mcp.py)

FastMCP server (`mcp` SDK v1.x, pinned `mcp<2`) exposing `snapshot`,
`devices` and `formats` tools over streamable HTTP
(default bind `0.0.0.0:8844`, endpoint path `/mcp`). The JPEG stays on the
server; tools return metadata with the file path (e.g. for scp).

The MCP server name is derived from the machine's hostname
(`webcam-<hostname>`, e.g. `webcam-raspi0` on raspi0-opeter), so several
webcam hosts can each run `webcam_mcp.py` and appear in a Copilot session
under their own tool prefix (`mcp__webcam-raspi0__snapshot` etc.) without
any per-host code changes.

- Optional auth: `WEBCAM_MCP_TOKEN=<secret>` env (or `--token`) enables a
  bearer-token ASGI guard on the whole app; without it the server is open
  to the LAN. `/ping` and `/healthz` always stay open (registered via
  `mcp.custom_route`): `GET /ping` -> `pong`, `GET /healthz` ->
  `{"ok": true, "engine": ..., "devices": [...]}`.
- Elvwatt-side client config for the raspi: endpoint
  `http://10.0.0.150:8844/mcp` (hostname `raspi0-opeter` does not resolve
  from elvwatt; use the IP or add a hosts entry). Send
  `Accept: application/json, text/event-stream`.

### Registering several webcams with Copilot

Each camera host runs one instance of this server (one camera per host:
V4L2 capture is exclusive, and the in-process `_capture_lock` cannot
protect across two servers). Give each a distinct name and IP/port when
registering with Copilot — the name is the only thing Copilot sees as the
tool prefix, so make it identify the machine:

```bash
# raspi0-opeter (Pi Zero W, Generalplus webcam at /dev/video0):
./scr/webcam-mcp-ctl.sh install                 # clone + unit + autostart + start
copilot mcp add --transport http webcam-raspi0 http://10.0.0.150:8844/mcp

# elvwatt-peter (this machine, second camera /dev/video0):
./scr/webcam-mcp-ctl.sh install --host peter@elvwatt \
  && copilot mcp add --transport http webcam-elvwatt http://10.0.0.20:8844/mcp

# with bearer auth baked in at install and sent by the client:
./scr/webcam-mcp-ctl.sh install --host <user>@<host> --token <secret>
copilot mcp add --transport http --header "Authorization: Bearer <secret>" \
  webcam-<host> http://<ip>:8844/mcp
```

`copilot mcp list` shows all registered servers (per-user config in
`~/.copilot/mcp-config.json`); `copilot mcp enable|disable <name>` toggles
an individual camera without uninstalling its service. Hostnames like
`raspi0-opeter` that don't resolve for HTTP need the IP (or an
`/etc/hosts` entry):

```bash
copilot mcp remove mobile-webcam               # drop the old name registration
copilot mcp add --transport http webcam-raspi0 http://10.0.0.150:8844/mcp
copilot mcp list
```

## Service control (scr/webcam-mcp-ctl.sh)

`scr/webcam-mcp-ctl.sh` manages `webcam-mcp.service` on the target host
(default `opeter@raspi0-opeter`) over ssh; the `--local` mode runs the same
commands directly on the MCP host (no ssh). `install` clones (or pulls) the
repo on the remote, bootstraps `.venv`, installs the unit file from
`scr/webcam-mcp.service` in this repo to `~/.config/systemd/user/`, enables
linger (boot autostart without root) and starts the service.

```bash
./scr/webcam-mcp-ctl.sh install             # clone/pull + venv + unit + enable + start
./scr/webcam-mcp-ctl.sh uninstall           # stop + disable + remove unit and clone
./scr/webcam-mcp-ctl.sh enable|disable      # boot autostart on/off
./scr/webcam-mcp-ctl.sh start|stop|restart|status
./scr/webcam-mcp-ctl.sh logs [N]            # last N journal lines (default 50)
./scr/webcam-mcp-ctl.sh ping                # HTTP /healthz probe from this machine

# On the MCP host itself (e.g. elvwatt or the raspi), without ssh:
scr/webcam-mcp-ctl.sh --local status
scr/webcam-mcp-ctl.sh --local ping
scr/webcam-mcp-ctl.sh --local logs [N]
scr/webcam-mcp-ctl.sh --local start|stop|restart|enable|disable
```

Global options (before the command): `--host USER@HOST`, `--unit NAME`,
`--clone PATH`, `--repo URL`, `--port N`, `--token SECRET` (bakes
`WEBCAM_MCP_TOKEN=...` into the unit at install), `-y` (skip the uninstall
confirmation). The `status`/`logs` subcommands map directly onto
`systemctl --user` / `journalctl --user` on the target host.

### Checking a host's service locally (`--local`)

Run this in the clone on the MCP host itself, e.g. to verify the elvwatt
instance (unit installed under `~/.config/systemd/user/webcam-mcp.service`,
autostart via linger):

```console
$ scr/webcam-mcp-ctl.sh --local status
● webcam-mcp.service - Webcam MCP server (FastMCP, streamable HTTP)
     Loaded: loaded (/home/peter/.config/systemd/user/webcam-mcp.service; enabled; preset: enabled)
     Active: active (running) since Sat 2027-01-02 09:55:37 CET; 5min ago
   Main PID: 4052622 (python)
   Memory: 42.7M (peak: 69.3M)

$ scr/webcam-mcp-ctl.sh --local ping
== healthz http://127.0.0.1:8844/healthz ==
{"ok":true,"engine":"ffmpeg","devices":["/dev/video0"],"path":"/healthz"}
```

Without the clone, plain systemd works too:
`systemctl --user is-active webcam-mcp.service`. From another machine,
drop `--local` and target the host: `./scr/webcam-mcp-ctl.sh --host
peter@elvwatt status` or `... ping`.
