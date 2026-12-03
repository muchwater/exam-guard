"""Reconstruct a device's data-frame (MPDU) progress from BlockAck frames, for sniffers that cannot decode its data.

    python -m capture.ba_recon --in capture.pcap --out recon.pcap --device <team MAC> [--device ...]

Why (docs/monitor_mode_test.md, 2026-11-27): the board's RTL8192EU decodes the HT-SIG of every HT PPDU but fails the
CRC of all of them (BB counter 0xF90 during uploads: HT OK 0, HT CRC error ~134/s), because the team device and the AP
use LDPC (both advertise it in HT Capabilities) and the RTL8192E has no LDPC decoder (vendor driver
hal/rtl8192e/rtl8192e_hal_init.c: HAL_DEF_RX_LDPC = FALSE). Control frames are sent at legacy rates and are received.

A compressed BlockAck (IEEE 802.11-2016 9.3.1.9.3) carries the recipient's scoreboard: Starting Sequence Number (SSN)
and a 64-bit bitmap, bit i = MPDU with SN (SSN + i) mod 4096 received. A transmitter numbers the QoS data MPDUs of
one TID consecutively, so the advance of the highest acknowledged SN between two captured BlockAcks is the number of
new MPDUs sent in between, also when BlockAcks in between were missed (while fewer than 2048 MPDUs pass: half the SN
space, beyond which an advance and an old BlockAck cannot be told apart).
  BA with RA = team device -> MPDUs the device sent (uplink)
  BA with TA = team device -> MPDUs the device received (downlink)
Each new MPDU becomes a pseudo QoS-data frame (MAC header only: its frame_len carries NO size information) timed
evenly over the A-MPDU that preceded the BlockAck: back to the previous BlockAck of the same flow, at most
aPPDUMaxTime = 5.484 ms (IEEE 802.11-2016 Table 19-25, HT PHY characteristics). The input frames are kept, so the
output pcap feeds every existing tool (net_event, tools/real_session, replay). Only frames of the given devices are
used; the input should already be MAC-filtered at capture (tools/linux_monitor_capture.sh).

A QoS Data frame the sniffer did decode (e.g. one sent at a legacy rate) is not counted twice: an SN revealed by a
BlockAck is skipped if a decoded frame of the same flow carried it since that flow's previous BlockAck. (Until
2026-12-03 the check used every decoded frame of the whole capture, so an SN that came round again after the 4096
wrap was dropped too: 435 and 2715 downlink MPDUs in dongle_calib1/2, of which 0 and 22 were real duplicates.)

Stale MPDUs (stale_s, 2026-12-03): when the device has had no captured BlockAck at all (any flow, either direction)
for stale_s or more, the SNs below a new BlockAck's SSN were acknowledged by BlockAcks the sniffer missed, so they were
sent at an unknown time before that silence -- typically the tail of a transfer that ended long ago. (Only the flow's
own gap is not enough: during a page load the sniffer can miss one flow's BlockAcks for 0.1 s while the other flow's
keep coming; dropping those SNs cut the page load's downlink and made it look like an upload, dongle_calib1/seg3.) Placing them just before the new BlockAck
made a burst out of nothing (data/runs/live_hd5: 5.16 s after an upload, a BlockAck with 1 new MPDU and SSN 104 above
the last captured one gave 105 "uplink MPDUs in 6 ms" and a false upload). Those SNs are left out and counted
(StreamReconstructor.stale); SNs from the SSN up are the A-MPDU this BlockAck answers and stay. With stale_s =
net_event.count_rule.burst_gap_s the rule changes nothing below that gap: there, any placement in (previous BlockAck,
this BlockAck] lies within one burst gap, so burst membership is the same.

StreamReconstructor is the online form (live sniffer, replay): frames go in in capture order and come out in time
order once no later BlockAck can place a pseudo frame before them. reconstruct() runs it over a whole capture. A
stream that already holds pseudo frames (a recon.pcap) passes through unchanged, so applying it twice is harmless.
"""
from __future__ import annotations

import argparse
import heapq
import struct
from collections import Counter
from dataclasses import dataclass, field
from typing import BinaryIO, Iterable, Iterator, Optional

from capture.dot11 import (LINKTYPE_IEEE802_11_RADIOTAP, build_dot11_header, build_radiotap, mac_str, parse_frame,
                           parse_radiotap)
from capture.macfilter import MacAllowlist, normalize_mac
from capture.pcap_io import iter_raw, write_pcap
from common.events import PacketRecord

