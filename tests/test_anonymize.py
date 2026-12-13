"""tools/anonymize_run: team MACs become synthetic ones byte-for-byte; pcaps stay readable with the same frames."""
from __future__ import annotations

from capture.pcap_io import iter_raw, read_pcap, write_pcap
from capture.macfilter import MacAllowlist
from tests.helpers import data_frame
from tools.anonymize_run import anonymize_tree, check_tree

REAL = "0a:1b:2c:3d:4e:5f"     # TEST FIXTURE ONLY: a stand-in "team" address


def test_pcap_and_text_rewritten(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    frames = [(1.0 + i * 0.01, data_frame(400, ta=REAL)[0]) for i in range(5)]
    write_pcap(src / "capture.pcap", frames)
    (src / "index.jsonl").write_text(f'{{"device": "{REAL}", "pcap": "x"}}\n')
    (src / "live.log").write_text("sniffer on wlx0a1b2c3d4e60\n\taddr 0a:1b:2c:3d:4e:60\nUPPER 0A1B2C3D4E5F\n")
    pairs = [(REAL, "02:00:00:00:00:01")]
    counts = anonymize_tree(src, dst, pairs, [])
    assert counts["capture.pcap"] == 5 and counts["index.jsonl"] == 1
    assert check_tree(dst, pairs, ["0a:1b:2c:3d:4e:60"]) == {}
    a = list(iter_raw(open(src / "capture.pcap", "rb")))
    b = list(iter_raw(open(dst / "capture.pcap", "rb")))
    assert [(t, len(d)) for t, d, _, _ in a] == [(t, len(d)) for t, d, _, _ in b]
    assert len(read_pcap(dst / "capture.pcap", MacAllowlist(["02:00:00:00:00:01"]))) == 5
    log = (dst / "live.log").read_text()
    assert "wlx000000000000" in log and "00:00:00:00:00:00" in log and "020000000001" in log
