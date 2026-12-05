"""Fit and evaluate the B2 glasses_touch rule on the team's B2 recordings, leaving one session out.

    python -m tools.b2_eval --poses data/derived/b2/poses_onnx [--write-config configs/b2_derived.yaml]

Rule (vision/action.py, docs/behavior_definitions.md B2), per pose sample in shoulder-width units:
    glasses_touch  <=>  min_wrist_to_nose < A  and  max_wrist_height > B
then TemporalSegmenter(min_duration_s, max_gap_s): an event is a run of rule samples whose gaps are <= max_gap_s,
kept if it lasts >= min_duration_s. Everything is set from the training sessions only:
  max_gap_s        longest interval between consecutive samples with both features present inside the reviewed
                   contact windows (configs/default.yaml: "longest keypoint dropout inside labeled behavior intervals")
  A, B, min_dur    grid search maximizing Youden's J = recall - false-unit rate (ties: fewer false events):
                     recall      B2 motion clips (tools/b2_data.B2_MOTION) with an event overlapping the reviewed
                                 motion window
                     false units chin_rest clips with any event, every motion clip whose part outside the
                                 window holds an event, and every 7 s piece of the training sessions' background
                                 recordings holding an event (7 s = one cue: ready 2 + action 3 + rest 2 s,
                                 session.json), so natural exam activity counts as much as a cue
                   grid: A at the 2nd..98th percentiles of the training samples, B at the 10th..90th (and
                   "no condition"),
                   min_dur 0..3 s (the cue's action time) in steps of the 0.1 s sampling period.
Held-out session: the same counts per motion, and its background recording (10 min of reading/writing, not
labeled: natural touches of the glasses would be true B2): events per hour and a still of each event in
data/derived/b2/review/ for inspection.
s01 (unreviewed, different camera) is scored with the final fit: B2 clips with any event, chin_rest clips with any.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from common.config import REPO_ROOT, load_config
from tools.b2_data import OUT, load_clips
from vision.action import RuleFrameClassifier, TemporalSegmenter, pose_features

LABELED = ("s02", "s03", "s04")
UNIT_S = 7.0          # source: one cue of the recording protocol, ready 2 + action 3 + rest 2 s (session.json cue)
MIN_DUR_GRID = np.round(np.arange(0, 3.01, 0.1), 1)   # source: step = sampling period of the extraction (stride 3
#   at 30 fps); upper end = the 3 s action time of a cue (session.json cue.action_s)


def load_take(poses: Path, c: dict, kpt_conf: float) -> dict | None:
    p = poses / f"{c['session']}_{c['cue']}.npz"
    if not p.exists():
        return None
    d = np.load(p)
    f = [pose_features(k, kpt_conf) for k in d["kpts"]]
    return dict(c, ts=d["ts"], m2n=np.array([x["min_wrist_to_nose"] for x in f]),
                wh=np.array([x["max_wrist_height"] for x in f]), present=np.isfinite(d["kpts"][:, 0, 0]))


def runs(ts: np.ndarray, hit: np.ndarray, min_dur: float, max_gap: float) -> list[tuple[float, float]]:
    """Events of TemporalSegmenter for one seat: they depend only on the rule samples' times."""
    t = ts[hit]
    if t.size == 0:
        return []
    cut = np.flatnonzero(np.diff(t) > max_gap)
    starts, ends = t[np.r_[0, cut + 1]], t[np.r_[cut, t.size - 1]]
    keep = ends - starts >= min_dur
    return list(zip(starts[keep], ends[keep]))


def hits(c: dict, a: float, b: float) -> np.ndarray:
    with np.errstate(invalid="ignore"):
        return (c["m2n"] < a) & (c["wh"] > b)


