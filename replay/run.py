"""Offline mode: run the full pipeline on a recorded pcap + video (works without any live hardware).

    python -m replay.run --pcap data/raw/demo1.pcap --video data/raw/demo1.mp4 \
        --out data/runs/demo1 [--speed 1.0] [--render]

Time sync (docs/time_sync.md): pcap timestamps and the video's .frames.csv timestamps are both
CLOCK_REALTIME of the capture host. The two streams are merged in timestamp order, so every module
sees exactly the sequence it saw live. If the two were recorded on different hosts, pass the measured
clock offset with --video-offset (added to the video timestamps).

With capture.ba_recon (board RTL8192EU dongle) the team devices' MPDUs are rebuilt from BlockAcks while reading, as
the live sniffer does; a pcap that is already reconstructed (recon.pcap, make_demo_session) passes through unchanged.

Outputs in --out: alerts.jsonl, net_events.jsonl, behavior_events.jsonl, seat_evidence.json (per-device seat
ranking over repeated uploads, fusion/seat_evidence.py), latency.csv (+ render.mp4).
--web [HOST:]PORT serves the browser view of demo.live (demo/web.py); use it with --speed 1.
"""
from __future__ import annotations

import argparse
import heapq
import json
import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import Iterator, Optional

from capture.ba_recon import iter_packets_recon, stale_s_from_config
from capture.macfilter import MacAllowlist
from capture.pcap_io import iter_packets
from common.config import load_config
from common.events import Alert, BehaviorEvent, NetEvent
from common.profiling import LatencyLog
from fusion.seat_evidence import SeatEvidence
from fusion.time_window import TimeWindowFusion
from net_event.detector import build_detector

log = logging.getLogger("replay")


def merged_stream(pcap: str, allow: MacAllowlist, video_source, ba_recon: bool = False,
                  stale_s: Optional[float] = None) -> Iterator[tuple[float, str, object]]:
    """Yield (ts, kind, item) for packets ("pkt") and frames ("frame") in global timestamp order.

    On equal timestamps the packet comes first (priority 0), so a frame sees every packet up to its time."""
    f = open(pcap, "rb")

    def pkts():
        for p in (iter_packets_recon(f, allow, stale_s) if ba_recon else iter_packets(f, allow)):
            yield (p.ts, 0, "pkt", p)

    def frames():
        if video_source is None:
            return
        for idx, ts, img in video_source:
            yield (ts, 1, "frame", (idx, ts, img))

    try:
        for ts, _prio, kind, item in heapq.merge(pkts(), frames(), key=lambda r: (r[0], r[1])):
            yield ts, kind, item
    finally:
        f.close()


class Pipeline:
    """Network + vision + fusion, driven by timestamped inputs (shared by replay and live demo)."""

    def __init__(self, cfg: dict, with_vision: bool = True, latency: Optional[LatencyLog] = None,
                 with_fusion: Optional[bool] = None):
        """with_fusion: default = with_vision (alerts need behavior events; a network-only run needs no fusion.*).
        A vision-only run (demo.live --no-net) passes with_fusion=False: no network events, so no fusion.* either."""
        self.lat = latency or LatencyLog()
        self.net = build_detector(cfg)
        fuse = with_vision if with_fusion is None else with_fusion
        self.fusion = TimeWindowFusion.from_config(cfg) if fuse else None
        self.vision = None
        self.evidence: Optional[SeatEvidence] = None
        if with_vision:
            from vision.pipeline import VisionPipeline
            self.vision = VisionPipeline(cfg, self.lat)
            if fuse and self.vision.seats is not None:
                self.evidence = SeatEvidence.from_config(cfg)
        self._cfg, self._fuse = cfg, fuse          # seats: auto -> the evidence starts once the seats are set up
        self.net_events: list[NetEvent] = []
        self.beh_events: list[BehaviorEvent] = []
        self.alerts: list[Alert] = []
        self.last_pose = None

    def _on_net(self, evs: list[NetEvent], now: float) -> list[Alert]:
        out = []
        for e in evs:
            self.net_events.append(e)
            if self.fusion is None:
                continue
            with self.lat.stage("fusion"):
                out += self.fusion.add_net(e, now)
                if self.evidence is not None:
                    self.evidence.add_net(e)
        return out

    def _on_beh(self, evs: list[BehaviorEvent], now: float) -> list[Alert]:
        out = []
        for e in evs:
            self.beh_events.append(e)
            if self.fusion is None:
                continue
            with self.lat.stage("fusion"):
                out += self.fusion.add_behavior(e, now)
                if self.evidence is not None:
                    self.evidence.add_behavior(e)
        return out

    def on_packet(self, pkt) -> list[Alert]:
        with self.lat.stage("net.detector"):
            evs = self.net.update(pkt)
        a = self._on_net(evs, pkt.ts)
        self.alerts += a
        return a

    def on_frame(self, idx: int, ts: float, img) -> list[Alert]:
        with self.lat.stage("net.detector"):
            nevs = self.net.advance(ts)
        a = self._on_net(nevs, ts)
        if self.vision is not None:
            self.last_pose, bevs = self.vision.process(idx, ts, img)
            if self._fuse and self.evidence is None and self.vision.seats is not None:
                self.evidence = SeatEvidence.from_config(self._cfg, list(self.vision.seats.polys))
                for e in self.net_events:                       # uploads seen while the seats were being set up
                    self.evidence.add_net(e)
            if self.evidence is not None:
                self.evidence.observe(ts)
            a += self._on_beh(bevs, ts)
        self.alerts += a
        return a

    def advance(self, now: float) -> list[Alert]:
        """Time has passed without input up to `now` (live mode): close what that decides (not timed: it runs
        every loop tick and would swamp the per-packet detector latency)."""
        a = self._on_net(self.net.advance(now), now)
        self.alerts += a
        return a

    def finish(self, now: float) -> list[Alert]:
        a = self._on_net(self.net.flush(), now)
        if self.vision is not None:
            a += self._on_beh(self.vision.flush(), now)
            self.vision.close()
        self.alerts += a
        return a


