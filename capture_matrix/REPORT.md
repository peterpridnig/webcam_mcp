# raspi0 webcam quality matrix — 2027-01-01 (second run, lit scene)

**Camera:** Generalplus Technology **GENERAL WEBCAM**, USB ID `1b3f:2247`, UVC driver,
serial `JH0319_20200710_v012`, on `/dev/video0` of `raspi0-opeter`.
**Method:** `v4l2-ctl --stream-mmap`, 60 frames skipped (auto-exposure settle), then 1 frame saved per mode;
raw YUYV frames converted with `ffmpeg -pixel_format yuyv422 … -q:v 2`.
Captured 23:41–23:42 CET.

## Why the rerun

The first run (22:54, same evening) captured a dark scene: the camera's GPEncoder auto-exposure never
converged, luma means were 1.5–6 / 255 (near-black), file sizes compressed to almost nothing.
The rerun with a lit scene gave stable exposure (luma 109–135) and realistic compression behavior —
file sizes grew 6–8×. Metrics from that first run are therefore not comparable; this report reflects the lit run.

## Device capabilities

| Pixelformat | Resolutions | Notes |
|---|---|---|
| MJPG | 1920×1080, 1280×720, 800×600, 800×480, 640×480, 640×360, 320×240, 176×144 | hardware JPEG encoder ("GPEncoder" in JPEG comment) |
| YUYV (raw 4:2:2) | 640×480, 640×360, 320×240, 176×144 | requests for 1280×720/1920×1080 are **silently clamped** to 640×480 by the driver (SVGA frame buffer). Raw rate = constant 16 bit/px, lossless. |

## Results

| Mode | Mpixels | Bytes | bits/px | colors* | luma μ | luma σ |
|---|---:|---:|---:|---:|---:|---:|
| MJPG 1920×1080 | 2.074 | 141 280 | 0.545 | 16 835 | 132 | 57 |
| MJPG 1280×720 | 0.922 | 78 592 | 0.682 | 16 257 | 132 | 57 |
| MJPG 800×600 | 0.480 | 46 752 | 0.779 | 15 154 | 117 | 57 |
| MJPG 800×480 | 0.384 | 35 616 | 0.742 | 14 215 | 122 | 58 |
| MJPG 640×480 | 0.307 | 32 832 | 0.855 | 15 487 | 118 | 57 |
| MJPG 640×360 | 0.230 | 24 768 | 0.860 | 14 441 | 128 | 58 |
| MJPG 320×240 | 0.077 | 10 720 | 1.117 | 15 413 | 122 | 57 |
| MJPG 176×144 | 0.025 | 4 768 | 1.505 | 16 836 | 125 | 59 |
| YUYV 640×480 (→JPEG q2) | 0.307 | 88 141 | 2.295 | 21 486 | 109 | 65 |
| YUYV 640×360 (→JPEG q2) | 0.230 | 57 513 | 1.997 | 20 068 | 135 | 66 |
| YUYV 320×240 (→JPEG q2) | 0.077 | 23 901 | 2.490 | 19 479 | 116 | 65 |
| YUYV 176×144 (→JPEG q2) | 0.025 | 10 355 | 3.269 | 20 338 | 126 | 68 |

\* unique colors in a 200×150 downscale (texture proxy).

## Findings

1. **Best stills: MJPG 1920×1080** — highest pixel count, lowest bits/px (0.545), equal detail
   σ and near-identical color counts vs. the other MJPG sizes; the hardware JPEG encoder
   keeps quality visually consistent across all resolutions, including 176×144.
2. **YUYV is the quality ceiling** — the uncompressed path shows ~30–45 % more unique colors
   (≈ 20 k vs ≈ 15–17 k in downscale) and higher luma σ: fine texture survives that MJPEG softens.
   But it stops at 640×480 — for resolution, MJPG wins by definition (max 1920×1080).
3. **Small frames are sensor-native, not downscaled** — luma correlation of MJPG 176×144 vs
   1080p downscaled to the same size is only 0.62, while same-resolution codec pairs correlate
   ≈ 0.97–0.99. The camera apparently switches (crops/bin) its sensor for the tiny modes.
4. **MJPG ≈ YUYV content-wise** (corr ≈ 0.97–0.99 at equal size): the MJPEG encode is
   conservative; differences in the table mainly come from slightly different exposure instants.
5. **Practical recommendation:** for snapshots use `--stream-skip=60` and MJPG 1920×1080
   (141 KB/frame, ~2.1 MB worth of pixels); for maximum fidelity analysis use YUYV 640×480.

## Files in this folder

- `index.html` — interactive overview (table + thumbnails, click to enlarge)
- `montage.png` — 4×3 contact sheet of all 12 frames
- `stats.json` — raw metrics per frame
- `matrix_mjpg_*.jpg` — 8 MJPG captures
- `yuyv_*.jpg` — 4 YUYV captures (JPEG q2 render of the raw frames)
