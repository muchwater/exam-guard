"""Browser view of the pipeline, served from the board: one page + a Server-Sent Events stream.

    python -m demo.live ... --web 8765                  # live (board)
    python -m replay.run ... --speed 1 --web 8765       # same page from a recording
    remote client:  ssh -N -L 8765:127.0.0.1:8765 rubik   then open http://localhost:8765

Endpoints
  /             demo/web/index.html (no external resources: works without internet)
  /events       SSE: a "hello" message (thresholds, mode), then an update every PUSH_S
  /video.mjpg   annotated camera frames (multipart JPEG), only while vision runs
  /state.json   one full snapshot, for scripts and tests
Privacy: only counts, decisions, events and alerts leave the process. Device MACs are replaced by aliases
("기기 1", in order of appearance); no address, payload or frame is sent.
Binding: 127.0.0.1 by default, reachable through an SSH tunnel; HOST 0.0.0.0 exposes the page to the board's LAN.
"""
from __future__ import annotations

import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

import cv2

from common.events import PacketRecord

BIN_S = 0.1          # display only: timeline bin width (an upload burst lasts ~0.1-0.4 s, docs/monitor_mode_test.md)
SPAN_S = 30.0        # display only: timeline length
PUSH_S = 0.25        # display only: update period of /events
JPEG_FPS = 10.0      # display only: max frame rate of /video.mjpg
JPEG_QUALITY = 70    # display only
KEEP_BURSTS = 5000   # display only: bursts kept for the scatter (a 16-min calibration session had ~350)
PAGE = Path(__file__).with_name("web") / "index.html"


def _r(x: Optional[float], nd: int = 3) -> Optional[float]:
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


