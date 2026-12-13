"""Re-reference the QR clock delays of tools/camera_latency.py to one clock offset (the smallest-round-trip probe).

    python -m tools.qr_offset_fix --run data/runs/<name> [--csv <run>/camera_delay.csv] --out <run>/camera_delay_fixed.json

tools/trial_server.py /clock draws "EG<laptop time + offset>", where the offset is re-estimated every 5 s from the
best of 10 /time probes and logged to <run>/clock_offset_browser.jsonl. Those estimates scatter by up to half their
round trip. Here every decoded frame gets the offset that was in effect when its QR was drawn removed and the single
estimate with the smallest round trip over the whole run put in instead. The remaining error of that offset is at
most half that round trip (NTP-style bound: the one-way delays are unknown but each lies within the round trip).
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--csv", help="per-frame CSV of camera_latency analyze (default <run>/camera_delay.csv)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    run = Path(a.run)
    offs = [json.loads(line) for line in open(run / "clock_offset_browser.jsonl")]
    offs = sorted((o for o in offs if o["page"] == "/clock"), key=lambda o: o["laptop_ms"])
    best = min(offs, key=lambda o: o["rtt_ms"])
    lap = np.array([o["laptop_ms"] for o in offs])
    off = np.array([o["board_minus_laptop_ms"] for o in offs])
    rows = [r for r in csv.DictReader(open(a.csv or run / "camera_delay.csv")) if r["shown"] not in ("", "None")]
    d_raw, d_fix = [], []
    for r in rows:
        shown_ms, ts = float(r["shown"]) * 1e3, float(r["ts"])
        # the batch in effect at draw time: the latest k whose post time is not after the draw's laptop time
        k = next((j for j in range(len(off) - 1, -1, -1) if lap[j] <= shown_ms - off[j]), 0)
        laptop_ms = shown_ms - off[k]
        d_raw.append(ts - shown_ms / 1e3)
        d_fix.append(ts - (laptop_ms + best["board_minus_laptop_ms"]) / 1e3)
    res = {"frames_decoded": len(rows), "offset_used_ms": best["board_minus_laptop_ms"], "offset_rtt_ms": best["rtt_ms"],
           "offset_error_bound_ms": best["rtt_ms"] / 2, "offset_batches": len(offs),
           "offset_batch_spread_ms": float(off.max() - off.min())}
    for name, d in (("delay_as_drawn_ms", d_raw), ("delay_ms", d_fix)):
        x = np.array(d) * 1e3
        res[name] = {k: round(float(v), 1) for k, v in {"median": np.median(x), "p90": np.percentile(x, 90),
                                                        "p99": np.percentile(x, 99), "max": x.max(), "min": x.min(),
                                                        "mean": x.mean()}.items()} if x.size else {}
    res["note"] = ("delay = frame timestamp (board, after the read) - time shown; includes the display's render->light "
                   "lag (one refresh at 60 Hz = 16.7 ms plus panel response), so an upper bound on the camera delay")
    Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res))


if __name__ == "__main__":
    main()
