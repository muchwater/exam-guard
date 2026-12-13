"""End-to-end alert delay and the fusion window from paired trials (a team member does B2 while an upload runs).

    python -m tools.alert_latency --run data/runs/<name> --uploads <run>/server_log.jsonl \
        --b2 <b2 labels.jsonl> [--b2-offset <s>] --out <run>/alert_latency.json

Ground truth, all on the board clock:
  uploads  the upload server's receive interval (tools/remote_session.sh writes <run>/server_log.jsonl:
           t_recv_start, t_recv_end) or a uploads.labels.jsonl (t_start, t_end)
  b2       one {"t_start", "t_end"} line per B2 action (tools/cue_player.py output, or frame annotation of
           <run>/video.mp4); --b2-offset = labelling host clock - board clock (tools/clock_offset.py), 0 if annotated
A trial = one B2 action paired with the upload that overlaps it or starts nearest to it.
Per trial:
  alert delay   = host time the alert was emitted (alerts_wall.csv) - max(B2 end, upload end)   [the instruction's
                  definition: alert time - end of whichever of the two events ended later]
  window lags   = detected upload start - detected B2 end (post_s must cover it) and detected B2 start - detected
                  upload end (pre_s must cover it), from behavior_detect.csv / net_detect.csv (the times fusion uses)
Reported as median, p90, max over the trials; a trial without an alert counts as a miss (its lags are still used if
both events were detected, which is what the window must cover).
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np


def _jsonl(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def _csv(p: Path) -> list[dict]:
    return [{k: (float(v) if k.startswith("t") or k.endswith("_s") or "_t_" in k else v) for k, v in r.items()}
            for r in csv.DictReader(open(p))] if p.exists() else []


def _iv(r: dict) -> tuple[float, float]:
    if "t_recv_start" in r:
        return float(r["t_recv_start"]), float(r["t_recv_end"])
    return float(r["t_start"]), float(r["t_end"])


def _overlap_or_gap(a: tuple[float, float], b: tuple[float, float]) -> float:
    """0 if the intervals overlap, else the gap between them (s)."""
    return max(0.0, max(a[0], b[0]) - min(a[1], b[1]))


def _dist(x: list[float]) -> dict:
    a = np.asarray(x, float)
    if not a.size:
        return {"n": 0}
    return {"n": int(a.size), "median_ms": round(float(np.median(a)) * 1e3, 1),
            "p90_ms": round(float(np.percentile(a, 90)) * 1e3, 1), "max_ms": round(float(a.max()) * 1e3, 1),
            "min_ms": round(float(a.min()) * 1e3, 1)}


def evaluate(run: Path, uploads: list[tuple[float, float]], b2: list[tuple[float, float]], max_pair_gap_s: float) -> dict:
    beh = _csv(run / "behavior_detect.csv")
    net = _csv(run / "net_detect.csv")
    alerts = _csv(run / "alerts_wall.csv")
    trials = []
    for gb in b2:
        up = min(uploads, key=lambda u: (_overlap_or_gap(gb, u), abs(u[0] - gb[0])), default=None)
        if up is None or _overlap_or_gap(gb, up) > max_pair_gap_s:
            trials.append({"b2": gb, "upload": None, "note": "no upload near this B2 action"})
            continue
        db = [b for b in beh if _overlap_or_gap((b["t_start"], b["t_end"]), gb) == 0.0]
        dn = [n for n in net if _overlap_or_gap((n["t_start"], n["t_end"]), up) == 0.0]
        al = [x for x in alerts if _overlap_or_gap((x["beh_t_start"], x["beh_t_end"]), gb) == 0.0
              and _overlap_or_gap((x["net_t_start"], x["net_t_end"]), up) == 0.0]
        t = {"b2": gb, "upload": up, "behavior_detected": bool(db), "upload_detected": bool(dn), "alert": bool(al)}
        if al:
            t["alert_delay_s"] = min(x["t_emitted"] for x in al) - max(gb[1], up[1])
        if db:
            t["behavior_detect_delay_s"] = db[0]["t_known"] - db[0]["t_end"]
        if dn:
            t["net_detect_delay_s"] = dn[0]["t_known"] - dn[0]["t_end"]
        if db and dn:
            b, n = db[0], dn[0]
            t["lag_post_s"] = n["t_start"] - b["t_end"]          # > 0: upload started after the motion ended
            t["lag_pre_s"] = b["t_start"] - n["t_end"]           # > 0: motion started after the upload ended
        trials.append(t)
    paired = [t for t in trials if t.get("upload")]
    return {
        "trials": len(b2), "paired": len(paired), "alerts": sum(t["alert"] for t in paired),
        "behavior_detected": sum(t["behavior_detected"] for t in paired),
        "upload_detected": sum(t["upload_detected"] for t in paired),
        "alert_delay": _dist([t["alert_delay_s"] for t in paired if "alert_delay_s" in t]),
        "lag_post": _dist([t["lag_post_s"] for t in paired if "lag_post_s" in t]),
        "lag_pre": _dist([t["lag_pre_s"] for t in paired if "lag_pre_s" in t]),
        "behavior_detect_delay": _dist([t["behavior_detect_delay_s"] for t in paired if "behavior_detect_delay_s" in t]),
        "net_detect_delay": _dist([t["net_detect_delay_s"] for t in paired if "net_detect_delay_s" in t]),
        "per_trial": trials,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--uploads", required=True)
    ap.add_argument("--b2", required=True)
    ap.add_argument("--b2-offset", type=float, default=0.0, help="labelling host clock - board clock, s")
    ap.add_argument("--max-pair-gap", type=float, default=10.0,
                    help="largest B2-upload gap still paired, s (protocol choice: trials are spaced more than twice "
                         "this apart, so a B2 action cannot pair with the next trial's upload)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    ups = [_iv(r) for r in _jsonl(Path(a.uploads))]
    b2 = [(_iv(r)[0] - a.b2_offset, _iv(r)[1] - a.b2_offset) for r in _jsonl(Path(a.b2))]
    res = evaluate(Path(a.run), ups, b2, a.max_pair_gap)
    res["b2_offset_s"] = a.b2_offset
    Path(a.out).write_text(json.dumps(res, indent=1, default=float) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "per_trial"}))


if __name__ == "__main__":
    main()