class WebState:
    """Everything the page shows. The pipeline thread writes (on_packet / on_frame / sync), HTTP threads read."""

    def __init__(self, cfg: dict, pipe, mode: str, source: str = ""):
        self.lock = threading.Lock()
        self.frame_cv = threading.Condition()
        self.cfg, self.pipe, self.mode, self.source = cfg, pipe, mode, source
        self.allow = {m.lower() for m in cfg["capture"]["allowed_macs"]} if isinstance(
            cfg["capture"].get("allowed_macs"), list) else set()
        self.alias: dict[str, str] = {}
        self.bins: dict[int, list[int]] = {}               # bin index -> [uplink data, downlink data, BlockAck, other]
        self.totals = [0, 0, 0, 0]
        self.bursts: list[dict] = []
        self.events: list[dict] = []
        self.alerts: list[dict] = []
        self.open: list[dict] = []
        self.now: Optional[float] = None
        self.last_pkt: Optional[float] = None
        self.final = False
        self.extra: dict = {}                              # live: capture stats (demo.live)
        self.started = time.time()
        self._n_ev = self._n_al = 0
        self.jpeg: Optional[bytes] = None
        self.jpeg_seq = 0
        self._jpeg_t = 0.0
        self._view = None
        det = pipe.net
        self.detector = det.name
        self.thresholds = None
        if det.name == "count_rule":
            det.on_burst = self._on_burst
            self.thresholds = {"min_up_mpdus": det.min_up_mpdus, "min_up_share": det.min_up_share,
                               "burst_gap_s": det.burst_gap_s}
        self.vision = pipe.vision is not None
        self.hello = {"type": "hello", "mode": mode, "source": source, "detector": self.detector,
                      "thresholds": self.thresholds, "vision": self.vision, "bin_s": BIN_S, "span_s": SPAN_S,
                      "channel": cfg["capture"].get("channel"), "ba_recon": bool(cfg["capture"].get("ba_recon"))}

    # -------------------------------------------------------------- writers (pipeline thread)
    def dev(self, mac: Optional[str]) -> str:
        if mac not in self.alias:
            self.alias[mac] = f"기기 {len(self.alias) + 1}"
        return self.alias[mac]

    def _kind(self, p: PacketRecord) -> int:
        if p.is_data and p.to_ds and not p.from_ds and p.addr2 in self.allow:
            return 0
        if p.is_data and p.from_ds and not p.to_ds and p.addr1 in self.allow:
            return 1
        if p.ftype == 1 and p.subtype == 9:
            return 2
        return 3

    def on_packet(self, p: PacketRecord) -> None:
        k = self._kind(p)
        i = int(math.floor(p.ts / BIN_S))
        with self.lock:
            b = self.bins.get(i)
            if b is None:
                b = self.bins[i] = [0, 0, 0, 0]
            b[k] += 1
            self.totals[k] += 1
            self.last_pkt = p.ts if self.last_pkt is None else max(self.last_pkt, p.ts)

    def _on_burst(self, b: dict) -> None:
        with self.lock:
            self.bursts.append({"id": len(self.bursts), "dev": self.dev(b["device"]), "t0": _r(b["t_start"]),
                                "t1": _r(b["t_end"]), "up": b["n_up"], "down": b["n_down"],
                                "share": _r(b["up_share"], 4), "event": b["event"]})
            if len(self.bursts) > KEEP_BURSTS:
                del self.bursts[: len(self.bursts) - KEEP_BURSTS]

    def on_frame(self, ts: float, img) -> None:
        """Annotated video for /video.mjpg (vision runs); encodes at most JPEG_FPS frames per second."""
        t = time.monotonic()
        if img is None or t - self._jpeg_t < 1.0 / JPEG_FPS:
            return
        self._jpeg_t = t
        if self._view is None:
            from demo.view import DemoView
            self._view = DemoView(self.cfg, None)
        for a in self.pipe.alerts[len(self._view.alerts):]:
            self._view.on_alert(a)
        ok, buf = cv2.imencode(".jpg", self._view.overlay(ts, img, self.pipe), [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if ok:
            with self.frame_cv:
                self.jpeg, self.jpeg_seq = buf.tobytes(), self.jpeg_seq + 1
                self.frame_cv.notify_all()

    def sync(self, now: float, wall: Optional[float] = None, final: bool = False) -> None:
        """Pick up new events/alerts from the pipeline. now: data time that is complete; wall: when it became known
        (live: host clock, so t_detect - t_end is the detection delay; replay: data time)."""
        det = self.pipe.net
        with self.lock:
            self.now = now if self.now is None else max(self.now, now)
            t_det = wall if wall is not None else now
            for e in self.pipe.net_events[self._n_ev:]:
                f = e.features
                self.events.append({"id": len(self.events), "dev": self.dev(e.device), "t0": _r(e.t_start),
                                    "t1": _r(e.t_end), "t_detect": _r(max(t_det, e.t_end)), "score": _r(e.score, 4),
                                    "up": f.get("n_up"), "down": f.get("n_down"), "share": _r(f.get("up_share"), 4)})
            self._n_ev = len(self.pipe.net_events)
            for a in self.pipe.alerts[self._n_al:]:
                self.alerts.append({"id": len(self.alerts), "t": _r(a.ts), "seat": a.seat, "behavior": a.behavior.label,
                                    "dev": self.dev(a.net.device), "net_t0": _r(a.net.t_start), "net_t1": _r(a.net.t_end)})
            self._n_al = len(self.pipe.alerts)
            self.open = [{"dev": self.dev(o["device"]), "t0": _r(o["t_start"]), "t1": _r(o["t_end"]), "up": o["n_up"],
                          "down": o["n_down"], "share": _r(o["up_share"], 4)}
                         for o in (det.open_bursts() if hasattr(det, "open_bursts") else [])]
            self.final = self.final or final
            lo = int(math.floor((self.now - SPAN_S) / BIN_S)) - 2
            for i in [i for i in self.bins if i < lo]:
                del self.bins[i]

    # -------------------------------------------------------------- readers (HTTP threads)
    def _status(self) -> dict:
        now = self.now
        rates = [0, 0, 0, 0]
        if now is not None:
            i1 = int(math.floor(now / BIN_S))
            n = max(1, int(round(1.0 / BIN_S)))
            for i in range(i1 - n + 1, i1 + 1):
                for k, v in enumerate(self.bins.get(i, (0, 0, 0, 0))):
                    rates[k] += v
        return {"now": _r(now), "wall": _r(time.time()), "uptime_s": _r(time.time() - self.started, 1),
                "final": self.final, "totals": dict(zip(("up", "down", "ba", "other"), self.totals)),
                "rate_per_s": dict(zip(("up", "down", "ba", "other"), rates)),
                "last_pkt_age_s": _r(now - self.last_pkt, 2) if now is not None and self.last_pkt is not None else None,
                "devices": len(self.alias), "n_events": len(self.events), "n_alerts": len(self.alerts),
                "n_bursts": len(self.bursts), "video_frames": self.jpeg_seq, **self.extra}

    def _bins(self) -> dict:
        if self.now is None:
            return {"i0": None, "up": [], "down": [], "ba": []}
        i1 = int(math.floor(self.now / BIN_S))
        i0 = i1 - int(round(SPAN_S / BIN_S)) + 1
        rows = [self.bins.get(i, (0, 0, 0, 0)) for i in range(i0, i1 + 1)]
        return {"i0": i0, "up": [r[0] for r in rows], "down": [r[1] for r in rows], "ba": [r[2] for r in rows]}

    def update(self, cur: dict) -> dict:
        """The next /events message for one client; cur holds how much of each list it already has."""
        with self.lock:
            b0 = self.bursts[0]["id"] if self.bursts else 0
            msg = {"type": "update", "status": self._status(), "bins": self._bins(), "open": self.open,
                   "bursts": [b for b in self.bursts[max(0, cur.get("bursts", 0) - b0):]],
                   "events": self.events[cur.get("events", 0):], "alerts": self.alerts[cur.get("alerts", 0):]}
            cur["bursts"] = (self.bursts[-1]["id"] + 1) if self.bursts else 0
            cur["events"], cur["alerts"] = len(self.events), len(self.alerts)
        return msg

    def snapshot(self) -> dict:
        return {"hello": self.hello, **self.update({})}


def _handler(state: WebState):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:                # quiet: the pipeline prints its own log
            pass

        def _head(self, code: int, ctype: str, extra: Optional[dict] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def do_GET(self) -> None:                           # noqa: N802 (http.server API)
            path = self.path.split("?")[0]
            try:
                if path in ("/", "/index.html"):
                    page = PAGE.read_bytes()
                    self._head(200, "text/html; charset=utf-8", {"Content-Length": str(len(page))})
                    self.wfile.write(page)
                elif path == "/state.json":
                    body = json.dumps(state.snapshot(), ensure_ascii=False).encode()
                    self._head(200, "application/json; charset=utf-8", {"Content-Length": str(len(body))})
                    self.wfile.write(body)
                elif path == "/events":
                    self._events()
                elif path == "/video.mjpg":
                    self._video()
                else:
                    self._head(404, "text/plain; charset=utf-8")
                    self.wfile.write(b"not found\n")
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _events(self) -> None:
            self._head(200, "text/event-stream; charset=utf-8", {"Connection": "keep-alive", "X-Accel-Buffering": "no"})
            self.wfile.write(f"data: {json.dumps(state.hello, ensure_ascii=False)}\n\n".encode())
            cur: dict = {}
            while True:
                msg = state.update(cur)
                self.wfile.write(f"data: {json.dumps(msg, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
                time.sleep(PUSH_S)

        def _video(self) -> None:
            self._head(200, "multipart/x-mixed-replace; boundary=frame")
            seen = -1
            while True:
                with state.frame_cv:
                    state.frame_cv.wait_for(lambda s=seen: state.jpeg_seq != s, timeout=5.0)
                    jpg, seen = state.jpeg, state.jpeg_seq
                if jpg is None:
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                self.wfile.flush()

    return H


def serve(state: WebState, spec: str) -> ThreadingHTTPServer:
    """spec: "PORT" (127.0.0.1) or "HOST:PORT". Serves in a daemon thread; returns the server."""
    host, _, port = spec.rpartition(":")
    srv = ThreadingHTTPServer((host or "127.0.0.1", int(port)), _handler(state))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    h, p = srv.server_address[:2]
    print(f"[web] serving http://{h}:{p}/  (remote: ssh -N -L {p}:127.0.0.1:{p} <board>, then http://localhost:{p}/)",
          flush=True)
    return srv
