"""Demo view: video with seats/skeletons/states, pipeline panel, suspicion scores, network timeline.

Layout (one image):  [ video + overlay                         | EXAM-GUARD panel                    ]
                     [ network timeline (uplink bytes per bin, net events) + per-seat behaviour bars    ]
Video overlay: seat cells (tinted, outlined; the identified seat in red), each person's box coloured by state
(seat colour / B2 active orange / alert red) with a seat badge, stage-0 seat setup (anchors gathering), an alert
banner. Panel: pipeline counters and timings (real values of this run: backend name, vision.total from the latency
log, frames and packets seen), the alert log, a suspicion-score bar per seat (-log10 of the Bonferroni-adjusted
p-value of fusion/seat_evidence.py, with the alpha line when fusion.evidence.alpha is set) and its history over the
uploads. Every number on screen comes from the pipeline; nothing is decorative.
Shared by replay (replay.run --render/--show) and the live demo (demo.live).
"""
from __future__ import annotations

import collections
import math
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from common.events import Alert

LOG_W = 440          # pixels, layout only
STRIP_H = 160
BINS = 120           # timeline bars across the strip, layout only
RENDER_H = 720       # rows of the video in the composed view (larger inputs are scaled down), layout only
BANNER_S = 3.0       # display only: how long the alert banner stays over the video
READY_S = 2.0        # display only: how long "seats ready" stays after stage 0
# seat colours (BGR), chosen away from the state colours orange (B2 active) and red (alert); layout only
SEAT_COLORS = [(230, 160, 60), (170, 190, 40), (200, 110, 170), (90, 190, 90), (200, 180, 140), (60, 160, 200),
               (160, 120, 230), (120, 200, 200)]
ORANGE, RED, WHITE, GREY = (0, 165, 255), (40, 40, 235), (235, 235, 235), (150, 150, 150)
FONT = cv2.FONT_HERSHEY_SIMPLEX


def _seat_color(name: str) -> tuple[int, int, int]:
    digits = "".join(c for c in name if c.isdigit())
    return SEAT_COLORS[(int(digits) - 1) % len(SEAT_COLORS)] if digits else SEAT_COLORS[0]


def _score(p_adj: float) -> float:
    return -math.log10(max(p_adj, 1e-12))


def _label(img, text, org, scale, color, thick=1, bg=None):
    (w, h), base = cv2.getTextSize(text, FONT, scale, thick)
    x, y = org
    if bg is not None:
        cv2.rectangle(img, (x - 3, y - h - 4), (x + w + 3, y + base), bg, -1)
    cv2.putText(img, text, (x, y), FONT, scale, color, thick, cv2.LINE_AA)
    return w