SN_MOD = 4096            # IEEE 802.11-2016 9.2.4.4.2: 12-bit sequence number
HALF = SN_MOD // 2       # comparison range of sequence numbers (IEEE 802.11-2016 10.3.2.11.1: modulo 4096, half space)
PPDU_MAX_S = 5.484e-3    # source: IEEE 802.11-2016 Table 19-25 aPPDUMaxTime (HT PHY)
QOS_DATA = 8             # IEEE 802.11-2016 Table 9-1: data frame subtype 8 = QoS Data
QOS_HDR = 26             # QoS Data MAC header without addr4: FC 2 + Duration 2 + 3 x addr 6 + SeqCtl 2 + QoS Ctl 2
_RT = build_radiotap(None, None, None)


@dataclass
class MpduProgress:
    ts: float            # time of the BlockAck that revealed the MPDUs
    t_from: float        # start of the interval the MPDUs are spread over
    device: str
    peer: str            # the other end (AP)
    direction: str       # "up": device -> peer, "down": peer -> device
    tid: int
    sns: list[int]
    decoded: set = field(default_factory=set)   # SNs of sns the sniffer decoded itself (no pseudo frame)
    stale: set = field(default_factory=set)     # SNs of sns below the SSN after a gap >= stale_s (no pseudo frame)


BA_COMPRESSED = 0x2      # BlockAck Control bits 1-4 "BA Type" (IEEE 802.11ax): 0 Basic, 1 Extended Compressed,
                         #   2 Compressed, 3 Multi-TID, 6 GCR, 10 GLK-GCR, 11 Multi-STA. source: Wireshark
                         #   epan/dissectors/packet-ieee80211.c (block_ack_type = (ba_control & 0x001E) >> 1)


def ba_type(mac: bytes) -> Optional[int]:
    """BA Type of a BlockAck frame (control subtype 9); None for any other frame."""
    if len(mac) < 18 or (mac[0] >> 2) & 3 != 1 or (mac[0] >> 4) & 0xF != 9:
        return None
    return (struct.unpack_from("<H", mac, 16)[0] & 0x001E) >> 1


def compressed_bitmap_bytes(frag: int) -> int:
    """Bitmap length of a Compressed BlockAck from the Fragment Number subfield of its Starting Sequence Control:
    HE/EHT stations negotiate 64- to 1024-bit scoreboards and signal the length there (IEEE 802.11ax/be).
    source: Wireshark epan/dissectors/packet-ieee80211.c, dissect_ieee80211_block_ack_details(), COMPRESSED_BLOCK_ACK
    (bits 1-2 == 2 -> 32 bytes; 0x8 -> 64; 0xA -> 128; otherwise the default 8)."""
    if (frag & 0x06) >> 1 == 2:
        return 32
    if frag == 0x8:
        return 64
    if frag == 0xA:
        return 128
    return 8


def parse_ba(mac: bytes) -> Optional[tuple[str, str, int, int, int]]:
    """(RA, TA, TID, SSN, bitmap) of a Compressed BlockAck (IEEE 802.11-2016 9.3.1.9.3; bitmap 64-1024 bits); None
    for other frames and other BlockAck variants (Multi-TID, GCR, Multi-STA, ...: counted by StreamReconstructor)."""
    if ba_type(mac) != BA_COMPRESSED or len(mac) < 20:
        return None
    ctl, ssc = struct.unpack_from("<HH", mac, 16)
    n = compressed_bitmap_bytes(ssc & 0xF)
    if len(mac) < 20 + n:
        return None
    return mac_str(mac[4:10]), mac_str(mac[10:16]), ctl >> 12, ssc >> 4, int.from_bytes(mac[20:20 + n], "little")


