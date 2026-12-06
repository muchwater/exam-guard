"""Scripted over-the-air traffic on the board for real-capture sessions (positives + realistic negatives).

    bash tools/ota_netns.sh up <eth> $(python -m tools.ota_session --print-blob-sizes)   # -> server address
    python -m tools.ota_session --server <fe80::...> --plan calib --seed 1 --out data/raw/real/<session>
    bash tools/ota_netns.sh down

All traffic goes from this device's Wi-Fi (--wlan) to the server address "<addr>%<wlan>" (see ota_netns.sh),
so the only frames on the air are this team device's. Every activity is logged on this device's clock:
  activities.jsonl   every activity {kind, t_start, t_end, bytes, ...}
  uploads.labels.jsonl  kind == upload (ground truth for net_event; same fields as capture.scenario_upload)
  background.jsonl   everything else (page loads, ping patterns, idle)
  markers.jsonl      clock markers: IPv6 UDP datagrams of distinct sizes (tools.real_session pairs them with
                     the sniffer's frames to get the clock offset)
Plans (values from configs/default.yaml unless noted):
  smoke  2 markers blocks, 1 upload (smallest resolution), 1 p50 page load (setup check, ~30 s)
  demo   for the live view (demo.live --web): uploads (largest, smallest, then a middle resolution) alternate with
         page loads (p50, p90, p25), GAP_MIN apart, ~2 min: every upload should light up, no page load should
  calib  every synth.netsim.image.resolutions x REPS uploads in random order, gaps U[GAP_MIN, GAP_MAX];
         after every len(resolutions) uploads one background block: page loads (each synth.netsim
         page_weight_bytes percentile once, back to back), sparse large pings, small periodic pings, idle;
         ~15 min. Uploads made during page loads are out of scope (README "범위") and not recorded; sessions
         of the earlier plan (dongle_calib1/2) end with 4, labelled "concurrent": "page_load".
JPEG payloads are synth.netsim.images.jpeg_encode (the synthetic set's exact bytes).
--export DIR writes a plan as plan.tsv + JPEGs for another team device that runs tools/remote_uploads.sh (bash + curl).
--repeat N runs the plan's steps N times back to back with the same seed (exam-length runs, docs/resource_use.md);
--print-duration prints the plan's scheduled time (sleeps, idles, pings; uploads and page loads add their transfer time).
"""
from __future__ import annotations

import argparse
import http.client
import json
import socket
import subprocess
import time
from pathlib import Path

import numpy as np

from common.config import load_config
from synth.netsim.images import jpeg_encode

REPS = 4             # analysis choice: uploads per resolution (4 x len(resolutions) positives per calib session)
GAP_MIN = 12.0       # source: > max(net_event.window_model.windows_s) = 10 s, so no window spans two uploads
GAP_MAX = 25.0       # analysis choice: bounds the session length (~16 min)
PING_LARGE = (1400, 0.5, 20)   # bytes, interval s, duration s: the sparse large-frame pattern that produced
#                                window-model false events in docs/real_capture_spark3.md
PING_SMALL = (56, 1.0, 30)     # ping(8) default payload 56 B at its default 1 s interval, 30 s
IDLE_S = 30.0        # analysis choice
MARKER_SIZES = [1000 + 7 * i for i in range(10)]   # distinct IPv6 UDP payloads; MPDU = payload + 98 B
MARKER_SPACING_S = 0.2                             # analysis choice: send spacing between markers


class Session:
    def __init__(self, server: str, wlan: str, out: Path):
        self.host = f"{server}%{wlan}"
        self.wlan = wlan
        self.out = out
        out.mkdir(parents=True, exist_ok=True)
        self.files = {k: open(out / f"{k}.jsonl", "a") for k in ("activities", "markers")}

    def log(self, rec: dict, kind: str = "activities") -> None:
        self.files[kind].write(json.dumps(rec) + "\n")
        self.files[kind].flush()

    def markers(self) -> None:
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        addr = socket.getaddrinfo(self.host, 9, socket.AF_INET6, socket.SOCK_DGRAM)[0][4]
        for n in MARKER_SIZES:
            t = time.time()
            s.sendto(bytes(n), addr)
            self.log({"udp_payload": n, "ip": 6, "t_send": t}, "markers")
            time.sleep(MARKER_SPACING_S)
        s.close()

    def upload(self, body: bytes, resolution: str, seq: int) -> None:
        t0 = time.time()
        c = http.client.HTTPConnection(self.host, 8080, timeout=30)
        c.request("POST", "/upload", body, {"Content-Type": "image/jpeg"})
        st = c.getresponse().status
        c.close()
        self.log({"kind": "upload", "seq": seq, "t_start": t0, "t_end": time.time(), "bytes": len(body),
                  "resolution": resolution, "status": st})

    def page_load(self, nbytes: int) -> None:
        t0 = time.time()
        c = http.client.HTTPConnection(self.host, 8081, timeout=60)
        c.request("GET", f"/{nbytes}.bin")
        r = c.getresponse()
        got = len(r.read())
        c.close()
        self.log({"kind": "page_load", "t_start": t0, "t_end": time.time(), "bytes": got, "status": r.status})

    def ping(self, kind: str, size: int, interval: float, duration: float) -> None:
        t0 = time.time()
        subprocess.run(["ping", "-6", "-q", "-s", str(size), "-i", str(interval), "-w", str(int(duration)),
                        self.host], capture_output=True)
        self.log({"kind": kind, "t_start": t0, "t_end": time.time(), "bytes": size, "interval_s": interval})

    def idle(self, d: float) -> None:
        t0 = time.time()
        time.sleep(d)
        self.log({"kind": "idle", "t_start": t0, "t_end": time.time()})

    def close(self) -> None:
        for f in self.files.values():
            f.close()
        acts = [json.loads(line) for line in open(self.out / "activities.jsonl")]
        with open(self.out / "uploads.labels.jsonl", "w") as f:
            for a in acts:
                if a["kind"] == "upload":
                    f.write(json.dumps(a) + "\n")
        with open(self.out / "background.jsonl", "w") as f:
            for a in acts:
                if a["kind"] != "upload":
                    f.write(json.dumps(a) + "\n")