class DemoView:
    def __init__(self, cfg: dict, out_path: Optional[Path] = None, show: bool = False, fps: Optional[float] = None):
        """fps: playback rate written into out_path; pass the rate the frames were taken at (replay: from the
        video's frame timestamps), or the render plays faster or slower than real time."""
        if out_path is not None and not fps:
            raise ValueError("DemoView: fps is required to write a render")
        self.fps = fps
        self.span = float(cfg["demo"]["timeline_s"])
        self.hold = float(cfg["demo"]["alert_hold_s"])
        self.kpt_conf = float(cfg["vision"]["pose"]["kpt_conf"])
        self.alpha = (cfg.get("fusion", {}).get("evidence") or {}).get("alpha")
        self.ba_recon = bool(cfg.get("capture", {}).get("ba_recon"))
        self.out_path, self.show = out_path, show
        self.writer = None
        self.up: collections.deque = collections.deque()      # (ts, bytes) uplink data frames
        self.alerts: list[Alert] = []
        self.log: collections.deque = collections.deque(maxlen=7)
        self.n_frames = self.n_pkts = self.n_up = 0
        self.history: list[dict[str, float]] = []             # score per seat after each upload
        self._n_net = 0
        self._ready_at: Optional[float] = None
        self._scores: list = []
        self._scores_key = None

    # --- inputs -----------------------------------------------------------------------------------
    def on_packet(self, pkt) -> None:
        self.n_pkts += 1
        if pkt.is_data and pkt.to_ds and not pkt.from_ds:
            self.up.append((pkt.ts, pkt.frame_len))
            self.n_up += 1

    def on_alert(self, a: Alert) -> None:
        self.alerts.append(a)
        import time as _t
        f = a.net.features
        size = f"{f['n_up']} MPDU" if "n_up" in f else f"{f.get('total_bytes', '?')}B"
        self.log.appendleft(f"{_t.strftime('%H:%M:%S', _t.localtime(a.ts))}  {a.seat}  {a.behavior.label} + upload {size}")

    # --- seat evidence ------------------------------------------------------------------------------
    def _ranking(self, pipe, now: float = 0.0) -> list:
        ev = getattr(pipe, "evidence", None)
        if ev is None or not ev.devices():
            return []
        # recompute when an event arrives and once a second: the chance probabilities shrink as the observed
        # period grows, so a ranking cached at the last event would show stale (too large) p-values
        key = (len(pipe.net_events), len(pipe.beh_events), int(now))
        if key != self._scores_key:
            self._scores_key = key
            self._scores = ev.ranking(ev.devices()[0])
        return self._scores

    def _update_history(self, now: float, pipe) -> None:
        """One point per upload; the newest point follows the score until the next upload, because the B2 event
        that matches an upload closes only after it (the score right at the upload would miss its own match)."""
        r = self._ranking(pipe, now)
        if len(pipe.net_events) != self._n_net:
            self._n_net = len(pipe.net_events)
            if r:
                self.history.append({})
        if self.history and r:
            self.history[-1] = {s.seat: _score(s.p_adj) for s in r}

    # --- video overlay ------------------------------------------------------------------------------
    def overlay(self, now: float, img: np.ndarray, pipe) -> np.ndarray:
        """The video frame with seats, people, states and banners drawn on it (also the browser view's video)."""
        from vision.pose import draw
        frame = img.copy()
        k = max(1.0, frame.shape[0] / 540)                # text keeps its size on large frames
        hot = {a.seat for a in self.alerts if now - a.ts <= self.hold}
        if pipe.vision is None:
            return frame
        v = pipe.vision
        scores = {s.seat: s for s in self._ranking(pipe, now)}
        if v.seats is None and v.seat_init is not None:              # stage 0: gathering anchors
            for f in v.seat_init.frames:
                for x, y in f:
                    cv2.circle(frame, (int(x), int(y)), int(3 * k), (255, 255, 0), -1, cv2.LINE_AA)
            _label(frame, "STAGE 0  SEAT SETUP", (int(12 * k), int(30 * k)), 0.75 * k, (255, 255, 0), max(2, int(2 * k)),
                   bg=(30, 30, 30))
            _label(frame, f"locating examinees in the first {v.seat_init.seconds:.1f} s", (int(12 * k), int(52 * k)),
                   0.5 * k, WHITE, max(1, int(k)), bg=(30, 30, 30))
        if v.seats is not None:
            if self._ready_at is None:
                self._ready_at = now
            tint = frame.copy()
            for name, poly in v.seats.polys.items():
                ident = name in scores and scores[name].identified
                cv2.fillPoly(tint, [poly.astype(np.int32)], RED if ident else _seat_color(name))
            frame = cv2.addWeighted(tint, 0.10, frame, 0.90, 0)
            for name, poly in v.seats.polys.items():
                ident = name in scores and scores[name].identified
                col = RED if (ident or name in hot) else _seat_color(name)
                cv2.polylines(frame, [poly.astype(np.int32)], True, col, max(2, int((3 if col == RED else 1.5) * k)),
                              cv2.LINE_AA)
            if self._ready_at is not None and now - self._ready_at <= READY_S and v.seat_init_result:
                n = len(v.seat_init_result["seats"])
                _label(frame, f"SEATS READY: {n} examinees  (Voronoi cells of shoulder anchors)",
                       (int(12 * k), int(30 * k)), 0.6 * k, (255, 255, 0), max(2, int(2 * k)), bg=(30, 30, 30))
        persons = pipe.last_pose.persons if pipe.last_pose is not None else []
        active = v.action.seg.active() if v.action is not None else {}
        for p in persons:
            x1, y1, x2, y2 = (int(c) for c in p.bbox)
            ident = p.seat in scores and scores[p.seat].identified
            if p.seat in hot or ident:
                col, state = RED, ("ALERT" if p.seat in hot else "IDENTIFIED")
            elif p.seat in active:
                col, state = ORANGE, active[p.seat]
            else:
                col, state = (_seat_color(p.seat) if p.seat else GREY), None
            cv2.rectangle(frame, (x1, y1), (x2, y2), col, max(2, int(2 * k)), cv2.LINE_AA)
            if p.seat:
                badge = p.seat
                if p.seat in scores and scores[p.seat].uploads:
                    s = scores[p.seat]
                    badge += f"  {s.matches}/{s.uploads}"
                _label(frame, badge, (x1 + 2, y1 - int(6 * k)), 0.5 * k, (20, 20, 20), max(1, int(k)), bg=col)
            if state:
                _label(frame, state, (x1 + 2, y2 + int(18 * k)), 0.5 * k, (20, 20, 20), max(1, int(k)), bg=col)
        draw(frame, persons, self.kpt_conf)
        banner = [a for a in self.alerts if now - a.ts <= BANNER_S]
        if banner:
            a = banner[-1]
            f = a.net.features
            size = f"{f['n_up']} MPDU" if "n_up" in f else f"{f.get('total_bytes', '?')} B"
            h = int(46 * k)
            band = frame.copy()
            cv2.rectangle(band, (0, frame.shape[0] - h), (frame.shape[1], frame.shape[0]), RED, -1)
            frame = cv2.addWeighted(band, 0.75, frame, 0.25, 0)
            _label(frame, f"ALERT  {a.seat}:  {a.behavior.label}  +  Wi-Fi upload {size}",
                   (int(14 * k), frame.shape[0] - int(15 * k)), 0.8 * k, WHITE, max(2, int(2 * k)))
        return frame

    # --- right panel ----------------------------------------------------------------------------------
    def _panel(self, now: float, h: int, pipe) -> np.ndarray:
        panel = np.full((h, LOG_W, 3), 22, np.uint8)
        hot = {a.seat for a in self.alerts if now - a.ts <= self.hold}
        y = 34
        _label(panel, "EXAM-GUARD", (14, y), 0.95, WHITE, 2)
        y += 22
        _label(panel, "Wi-Fi uplink x pose fusion, on-device", (14, y), 0.45, GREY)
        y += 30
        _label(panel, "PIPELINE", (14, y), 0.5, (255, 255, 0), 1)
        lat = pipe.lat.samples.get("vision.total") if hasattr(pipe, "lat") else None
        backend = getattr(getattr(pipe.vision, "runner", None), "name", "-") if pipe.vision else "-"
        vt = f"{lat[-1]:5.1f} ms  (mean {sum(lat) / len(lat):.1f})" if lat else "-"
        lines = [("pose backend", backend), ("vision.total", vt), ("video frames", f"{self.n_frames}"),
                 ("Wi-Fi frames in", f"{self.n_pkts}"),
                 ("uplink MPDUs" + (" (BlockAck)" if self.ba_recon else ""), f"{self.n_up}"),
                 ("events", f"upload {len(pipe.net_events)}   B2 {len(pipe.beh_events)}   alert {len(self.alerts)}")]
        for name, val in lines:
            y += 20
            _label(panel, name, (20, y), 0.42, GREY)
            _label(panel, val, (190, y), 0.42, WHITE)
        y += 30
        _label(panel, "ALERTS", (14, y), 0.5, RED if hot else (255, 255, 0), 1)
        for line in self.log:
            y += 18
            _label(panel, line, (20, y), 0.38, WHITE)
        y = max(y, 330) + 30
        title = "SUSPICION SCORE  -log10 p (adjusted)"
        _label(panel, title, (14, y), 0.5, (255, 255, 0), 1)
        bars_top = y + 8
        ranking = self._ranking(pipe, now)
        thr = _score(self.alpha) if self.alpha else None
        top = max([_score(s.p_adj) for s in ranking] + [thr or 0, 2.0])
        x0, bw = 70, LOG_W - 70 - 110
        for s in ranking[:6]:
            y += 24
            sc = _score(s.p_adj)
            col = RED if s.identified else _seat_color(s.seat)
            _label(panel, s.seat, (20, y), 0.5, col, 1)
            cv2.rectangle(panel, (x0, y - 13), (x0 + bw, y + 1), (50, 50, 50), -1)
            cv2.rectangle(panel, (x0, y - 13), (x0 + int(bw * sc / top), y + 1), col, -1)
            _label(panel, f"{s.matches}/{s.uploads}  p={s.p_value:.1g}", (x0 + bw + 8, y - 1), 0.38, WHITE)
        if thr and ranking:
            xt = x0 + int(bw * thr / top)
            cv2.line(panel, (xt, bars_top), (xt, y + 4), (255, 255, 255), 1, cv2.LINE_AA)
            _label(panel, f"alpha {self.alpha:g}", (xt - 30, y + 18), 0.35, GREY)
            ident = [s.seat for s in ranking if s.identified]
            if ident:
                y += 40
                _label(panel, f"IDENTIFIED: {', '.join(ident)}", (20, y), 0.6, RED, 2)
        # score history over the uploads
        gy0, gy1 = h - 150, h - 20
        if self.history and gy0 > y + 30:
            _label(panel, "score after each upload", (14, gy0 - 8), 0.42, GREY)
            gx0, gx1 = 40, LOG_W - 20
            cv2.rectangle(panel, (gx0, gy0), (gx1, gy1), (60, 60, 60), 1)
            n = max(2, len(self.history))
            ymax = max([max(hh.values()) for hh in self.history] + [thr or 0, 2.0]) * 1.1
            px = lambda i: gx0 + int((gx1 - gx0) * i / (n - 1))                   # noqa: E731
            py = lambda v: gy1 - int((gy1 - gy0) * v / ymax)                       # noqa: E731
            if thr:
                cv2.line(panel, (gx0, py(thr)), (gx1, py(thr)), (200, 200, 200), 1, cv2.LINE_AA)
            for seat in sorted({s for hh in self.history for s in hh}):
                pts = [(px(i), py(hh.get(seat, 0.0))) for i, hh in enumerate(self.history)]
                ident = any(s.seat == seat and s.identified for s in ranking)
                col = RED if ident else _seat_color(seat)
                for a, b in zip(pts, pts[1:]):
                    cv2.line(panel, a, b, col, 2, cv2.LINE_AA)
                for pt in pts:
                    cv2.circle(panel, pt, 3, col, -1, cv2.LINE_AA)
            for i in range(len(self.history)):
                _label(panel, str(i + 1), (px(i) - 4, gy1 + 14), 0.35, GREY)
        return panel

    # --- bottom timeline ------------------------------------------------------------------------------
    def _timeline(self, now: float, width: int, pipe) -> np.ndarray:
        img = np.full((STRIP_H, width, 3), 30, np.uint8)
        t0 = now - self.span
        while self.up and self.up[0][0] < t0:
            self.up.popleft()
        x = lambda t: int((t - t0) / self.span * (width - 1))  # noqa: E731
        bins = np.zeros(BINS)
        for ts, b in self.up:
            bins[min(BINS - 1, int((ts - t0) / self.span * BINS))] += b
        top = 20
        h_net = 70
        if bins.max() > 0:
            bw = width / BINS
            for i, v in enumerate(bins):
                hh = int(v / bins.max() * (h_net - 4))
                cv2.rectangle(img, (int(i * bw), top + h_net - hh), (int((i + 1) * bw) - 1, top + h_net), (200, 160, 60), -1)
        for e in pipe.net_events:
            if e.t_end >= t0:
                cv2.rectangle(img, (max(0, x(e.t_start)), top), (x(e.t_end) + 1, top + h_net), (0, 200, 255), 2)
        _label(img, f"Wi-Fi uplink bytes / {self.span / BINS:.2f} s   (boxes: upload events)", (6, 14), 0.45, (220, 220, 220))
        seats = sorted({e.seat for e in pipe.beh_events} | set(getattr(pipe.vision.action.seg, "runs", {}) if pipe.vision else []))
        y = top + h_net + 8
        rows = max(1, len(seats))
        rh = max(8, (STRIP_H - y - 4) // rows)
        for i, s in enumerate(seats):
            yy = y + i * rh
            _label(img, s, (2, yy + rh - 2), 0.35, _seat_color(s))
            for e in pipe.beh_events:
                if e.seat == s and e.t_end >= t0:
                    cv2.rectangle(img, (max(40, x(e.t_start)), yy), (x(e.t_end) + 1, yy + rh - 2), _seat_color(s), -1)
        cv2.line(img, (width - 1, 0), (width - 1, STRIP_H), (255, 255, 255), 1)
        return img

    def on_frame(self, now: float, img: np.ndarray, pipe) -> None:
        self.n_frames += 1
        self._update_history(now, pipe)
        frame = self.overlay(now, img, pipe)
        if frame.shape[0] > RENDER_H:
            frame = cv2.resize(frame, (round(frame.shape[1] * RENDER_H / frame.shape[0]), RENDER_H),
                               interpolation=cv2.INTER_AREA)
        top = np.hstack([frame, self._panel(now, frame.shape[0], pipe)])
        out = np.vstack([top, self._timeline(now, top.shape[1], pipe)])
        if self.out_path is not None:
            if self.writer is None:
                self.writer = cv2.VideoWriter(str(self.out_path), cv2.VideoWriter_fourcc(*"mp4v"), self.fps,
                                              (out.shape[1], out.shape[0]))
            self.writer.write(out)
        if self.show:
            cv2.imshow("exam-guard", out)
            cv2.waitKey(1)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.release()
        if self.show:
            cv2.destroyAllWindows()
