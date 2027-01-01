---
name: display-webcam-image
description: Render an image file visually on the local X display of this machine (elvwatt). Made for raspi/mobile-webcam snapshots but works for any local image. Use when the user asks to show, display, render or open a webcam picture on the desktop. Opens the file with the default image viewer (xviewer) on DISPLAY=:0; falls back to eog, then feh. Verifies the viewer appeared. Does NOT fetch or capture images itself — combine it with other tools that produce the file first.
---

# Display Webcam Image (elvwatt desktop)

**Goal:** make a local image file visible on the user's screen.

## Prerequisites

- X11 session on this machine (`elvwatt`), display `:0` (`/tmp/.X11-unix/X0`).
- A real image file path on this host (JPEG/PNG/BMP...). MCP image base64
  payloads and session-file images must already be decoded to a file
  (e.g. in the session `files/` folder) before using this skill.

**MCP base64 payloads:** `mobile-webcam-snapshot` returns JSON whose
`image.data` field is base64; the output is often parked in a temp file.
Run the bundled helper once to decode + display + verify:

```bash
bash ~/.copilot/skills/display-image/snapshot-show.sh /tmp/copilot-*/<id>-copilot-tool-output-*.txt
```

It decodes to the session `files/` folder (honours `$COPILOT_SESSION_FILES`),
validates the file is an image, opens it, verifies with `wmctrl`, and falls
back through xviewer → eog → display → feh. A plain image path works too.
The script must be run with `bash` (not executed directly) unless it has
been approved as executable source.

## Steps

1. **Check the display** before opening anything:

   ```bash
   echo "$DISPLAY"; ls /tmp/.X11-unix/ 2>/dev/null
   ```
   Expected: `DISPLAY=:0` (or set it explicitly) and an `X0` socket.
   If `$DISPLAY` is empty but the socket exists, prefix commands with
   `DISPLAY=:0`.

2. **Open the image with the default handler**, detached, errors silenced:

   ```bash
   xdg-open /path/to/image.jpg >/dev/null 2>&1 & sleep 2
   ```
   This is the primary solution that worked for the webcam snapshots.
   `xdg-open` on this machine dispatches to the GNOME image viewer (eog).

3. **Verify** the viewer is actually up — do not trust the exit code
   (`xdg-open` often returns 0 even when dispatching fails):

   ```bash
   wmctrl -l | tail -5     # a new window entry must appear
   pgrep -a xviewer        # the machine's actual image viewer (MATE xviewer)
   ```
   On elvwatt `xdg-open` dispatches to **xviewer** (eog fork) — `pgrep -a eog`
   therefore finds nothing; check `xviewer`. The document window title is the
   file's basename (may stay at the first-opened name on subsequent opens of
   the same viewer instance).

4. **If no window appeared**, fall back in this order, each still on
   `DISPLAY=:0`:

   ```bash
   xviewer /path/to/image.jpg &              # the direct viewer on elvwatt
   display -DISPLAY=:0 /path/to/image.jpg &  # ImageMagick
   feh --scale-down /path/to/image.jpg &     # feh, if installed
   ```
   If all viewers are missing, tell the user the file path instead of
   pretending the image is visible.

## Notes and pitfalls

- Run from a shell that can reach the user's X session; commands executed
  in an isolated process still see `DISPLAY=:0` on this host, which is why
  the plain `&`-detached `xdg-open` works.
- Silence viewer output, otherwise the tool response gets polluted with
  X11 warnings (dbus/GTK noise on stderr).
- The window may open behind other windows — mention that the user can
  raise it from the taskbar; do not force-raise with wmctrl unless asked.
- Known environment from the original solution: `/usr/bin/xdg-open` +
  **xviewer** (MATE image viewer), X11 on `:0`, hostname `elvwatt`,
  `wmctrl` available for verification.
- xviewer is a single-instance app: opening a second image while one is
  already open updates the running window (same window title) instead of
  spawning a new one.
- Cleanup: do NOT delete the image file afterwards; the user usually wants
  to look at it again. Closing the viewer window is the user's call.