def page_sizes(cfg: dict) -> list[int]:
    return [int(v) for v in cfg["synth"]["netsim"]["page_weight_bytes"].values()]


def plan_steps(plan: str, seed: int, cfg: dict) -> list[tuple]:
    """The activity sequence of a plan: ("markers",), ("idle", s), ("upload", resolution), ("sleep", s),
    ("page", bytes), ("ping", kind, size, interval, duration). Same random draws, in the same order, as the
    sessions recorded before this list existed."""
    resolutions = list(cfg["synth"]["netsim"]["image"]["resolutions"])
    rng = np.random.default_rng(seed)
    steps: list[tuple] = [("markers",)]
    if plan == "smoke":
        steps += [("idle", 2.0), ("upload", resolutions[0]), ("idle", 3.0), ("page", page_sizes(cfg)[2]), ("idle", 2.0)]
    elif plan == "demo":
        pages = page_sizes(cfg)
        steps.append(("idle", 5.0))
        for res, page in zip([resolutions[-1], resolutions[0], resolutions[len(resolutions) // 2]],
                             [pages[2], pages[4], pages[1]]):
            steps += [("upload", res), ("sleep", GAP_MIN), ("page", page), ("sleep", GAP_MIN)]
    else:
        steps.append(("idle", IDLE_S))
        order = [r for r in resolutions for _ in range(REPS)]
        rng.shuffle(order)
        for i, res in enumerate(order):
            steps += [("upload", res), ("sleep", float(rng.uniform(GAP_MIN, GAP_MAX)))]
            if (i + 1) % len(resolutions) == 0:                      # background block
                steps += [("page", int(n)) for n in rng.permutation(page_sizes(cfg))]
                steps += [("sleep", GAP_MIN), ("ping", "ping_large", *PING_LARGE), ("sleep", GAP_MIN),
                          ("ping", "ping_small", *PING_SMALL), ("idle", IDLE_S)]
    return steps + [("markers",)]


def export_plan(steps: list[tuple], cfg: dict, out: Path) -> None:
    """For a device without this repo (tools/remote_uploads.sh: bash + curl): plan.tsv + the JPEGs it uploads."""
    img = cfg["synth"]["netsim"]["image"]
    out.mkdir(parents=True, exist_ok=True)
    rows, seq = [], 0
    for st in steps:
        if st[0] == "upload":
            name = f"img_{seq:03d}_{st[1]}.jpg"
            (out / name).write_bytes(jpeg_encode(img["reference"], st[1], int(img["jpeg_quality"])))
            rows.append(f"upload\t{name}\t{st[1]}\t{seq}")
            seq += 1
        elif st[0] != "markers":                                    # in-band clock markers need a decoding sniffer
            rows.append("\t".join(str(x) for x in st))
    (out / "plan.tsv").write_text("\n".join(rows) + "\n")
    print(f"exported {len(rows)} steps, {seq} JPEGs -> {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server")
    ap.add_argument("--wlan", default="wlan0")
    ap.add_argument("--plan", choices=["smoke", "demo", "calib"])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out")
    ap.add_argument("--config", action="append", default=[])
    ap.add_argument("--print-blob-sizes", action="store_true", help="download sizes the server must host")
    ap.add_argument("--export", metavar="DIR", help="write the plan (plan.tsv + JPEGs) for tools/remote_uploads.sh")
    ap.add_argument("--repeat", type=int, default=1, help="run the plan's steps this many times (same seed)")
    ap.add_argument("--print-duration", action="store_true", help="scheduled seconds and upload count, then exit")
    a = ap.parse_args()
    cfg = load_config(*a.config)
    if a.print_blob_sizes:
        print(" ".join(str(n) for n in page_sizes(cfg)))
        return
    steps = plan_steps(a.plan, a.seed, cfg) * a.repeat
    if a.print_duration:
        sched = sum(st[1] for st in steps if st[0] in ("idle", "sleep")) + sum(st[4] for st in steps if st[0] == "ping")
        print(f"{sched:.0f} s scheduled, {sum(st[0] == 'upload' for st in steps)} uploads, "
              f"{sum(st[0] == 'page' for st in steps)} page loads")
        return
    if a.export:
        export_plan(steps, cfg, Path(a.export))
        return
    img = cfg["synth"]["netsim"]["image"]
    ref, q = img["reference"], int(img["jpeg_quality"])
    out = Path(a.out)
    (out / "session.json").parent.mkdir(parents=True, exist_ok=True)
    (out / "session.json").write_text(json.dumps({"plan": a.plan, "seed": a.seed, "wlan": a.wlan, "server": a.server,
                                                  "image": ref, "quality": q, "started": time.time()}, indent=1))
    s = Session(a.server, a.wlan, out)
    seq = 0
    for st in steps:
        if st[0] == "markers":
            s.markers()
        elif st[0] == "idle":
            s.idle(st[1])
        elif st[0] == "sleep":
            time.sleep(st[1])
        elif st[0] == "upload":
            s.upload(jpeg_encode(ref, st[1], q), st[1], seq)
            seq += 1
        elif st[0] == "page":
            s.page_load(st[1])
        elif st[0] == "ping":
            s.ping(*st[1:])
    s.close()
    print(f"done: {seq} uploads -> {out}")


if __name__ == "__main__":
    main()