def _dump(path: Path, items) -> None:
    with open(path, "w") as f:
        for x in items:
            f.write((x.to_json() if isinstance(x, Alert) else json.dumps(asdict(x), default=float)) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pcap", required=True)
    ap.add_argument("--video", help="recorded video (with <stem>.frames.csv); omit for network-only replay")
    ap.add_argument("--video-offset", type=float, default=0.0, help="seconds added to video timestamps (cross-host)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", action="append", default=[])
    ap.add_argument("--speed", type=float, default=0.0, help="1.0 = real time, 0 = as fast as possible")
    ap.add_argument("--render", action="store_true", help="write render.mp4 with the demo view")
    ap.add_argument("--show", action="store_true", help="show the demo view in a window")
    ap.add_argument("--web", metavar="[HOST:]PORT", help="serve the browser view (demo/web.py); default host 127.0.0.1")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config(*a.config)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    video = None
    if a.video:
        from vision.camera import VideoFileSource
        meta = Path(a.video).with_suffix(".meta.json")
        offset = a.video_offset
        if meta.exists() and json.loads(meta.read_text()).get("pipeline_delay_s_subtracted") is None:
            delay = cfg["vision"]["camera"].get("pipeline_delay_s")
            if not isinstance(delay, str):
                offset -= float(delay)
            else:
                log.warning("camera pipeline delay is TBD: video timestamps are raw grab times")
        video = VideoFileSource(a.video, offset_s=offset)

    pipe = Pipeline(cfg, with_vision=video is not None)
    view = None
    if a.render or a.show:
        from demo.view import DemoView
        fps = None
        if video is not None and len(video.ts) > 1:          # true frame rate from the timestamp CSV
            fps = (len(video.ts) - 1) / (video.ts[-1] - video.ts[0])
        if a.render and fps is None:
            raise SystemExit("--render needs --video (the render is written per video frame)")
        view = DemoView(cfg, out / "render.mp4" if a.render else None, show=a.show, fps=fps)

    allow = MacAllowlist.from_config(cfg)
    web = None
    if a.web:
        from demo.web import WebState, serve
        web = WebState(cfg, pipe, mode="replay", source=Path(a.pcap).name)
        serve(web, a.web)
    wall0 = data0 = None
    last_ts = 0.0
    ba_recon = bool(cfg["capture"].get("ba_recon"))
    for ts, kind, item in merged_stream(a.pcap, allow, video, ba_recon, stale_s_from_config(cfg) if ba_recon else None):
        if a.speed > 0:
            wall0, data0 = (time.monotonic(), ts) if wall0 is None else (wall0, data0)
            lag = (ts - data0) / a.speed - (time.monotonic() - wall0)
            while lag > 0:                    # sleep in steps so the browser view keeps moving through quiet spells
                step = min(lag, 0.1)
                time.sleep(step)
                lag -= step
                if web:
                    now = data0 + (time.monotonic() - wall0) * a.speed
                    pipe.advance(now)
                    web.sync(now)
        last_ts = ts
        if kind == "pkt":
            alerts = pipe.on_packet(item)
            if view:
                view.on_packet(item)
            if web:
                web.on_packet(item)
        else:
            alerts = pipe.on_frame(*item)
            if view:
                view.on_frame(item[1], item[2], pipe)
            if web:
                web.on_frame(item[1], item[2])
        if web:
            web.sync(ts)
        for al in alerts:
            print(f"[ALERT] t={al.ts:.3f} seat={al.seat} behavior={al.behavior.label} "
                  f"({al.behavior.t_start:.2f}-{al.behavior.t_end:.2f}) net=({al.net.t_start:.2f}-{al.net.t_end:.2f})")
            if view:
                view.on_alert(al)
    for al in pipe.finish(last_ts):
        print(f"[ALERT] t={al.ts:.3f} seat={al.seat} behavior={al.behavior.label}")
    if web:
        web.sync(last_ts, final=True)
    if view:
        view.close()
    if video:
        video.close()
    if pipe.vision is not None and pipe.vision.seat_init_result is not None:
        (out / "seat_init.json").write_text(json.dumps(pipe.vision.seat_init_result, indent=1) + "\n")
    _dump(out / "alerts.jsonl", pipe.alerts)
    _dump(out / "net_events.jsonl", pipe.net_events)
    _dump(out / "behavior_events.jsonl", pipe.beh_events)
    if pipe.evidence is not None:
        ev = {d: {"final": [r.to_dict() for r in pipe.evidence.ranking(d)], "after_each_upload": pipe.evidence.history(d)}
              for d in pipe.evidence.devices()}
        (out / "seat_evidence.json").write_text(json.dumps(ev, indent=1) + "\n")
        for d, v in ev.items():
            top = v["final"][0] if v["final"] else None
            if top:
                print(f"[EVIDENCE] device {d}: top seat {top['seat']} matched {top['matches']}/{top['uploads']} uploads, "
                      f"p={top['p_value']:.3g} (Bonferroni {top['p_adj']:.3g})")
    pipe.lat.dump_csv(out / "latency.csv")
    print(f"{len(pipe.net_events)} net events, {len(pipe.beh_events)} behavior events, {len(pipe.alerts)} alerts")
    print(pipe.lat.format_summary())


if __name__ == "__main__":
    main()
