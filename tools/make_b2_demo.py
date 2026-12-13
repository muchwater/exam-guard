"""OFFLINE B2 demo: the team's B2 recordings (tools/b2_data) + REAL board-dongle upload bursts (DEMO COMPOSITE).

    python -m tools.make_b2_demo --out data/runs/demo_b2 --real-session data/runs/live_hd4 \
        --scene s02/cue-07:upload --scene s02/cue-02 --scene s02/normal@60:upload --scene s02/cue-14:upload
    python -m replay.run --pcap data/runs/demo_b2/net.pcap --video data/runs/demo_b2/video.mp4 \
        --out data/runs/demo_b2/replay --config configs/real_dongle_v1_derived.yaml --config configs/b2_derived.yaml \
        --config data/runs/demo_b2/session.yaml --render

Scenes play back to back on one timeline (t = frame index / 30 fps):
  <session>/<cue>[:upload]          a whole cue take (about 7 s); upload at the middle of its reviewed contact
                                    window (else motion window)
  <session>/normal@<s>[:upload]     7 s of the session's 10 min exam-activity recording from second <s>;
                                    upload at its middle
Packets: real upload bursts of a board-dongle live session (sniffer and uploader share the board clock), each
cut with --real-window s of context and re-timed to its scene (tools/make_demo_session.real_composite): only the
timing is constructed. The team MAC is rewritten to the synthetic 02:00:00:00:00:01 so the demo files carry no
real address.
session.yaml marks its DEMO-ONLY values: fusion.pre_s/post_s 0 (uploads placed inside the behaviour by
construction, one clock) and camera.pipeline_delay_s 0 (file replay). The B2 rule comes from configs/b2_derived.yaml
unchanged.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import cv2
import yaml

from common.config import load_config
from capture.pcap_io import iter_raw, write_pcap
from tools.b2_data import RAW, SEAT_CFG, load_clips, read_ts, seats_for
from tools.make_demo_session import real_composite

FPS = 30.0              # source: capture.json delivered_fps of the B2 takes (30.03)
SCENE_S = 7.0           # source: one cue of the recording protocol, ready 2 + action 3 + rest 2 s (session.json)
DEMO_MAC = "02:00:00:00:00:01"   # locally administered (IEEE 802 U/L bit), as synth.netsim.macs.device


def mac_bytes(m: str) -> bytes:
    return bytes(int(x, 16) for x in m.split(":"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scene", action="append", required=True)
    ap.add_argument("--real-session", required=True, help="board-dongle live session (data/runs/<name>)")
    ap.add_argument("--real-resolution", help="re-use only real uploads of this resolution")
    ap.add_argument("--real-window", type=float, default=1.0, help="DEMO-ONLY: seconds of capture around a burst")
    ap.add_argument("--site", default="configs/site_rubik.yaml", help="holds the board's team MAC (not committed)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    clips = {(c["session"], c["cue"]): c for c in load_clips()}
    seat_cfg = load_config(SEAT_CFG)
    writer, rows, scenes, uploads, idx = None, [], [], [], 0
    seats = None
    for spec in a.scene:
        body, _, flag = spec.partition(":")
        sess, _, rest = body.partition("/")
        cue, _, start = rest.partition("@")
        c = clips[(sess, cue)]
        take = RAW / c["take"]
        ts = read_ts(take / "capture.frames.csv")
        if cue == "normal":
            f0 = int(float(start) * FPS)
            f1 = f0 + int(SCENE_S * FPS)
        else:
            f0, f1 = 0, len(ts)
        s_seats = seats_for(seat_cfg, sess)
        if seats is not None and s_seats != seats:
            raise SystemExit("scenes from different camera placements cannot share one seat map")
        seats = s_seats
        cap = cv2.VideoCapture(str(take / "capture.mp4"))
        cap.set(cv2.CAP_PROP_POS_FRAMES, f0)
        t_scene = idx / FPS
        for _ in range(f0, f1):
            ok, img = cap.read()
            if not ok:
                break
            if writer is None:
                writer = cv2.VideoWriter(str(out / "video.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS,
                                         (img.shape[1], img.shape[0]))
            writer.write(img)
            rows.append((idx, idx / FPS))
            idx += 1
        cap.release()
        def to_new(t, f0=f0, ts=ts, t_scene=t_scene):   # original -> demo timeline
            return t_scene + (t - ts[f0])
        sc = {"scene": spec, "motion": c["motion"], "b2": c["b2"], "t_start": t_scene, "t_end": idx / FPS}
        if cue != "normal":
            sc.update(motion_window=[to_new(c["t_start"]), to_new(c["t_end"])])
            if "t_contact_start" in c:
                sc.update(contact_window=[to_new(c["t_contact_start"]), to_new(c["t_contact_end"])])
        if flag == "upload":
            w = sc.get("contact_window") or sc.get("motion_window") or [sc["t_start"], sc["t_end"]]
            sc["upload_at"] = (w[0] + w[1]) / 2
            uploads.append(sc["upload_at"])
        scenes.append(sc)
    writer.release()
    with open(out / "video.frames.csv", "w", newline="") as f:
        csv.writer(f).writerows([("frame_idx", "ts"), *rows])
    (out / "video.meta.json").write_text(json.dumps(
        {"source": "file (team B2 recordings)", "pipeline_delay_s_subtracted": 0.0,
         "note": "timestamps = frame index / 30 fps; no camera pipeline"}, indent=1) + "\n")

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
    (out / "session.json").write_text(json.dumps({"scenes": scenes, "uploads_at": uploads, "packets": meta,
                                                  "real_session": Path(a.real_session).name}, indent=1) + "\n")
    overlay = {"capture": {"allowed_macs": [DEMO_MAC]},
               "vision": {"seats": seats, "camera": {"pipeline_delay_s": 0.0}},
               "fusion": {"pre_s": 0.0, "post_s": 0.0}}
    head = ("# OFFLINE B2 DEMO overlay generated by tools/make_b2_demo.py -- not for the live system.\n"
            "# capture.allowed_macs: the board's team MAC rewritten to a synthetic address; the bursts are REAL\n"
            f"#   board-dongle captures re-timed into the scenes (DEMO COMPOSITE, {a.real_window} s of context).\n"
            "# vision.seats: the actor seat of these recordings (configs/b2_actor_seat.yaml).\n"
            "# DEMO-ONLY (not measured): camera.pipeline_delay_s 0 (file replay); fusion.pre_s/post_s 0 = uploads\n"
            "#   placed inside the behaviour by construction (one clock). Real values need the board camera.\n")
    (out / "session.yaml").write_text(head + yaml.safe_dump(overlay, sort_keys=False))
    print(json.dumps({"scenes": [(s["scene"], s["motion"], round(s["t_start"], 1), round(s["t_end"], 1),
                                  round(s.get("upload_at", -1), 2)) for s in scenes],
                      "frames": idx, "packets": meta["frames"]}, indent=1))


if __name__ == "__main__":
    main()
