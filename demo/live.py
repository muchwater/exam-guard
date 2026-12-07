"""Live demo on the Rubik Pi 3: sniffer (+ camera) -> pipeline -> browser view / window. Every run is recorded.

    .venv/bin/python -m demo.live --run data/runs/live_001 --config configs/site_rubik.yaml \
        --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml --monitor --no-video --web 8765
    remote client:  ssh -N -L 8765:127.0.0.1:8765 rubik    then open http://localhost:8765

--monitor puts capture.iface into monitor mode on capture.channel first and back to managed mode at the end
(capture/monitor_setup.py; it refuses an interface that carries the host's own link). tcpdump, ip and iw run
through `sudo -n`, so run this as the normal user.
Time: packets and camera frames are handled in timestamp order, a time t only once the host clock has passed
t + capture.delivery_delay_s (+ PPDU_MAX_S with capture.ba_recon), so every packet up to t has arrived; the pipeline
therefore sees the same sequence as replay.run on the recording.
Records <run>/capture.pcap (raw sniffer frames, before BlockAck reconstruction) and, with a camera,
<run>/video.mp4 + .frames.csv, so the run replays with
    python -m replay.run --pcap <run>/capture.pcap [--video <run>/video.mp4] --out <run>/replay --config ...
Outputs: alerts.jsonl, net_events.jsonl, behavior_events.jsonl, latency.csv (streamed, with wall time),
net_detect.csv (detection delay of each network event, for time trends), with a camera behavior_detect.csv and
alerts_wall.csv (host time each behavior event / alert was emitted: alert delay, docs/resource_use.md), live_stats.json (frame arrival delays:
the source for capture.delivery_delay_s; late frames; detection delay of each network event).
Without a camera (vision.camera.source TBD, or --no-video) the run is network-only. If the sniffer fails, the demo
keeps running vision-only and says so.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import logging
import signal
import time
from pathlib import Path

import cv2
import numpy as np

from capture.ba_recon import stale_s_from_config
from capture.macfilter import MacAllowlist
from capture.sniffer import LiveFeed
from capture.sniffer import from_config as sniffer_from_config
from common.config import is_tbd, load_config, require
from replay.run import Pipeline, _dump

log = logging.getLogger("live")
TICK_S = 0.02        # loop period without a camera (display/latency only: final times advance with the host clock)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True, help="output directory for recordings and results")
    ap.add_argument("--config", action="append", default=[])
    ap.add_argument("--no-show", action="store_true", help="no OpenCV window")
    ap.add_argument("--no-net", action="store_true", help="skip the sniffer (vision only)")
    ap.add_argument("--no-video", action="store_true", help="skip the camera (network only)")
    ap.add_argument("--monitor", action="store_true", help="set capture.iface to monitor mode, restore at the end")
    ap.add_argument("--web", metavar="[HOST:]PORT", help="serve the browser view (demo/web.py); default host 127.0.0.1")
    ap.add_argument("--duration", type=float, help="stop after this many seconds (default: Ctrl-C / SIGTERM)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config(*a.config)
    run = Path(a.run)
    run.mkdir(parents=True, exist_ok=True)

    stop = {"flag": False}

    def _stop(*_a) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    iface = None
    if a.monitor and not a.no_net:
        from capture.monitor_setup import set_monitor
        iface, ch = require(cfg, "capture.iface", "capture.channel")
        set_monitor(iface, int(ch))
    try:
        _run(a, cfg, run, stop)
    finally:
        if iface is not None:
            from capture.monitor_setup import restore_managed
            restore_managed(iface)


def _run(a, cfg: dict, run: Path, stop: dict) -> None:
    sniffer = feed = None
    if not a.no_net:
        try:
            allow = MacAllowlist.from_config(cfg)
            delay = require(cfg, "capture.delivery_delay_s")
            sniffer = sniffer_from_config(run / "capture.pcap", cfg, raw=True).start()
            recon = bool(cfg["capture"].get("ba_recon"))
            feed = LiveFeed(sniffer, allow, float(delay), recon, stale_s_from_config(cfg) if recon else None)
            log.info("sniffer on %s (BlockAck reconstruction %s, delivery delay %.3f s)", cfg["capture"]["iface"],
                     "on" if feed.ba_recon else "off", feed.delay)
        except Exception as e:  # noqa: BLE001
            log.error("sniffer not started (%s): continuing without network", e)
            sniffer = feed = None

    cam = None
    if not a.no_video:
        if is_tbd(cfg["vision"]["camera"]["source"]):
            log.warning("vision.camera.source is TBD: network only")
        else:
            from vision.record import camera_from_config
            cam = camera_from_config(cfg)
    if cam is None and feed is None:
        raise SystemExit("neither sniffer nor camera is running")

    pipe = Pipeline(cfg, with_vision=cam is not None, with_fusion=cam is not None and feed is not None)
    pipe.lat.stream_to(run / "latency.csv")               # rows with wall time, not kept in memory
    view = None
    if cam is not None and not a.no_show:
        from demo.view import DemoView
        view = DemoView(cfg, None, show=True)
    web = None
    if a.web:
        from demo.web import WebState, serve
        web = WebState(cfg, pipe, mode="live", source=run.name)
        serve(web, a.web)

    vw = fcsv = wr = None
    if cam is not None:
        fcsv = open(run / "video.frames.csv", "w", newline="")
        wr = csv.writer(fcsv)
        wr.writerow(["frame_idx", "ts"])

    pending: collections.deque = collections.deque()      # camera frames waiting for their time to be final
    detect_delay: list[float] = []                         # host time an event became known - its t_end
    detect_rows: list[tuple[float, float, float]] = []     # (t_start, t_end, host time known) per network event
    beh_rows: list[tuple[float, float, float, str, str]] = []   # same per behavior event (+ seat, label)
    alert_rows: list[tuple] = []                           # per alert: data time, host time emitted, both events
    n_ev = n_beh = 0
    last_ts = 0.0

    def announce(alerts, now_wall: float) -> None:
        nonlocal n_ev, n_beh
        for b in pipe.beh_events[n_beh:]:
            beh_rows.append((b.t_start, b.t_end, now_wall, b.seat, b.label))
        n_beh = len(pipe.beh_events)
        for e in pipe.net_events[n_ev:]:
            detect_delay.append(now_wall - e.t_end)
            detect_rows.append((e.t_start, e.t_end, now_wall))
            print(f"[NET] {time.strftime('%H:%M:%S', time.localtime(e.t_start))} upload-like burst "
                  f"{(e.t_end - e.t_start) * 1e3:.0f} ms, features {json.dumps(e.features, default=float)}, "
                  f"known {1e3 * (now_wall - e.t_end):.0f} ms after it ended", flush=True)
        n_ev = len(pipe.net_events)
        for al in alerts:
            alert_rows.append((al.ts, now_wall, al.seat, al.behavior.label, al.behavior.t_start, al.behavior.t_end,
                               al.net.t_start, al.net.t_end))
            print(f"[ALERT] seat={al.seat} {al.behavior.label}", flush=True)
            if view:
                view.on_alert(al)

    def handle(pkts, until: float) -> list:
        nonlocal last_ts
        alerts, i = [], 0
        while pending and pending[0][1] <= until:
            idx, ts, img = pending.popleft()
            while i < len(pkts) and pkts[i].ts <= ts:        # a frame sees every packet up to its time (as replay)
                alerts += _pkt(pkts[i])
                i += 1
            alerts += pipe.on_frame(idx, ts, img)
            if view:
                view.on_frame(ts, img, pipe)
            if web:
                web.on_frame(ts, img)
            last_ts = max(last_ts, ts)
        for p in pkts[i:]:
            alerts += _pkt(p)
        return alerts

    def _pkt(p) -> list:
        nonlocal last_ts
        last_ts = max(last_ts, p.ts)
        if view:
            view.on_packet(p)
        if web:
            web.on_packet(p)
        return pipe.on_packet(p)

    t_end = time.time() + a.duration if a.duration else float("inf")
    try:
        while not stop["flag"] and time.time() < t_end:
            if cam is not None:
                fr = cam.read()
                if fr is None:
                    log.error("camera returned no frame: stopping")
                    break
                idx, ts, img = fr
                if vw is None:
                    h, w = img.shape[:2]
                    vw = cv2.VideoWriter(str(run / "video.mp4"), cv2.VideoWriter_fourcc(*"mp4v"),
                                         cam.cap.get(cv2.CAP_PROP_FPS) or 30.0, (w, h))   # container hint; CSV has true times
                vw.write(img)
                wr.writerow([idx, f"{ts:.6f}"])
                pending.append(fr)
            else:
                time.sleep(TICK_S)
            now = time.time()
            final = feed.final_time(now) if feed else now
            pkts = feed.poll(now) if feed else []
            alerts = handle(pkts, final) + pipe.advance(final)
            announce(alerts, now)
            if web:
                if sniffer is not None and sniffer.error:
                    web.extra["capture_error"] = sniffer.error
                if feed is not None:
                    web.extra["late_frames"] = feed.late
                web.sync(final, wall=now)
            if sniffer is not None and sniffer.proc and sniffer.proc.poll() is not None:
                log.error("sniffer stopped: %s", sniffer.error or f"tcpdump exit {sniffer.proc.returncode}")
                if web:
                    web.extra["capture_error"] = sniffer.error or "tcpdump stopped"
                if cam is None:
                    break
                sniffer = None
    finally:
        if sniffer is not None:
            sniffer.stop()
        pkts = feed.flush() if feed else []
        alerts = handle(pkts, float("inf"))
        alerts += pipe.finish(last_ts or time.time())
        announce(alerts, time.time())
        if web:
            web.sync(last_ts, wall=time.time(), final=True)
        if vw is not None:
            vw.release()
        if fcsv is not None:
            fcsv.close()
            raw_delay = cfg["vision"]["camera"].get("pipeline_delay_s")
            (run / "video.meta.json").write_text(json.dumps({
                "pipeline_delay_s_subtracted": raw_delay if not isinstance(raw_delay, str) else None,
                "clock": "CLOCK_REALTIME (time.time) on the recording host"}))
        if cam is not None:
            cam.close()
        if view:
            view.close()
        _dump(run / "alerts.jsonl", pipe.alerts)
        _dump(run / "net_events.jsonl", pipe.net_events)
        _dump(run / "behavior_events.jsonl", pipe.beh_events)
        pipe.lat.dump_csv(run / "latency.csv")
        with open(run / "net_detect.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_start", "t_end", "t_known", "delay_s"])
            w.writerows((f"{a:.6f}", f"{b:.6f}", f"{c:.6f}", f"{c - b:.6f}") for a, b, c in detect_rows)
        if cam is not None:
            with open(run / "behavior_detect.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["t_start", "t_end", "t_known", "delay_s", "seat", "label"])
                w.writerows((f"{a:.6f}", f"{b:.6f}", f"{c:.6f}", f"{c - b:.6f}", st, lb) for a, b, c, st, lb in beh_rows)
            with open(run / "alerts_wall.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["t_alert", "t_emitted", "seat", "label", "beh_t_start", "beh_t_end", "net_t_start", "net_t_end"])
                w.writerows((f"{r[0]:.6f}", f"{r[1]:.6f}", r[2], r[3], *(f"{x:.6f}" for x in r[4:])) for r in alert_rows)
        dd = np.asarray(detect_delay)
        stats = {"config": a.config, "network": feed.stats() if feed else None,
                 "net_events": len(pipe.net_events), "alerts": len(pipe.alerts),
                 "detection_delay_s": {"n": int(dd.size), "median": float(np.median(dd)) if dd.size else None,
                                       "max": float(dd.max()) if dd.size else None,
                                       "note": "host time the event was emitted - burst end (incl. burst_gap_s)"}}
        (run / "live_stats.json").write_text(json.dumps(stats, indent=1) + "\n")
        print(f"{len(pipe.net_events)} net events, {len(pipe.beh_events)} behavior events, {len(pipe.alerts)} alerts")
        if feed:
            s = stats["network"]
            print(f"frames {s['frames_in']}, late {s['late']}, arrival delay p50/p99/max "
                  f"{s['arrival_delay_s']['p50']}/{s['arrival_delay_s']['p99']}/{s['arrival_delay_s']['max']} s")
        print(pipe.lat.format_summary())


if __name__ == "__main__":
    main()
