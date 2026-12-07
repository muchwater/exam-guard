"""Camera delay with an on-screen millisecond clock: display time in the picture vs the frame's capture timestamp.

1. Display host (full screen, in front of the camera): every refresh shows a QR code of its time.time() in ms and
   the same number in digits.
       python -m tools.camera_latency show [--size 900]
2. Board: record through the real pipeline (demo.live with the camera: video.mp4 + video.frames.csv, the timestamps
   fusion uses) or the camera alone (python -m vision.record), at least 300 frames (21 s at 14.37 fps).
3. If the display host is not the board, measure its clock against the board (tools/clock_offset.py:
   board `serve`, display host `probe`) and pass display clock - board clock as --offset.
       python -m tools.camera_latency analyze --video <run>/video.mp4 [--offset <s>] --out camera_delay.json
delay = frame timestamp - (time shown - offset), per frame whose QR decodes. It includes the display's own lag
(render -> light, up to one refresh + panel response), so it is an upper bound on the camera delay; frames that
caught two refreshes mid-change do not decode and are counted, not used.
The median is the source for vision.camera.pipeline_delay_s; the spread around it (with the clock offset's error)
is the source for fusion.pre_s (docs/resource_use.md).
"""
from __future__ import annotations

import argparse
import csv
import json
import time
from pathlib import Path

import cv2
import numpy as np

PREFIX = "EG"
MIN_FRAMES = 300     # source: measurement instruction (300 frames = 21 s at the camera's 14.37 fps)


def show(size: int) -> None:
    enc = cv2.QRCodeEncoder.create()
    cv2.namedWindow("clock", cv2.WND_PROP_FULLSCREEN)
    cv2.setWindowProperty("clock", cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
    while True:
        ms = int(time.time() * 1000)
        q = enc.encode(f"{PREFIX}{ms}")
        q = cv2.resize(q, (size, size), interpolation=cv2.INTER_NEAREST)
        img = np.full((size + 160, size + 80), 255, np.uint8)
        img[40:40 + size, 40:40 + size] = q
        cv2.putText(img, f"{ms % 100000:05d}", (40, size + 130), cv2.FONT_HERSHEY_SIMPLEX, 3.0, 0, 6)
        cv2.imshow("clock", img)
        if cv2.waitKey(1) & 0xFF in (27, ord("q")):
            break


def decode(video: Path, ts_csv: Path, offset: float, every: int = 1, t_from: float = 0.0,
           t_to: float = float("inf")) -> list[dict]:
    with open(ts_csv) as f:
        ts = [float(r["ts"]) for r in csv.DictReader(f)]
    det = cv2.QRCodeDetector()
    cap = cv2.VideoCapture(str(video))
    rows, i = [], 0
    while True:
        ok, img = cap.read()
        if not ok or i >= len(ts):
            break
        if i % every == 0 and t_from <= ts[i] <= t_to:
            txt, _pts, _ = det.detectAndDecode(img)
            shown = int(txt[len(PREFIX):]) / 1000 if txt.startswith(PREFIX) and txt[len(PREFIX):].isdigit() else None
            rows.append({"frame": i, "ts": ts[i], "shown": shown,
                         "delay_s": None if shown is None else ts[i] - (shown - offset)})
        i += 1
    return rows


def analyze(a) -> None:
    video = Path(a.video)
    rows = decode(video, Path(a.frames) if a.frames else video.with_suffix(".frames.csv"), a.offset, a.every,
                  a.t_from, a.t_to)
    d = np.array([r["delay_s"] for r in rows if r["delay_s"] is not None])
    out = {"video": str(video), "offset_display_minus_board_s": a.offset, "offset_source": a.offset_source,
           "frames": len(rows), "decoded": int(d.size), "min_frames": MIN_FRAMES, "enough": bool(d.size >= MIN_FRAMES)}
    if d.size:
        out["delay_ms"] = {k: round(float(v) * 1e3, 2) for k, v in
                           {"median": np.median(d), "p90": np.percentile(d, 90), "p99": np.percentile(d, 99),
                            "max": d.max(), "min": d.min(), "mean": d.mean()}.items()}
        out["note"] = "upper bound: includes the display's render -> light lag"
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    with open(Path(a.out).with_suffix(".csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["frame", "ts", "shown", "delay_s"])
        w.writeheader()
        w.writerows(rows)
    print(json.dumps({k: v for k, v in out.items() if k != "video"}))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--size", type=int, default=900, help="QR side in screen pixels (display choice)")
    z = sub.add_parser("analyze")
    z.add_argument("--video", required=True)
    z.add_argument("--frames", help="frame timestamp CSV (default: <video>.frames.csv)")
    z.add_argument("--offset", type=float, default=0.0, help="display host clock - board clock, s (0: board display)")
    z.add_argument("--offset-source", default="board display (same clock)", help="where --offset came from")
    z.add_argument("--every", type=int, default=1, help="decode every k-th frame")
    z.add_argument("--t-from", type=float, default=0.0, help="decode only frames with ts >= this (board clock)")
    z.add_argument("--t-to", type=float, default=float("inf"), help="decode only frames with ts <= this")
    z.add_argument("--out", required=True)
    a = ap.parse_args()
    show(a.size) if a.cmd == "show" else analyze(a)


if __name__ == "__main__":
    main()
