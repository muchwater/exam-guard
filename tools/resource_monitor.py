"""Board resource use over an exam-length run: CPU per core, process CPU/RSS, SoC temperature, CPU clock, throttling.

    python -m tools.resource_monitor record --out <run>/res --duration 4800 --label b_network \
        --proc live=demo.live --proc tcpdump=tcpdump --proc server=upload_server
    python -m tools.resource_monitor journal <run>/res          # on the board, after the run: OS jobs in the window
    python -m tools.resource_monitor summarize <run>/res [<run>/res ...] [--live <run>] --out summary.json

record samples every --interval seconds (stdlib only, /proc and /sys reads) until --duration passes, <out>/STOP
appears or SIGTERM:
  system.csv  t, cpu_total, cpu0..N (busy % of each core), iowait, mem_used_mb, mem_avail_mb, load1, soc_temp_c,
              temp_<zone> (every *-thermal zone, deg C), freq_cpuN (MHz), smax_policyN (scaling_max_freq, MHz),
              cool_<device> (thermal cooling device cur_state), fan_pwm
  procs.csv   t, name, n, cpu_pct (100 = one core), rss_mb, threads   (one row per --proc name per sample; a process
              belongs to NAME when one of its arguments, or that argument's basename, equals the pattern)
  meta.json   label, start, kernel, CPU policies, zone trip points, cooling devices, process snapshot at start
soc_temp_c = max over the cpu*/cpuss* zones (the CPU subsystem sensors; QCS6490 thermal zone names).
Throttling shows as cool_cpufreq-cpuN > 0 (thermal framework capping a cluster), smax_policyN below its
cpuinfo_max_freq, or cool_cdsp* > 0 (NPU). Power: the board exposes no input power sensor (docs/resource_use.md).

summarize: mean, p95 and max of every metric per run (JSON), the RSS slope of each process (MB/h), the thermal
settling time of soc_temp_c (first-order step-response fit, t95 = 3 tau), and with --live <demo.live run dir> the
time trend of vision.total (latency.csv) and of the network detection delay (net_detect.csv).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import platform
import signal
import subprocess
import time
from pathlib import Path

CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") / 1024
THERMAL = Path("/sys/class/thermal")
CPUFREQ = Path("/sys/devices/system/cpu/cpufreq")
TREND_BIN_S = 300.0     # analysis choice: 5-min bins for time trends (16 bins over an 80-min run)


def _read(p: Path | str) -> str | None:
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return None


def _cpu_times() -> dict[str, tuple[int, int, int]]:
    """{cpu|cpuN: (busy, total, iowait)} jiffies from /proc/stat."""
    out = {}
    for line in open("/proc/stat"):
        if not line.startswith("cpu"):
            break
        f = line.split()
        v = [int(x) for x in f[1:]]
        idle, iowait = v[3], v[4]
        total = sum(v[:8])                                  # user..steal (guest is already in user)
        out[f[0]] = (total - idle - iowait, total, iowait)
    return out


def _zones() -> list[tuple[str, Path]]:
    zs = []
    for z in sorted(THERMAL.glob("thermal_zone*"), key=lambda p: int(p.name[12:])):
        t = _read(z / "type") or z.name
        if t.endswith("-thermal"):                          # temperature sensors (skips battery/BCL level zones)
            zs.append((t[:-8], z / "temp"))
    return zs


def _cooling() -> list[tuple[str, Path, str | None]]:
    cs = []
    for c in sorted(THERMAL.glob("cooling_device*"), key=lambda p: int(p.name[14:])):
        cs.append((_read(c / "type") or c.name, c / "cur_state", _read(c / "max_state")))
    return cs


def _policies() -> list[dict]:
    out = []
    for p in sorted(CPUFREQ.glob("policy*"), key=lambda p: int(p.name[6:])):
        out.append({"policy": p.name, "cpus": _read(p / "related_cpus"), "governor": _read(p / "scaling_governor"),
                    "cpuinfo_min_mhz": int(_read(p / "cpuinfo_min_freq") or 0) / 1e3,
                    "cpuinfo_max_mhz": int(_read(p / "cpuinfo_max_freq") or 0) / 1e3})
    return out


def _trips(zpath: Path) -> list[dict]:
    z = zpath.parent
    out = []
    for tp in sorted(z.glob("trip_point_*_temp")):
        i = tp.name.split("_")[2]
        out.append({"type": _read(z / f"trip_point_{i}_type"), "temp_c": int(_read(tp) or 0) / 1e3})
    return out


class ProcTracker:
    """CPU % and RSS summed over the processes whose command line contains a pattern."""

    def __init__(self, patterns: dict[str, str]):
        self.patterns = patterns
        self.names: dict[int, str | None] = {}              # pid -> matched name (cmdline does not change)
        self.prev: dict[int, int] = {}                      # pid -> utime + stime at the previous sample
        self.boot = time.time() - float(open("/proc/uptime").read().split()[0])
        self.t_prev: float | None = None
        self.me = os.getpid()

    def _match(self, pid: int) -> str | None:
        if pid == self.me:
            return "monitor"
        raw = _read(f"/proc/{pid}/cmdline")
        if not raw:
            return None
        argv = raw.split("\0")
        for name, pat in self.patterns.items():   # whole argument or its basename: `python -m demo.live`, tcpdump,
            if any(x == pat or x.rsplit("/", 1)[-1] == pat for x in argv):   # not a shell whose -c string names it
                return name
        return None

    def sample(self, t: float) -> list[tuple[str, int, float, float, int]]:
        agg = {n: [0, 0.0, 0.0, 0] for n in [*self.patterns, "monitor"]}
        seen = set()
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            pid = int(d)
            if pid not in self.names:
                self.names[pid] = self._match(pid)
            name = self.names[pid]
            if name is None:
                continue
            st = _read(f"/proc/{pid}/stat")
            if st is None:
                continue
            f = st[st.rfind(")") + 2:].split()             # fields after "(comm)", starting at state
            ticks, threads, start, rss = int(f[11]) + int(f[12]), int(f[17]), int(f[19]), int(f[21])
            seen.add(pid)
            p0 = self.prev.get(pid)
            if p0 is None and self.t_prev is not None and self.boot + start / CLK_TCK >= self.t_prev:
                p0 = 0                                      # started since the last sample: all its ticks count
            a = agg[name]
            a[0] += 1
            if p0 is not None and self.t_prev is not None:
                a[1] += (ticks - p0) / CLK_TCK / (t - self.t_prev) * 100
            a[2] += rss * PAGE_KB / 1024
            a[3] += threads
            self.prev[pid] = ticks
        for pid in list(self.names):
            if pid not in seen and not os.path.exists(f"/proc/{pid}"):
                self.names.pop(pid, None)
                self.prev.pop(pid, None)
        self.t_prev = t
        return [(n, a[0], a[1], a[2], a[3]) for n, a in agg.items()]


def record(a) -> None:
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "STOP").unlink(missing_ok=True)
    zones, cool, pols = _zones(), _cooling(), _policies()
    ncpu = os.cpu_count() or 1
    soc_cols = [n for n, _ in zones if n.startswith("cpu")]  # cpu0..cpuN and cpuss0/1
    fan = next((h for h in Path("/sys/class/hwmon").glob("hwmon*") if _read(h / "name") == "pwmfan"), None)
    patterns = dict(p.split("=", 1) for p in a.proc)
    snap = subprocess.run(["ps", "-eo", "pid,comm,%cpu,rss,args", "--sort=-%cpu"], capture_output=True, text=True).stdout
    meta = {"label": a.label, "start": time.time(), "interval_s": a.interval, "duration_s": a.duration,
            "kernel": platform.release(), "host": platform.node(), "ncpu": ncpu, "policies": pols,
            "zones": {n: {"trips": _trips(p)} for n, p in zones if n in soc_cols},
            "soc_temp_zones": soc_cols, "cooling": [{"type": t, "max_state": m} for t, _, m in cool],
            "procs": patterns, "commit": a.commit, "note": a.note,
            "ps_at_start": snap.splitlines()[:30]}
    (out / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")

    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    tr = ProcTracker(patterns)
    fs, fp = open(out / "system.csv", "w", newline=""), open(out / "procs.csv", "w", newline="")
    ws, wp = csv.writer(fs), csv.writer(fp)
    ws.writerow(["t", "cpu_total", *[f"cpu{i}" for i in range(ncpu)], "iowait", "mem_used_mb", "mem_avail_mb",
                 "load1", "soc_temp_c", *[f"temp_{n}" for n, _ in zones], *[f"freq_cpu{i}" for i in range(ncpu)],
                 *[f"smax_{p['policy']}" for p in pols], *[f"cool_{t}" for t, _, _ in cool], "fan_pwm"])
    wp.writerow(["t", "name", "n", "cpu_pct", "rss_mb", "threads"])
    c0 = _cpu_times()
    tr.sample(time.time())
    t_start = time.monotonic()
    k = 0
    while not stop["flag"]:
        k += 1
        t_next = t_start + k * a.interval
        if a.duration and t_next - t_start > a.duration + 1e-6:
            break
        time.sleep(max(0.0, t_next - time.monotonic()))
        if (out / "STOP").exists():
            break
        t = time.time()
        c1 = _cpu_times()

        def pct(key: str, i: int = 0, c0=c0, c1=c1) -> float:
            db, dt = c1[key][i] - c0[key][i], c1[key][1] - c0[key][1]
            return round(100.0 * db / dt, 2) if dt > 0 else 0.0
        mem = {ln.split(":")[0]: int(ln.split()[1]) for ln in open("/proc/meminfo") if ln.split(":")[0] in
               ("MemTotal", "MemAvailable")}
        temps = [int(_read(p) or 0) / 1e3 for _, p in zones]
        soc = max(t_ for (n, _), t_ in zip(zones, temps) if n in soc_cols)
        freqs = [int(_read(f"/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq") or 0) / 1e3 for i in range(ncpu)]
        smax = [int(_read(CPUFREQ / p["policy"] / "scaling_max_freq") or 0) / 1e3 for p in pols]
        cs = [_read(p) for _, p, _ in cool]
        ws.writerow([f"{t:.3f}", pct("cpu"), *[pct(f"cpu{i}") for i in range(ncpu)], pct("cpu", 2),
                     round((mem["MemTotal"] - mem["MemAvailable"]) / 1024, 1), round(mem["MemAvailable"] / 1024, 1),
                     open("/proc/loadavg").read().split()[0], soc, *temps, *freqs, *smax, *cs,
                     _read(fan / "pwm1") if fan else ""])
        for name, n, cpu, rss, th in tr.sample(t):
            wp.writerow([f"{t:.3f}", name, n, round(cpu, 2), round(rss, 1), th])
        c0 = c1
        if k % 10 == 0:
            fs.flush()
            fp.flush()
    fs.close()
    fp.close()
    meta["end"] = time.time()
    meta["samples"] = k - 1
    (out / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")


# ----------------------------------------------------------------------------------------------- summarize
def _stats(x) -> dict:
    import numpy as np
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if not x.size:
        return {"n": 0}
    return {"n": int(x.size), "mean": round(float(x.mean()), 3), "p95": round(float(np.percentile(x, 95)), 3),
            "max": round(float(x.max()), 3), "min": round(float(x.min()), 3)}


def _slope_per_h(t, y) -> float | None:
    import numpy as np
    t, y = np.asarray(t, float), np.asarray(y, float)
    if t.size < 3 or np.ptp(t) <= 0:
        return None
    return round(float(np.polyfit((t - t[0]) / 3600.0, y, 1)[0]), 4)


TAU_MAX_RUNS = 20   # tau search upper bound in run lengths (analysis choice: beyond it the fit is a straight line)


def thermal_settling(t, temp) -> dict:
    """Fit T(t) = T_inf - (T_inf - T_0) exp(-t / tau) (first-order step response) to the 60-s moving mean;
    t95 = 3 tau is the time to 95 % of the rise (standard first-order settling time). tau by grid search,
    (T_inf, T_0) by linear least squares for each tau."""
    import numpy as np
    t, y = np.asarray(t, float) - t[0], np.asarray(temp, float)
    w = 60
    if y.size < 2 * w:
        return {"note": "too short"}
    ym = np.convolve(y, np.ones(w) / w, mode="valid")
    tm = t[w // 2: w // 2 + ym.size]
    best = None
    for tau in np.geomspace(10.0, TAU_MAX_RUNS * max(tm[-1], 1.0), 400):
        e = np.exp(-tm / tau)
        A = np.stack([1 - e, e], axis=1)                    # T = T_inf (1 - e) + T_0 e
        coef, *_ = np.linalg.lstsq(A, ym, rcond=None)
        r = float(np.sqrt(np.mean((A @ coef - ym) ** 2)))
        if best is None or r < best[0]:
            best = (r, float(tau), float(coef[0]), float(coef[1]))
    r, tau, tinf, t0 = best
    steps = np.diff(np.unique(np.round(y, 3)))
    res = float(steps.min()) if steps.size else None
    rise = tinf - t0
    out = {"tau_s": round(tau, 1), "t_inf_c": round(tinf, 2), "t_0_c": round(t0, 2), "rise_c": round(rise, 2),
           "t95_s": round(3 * tau, 1), "rmse_c": round(r, 3), "sensor_step_c": res,
           "first_5min_mean_c": round(float(y[t < 300].mean()), 2), "last_5min_mean_c": round(float(y[t > t[-1] - 300].mean()), 2)}
    change = rise * (np.exp(-tm[0] / tau) - np.exp(-tm[-1] / tau))   # fitted change over the smoothed run
    out["fit_change_in_run_c"] = round(float(change), 2)
    if res is not None and abs(change) < res:
        out["verdict"] = "flat: fitted change inside the run below one sensor step"
    elif rise < 0:
        out["verdict"] = f"no heating: falls {change:+.2f} C inside the run (fit; ambient drift)"
    elif tau >= TAU_MAX_RUNS * tm[-1] * 0.99:
        out["verdict"] = f"still rising at the end, almost linearly ({change:+.2f} C inside the run); no plateau"
    elif 3 * tau <= t[-1]:
        out["verdict"] = f"settled: t95 {3 * tau / 60:.1f} min < run {t[-1] / 60:.1f} min"
    else:
        out["verdict"] = f"still rising at the end: t95 {3 * tau / 60:.1f} min > run {t[-1] / 60:.1f} min (extrapolated)"
    return out


def _bins(t, y, t0: float) -> list[dict]:
    import numpy as np
    t, y = np.asarray(t, float), np.asarray(y, float)
    out = []
    for b in range(int(np.ceil((t.max() - t0) / TREND_BIN_S)) if t.size else 0):
        m = (t >= t0 + b * TREND_BIN_S) & (t < t0 + (b + 1) * TREND_BIN_S)
        if m.any():
            out.append({"bin_start_min": round(b * TREND_BIN_S / 60, 1), "n": int(m.sum()),
                        "median": round(float(np.median(y[m])), 3), "p95": round(float(np.percentile(y[m], 95)), 3)})
    return out


def _open_csv(p: Path):
    """p, or its gzip copy p.gz (the committed data/measured/resource/ runs are gzipped)."""
    return open(p, newline="") if p.exists() else gzip.open(str(p) + ".gz", "rt", newline="")


def _has_csv(p: Path) -> bool:
    return p.exists() or Path(str(p) + ".gz").exists()


def live_trends(run: Path, t0: float) -> dict:
    out = {}
    lat = run / "latency.csv"
    if _has_csv(lat):
        ts, ms = [], []
        with _open_csv(lat) as f:
            for r in csv.DictReader(f):
                if r["stage"] == "vision.total" and r.get("t"):
                    ts.append(float(r["t"]))
                    ms.append(float(r["ms"]))
        if ts:
            out["vision_total_ms"] = {**_stats(ms), "slope_ms_per_h": _slope_per_h(ts, ms), "bins": _bins(ts, ms, t0)}
    nd = run / "net_detect.csv"
    if _has_csv(nd):
        with _open_csv(nd) as f:
            rows = list(csv.DictReader(f))
        if rows:
            ts = [float(r["t_end"]) for r in rows]
            dl = [1e3 * float(r["delay_s"]) for r in rows]
            out["net_detect_delay_ms"] = {**_stats(dl), "slope_ms_per_h": _slope_per_h(ts, dl), "bins": _bins(ts, dl, t0),
                                          "note": "every network event (bursts that passed count_rule), host time known - burst end"}
    return out


# systemd catalog message ids (systemd/catalog/systemd.catalog.in): unit starting, unit started/finished,
# unit resources consumed (carries CPU_USAGE_NSEC)
JOB_STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
JOB_DONE = "39f53479d3a045ac8e11786248231fbf"
JOB_RESOURCES = "ae8f7b866b0347b9af31fe1c80b127c0"


def journal(a) -> None:
    """OS background jobs (systemd .service units started by PID 1, e.g. apt-daily) during a recorded run, from the
    system journal: unit name, start, end, CPU time. Written to <res>/os_jobs.json; summarize lists them and reports
    the CPU statistics with and without their windows, since they fire on their own timers in any condition."""
    res = Path(a.res)
    meta = json.loads((res / "meta.json").read_text())
    t0, t1 = meta["start"], meta.get("end") or time.time()
    txt = subprocess.run(["journalctl", "-q", "-o", "json", "_PID=1", "--since", f"@{int(t0)}", "--until", f"@{int(t1) + 1}"],
                         capture_output=True, text=True, check=True).stdout
    out = parse_jobs(txt.splitlines())
    (res / "os_jobs.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"{len(out)} jobs -> {res / 'os_jobs.json'}: " +
          ", ".join(f"{j['unit']} {j['cpu_s']} s" for j in out if (j["cpu_s"] or 0) >= 1.0))


def parse_jobs(lines) -> list[dict]:
    """journalctl -o json lines from PID 1 -> [{unit, t_start, t_end, cpu_s}] for .service units, by start time."""
    jobs: dict[str, list[dict]] = {}
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        u, mid = d.get("UNIT"), d.get("MESSAGE_ID")
        if not u or not u.endswith(".service"):
            continue
        t = int(d["__REALTIME_TIMESTAMP"]) / 1e6
        if mid == JOB_STARTING:
            jobs.setdefault(u, []).append({"unit": u, "t_start": t, "t_end": None, "cpu_s": None})
        elif mid in (JOB_DONE, JOB_RESOURCES) and jobs.get(u):
            j = jobs[u][-1]
            j["t_end"] = t if j["t_end"] is None else max(j["t_end"], t)
            if d.get("CPU_USAGE_NSEC"):
                j["cpu_s"] = round(int(d["CPU_USAGE_NSEC"]) / 1e9, 3)
    return sorted((j for js in jobs.values() for j in js), key=lambda j: j["t_start"])


def _median_where(t, y, keep) -> float:
    import numpy as np
    return round(float(np.median([v for tt, v in zip(t, y) if keep(tt)])), 1)


def summarize(a) -> None:
    import numpy as np
    result = {}
    for i, d in enumerate(a.runs):
        d = Path(d)
        meta = json.loads((d / "meta.json").read_text())
        with _open_csv(d / "system.csv") as f:
            sysr = list(csv.DictReader(f))
        cols = {k: np.array([float(r[k]) if r[k] not in ("", None) else np.nan for r in sysr]) for k in sysr[0]}
        t = cols["t"]
        rep = {"label": meta["label"], "start": meta["start"], "duration_min": round(float(t[-1] - meta["start"]) / 60, 2),
               "samples": len(sysr), "commit": meta.get("commit"), "note": meta.get("note")}
        sk = ["cpu_total", *[k for k in cols if k.startswith("cpu") and k[3:].isdigit()], "iowait", "mem_used_mb",
              "load1", "soc_temp_c", *[k for k in cols if k.startswith("temp_")],
              *[k for k in cols if k.startswith("freq_")]]
        rep["system"] = {k: _stats(cols[k]) for k in sk}
        rep["mem_used_slope_mb_per_h"] = _slope_per_h(t, cols["mem_used_mb"])
        pmax = {p["policy"]: p["cpuinfo_max_mhz"] for p in meta["policies"]}
        thr = {}
        for k in cols:
            if k.startswith("smax_"):
                v = cols[k]
                thr[k] = {"cpuinfo_max_mhz": pmax[k[5:]], "min_seen_mhz": float(np.nanmin(v)),
                          "frac_below_max": round(float(np.mean(v < pmax[k[5:]])), 4)}
            if k.startswith("cool_") and not k.startswith("cool_idle-"):
                v = cols[k]
                thr[k] = {"max_state": float(np.nanmax(v)), "frac_nonzero": round(float(np.mean(v > 0)), 4)}
        oj = d / "os_jobs.json"
        if oj.exists():
            jobs = json.loads(oj.read_text())
            rep["os_jobs"] = [{"unit": j["unit"], "t_start_min": round((j["t_start"] - meta["start"]) / 60, 2),
                               "dur_s": None if j["t_end"] is None else round(j["t_end"] - j["t_start"], 1),
                               "cpu_s": j["cpu_s"]} for j in jobs]
            busy = np.zeros(t.size, bool)
            for j in jobs:
                busy |= (t >= j["t_start"] - 1) & (t <= (j["t_end"] or j["t_start"]) + 1)
            rep["outside_os_jobs"] = {"samples": int((~busy).sum()), "cpu_total": _stats(cols["cpu_total"][~busy]),
                                      "note": "samples outside [start - 1 s, end + 1 s] of every OS job"}
        rep["throttling"] = thr
        rep["throttled"] = any(v.get("frac_below_max", 0) > 0 or v.get("frac_nonzero", 0) > 0 for v in thr.values())
        rep["soc_temp_trips_c"] = sorted({tp["temp_c"] for z in meta["zones"].values() for tp in z["trips"]
                                          if tp["type"] in ("passive", "hot", "critical")})
        rep["thermal_settling"] = thermal_settling(t, cols["soc_temp_c"])
        procs: dict[str, dict[str, list]] = {}
        for r in csv.DictReader(_open_csv(d / "procs.csv")):
            if int(r["n"]) == 0:
                continue
            p = procs.setdefault(r["name"], {"t": [], "cpu": [], "rss": [], "threads": []})
            p["t"].append(float(r["t"]))
            p["cpu"].append(float(r["cpu_pct"]))
            p["rss"].append(float(r["rss_mb"]))
            p["threads"].append(float(r["threads"]))
        rep["procs"] = {n: {"cpu_pct": _stats(p["cpu"]), "rss_mb": _stats(p["rss"]),
                            "rss_slope_mb_per_h": _slope_per_h(p["t"], p["rss"]),
                            "rss_first_last_5min_mb": [_median_where(p["t"], p["rss"], lambda tt, t0=p["t"][0]: tt < t0 + 300),
                                                       _median_where(p["t"], p["rss"], lambda tt, t1=p["t"][-1]: tt > t1 - 300)],
                            "threads_max": max(p["threads"])} for n, p in procs.items()}
        if a.live and i < len(a.live) and a.live[i]:
            rep["live"] = live_trends(Path(a.live[i]), meta["start"])
        result[meta["label"]] = rep
    Path(a.out).write_text(json.dumps(result, indent=1) + "\n")
    for k, r in result.items():
        s = r["system"]
        print(f"{k}: {r['duration_min']} min, cpu {s['cpu_total']['mean']}/{s['cpu_total']['p95']}/{s['cpu_total']['max']} %, "
              f"mem {s['mem_used_mb']['mean']} MB, soc {s['soc_temp_c']['mean']}/{s['soc_temp_c']['max']} C, "
              f"throttled {r['throttled']}, {r['thermal_settling'].get('verdict')}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--out", required=True)
    r.add_argument("--duration", type=float, default=0.0, help="seconds (0: until STOP / SIGTERM)")
    r.add_argument("--interval", type=float, default=1.0)
    r.add_argument("--label", required=True)
    r.add_argument("--proc", action="append", default=[], metavar="NAME=ARGUMENT")
    r.add_argument("--commit", default=None)
    r.add_argument("--note", default=None)
    s = sub.add_parser("summarize")
    s.add_argument("runs", nargs="+")
    s.add_argument("--live", action="append", help="demo.live run dir for the matching run (repeat, in order)")
    s.add_argument("--out", required=True)
    j = sub.add_parser("journal")
    j.add_argument("res", help="<run>/res of a finished recording (on the board)")
    a = ap.parse_args()
    {"record": record, "summarize": summarize, "journal": journal}[a.cmd](a)


if __name__ == "__main__":
    main()
