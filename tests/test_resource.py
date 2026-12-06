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
