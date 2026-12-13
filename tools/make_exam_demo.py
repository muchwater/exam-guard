"""OFFLINE exam-room demo: a staged multi-person exam video + REAL board-dongle upload bursts (DEMO COMPOSITE).

    python -m tools.make_exam_demo --video data/raw/exam_room/exam_room_5people.mp4 --out data/runs/demo_exam \
        --real-session data/runs/live_hd4 --upload-at 14.5 --upload-at 21.5 --upload-at 35.5 --upload-at 46.0
    python -m replay.run --pcap data/runs/demo_exam/net.pcap --video data/runs/demo_exam/video.mp4 \
        --out data/runs/demo_exam/replay --config configs/real_dongle_v1_derived.yaml --config configs/b2_derived.yaml \
        --config data/runs/demo_exam/session.yaml --render

The video is a staged exam scene made by the team (five consenting actors; not committed). One examinee (the uploader) touches the
glasses temple several times; --upload-at are the times of those touches, read off the video frames by eye
(not from the detector, which would make the result circular). Every touch gets one REAL upload burst of a
board-dongle live session, re-timed so the burst starts there (tools/make_demo_session.real_composite): only the
timing is constructed. The team MAC is rewritten to the synthetic 02:00:00:00:00:01.
The seats are not annotated: session.yaml sets vision.seats: auto, so the pipeline sets them up from the first
second of video (vision/seat_init.py). The seat evidence (fusion/seat_evidence.py) then ranks the seats over the
uploads: the uploader's seat matches every upload, other seats only by chance.
session.yaml marks its DEMO-ONLY values: fusion.pre_s/post_s 0 (uploads placed at the touches by construction,
one clock) and camera.pipeline_delay_s 0 (file replay).
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
from pathlib import Path

import cv2
import yaml

from capture.pcap_io import iter_raw, write_pcap
from common.config import load_config
from tools.make_b2_demo import DEMO_MAC, mac_bytes
from tools.make_demo_session import real_composite


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--upload-at", type=float, action="append", required=True,
                    help="seconds into the video where an upload burst starts (one per glasses touch)")
    ap.add_argument("--real-session", required=True, help="board-dongle live session (data/runs/<name>)")
    ap.add_argument("--real-resolution", help="re-use only real uploads of this resolution")
    ap.add_argument("--real-window", type=float, default=1.0, help="DEMO-ONLY: seconds of capture around a burst")
    ap.add_argument("--site", default="configs/site_rubik.yaml", help="holds the board's team MAC (not committed)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(a.video)
    fps, n = cap.get(cv2.CAP_PROP_FPS), int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    cap.release()
    shutil.copyfile(a.video, out / "video.mp4")
    with open(out / "video.frames.csv", "w", newline="") as f:          # t = frame index / container fps
        csv.writer(f).writerows([("frame_idx", "ts"), *((i, i / fps) for i in range(n))])
    (out / "video.meta.json").write_text(json.dumps(
        {"source": "file (staged exam video made by the team)", "pipeline_delay_s_subtracted": 0.0,
         "note": f"timestamps = frame index / {fps:g} fps; no camera pipeline", "size": size}, indent=1) + "\n")

    uploads = sorted(a.upload_at)
    team = load_config(a.site)["capture"]["allowed_macs"][0].lower()
    meta = real_composite(Path(a.real_session), team, "session/uploads.labels.jsonl", "session/markers.jsonl",
                          "capture.pcap", a.real_resolution, a.real_window, uploads, out / "real.pcap", offset=0.0)
    real, fake = mac_bytes(team), mac_bytes(DEMO_MAC)
    frames = [(ts, data.replace(real, fake)) for ts, data, _, _ in iter_raw(open(out / "real.pcap", "rb"))]
    write_pcap(out / "net.pcap", frames)
    labels = [json.loads(line) for line in open(out / "real.labels.jsonl")]
    (out / "net.labels.jsonl").write_text("".join(json.dumps(r) + "\n" for r in labels))
    (out / "real.pcap").unlink()
    (out / "real.labels.jsonl").unlink()
    meta.pop("source", None)
    (out / "session.json").write_text(json.dumps({"video": Path(a.video).name, "frames": n, "fps": fps,
                                                  "uploads_at": uploads, "packets": meta,
                                                  "real_session": Path(a.real_session).name}, indent=1) + "\n")
    overlay = {"capture": {"allowed_macs": [DEMO_MAC]},
               "vision": {"seats": "auto", "camera": {"pipeline_delay_s": 0.0}},
               "fusion": {"pre_s": 0.0, "post_s": 0.0, "evidence": {"alpha": 0.05}}}
    head = ("# OFFLINE EXAM-ROOM DEMO overlay generated by tools/make_exam_demo.py -- not for the live system.\n"
            "# capture.allowed_macs: the board's team MAC rewritten to a synthetic address; the bursts are REAL\n"
            f"#   board-dongle captures re-timed to the uploader's glasses touches (DEMO COMPOSITE, {a.real_window} s).\n"
            "# vision.seats: auto = set up from the first second of the video (vision/seat_init.py).\n"
            "# DEMO-ONLY (not measured): camera.pipeline_delay_s 0 (file replay); fusion.pre_s/post_s 0 = uploads\n"
            "#   placed at the touches by construction (one clock).\n"
            "# fusion.evidence.alpha 0.05: the conventional 5 % significance level, a DEMO choice to mark the seat as\n"
            "#   identified on screen once its Bonferroni-adjusted p-value falls below it (fusion/seat_evidence.py).\n")
    (out / "session.yaml").write_text(head + yaml.safe_dump(overlay, sort_keys=False))
    print(json.dumps({"frames": n, "fps": fps, "uploads_at": uploads, "packets": meta["frames"],
                      "real_uploads": [(round(u["t_start"], 2), round(u["t_end"], 2), u.get("resolution")) for u in labels]}))


if __name__ == "__main__":
    main()
