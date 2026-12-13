"""Live 802.11 sniffer: tcpdump (kernel BPF own-MAC filter) -> pcap file + frame stream.

tcpdump writes the filtered pcap stream to stdout (`--immediate-mode -U -w -`); this module tees the
bytes to disk (so every live run can be replayed) and decodes them on the fly.
Frames of non-team devices are dropped by the kernel BPF filter before user space.

    sudo python -m capture.sniffer --out data/raw/run1.pcap --duration 60 [--config configs/site_x.yaml]

LiveFeed turns the raw frames into PacketRecords in time order for the live pipeline: with capture.ba_recon it
first rebuilds the team devices' MPDUs from BlockAcks (capture/ba_recon.py), exactly as replay does on the
recorded pcap, and it releases a time only once every frame up to it has arrived (capture.delivery_delay_s).
"""
from __future__ import annotations

import argparse
import os
import queue
import subprocess
import threading
import time
from array import array
from pathlib import Path
from typing import BinaryIO, Callable, Optional

import numpy as np

from capture.ba_recon import PPDU_MAX_S, StreamReconstructor
from capture.dot11 import LINKTYPE_IEEE802_11_RADIOTAP, parse_frame
from capture.macfilter import MacAllowlist
from capture.pcap_io import iter_packets, iter_raw
from common.config import load_config, require
from common.events import PacketRecord


class _Tee:
    """File-like reader that copies everything it reads to a second file."""

    def __init__(self, src: BinaryIO, dst: BinaryIO):
        self.src, self.dst = src, dst

    def read(self, n: int) -> bytes:
        b = self.src.read(n)
        if b:
            self.dst.write(b)
            self.dst.flush()
        return b


def tcpdump_cmd(iface: str, allow: MacAllowlist, snaplen: int) -> list[str]:
    # --immediate-mode: hand each packet to tcpdump as it arrives instead of when a capture buffer block fills or
    # times out (tcpdump(1), pcap_set_immediate_mode(3PCAP)); -U: write each packet to the pipe right away
    cmd = ["tcpdump", "-i", iface, "-y", "IEEE802_11_RADIO", "--immediate-mode", "-U", "-w", "-", "-s", str(snaplen),
           "--time-stamp-precision=micro", allow.bpf()]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    return cmd


