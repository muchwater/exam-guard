"""Resource measurement helpers: streamed latency log, thermal settling fit."""
import csv

import numpy as np

from common.profiling import LatencyLog
from tools.resource_monitor import thermal_settling


def test_latency_stream_keeps_rows_out_of_memory(tmp_path):
    lat = LatencyLog()
    lat.add("a", 1.0)                       # recorded before streaming starts: written out too
    lat.stream_to(tmp_path / "latency.csv")
    for i in range(5):
        lat.add("b", float(i))
    assert lat.rows == []
    lat.dump_csv(tmp_path / "latency.csv")
    rows = list(csv.DictReader(open(tmp_path / "latency.csv")))
    assert [r["stage"] for r in rows] == ["a"] + ["b"] * 5
    assert all(float(r["t"]) > 1e9 for r in rows)
    assert lat.summary()["b"]["n"] == 5 and lat.summary()["b"]["median_ms"] == 2.0


def test_thermal_settling_recovers_tau():
    t = np.arange(4800.0)
    y = 70 - 20 * np.exp(-t / 600.0) + np.random.default_rng(0).normal(0, 0.2, t.size)
    r = thermal_settling(t, np.round(y, 1))
    assert abs(r["tau_s"] - 600) / 600 < 0.1
    assert abs(r["t_inf_c"] - 70) < 0.5
    assert r["verdict"].startswith("settled")


def test_thermal_settling_flat():
    t = np.arange(3000.0)
    y = np.full(t.size, 49.6)
    y[::7] = 50.0
    assert thermal_settling(t, y)["verdict"].startswith("flat")


def test_parse_jobs():
    import json
    from tools.resource_monitor import JOB_DONE, JOB_RESOURCES, JOB_STARTING, parse_jobs
    def ev(t, mid, unit, **kw):
        return json.dumps({"__REALTIME_TIMESTAMP": str(int(t * 1e6)), "MESSAGE_ID": mid, "UNIT": unit, **kw})
    lines = [ev(100, JOB_STARTING, "apt-daily.service"), ev(101, JOB_STARTING, "session-3.scope"),
             ev(120, JOB_RESOURCES, "apt-daily.service", CPU_USAGE_NSEC="16700000000"),
             ev(122, JOB_DONE, "apt-daily.service"), "not json"]
    jobs = parse_jobs(lines)
    assert jobs == [{"unit": "apt-daily.service", "t_start": 100.0, "t_end": 122.0, "cpu_s": 16.7}]


def test_qr_offset_fix(tmp_path):
    """Frames drawn with drifting per-batch offsets are re-referenced to the min-RTT offset."""
    import csv
    import json
    import subprocess
    import sys
    run = tmp_path
    true_off, delay = 120.0, 0.1                       # board - laptop (ms); camera delay (s)
    batches = [(1000.0 + 5000 * k, true_off + e, r) for k, (e, r) in enumerate([(20, 110), (-5, 52), (15, 100)])]
    with open(run / "clock_offset_browser.jsonl", "w") as f:
        for lap, off, rtt in batches:
            f.write(json.dumps({"laptop_ms": lap, "board_minus_laptop_ms": off, "rtt_ms": rtt, "page": "/clock"}) + "\n")
    rows = []
    for i in range(30):
        lap_draw = 1500.0 + 500 * i                     # laptop time of the draw (ms)
        k = max(j for j, b in enumerate(batches) if b[0] <= lap_draw)
        shown = (lap_draw + batches[k][1]) / 1e3          # what the QR says (board estimate, s)
        ts = (lap_draw + true_off) / 1e3 + delay          # true board time of the frame
        rows.append({"frame": i, "ts": ts, "shown": shown, "delay_s": ts - shown})
    with open(run / "camera_delay.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["frame", "ts", "shown", "delay_s"])
        w.writeheader()
        w.writerows(rows)
    subprocess.run([sys.executable, "-m", "tools.qr_offset_fix", "--run", str(run), "--out", str(run / "fix.json")],
                   check=True, capture_output=True)
    res = json.loads((run / "fix.json").read_text())
    assert res["offset_rtt_ms"] == 52
    assert abs(res["delay_ms"]["median"] - (delay * 1e3 + 5)) < 0.5     # best offset 5 ms low -> delay 5 ms high
    assert res["delay_ms"]["max"] - res["delay_ms"]["min"] < 0.5        # the batch-to-batch scatter is gone
