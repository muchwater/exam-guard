"""demo.live building blocks without hardware: LiveFeed ordering, browser state. Times/counts are TEST FIXTURES."""
import io
import json
import queue
import struct
import urllib.request

from capture.ba_recon import PPDU_MAX_S, iter_packets_recon
from capture.dot11 import build_ctrl_frame, build_dot11_header, build_radiotap
from capture.macfilter import MacAllowlist
from capture.pcap_io import PcapWriter
from capture.sniffer import LiveFeed
from common.config import load_config
from replay.run import Pipeline

DEV = "02:00:00:00:00:01"
AP = "02:00:00:00:00:fe"
RT = build_radiotap(None, None, None)


def ba(ra: str, ta: str, ssn: int, bitmap: int) -> bytes:
    f = bytearray(build_ctrl_frame(9, ra, ta, body_len=12))
    struct.pack_into("<HHQ", f, 16, 0x4, ssn << 4, bitmap)
    return RT + bytes(f)


def upload_frames(t0: float, n_ba: int, up0: int = 0, dn0: int = 0, per_ba: int = 32, dt: float = 0.004):
    """Uplink BlockAcks (per_ba new MPDUs each after the first) and a few downlink ones; highest SNs start at up0/dn0."""
    out = [(t0, ba(DEV, AP, up0, 1)), (t0 + 0.0005, ba(AP, DEV, dn0, 1))]
    for i in range(1, n_ba + 1):
        out.append((t0 + i * dt, ba(DEV, AP, up0 + per_ba * i - (per_ba - 1), (1 << per_ba) - 1)))   # high up0+32i
        if i % 4 == 0:
            out.append((t0 + i * dt + 0.001, ba(AP, DEV, dn0 + 3 * (i // 4) - 2, 0b111)))           # high dn0+3k
    return out


class FakeSniffer:
    def __init__(self):
        self.queue = queue.Queue()


def cfg_count_rule():
    cfg = load_config()
    cfg["capture"]["allowed_macs"] = [DEV]
    cfg["capture"]["ba_recon"] = True
    cfg["net_event"]["detector"] = "count_rule"
    cfg["net_event"]["count_rule"] = {"burst_gap_s": 0.1, "min_up_mpdus": 90, "min_up_share": 0.5}
    return cfg


def test_live_feed_releases_in_time_order_like_replay():
    frames = upload_frames(100.0, 10) + upload_frames(103.0, 2, up0=320, dn0=6)
    buf = io.BytesIO()
    w = PcapWriter(buf)
    for t, d in frames:
        w.write(t, d)
    allow = MacAllowlist([DEV])
    replay = [(p.ts, p.ftype, p.subtype) for p in iter_packets_recon(io.BytesIO(buf.getvalue()), allow)]
    sn = FakeSniffer()
    feed = LiveFeed(sn, allow, delivery_delay_s=0.01, ba_recon=True)
    got, k = [], 0
    for now in [100.0 + 0.003 * i for i in range(1400)]:        # host clock; a frame arrives 2 ms after capture
        while k < len(frames) and frames[k][0] + 0.002 <= now:
            sn.queue.put((frames[k][0], frames[k][1], frames[k][0] + 0.002))
            k += 1
        out = feed.poll(now)
        assert all(p.ts <= feed.final_time(now) for p in out)
        got += [(p.ts, p.ftype, p.subtype) for p in out]
    got += [(p.ts, p.ftype, p.subtype) for p in feed.flush()]
    assert [round(t, 6) for t, *_ in got] == [round(t, 6) for t, *_ in replay] and len(got) == len(replay)
    assert feed.late == 0 and feed.final_time(10.0) == 10.0 - 0.01 - PPDU_MAX_S


def test_web_state_reports_bursts_events_and_aliases(tmp_path):
    from demo.web import WebState, serve
    cfg = cfg_count_rule()
    pipe = Pipeline(cfg, with_vision=False)
    web = WebState(cfg, pipe, mode="replay", source="t.pcap")
    buf = io.BytesIO()
    w = PcapWriter(buf)
    for t, d in upload_frames(100.0, 10) + upload_frames(101.0, 1, up0=320, dn0=6):
        w.write(t, d)
    for p in iter_packets_recon(io.BytesIO(buf.getvalue()), MacAllowlist([DEV])):
        pipe.on_packet(p)
        web.on_packet(p)
        web.sync(p.ts)
    pipe.finish(102.0)
    web.sync(102.0, final=True)
    cur: dict = {}
    m = web.update(cur)
    assert [b["event"] for b in m["bursts"]] == [True, False]       # 320 MPDUs vs 32 (< 90)
    assert len(m["events"]) == 1 and m["events"][0]["up"] == 320 and m["events"][0]["dev"] == "기기 1"
    assert m["status"]["totals"]["up"] == 352 and m["status"]["final"]
    assert web.update(cur)["bursts"] == [] and web.update({})["bursts"]   # cursor: only new items
    text = json.dumps(web.snapshot(), ensure_ascii=False)
    assert DEV not in text and AP not in text                        # no address leaves the process
    srv = serve(web, "127.0.0.1:0")
    port = srv.server_address[1]
    page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode()
    state = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/state.json", timeout=5).read())
    srv.shutdown()
    assert "EventSource" in page and state["hello"]["thresholds"]["min_up_mpdus"] == 90


def test_network_only_pipeline_needs_no_fusion_params():
    cfg = cfg_count_rule()                       # fusion.pre_s / post_s are TBD in configs/default.yaml
    pipe = Pipeline(cfg, with_vision=False)
    assert pipe.fusion is None and pipe.advance(1.0) == []