class BaReconstructor:
    """Feed MAC frames (radiotap stripped) in capture order; returns the MPDUs each BlockAck reveals."""

    def __init__(self, devices: Iterable[str], stale_s: Optional[float] = None):
        self.devices = {normalize_mac(d) for d in devices}
        self.stale_s = stale_s                               # None: keep every SN (module docstring, "Stale MPDUs")
        self.state: dict[tuple, tuple[int, float]] = {}      # (device, peer, direction, tid) -> (highest SN, ts)
        self.seen: dict[tuple, set] = {}                     # same key -> SNs decoded since that flow's last BlockAck
        self.last_ba: dict[str, float] = {}                  # device -> time of its last captured BlockAck (any flow)

    def _flow(self, ta: str, ra: str, tid: int) -> Optional[tuple]:
        if ta in self.devices:
            return ta, ra, "up", tid
        if ra in self.devices:
            return ra, ta, "down", tid
        return None

    def feed(self, ts: float, mac: bytes) -> Optional[MpduProgress]:
        d = decoded_qos_data(mac)
        if d is not None:
            key = self._flow(*d[:3])
            if key is not None:
                self.seen.setdefault(key, set()).add(d[3])
            return None
        ba = parse_ba(mac)
        if ba is None:
            return None
        ra, ta, tid, ssn, bitmap = ba
        key = self._flow(ta=ra, ra=ta, tid=tid)              # the BlockAck's recipient (RA) sent the data
        if key is None:
            return None
        dev, peer, direction, _ = key
        quiet = ts - self.last_ba.get(dev, float("-inf"))      # time since the device's previous BlockAck, any flow
        self.last_ba[dev] = ts
        high = (ssn + bitmap.bit_length() - 1) % SN_MOD      # empty bitmap -> SSN - 1
        prev = self.state.get(key)
        if prev is None:
            self.state[key] = (high, ts)
            self.seen.pop(key, None)
            return None
        delta = (high - prev[0]) % SN_MOD
        if delta == 0 or delta >= HALF:                      # same scoreboard again, or an older BlockAck
            return None
        self.state[key] = (high, ts)
        sns = [(prev[0] + 1 + i) % SN_MOD for i in range(delta)]
        seen = self.seen.pop(key, set())
        stale: set = set()
        below = (ssn - prev[0] - 1) % SN_MOD                 # SNs prev_high+1 .. SSN-1, if the SSN lies past prev_high
        if self.stale_s is not None and quiet >= self.stale_s and below < delta:
            stale = set(sns[:below])
        return MpduProgress(ts, max(prev[1], ts - PPDU_MAX_S), dev, peer, direction, tid, sns,
                            {sn for sn in sns if sn in seen}, stale)


def pseudo_frames(p: MpduProgress) -> list[tuple[float, bytes]]:
    """One header-only frame per new MPDU the sniffer did not decode, evenly over [t_from, ts]."""
    up = p.direction == "up"
    a1, a2 = (p.peer, p.device) if up else (p.device, p.peer)
    n = len(p.sns)
    return [(p.t_from + (p.ts - p.t_from) * (i + 1) / n,
             _RT + build_dot11_header(2, QOS_DATA, a1, a2, p.peer, to_ds=up, from_ds=not up, protected=True, seq=sn))
            for i, sn in enumerate(p.sns) if sn not in p.decoded and sn not in p.stale]


def decoded_qos_data(mac: bytes) -> Optional[tuple[str, str, int, int]]:
    """(TA, RA, TID, SN) of a QoS Data frame the sniffer decoded (not a pseudo frame); None otherwise."""
    if len(mac) <= QOS_HDR or (mac[0] >> 2) & 3 != 2 or (mac[0] >> 4) & 0xF != QOS_DATA:
        return None
    return mac_str(mac[10:16]), mac_str(mac[4:10]), mac[24] & 0xF, struct.unpack_from("<H", mac, 22)[0] >> 4


def is_pseudo(mac: bytes) -> bool:
    """A frame made by this module: protected QoS Data with no body (a real one carries at least CCMP header + MIC)."""
    return (len(mac) == QOS_HDR and (mac[0] >> 2) & 3 == 2 and (mac[0] >> 4) & 0xF == QOS_DATA
            and bool(mac[1] & 0x40))


