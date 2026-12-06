"""Per-stage latency recording (milliseconds).

    lat = LatencyLog()
    with lat.stage("pose.inference"):
        ...
    lat.summary()            # {stage: {n, median_ms, p90_ms, mean_ms, max_ms}}
    lat.dump_csv(path)       # seq, stage, ms, t (wall clock at the end of the stage)

Long live sessions call stream_to(path) first: rows then go to the file as they are recorded instead of being kept,
and only one float per sample stays in memory (for the summary), so an exam-length run does not grow by the log.
"""
from __future__ import annotations

import csv
import time
from array import array
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

import numpy as np

HEADER = ["seq", "stage", "ms", "t"]


class LatencyLog:
    def __init__(self) -> None:
        self.samples: dict[str, array] = defaultdict(lambda: array("d"))
        self.rows: list[tuple[int, str, float, float]] = []
        self._seq = 0
        self._file = self._writer = None
        self._path: Path | None = None

    def stream_to(self, path: str | Path) -> None:
        self._path = Path(path)
        self._file = open(self._path, "w", newline="")
        self._writer = csv.writer(self._file)
        self._writer.writerow(HEADER)
        self._writer.writerows((s, n, f"{ms:.4f}", f"{t:.6f}") for s, n, ms, t in self.rows)
        self.rows = []

    @contextmanager
    def stage(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, (time.perf_counter() - t0) * 1e3)

    def add(self, name: str, ms: float) -> None:
        self.samples[name].append(ms)
        row = (self._seq, name, ms, time.time())
        if self._writer is not None:
            self._writer.writerow((row[0], name, f"{ms:.4f}", f"{row[3]:.6f}"))
        else:
            self.rows.append(row)
        self._seq += 1

    def summary(self) -> dict[str, dict[str, float]]:
        out = {}
        for name, xs in self.samples.items():
            a = np.frombuffer(xs, dtype=np.float64) if len(xs) else np.zeros(0)
            if not a.size:
                continue
            out[name] = {
                "n": int(a.size),
                "median_ms": float(np.median(a)),
                "p90_ms": float(np.percentile(a, 90)),
                "mean_ms": float(a.mean()),
                "max_ms": float(a.max()),
            }
        return out

    def dump_csv(self, path: str | Path) -> None:
        if self._file is not None and self._path is not None and Path(path).resolve() == self._path.resolve():
            self._file.close()
            self._file = self._writer = None
            return
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(HEADER)
            w.writerows((s, n, f"{ms:.4f}", f"{t:.6f}") for s, n, ms, t in self.rows)

    def format_summary(self) -> str:
        lines = [f"{'stage':32s} {'n':>6s} {'median':>9s} {'p90':>9s} {'max':>9s}  (ms)"]
        for name, s in sorted(self.summary().items()):
            lines.append(f"{name:32s} {s['n']:6d} {s['median_ms']:9.2f} {s['p90_ms']:9.2f} {s['max_ms']:9.2f}")
        return "\n".join(lines)
