"""Ground truth for a remote-device run (tools/remote_session.sh + tools/remote_uploads.sh), on the board clock.

    python -m tools.remote_labels --run data/runs/<name> --client-log <plan dir>/client_log.tsv
    -> <run>/session/uploads.labels.jsonl, <run>/session/background.jsonl, <run>/session/clock.json

Uploads: the upload server's receive interval (board clock, <run>/server_log.jsonl), matched in order to the client's
successful uploads. Background activities (page loads, pings, idle) only exist in the client log (device clock): they
are mapped with board = a + b * device, fitted on the upload pairs (client start -> server receive start) by the
Theil-Sen estimator (median of pairwise slopes, then median intercept), which ignores the few uploads whose connection
took seconds to set up. A clock that is not NTP-synced drifts: spark3 ran 0.53 ms/s fast on 2026-12-03, i.e. 0.4 s over
a 13-minute session, so one constant offset is not enough. The fit residuals are reported (connection setup, ~ms).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def read_client(path: Path) -> list[dict]:
    out = []
    for line in path.read_text().splitlines():
        f = line.split("\t")
        r = {"kind": f[0], "t_start": float(f[1]), "t_end": float(f[2]), "bytes": int(float(f[3]))}
        if f[0] == "upload":
            r.update(resolution=f[4], seq=int(f[5]), status=int(f[6]))
        out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--client-log", required=True)
    a = ap.parse_args()
    run = Path(a.run)
    server = [json.loads(line) for line in open(run / "server_log.jsonl")]
    client = read_client(Path(a.client_log))
    ups = [r for r in client if r["kind"] == "upload" and r["status"] == 200]
    if len(ups) != len(server):
        raise SystemExit(f"{len(ups)} successful client uploads but {len(server)} server receptions")
    for u, s in zip(ups, server):
        if u["bytes"] != s["bytes"]:
            raise SystemExit(f"upload {u['seq']}: client sent {u['bytes']} B, server got {s['bytes']} B")
    x = np.array([u["t_start"] for u in ups])
    y = np.array([s["t_recv_start"] for s in server])
    i, j = np.triu_indices(len(x), 1)
    keep = x[j] != x[i]
    b = float(np.median((y[j] - y[i])[keep] / (x[j] - x[i])[keep])) if keep.any() else 1.0
    a = float(np.median(y - b * (x - x[0]))) - b * x[0]           # board = a + b * device
    resid = y - (a + b * x)
    to_board = lambda t: a + b * t                                  # noqa: E731
    out = run / "session"
    out.mkdir(exist_ok=True)
    with open(out / "uploads.labels.jsonl", "w") as f:
        for u, s in zip(ups, server):
            f.write(json.dumps({"kind": "upload", "seq": u["seq"], "t_start": s["t_recv_start"],
                                "t_end": s["t_recv_end"], "bytes": s["bytes"], "resolution": u["resolution"]}) + "\n")
    with open(out / "background.jsonl", "w") as f:
        for r in client:
            if r["kind"] != "upload":
                f.write(json.dumps({**r, "t_start": to_board(r["t_start"]), "t_end": to_board(r["t_end"])}) + "\n")
    med = float(np.median(resid))
    clock = {"board_minus_device_at_first_upload_s": float(to_board(x[0]) - x[0]), "rate_ppm": (b - 1.0) * 1e6,
             "residual_median_s": med, "residual_mad_s": float(np.median(np.abs(resid - med))),
             "residual_max_abs_s": float(np.abs(resid).max()), "n": int(x.size),
             "note": "uploads: server receive interval (board clock); background: board = a + b * device (Theil-Sen)"}
    (out / "clock.json").write_text(json.dumps(clock, indent=1) + "\n")
    print(f"{len(ups)} uploads, {sum(r['kind'] != 'upload' for r in client)} background activities; board - device "
          f"{clock['board_minus_device_at_first_upload_s']:+.3f} s at the first upload, drift {clock['rate_ppm']:+.0f} ppm, "
          f"fit residual median {1e3 * med:.1f} ms (MAD {1e3 * clock['residual_mad_s']:.1f} ms, "
          f"max {1e3 * clock['residual_max_abs_s']:.0f} ms)")


if __name__ == "__main__":
    main()