class StreamReconstructor:
    """Online reconstruction: push() frames in capture order, get input + pseudo frames back in time order.

    A pseudo frame lies at most PPDU_MAX_S before the BlockAck that reveals it, so once the capture has reached time T,
    every frame up to T - PPDU_MAX_S is final. push() returns those; release(t) returns the frames up to t (a live
    caller passes its clock minus the capture delivery delay, so frames come out while the air is quiet); flush()
    returns the rest. On equal times an input frame comes before a pseudo frame, as in a stable sort of
    input + pseudo frames.
    """

    def __init__(self, devices: Iterable[str], stale_s: Optional[float] = None):
        self.rec = BaReconstructor(devices, stale_s)
        self.stale: Counter = Counter()                      # (device, direction) -> stale SNs left out
        self.heap: list[tuple[float, int, int, bytes]] = []  # (ts, 0 input | 1 pseudo, arrival no., radiotap + MAC)
        self.n = 0
        self.latest = float("-inf")
        self.counts: Counter = Counter()                     # (device, direction) -> pseudo frames made
        self.ba_types: Counter = Counter()                   # BA Type -> BlockAcks seen (only Compressed is used)
        self.passthrough = False                             # input already reconstructed

    def _put(self, ts: float, kind: int, data: bytes) -> None:
        heapq.heappush(self.heap, (ts, kind, self.n, data))
        self.n += 1

    def push(self, ts: float, data: bytes) -> list[tuple[float, bytes]]:
        self._put(ts, 0, data)
        self.latest = max(self.latest, ts)
        try:
            rt_len, _ = parse_radiotap(data)
        except ValueError:
            return self.release(self.latest - PPDU_MAX_S)
        mac = data[rt_len:]
        if not self.passthrough and is_pseudo(mac):
            self.passthrough = True
            self.heap = [x for x in self.heap if x[1] == 0]
            heapq.heapify(self.heap)
            self.counts.clear()
        t = ba_type(mac)
        if t is not None:
            self.ba_types[t] += 1
        if not self.passthrough:
            p = self.rec.feed(ts, mac)
            if p is not None:
                fr = pseudo_frames(p)
                self.counts[(p.device, p.direction)] += len(fr)
                self.stale[(p.device, p.direction)] += len(p.stale)
                for t, f in fr:
                    self._put(t, 1, f)
        return self.release(self.latest - PPDU_MAX_S)

    def release(self, until: float) -> list[tuple[float, bytes]]:
        out = []
        while self.heap and self.heap[0][0] <= until:
            ts, _k, _n, data = heapq.heappop(self.heap)
            out.append((ts, data))
        return out

    def flush(self) -> list[tuple[float, bytes]]:
        return self.release(float("inf"))


def reconstruct(frames: Iterable[tuple[float, bytes]], devices: Iterable[str], stale_s: Optional[float] = None
                ) -> tuple[list[tuple[float, bytes]], Counter]:
    """frames: (ts, radiotap + MAC bytes). Returns input frames + pseudo data frames sorted by time, and counts."""
    sr = StreamReconstructor(devices, stale_s)
    out: list[tuple[float, bytes]] = []
    for ts, data in frames:
        out += sr.push(ts, data)
    out += sr.flush()
    return out, sr.counts


def stale_s_from_config(cfg: dict) -> Optional[float]:
    """capture.ba_recon_stale_s; null keeps every SN (the behaviour before 2026-12-03)."""
    v = cfg["capture"].get("ba_recon_stale_s")
    if isinstance(v, str):
        from common.config import TBDError
        raise TBDError(["capture.ba_recon_stale_s"])
    return None if v is None else float(v)


def iter_packets_recon(f: BinaryIO, allow: MacAllowlist, stale_s: Optional[float] = None) -> Iterator[PacketRecord]:
    """capture.pcap_io.iter_packets with the allowlisted devices' MPDUs rebuilt from BlockAcks (replay.run)."""
    sr = StreamReconstructor(sorted(allow.macs), stale_s)

    def emit(frames: list[tuple[float, bytes]]) -> Iterator[PacketRecord]:
        for ts, data in frames:
            p = parse_frame(ts, data, len(data), LINKTYPE_IEEE802_11_RADIOTAP)
            if p is not None and allow.match(p):
                yield p

    for ts, data, _orig, lt in iter_raw(f):
        if lt != LINKTYPE_IEEE802_11_RADIOTAP:
            raise ValueError(f"BlockAck reconstruction needs a radiotap capture (linktype 127), got {lt}")
        yield from emit(sr.push(ts, data))
    yield from emit(sr.flush())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", action="append", required=True)
    ap.add_argument("--stale-s", type=float, help="leave out stale SNs (module docstring); default: keep all")
    a = ap.parse_args()
    raw = list(iter_raw(open(a.inp, "rb")))
    if any(lt != LINKTYPE_IEEE802_11_RADIOTAP for _ts, _d, _o, lt in raw):
        raise SystemExit("need a radiotap capture (linktype 127)")
    frames = [(ts, data) for ts, data, _orig, _lt in raw]
    sr = StreamReconstructor(a.device, a.stale_s)
    out = []
    for ts, data in frames:
        out += sr.push(ts, data)
    out += sr.flush()
    write_pcap(a.out, out)
    for (dev, d), n in sorted(sr.counts.items()):
        print(f"{dev} {d}: {n} MPDUs reconstructed")
    print("BlockAcks by BA Type (2 = Compressed, the only one used):", dict(sorted(sr.ba_types.items())))
    if a.stale_s is not None:
        print("stale SNs left out:", {d: n for (_dev, d), n in sorted(sr.stale.items())})
    print(f"{len(frames)} input frames -> {len(out)} frames in {a.out}")


if __name__ == "__main__":
    main()