class LiveSniffer:
    """Runs tcpdump in a thread; decoded frames go to `self.queue` (or `on_packet`).

    raw=True: the queue gets (ts, radiotap + MAC bytes, arrival time.time()) instead, for LiveFeed."""

    def __init__(self, iface: str, allow: MacAllowlist, out_path: str | Path, snaplen: int,
                 on_packet: Optional[Callable[[PacketRecord], None]] = None, raw: bool = False):
        self.iface, self.allow, self.out_path, self.snaplen = iface, allow, Path(out_path), snaplen
        self.queue: "queue.Queue" = queue.Queue()
        self.on_packet = on_packet or self.queue.put
        self.raw = raw
        self.proc: Optional[subprocess.Popen] = None
        self.thread: Optional[threading.Thread] = None
        self.n = 0
        self.error: Optional[str] = None

    def start(self) -> "LiveSniffer":
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(tcpdump_cmd(self.iface, self.allow, self.snaplen),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self

    def _loop(self) -> None:
        assert self.proc and self.proc.stdout
        with open(self.out_path, "wb") as f:
            if self.raw:
                for ts, data, _orig, lt in iter_raw(_Tee(self.proc.stdout, f)):
                    if lt != LINKTYPE_IEEE802_11_RADIOTAP:
                        self.error = f"linktype {lt}: monitor mode with radiotap headers expected"
                        break
                    self.n += 1
                    self.queue.put((ts, data, time.time()))
            else:
                for pkt in iter_packets(_Tee(self.proc.stdout, f), self.allow):  # 2nd allowlist check
                    self.n += 1
                    self.on_packet(pkt)
        rc = self.proc.wait()
        if rc not in (0, -15):
            self.error = (self.proc.stderr.read() or b"").decode(errors="replace").strip()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        if self.thread:
            self.thread.join(timeout=5)


class LiveFeed:
    """Raw sniffer frames -> (BlockAck reconstruction) -> allowlisted PacketRecords in time order.

    A frame reaches this process at most delivery_delay_s after its capture timestamp, so at host time `now` every
    frame up to now - delivery_delay_s is in; with reconstruction a pseudo frame can still be placed up to PPDU_MAX_S
    before that. final_time(now) is the latest time that is complete; poll(now) returns the packets up to it, so
    the detectors see the same sequence as replay.run on the recorded pcap. Frames that arrive later than the delay
    allows are still passed on and counted in stats()["late"].
    """

    def __init__(self, sniffer: LiveSniffer, allow: MacAllowlist, delivery_delay_s: float, ba_recon: bool,
                 stale_s: Optional[float] = None):
        self.sniffer, self.allow, self.delay, self.ba_recon = sniffer, allow, float(delivery_delay_s), ba_recon
        self.recon = StreamReconstructor(sorted(allow.macs), stale_s)
        self.recon.passthrough = not ba_recon                # reorder buffer only
        self.ready: list[tuple[float, bytes]] = []             # final in capture order, not yet due (> final time)
        self.released = float("-inf")
        self.delays = array("d")                        # 8 B per frame (capped below): exam-length runs
        self.late = 0
        self.n_in = 0

    def final_time(self, now: float) -> float:
        return now - self.delay - (PPDU_MAX_S if self.ba_recon else 0.0)

    def _emit(self, frames: list[tuple[float, bytes]]) -> list[PacketRecord]:
        out = []
        for ts, data in frames:
            p = parse_frame(ts, data, len(data), LINKTYPE_IEEE802_11_RADIOTAP)
            if p is not None and self.allow.match(p):        # 2nd allowlist check
                out.append(p)
        return out

    def poll(self, now: float) -> list[PacketRecord]:
        frames: list[tuple[float, bytes]] = []
        while True:
            try:
                ts, data, t_arr = self.sniffer.queue.get_nowait()
            except queue.Empty:
                break
            self.n_in += 1
            if len(self.delays) < 2_000_000:
                self.delays.append(t_arr - ts)
            if ts <= self.released:
                self.late += 1
            self.ready += self.recon.push(ts, data)
        until = self.final_time(now)
        self.ready += self.recon.release(until)
        k = 0
        while k < len(self.ready) and self.ready[k][0] <= until:   # camera frames up to `until` come in between
            k += 1
        frames, self.ready = self.ready[:k], self.ready[k:]
        self.released = max(self.released, until)
        return self._emit(frames)

    def flush(self) -> list[PacketRecord]:
        """End of the run (sniffer stopped): every frame still queued or buffered."""
        out = self.poll(time.time())
        rest, self.ready = self.ready + self.recon.flush(), []
        return out + self._emit(rest)

    def stats(self) -> dict:
        d = np.frombuffer(self.delays, dtype=np.float64) if len(self.delays) else np.zeros(0)
        def q(x: float):
            return float(np.quantile(d, x)) if d.size else None
        return {"frames_in": self.n_in, "late": self.late, "delivery_delay_s_used": self.delay,
                "arrival_delay_s": {"n": int(d.size), "p50": q(0.5), "p99": q(0.99), "p999": q(0.999),
                                    "max": float(d.max()) if d.size else None},
                "reconstructed_mpdus": {k: sum(n for (_d, kk), n in self.recon.counts.items() if kk == k)
                                        for k in ("up", "down")},
                "blockacks_by_type": {str(k): v for k, v in sorted(self.recon.ba_types.items())},
                "stale_mpdus_left_out": {k: sum(n for (_d, kk), n in self.recon.stale.items() if kk == k)
                                         for k in ("up", "down")}}


def from_config(out_path: str | Path, cfg: dict | None = None, **kw) -> LiveSniffer:
    cfg = cfg or load_config()
    iface, snaplen = require(cfg, "capture.iface", "capture.snaplen")
    return LiveSniffer(iface, MacAllowlist.from_config(cfg), out_path, snaplen, **kw)


def main() -> None:
    ap = argparse.ArgumentParser(description="Capture own-device 802.11 frames to pcap (interface already in monitor "
                                             "mode: capture.monitor_setup); reports frame arrival delays.")
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration", type=float, default=None, help="seconds; default: until Ctrl-C")
    ap.add_argument("--config", action="append", default=[], help="override yaml (repeatable)")
    a = ap.parse_args()
    s = from_config(a.out, load_config(*a.config), raw=True).start()
    delays: list[float] = []
    t0 = time.time()
    try:
        while a.duration is None or time.time() - t0 < a.duration:
            time.sleep(0.2)
            while True:
                try:
                    ts, _data, t_arr = s.queue.get_nowait()
                except queue.Empty:
                    break
                delays.append(t_arr - ts)
            print(f"\r{s.n} frames", end="", flush=True)
            if s.proc and s.proc.poll() is not None:
                break
    except KeyboardInterrupt:
        pass
    s.stop()
    print(f"\nsaved {s.n} frames to {a.out}" + (f"\ntcpdump error: {s.error}" if s.error else ""))
    if delays:
        d = np.asarray(delays)
        print("arrival delay (time.time() at arrival - capture timestamp) [ms]: "
              + ", ".join(f"{k} {1e3 * v:.2f}" for k, v in (("p50", np.quantile(d, .5)), ("p99", np.quantile(d, .99)),
                                                            ("p99.9", np.quantile(d, .999)), ("max", d.max())))
              + f"  (n={d.size})")


if __name__ == "__main__":
    main()
