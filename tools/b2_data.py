"""B2 (glasses_touch) recordings acted by a team member: index, pose extraction, stills.

    python -m tools.b2_data index                                # -> data/derived/b2/clips.jsonl
    python -m tools.b2_data extract --backend onnx --jobs 8      # -> data/derived/b2/poses_<backend>/<session>_<cue>.npz
    python -m tools.b2_data stills                               # -> data/derived/b2/stills/ (raw frames, as recorded)

Raw layout (recording tool of the teammate, see docs/b2_dataset.md): data/raw/b2/<session>/session.json (cue plan),
take-*/capture.mp4 + capture.frames.csv (frame_idx, ts) + capture.json (cue_id, created_ns, status, frames)
+ review.json (decision, start_frame, end_frame, temple_contact, contact_window_*). The latest take of a cue counts.

Labels follow docs/behavior_definitions.md B2, "the hand rises to the glasses frame / temple area" (user decision
2026-12-05), not the recording's temple_contact field (contact with the temple arm itself): see B2_MOTION.

Privacy: videos stay in data/raw (not in git). Poses are kept only for the person whose shoulder anchor lies in the
actor's seat polygon (configs/b2_actor_seat.yaml); other people in the background are never stored.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

from common.config import REPO_ROOT, load_config

RAW = REPO_ROOT / "data/raw/b2"
OUT = REPO_ROOT / "data/derived/b2"
SEAT_CFG = REPO_ROOT / "configs/b2_actor_seat.yaml"
ACTOR = "S1"

# Motion cue -> B2 under docs/behavior_definitions.md ("hand at the glasses frame / temple area"). None = unlabeled.
B2_MOTION = {
    "single_press": True,     # simulated capture-button press on the temple arm (once)
    "double_press": True,     # ... twice
    "temple_adjust": True,    # adjusting the glasses by the temple arm
    "temple_scratch": True,   # scratching the temple, next to the temple arm
    "bridge_adjust": True,    # pushing the frame up at the nose bridge (front of the frame)
    "eye_rub": True,          # rubbing an eye behind the lens (front of the frame)
    "ear_touch": True,        # touching the ear, where the temple arm rests
    "chin_rest": False,       # hand at the chin, below the frame
    "exam_activity": None,    # 10 min of reading/writing/page turning; may contain natural touches (unlabeled)
}


def read_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def read_ts(p: Path) -> np.ndarray:
    with p.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if [int(r["frame_idx"]) for r in rows] != list(range(len(rows))):
        raise ValueError(f"{p}: frame_idx is not 0..n-1")
    ts = np.array([float(r["ts"]) for r in rows])
    if not (np.diff(ts) > 0).all():
        raise ValueError(f"{p}: timestamps not increasing")
    return ts


def latest_takes(session_dir: Path) -> dict[str, Path]:
    """cue_id -> latest take directory by capture.json created_ns (older takes of a cue are superseded)."""
    best: dict[str, tuple[int, Path]] = {}
    for cj in session_dir.glob("take-*/capture.json"):
        c = read_json(cj)
        if c["cue_id"] not in best or c["created_ns"] > best[c["cue_id"]][0]:
            best[c["cue_id"]] = (c["created_ns"], cj.parent)
    return {k: v[1] for k, v in best.items()}


def index(raw: Path = RAW) -> list[dict]:
    clips = []
    for sdir in sorted(p for p in raw.iterdir() if p.is_dir() and (p / "session.json").exists()):
        plan, takes = read_json(sdir / "session.json"), latest_takes(sdir)
        for cue in plan["cues"]:
            rec = {"session": sdir.name, "cue": cue["id"], "motion": cue["motion"], "scenario": cue["scenario"],
                   "hand": cue["hand"], "b2": B2_MOTION[cue["motion"]],
                   "role": "background" if cue["motion"] == "exam_activity" else "motion"}
            tdir = takes.get(cue["id"])
            if tdir is None:
                clips.append(dict(rec, status="missing"))
                continue
            cap, rv = read_json(tdir / "capture.json"), {}
            if (tdir / "review.json").exists():
                rv = read_json(tdir / "review.json")
            rec.update(take=str(tdir.relative_to(raw)), status=cap["status"], frames=cap["frames"],
                       fps=cap["delivered_fps"], width=cap["width"], height=cap["height"],
                       review=rv.get("decision", "unreviewed"), temple_contact=rv.get("temple_contact"))
            if rv.get("decision") == "approved" and "start_frame" in rv:
                ts = read_ts(tdir / "capture.frames.csv")
                rec.update(t_start=float(ts[rv["start_frame"]]), t_end=float(ts[rv["end_frame"]]),
                           boundaries_approximate=rv.get("boundaries_approximate"))
                if "contact_window_start_frame" in rv:
                    rec.update(t_contact_start=float(ts[rv["contact_window_start_frame"]]),
                               t_contact_end=float(ts[rv["contact_window_end_frame"]]))
            clips.append(rec)
    return clips


# ---- pose extraction (one VisionPipeline per worker process) ----
_PIPE = None


def _init_worker(backend: str, threads: int) -> None:
    global _PIPE
    from vision.pipeline import VisionPipeline
    cfg = load_config(SEAT_CFG)
    cfg["vision"]["pose"].update(backend=backend, cpu_threads=threads)
    _PIPE = VisionPipeline(cfg, with_action=False)


def seats_for(cfg: dict, session: str) -> dict:
    """Actor seat polygon of a session: b2_sessions.<session> overrides vision.seats (camera moved)."""
    return (cfg.get("b2_sessions") or {}).get(session, cfg["vision"]["seats"])


def _extract_one(take: str, seats: dict, stride: int, dst: str) -> tuple[str, int, float]:
    import cv2
    from vision.seats import SeatMap
    _PIPE.seats = SeatMap(seats, _PIPE.kpt_conf)
    tdir = RAW / take
    ts = read_ts(tdir / "capture.frames.csv")
    cap = cv2.VideoCapture(str(tdir / "capture.mp4"))
    times, kpts = [], []
    i = 0
    while i < len(ts):
        if i % stride:
            if not cap.grab():
                break
        else:
            ok, img = cap.read()
            if not ok:
                break
            pf, _ = _PIPE.process(i, float(ts[i]), img)
            actor = next((p for p in pf.persons if p.seat == ACTOR), None)
            times.append(ts[i])
            kpts.append(actor.keypoints if actor is not None else np.full((17, 3), np.nan, np.float32))
        i += 1
    cap.release()
    if i != len(ts):
        raise ValueError(f"{take}: decoded {i} frames, timestamps list {len(ts)}")
    k = np.stack(kpts).astype(np.float32)
    tmp = dst + ".tmp.npz"
    np.savez_compressed(tmp, ts=np.asarray(times), kpts=k)
    os.replace(tmp, dst)
    return take, len(times), float(np.isfinite(k[:, 0, 0]).mean())


def extract(clips: list[dict], backend: str, jobs: int, threads: int, stride: int, out: Path) -> None:
    cfg = load_config(SEAT_CFG)
    v = cfg["vision"]["pose"]
    model = REPO_ROOT / (v["qnn_context"] if backend == "qnn" else v["onnx"])
    meta = {"backend": backend, "model": model.name,
            "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(), "stride": stride,
            "seats": {"default": cfg["vision"]["seats"], **(cfg.get("b2_sessions") or {})}, "kpt_conf": v["kpt_conf"],
            "conf_thres": v["conf_thres"], "iou_thres": v["iou_thres"]}
    out.mkdir(parents=True, exist_ok=True)
    mp = out / "extraction.json"
    if mp.exists() and read_json(mp) != meta:
        raise SystemExit(f"{out} holds a different extraction ({mp}); choose another --out")
    mp.write_text(json.dumps(meta, indent=1))
    todo = [(c["take"], seats_for(cfg, c["session"]), str(out / f"{c['session']}_{c['cue']}.npz")) for c in clips
            if c.get("status") == "complete" and not (out / f"{c['session']}_{c['cue']}.npz").exists()]
    todo.sort(key=lambda t: -next(c["frames"] for c in clips if c.get("take") == t[0]))   # long takes first
    print(f"{len(todo)} takes to extract ({backend}, every {stride} frame(s), {jobs} x {threads} threads)", flush=True)
    with ProcessPoolExecutor(jobs, initializer=_init_worker, initargs=(backend, threads)) as ex:
        futs = [ex.submit(_extract_one, take, seats, stride, dst) for take, seats, dst in todo]
        for n, f in enumerate(as_completed(futs), 1):
            take, k, cov = f.result()
            print(f"[{n}/{len(todo)}] {take}: {k} samples, actor found in {cov:.0%}", flush=True)


# ---- stills for the presentation (raw frames, no post-processing) ----
def stills(clips: list[dict], out: Path, poses: Path | None) -> None:
    import cv2
    from common.events import Person
    from vision.pose import draw
    out.mkdir(parents=True, exist_ok=True)
    seen = set()
    for c in clips:                                    # one approved example per motion, mid contact/motion window
        if c["role"] != "motion" or c.get("review") != "approved" or c["motion"] in seen:
            continue
        seen.add(c["motion"])
        t = (c.get("t_contact_start", c["t_start"]) + c.get("t_contact_end", c["t_end"])) / 2
        ts = read_ts(RAW / c["take"] / "capture.frames.csv")
        i = int(np.argmin(np.abs(ts - t)))
        cap = cv2.VideoCapture(str(RAW / c["take"] / "capture.mp4"))
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, img = cap.read()
        cap.release()
        if not ok:
            continue
        name = f"{c['motion']}_{c['session']}_{c['cue']}_f{i}"
        cv2.imwrite(str(out / f"{name}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        npz = poses / f"{c['session']}_{c['cue']}.npz" if poses else None
        if npz and npz.exists():
            d = np.load(npz)
            j = int(np.argmin(np.abs(d["ts"] - ts[i])))
            if np.isfinite(d["kpts"][j, 0, 0]):
                k = d["kpts"][j]
                ok_k = k[:, 2] >= 0.5
                xy = k[ok_k, :2]
                p = Person(bbox=np.r_[xy.min(0), xy.max(0)].astype(np.float32), score=1.0, keypoints=k, seat=ACTOR)
                draw(img, [p], 0.5)
                cv2.imwrite(str(out / f"{name}_pose.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        print(f"{name}.jpg (B2={c['b2']})")


def load_clips() -> list[dict]:
    return [json.loads(line) for line in open(OUT / "clips.jsonl")]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index")
    e = sub.add_parser("extract")
    e.add_argument("--backend", choices=["onnx", "qnn"], default="onnx")
    e.add_argument("--jobs", type=int, default=4)
    e.add_argument("--threads", type=int, default=2)
    e.add_argument("--stride", type=int, default=3,
                   help="pose every Nth frame; 3 = 10 Hz at the recorded 30 fps (analysis choice, see docs)")
    e.add_argument("--out")
    s = sub.add_parser("stills")
    s.add_argument("--poses", help="pose directory for the overlay copies")
    a = ap.parse_args()
    if a.cmd == "index":
        clips = index()
        OUT.mkdir(parents=True, exist_ok=True)
        with open(OUT / "clips.jsonl", "w") as f:
            for c in clips:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        from collections import Counter
        print(len(clips), "cues;", dict(Counter((c["session"], c["role"], c.get("review", c["status"])) for c in clips)))
    elif a.cmd == "extract":
        extract(load_clips(), a.backend, a.jobs, a.threads, a.stride, Path(a.out) if a.out else OUT / f"poses_{a.backend}")
    else:
        stills(load_clips(), OUT / "stills", Path(a.poses) if a.poses else None)


if __name__ == "__main__":
    main()