def bg_units(c: dict, a: float, b: float, min_dur: float, max_gap: float) -> tuple[int, int, int]:
    """Background recording cut into UNIT_S pieces: (pieces with an event, pieces, events)."""
    ev = runs(c["ts"], hits(c, a, b), min_dur, max_gap)
    n = int(np.ceil((c["ts"][-1] - c["ts"][0]) / UNIT_S))
    hit = set()
    for s, e in ev:
        hit.update(range(int((s - c["ts"][0]) // UNIT_S), int((e - c["ts"][0]) // UNIT_S) + 1))
    return len(hit), n, len(ev)


def score(clips: list[dict], a: float, b: float, min_dur: float, max_gap: float, bg: tuple = ()) -> dict:
    tp = n_pos = false_units = n_false_units = false_events = 0
    for c in bg:
        u, n, e = bg_units(c, a, b, min_dur, max_gap)
        false_units, n_false_units, false_events = false_units + u, n_false_units + n, false_events + e
    per_motion = defaultdict(lambda: [0, 0, 0])            # motion -> [clips, detected (B2) / false (chin), false rest]
    for c in clips:
        ev = runs(c["ts"], hits(c, a, b), min_dur, max_gap)
        m = per_motion[c["motion"]]
        m[0] += 1
        if c["b2"]:
            inside = [e for e in ev if e[1] >= c["t_start"] and e[0] <= c["t_end"]]
            n_pos += 1
            tp += bool(inside)
            m[1] += bool(inside)
            outside = len(ev) - len(inside)
        else:
            outside = len(ev)                              # chin_rest: any event is false
            m[1] += bool(ev)
        n_false_units += 1
        false_units += bool(outside)
        false_events += outside
        m[2] += bool(outside) if c["b2"] else 0
    recall = tp / n_pos if n_pos else float("nan")
    fur = false_units / n_false_units if n_false_units else float("nan")
    return {"recall": recall, "false_unit_rate": fur, "J": recall - fur, "tp": tp, "positives": n_pos,
            "false_units": false_units, "units": n_false_units, "false_events": false_events,
            "per_motion": {k: dict(zip(("clips", "detected_or_false", "false_rest"), v)) for k, v in per_motion.items()}}


def max_gap_of(clips: list[dict]) -> float:
    g = 0.0
    for c in clips:
        if c["b2"] and "t_contact_start" in c:
            w = (c["ts"] >= c["t_contact_start"]) & (c["ts"] <= c["t_contact_end"])
            t = c["ts"][w & np.isfinite(c["m2n"]) & np.isfinite(c["wh"])]
            if t.size > 1:
                g = max(g, float(np.diff(t).max()))
    return g


def fit(clips: list[dict], bg: list[dict]) -> dict:
    max_gap = max_gap_of(clips)
    m2n = np.concatenate([c["m2n"] for c in clips])
    wh = np.concatenate([c["wh"] for c in clips])
    q = np.linspace(0.02, 0.98, 49)
    A = np.unique(np.quantile(m2n[np.isfinite(m2n)], q))
    B = np.r_[-np.inf, np.unique(np.quantile(wh[np.isfinite(wh)], np.linspace(0.1, 0.9, 9)))]
    best = None
    for a in A:
        for b in B:
            for md in MIN_DUR_GRID:
                s = score(clips, a, b, md, max_gap, bg)
                key = (s["J"], -s["false_events"])
                if best is None or key > best[0]:
                    best = (key, {"A": float(a), "B": float(b), "min_duration_s": float(md), "max_gap_s": max_gap})
    return best[1]


def check_equivalence(c: dict, p: dict, kpt_conf: float) -> bool:
    """The vectorized runs() against vision/action.py on one clip (the code the live pipeline runs)."""
    clf = RuleFrameClassifier({"glasses_touch": [{"feature": "min_wrist_to_nose", "op": "<", "value": p["A"]},
                                                 {"feature": "max_wrist_height", "op": ">", "value": p["B"]}]})
    seg, ev = TemporalSegmenter(p["min_duration_s"], p["max_gap_s"]), []
    d = np.load(c["_npz"])
    for t, k in zip(d["ts"], d["kpts"]):
        if np.isfinite(k[0, 0]):
            ev += seg.update("S1", float(t), clf(pose_features(k, kpt_conf)))
        ev += seg.advance(float(t))
    ev += seg.flush()
    mine = runs(c["ts"], hits(c, p["A"], p["B"]), p["min_duration_s"], p["max_gap_s"])
    return [(e.t_start, e.t_end) for e in ev] == [(float(s), float(e)) for s, e in mine]


def background(clips: list[dict], p: dict) -> dict:
    out = {"duration_s": 0.0, "events": []}
    for c in clips:
        out["duration_s"] += float(c["ts"][-1] - c["ts"][0])
        for s, e in runs(c["ts"], hits(c, p["A"], p["B"]), p["min_duration_s"], p["max_gap_s"]):
            out["events"].append({"session": c["session"], "take": c["take"], "t_start": float(s), "t_end": float(e),
                                  "offset_s": round(float(s - c["ts"][0]), 1)})
    out["per_hour"] = len(out["events"]) / out["duration_s"] * 3600 if out["duration_s"] else float("nan")
    return out


def review_stills(events: list[dict], dst: Path, tag: str) -> None:
    import cv2
    from tools.b2_data import RAW, read_ts
    dst.mkdir(parents=True, exist_ok=True)
    for i, e in enumerate(events):
        ts = read_ts(RAW / e["take"] / "capture.frames.csv")
        f = int(np.argmin(np.abs(ts - (e["t_start"] + e["t_end"]) / 2)))
        cap = cv2.VideoCapture(str(RAW / e["take"] / "capture.mp4"))
        cap.set(cv2.CAP_PROP_POS_FRAMES, f)
        ok, img = cap.read()
        cap.release()
        if ok:
            cv2.imwrite(str(dst / f"{tag}_{i:02d}_{e['session']}_{e['offset_s']}s.jpg"), cv2.resize(img, (960, 540)))


def compare(ref: Path, other: Path, params: dict, kpt_conf: float) -> dict:
    """The fitted rule on two pose extractions of the same takes (e.g. PC fp32 vs board NPU): per-sample
    min_wrist_to_nose, clip-level outcomes, background events. Only takes present in both are used."""
    out = {"A": params["A"], "m2n_cpu": [], "m2n_npu": [], "cpu": Counter(), "npu": Counter(), "clips_same": 0,
           "clips": 0, "takes": []}
    for c in load_clips():
        if c.get("status") != "complete" or c["session"] not in LABELED:
            continue
        if c["role"] == "motion" and c.get("review") != "approved":
            continue
        ta, tb = load_take(ref, c, kpt_conf), load_take(other, c, kpt_conf)
        if ta is None or tb is None:
            continue
        if not np.array_equal(ta["ts"], tb["ts"]):
            raise SystemExit(f"{c['session']}/{c['cue']}: the two extractions sampled different frames")
        ok = np.isfinite(ta["m2n"]) & np.isfinite(tb["m2n"])
        out["m2n_cpu"] += ta["m2n"][ok].round(4).tolist()
        out["m2n_npu"] += tb["m2n"][ok].round(4).tolist()
        out["takes"].append(f"{c['session']}/{c['cue']}")
        res = []
        for key, t in (("cpu", ta), ("npu", tb)):
            ev = runs(t["ts"], hits(t, params["A"], params["B"]), params["min_duration_s"], params["max_gap_s"])
            if c["role"] == "background":
                out[key]["bg_events"] += len(ev)
                out[key]["bg_s"] += float(t["ts"][-1] - t["ts"][0])
                res.append(len(ev))
                continue
            inside = [e for e in ev if e[1] >= c["t_start"] and e[0] <= c["t_end"]]
            if c["b2"]:
                out[key]["positives"] += 1
                out[key]["tp"] += bool(inside)
                out[key]["rest_false"] += len(ev) > len(inside)
            else:
                out[key]["chin"] += 1
                out[key]["chin_false"] += bool(ev)
            res.append((bool(inside), len(ev) - len(inside)))
        if c["role"] == "motion":
            out["clips"] += 1
            out["clips_same"] += res[0] == res[1]
    d = np.abs(np.asarray(out["m2n_cpu"]) - np.asarray(out["m2n_npu"]))
    out["m2n_absdiff_median"] = float(np.median(d)) if d.size else float("nan")
    out["m2n_absdiff_p90"] = float(np.percentile(d, 90)) if d.size else float("nan")
    out["event_match"] = f"{out['clips_same']}/{out['clips']} clips"
    out["cpu"], out["npu"] = dict(out["cpu"]), dict(out["npu"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--poses", required=True)
    ap.add_argument("--write-config")
    ap.add_argument("--stills", action="store_true", help="save a frame of every background event for review")
    ap.add_argument("--against", help="second pose extraction (e.g. board NPU): score the fitted rule (eval.json "
                                      "final) on both and write <against>/compare.json")
    a = ap.parse_args()
    poses = Path(a.poses)
    if a.against:
        kpt_conf = float(load_config()["vision"]["pose"]["kpt_conf"])
        final = json.load(open(poses / "eval.json"))["final"]
        r = compare(poses, Path(a.against), final, kpt_conf)
        (Path(a.against) / "compare.json").write_text(json.dumps(r, default=float))
        print({k: r[k] for k in ("cpu", "npu", "event_match", "m2n_absdiff_median", "m2n_absdiff_p90")},
              len(r["takes"]), "takes")
        return
    kpt_conf = float(load_config()["vision"]["pose"]["kpt_conf"])
    data = []
    for c in load_clips():
        if c.get("status") != "complete" or c["role"] == "motion" and c["session"] in LABELED and c.get("review") != "approved":
            continue
        t = load_take(poses, c, kpt_conf)
        if t is not None:
            t["_npz"] = str(poses / f"{c['session']}_{c['cue']}.npz")
            data.append(t)
    motion = [c for c in data if c["role"] == "motion" and c["session"] in LABELED]
    bg = [c for c in data if c["role"] == "background"]
    report = {"poses": str(poses), "folds": {}}
    tot = Counter()
    for held in LABELED:
        p = fit([c for c in motion if c["session"] != held], [c for c in bg if c["session"] != held])
        test = [c for c in motion if c["session"] == held]
        s = score(test, p["A"], p["B"], p["min_duration_s"], p["max_gap_s"])
        b = background([c for c in bg if c["session"] == held], p)
        report["folds"][held] = {"params": p, "test": s, "background": b}
        tot.update(tp=s["tp"], positives=s["positives"], false_units=s["false_units"], units=s["units"],
                   bg_events=len(b["events"]), bg_s=b["duration_s"])
        print(f"held out {held}: A={p['A']:.3f} B={p['B']:.3f} min_dur={p['min_duration_s']} max_gap={p['max_gap_s']:.3f}"
              f" | recall {s['tp']}/{s['positives']}, false units {s['false_units']}/{s['units']}"
              f" | background {len(b['events'])} events in {b['duration_s'] / 60:.1f} min")
        for m, v in sorted(s["per_motion"].items()):
            print(f"    {m:15s} {v}")
        if a.stills and b["events"]:
            review_stills(b["events"], OUT / "review", f"bg_heldout_{held}")
    report["total"] = {"recall": tot["tp"] / tot["positives"], "tp": tot["tp"], "positives": tot["positives"],
                       "false_units": tot["false_units"], "units": tot["units"], "background_events": tot["bg_events"],
                       "background_per_hour": tot["bg_events"] / tot["bg_s"] * 3600}
    print("LOSO total:", report["total"])
    final = fit(motion, [c for c in bg if c["session"] in LABELED])
    report["final"] = final
    s01 = [c for c in data if c["session"] == "s01" and c["role"] == "motion"]
    if s01:
        det = Counter()
        for c in s01:
            ev = runs(c["ts"], hits(c, final["A"], final["B"]), final["min_duration_s"], final["max_gap_s"])
            det[(c["motion"], c["b2"], bool(ev))] += 1
        report["s01"] = {f"{m}|b2={b2}|event={e}": n for (m, b2, e), n in sorted(det.items())}
        print("s01 (unreviewed, other camera), final fit:", report["s01"])
    eq = [check_equivalence(c, final, kpt_conf) for c in motion[:20]]
    report["equivalence_with_vision_action"] = f"{sum(eq)}/{len(eq)} clips identical"
    print("final fit on", LABELED, final, "| vision/action.py equivalence:", report["equivalence_with_vision_action"])
    (poses / "eval.json").write_text(json.dumps(report, indent=1, default=float))
    if a.write_config:
        write_config(Path(a.write_config), final, report, poses)


def write_config(path: Path, p: dict, report: dict, poses: Path) -> None:
    t = report["total"]
    src = (f"tools/b2_eval.py fit on {', '.join(LABELED)} ({poses.name}); leave-one-session-out recall "
           f"{t['tp']}/{t['positives']}, false units {t['false_units']}/{t['units']}, background "
           f"{t['background_per_hour']:.1f}/h (docs/b2_dataset.md)")
    path.write_text(f"""# B2 glasses_touch rule fitted on the team's B2 recordings. Generated by tools/b2_eval.py --write-config.
vision:
  action:
    classifier: rule
    min_duration_s: {p['min_duration_s']}   # source: {src}
    max_gap_s: {p['max_gap_s']:.4f}         # source: longest interval between pose samples with both features inside
                                            #   the reviewed contact windows (s02-s04, 10 Hz extraction)
    behaviors:
      glasses_touch:   # docs/behavior_definitions.md B2
        - {{feature: min_wrist_to_nose, op: "<", value: {p['A']:.4f}}}   # source: same fit
""" + ("" if np.isinf(p["B"]) else
       f"        - {{feature: max_wrist_height, op: \">\", value: {p['B']:.4f}}}   # source: same fit\n"))
    # B = -inf: the fit kept no wrist-height condition (max_wrist_height is present whenever min_wrist_to_nose is)
    print("wrote", path)


if __name__ == "__main__":
    main()
