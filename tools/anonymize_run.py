"""Copy recorded runs with the team-device MACs replaced by synthetic ones, so captures can be shared.

    python -m tools.anonymize_run --site configs/site_rubik.yaml --src data/raw/real/dongle_calib1 \
        --dst <share>/real_anon/dongle_calib1 [--src ... --dst ...] [--rename-prefix data/raw/real/=real_anon/]

capture.allowed_macs[i] of the site config becomes 02:00:00:00:00:<i+1> (locally administered, the address the demo
builders already use, tools/make_b2_demo.DEMO_MAC). The replacement is byte-for-byte, so every pcap keeps its exact
structure and timestamps:
  - binary files (pcap, npz, ...): the 6-byte address;
  - text files (jsonl, json, csv, log, yaml, txt, tsv): the address as aa:bb:.., aa-bb-.. and aabb.. in either
    case, and kernel interface names that embed a MAC (wlx<12 hex>, enx<12 hex>; the sniffer dongle's own address
    is in its name) become wlx000000000000 / enx000000000000; that embedded address (e.g. in `iw dev` output of a
    log) becomes 00:00:00:00:00:00.
Videos are copied unchanged (they hold no addresses). The tool prints per-file replacement counts, never an address.
--rename-prefix rewrites path strings inside text files (e.g. the pcap paths of an index) to the shared layout.

    python -m tools.anonymize_run --site configs/site_rubik.yaml --check <share dir>

--check scans every file under a directory (videos included) for any form of a team MAC and for MAC-bearing
interface names, and prints only the files that hit and how often; exit status 1 if anything is found.
"""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

from common.config import load_config

TEXT_EXT = {".jsonl", ".json", ".csv", ".log", ".yaml", ".yml", ".txt", ".tsv", ".out", ".md"}
COPY_ONLY_EXT = {".mp4", ".avi", ".jpg", ".png"}
IFNAME = re.compile(rb"\b(wlx|enx)[0-9a-fA-F]{12}\b")


def fake_mac(i: int) -> str:
    return f"02:00:00:00:00:{i + 1:02x}"


def mac_forms(mac: str) -> list[bytes]:
    h = mac.lower().replace(":", "").replace("-", "")
    parts = [h[i:i + 2] for i in range(0, 12, 2)]
    out = []
    for s in (":".join(parts), "-".join(parts), h):
        out += [s.encode(), s.upper().encode()]
    return out


def build_map(site_paths: list[str]) -> list[tuple[str, str]]:
    macs: list[str] = []
    for p in site_paths:
        for m in load_config(p)["capture"]["allowed_macs"]:
            if m.lower() not in macs:
                macs.append(m.lower())
    return [(m, fake_mac(i)) for i, m in enumerate(macs)]


def scrub_bytes(data: bytes, pairs: list[tuple[str, str]], text: bool, renames: list[tuple[bytes, bytes]]) -> tuple[bytes, int]:
    n = 0
    for real, fake in pairs:
        if text:
            for r, f in zip(mac_forms(real), mac_forms(fake)):
                n += data.count(r)
                data = data.replace(r, f)
        else:
            r, f = bytes.fromhex(real.replace(":", "")), bytes.fromhex(fake.replace(":", ""))
            n += data.count(r)
            data = data.replace(r, f)
    if text:
        for h in {m.group(0)[3:].lower() for m in IFNAME.finditer(data)}:    # the interface's own address
            for r, f in zip(mac_forms(h.decode()), mac_forms("00:00:00:00:00:00")):
                n += data.count(r)
                data = data.replace(r, f)
        data, k = IFNAME.subn(lambda m: m.group(1) + b"000000000000", data)
        n += k
        for old, new in renames:
            data = data.replace(old, new)
    return data, n


def anonymize_tree(src: Path, dst: Path, pairs, renames) -> dict[str, int]:
    counts = {}
    files = [src] if src.is_file() else sorted(p for p in src.rglob("*") if p.is_file())
    for p in files:
        rel = p.name if src.is_file() else p.relative_to(src)
        out = dst if src.is_file() else dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() in COPY_ONLY_EXT:
            shutil.copyfile(p, out)
            continue
        data, n = scrub_bytes(p.read_bytes(), pairs, p.suffix.lower() in TEXT_EXT, renames)
        out.write_bytes(data)
        counts[str(rel)] = n
    return counts


def check_tree(root: Path, pairs, iface_macs: list[str]) -> dict[str, int]:
    needles = []
    for real in [r for r, _ in pairs] + iface_macs:
        needles += mac_forms(real) + [bytes.fromhex(real.replace(":", ""))]
    hits = {}
    for p in sorted(q for q in root.rglob("*") if q.is_file()):
        data = p.read_bytes()
        n = sum(data.count(x) for x in needles) + len(IFNAME.findall(data.replace(b"wlx000000000000", b"")
                                                                     .replace(b"enx000000000000", b"")))
        if n:
            hits[str(p.relative_to(root))] = n
    return hits


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", action="append", required=True, help="site config(s) holding capture.allowed_macs")
    ap.add_argument("--src", action="append", default=[])
    ap.add_argument("--dst", action="append", default=[])
    ap.add_argument("--check", help="scan a directory for team MACs instead of copying")
    ap.add_argument("--rename-prefix", action="append", default=[], help="OLD=NEW path prefix inside text files")
    a = ap.parse_args()
    if len(a.src) != len(a.dst):
        ap.error("give one --dst per --src")
    pairs = build_map(a.site)
    if a.check:
        ifaces = [str(load_config(p)["capture"].get("iface", "")) for p in a.site]
        iface_macs = [i[3:] for i in ifaces if IFNAME.fullmatch(i.encode())]
        hits = check_tree(Path(a.check), pairs, iface_macs)
        print(f"{len(hits)} file(s) with a team MAC or MAC-bearing interface name")
        for f, n in hits.items():
            print(f"  {f}: {n}")
        raise SystemExit(1 if hits else 0)
    renames = [tuple(s.encode() for s in r.split("=", 1)) for r in a.rename_prefix]
    print(f"{len(pairs)} team MAC(s) -> {', '.join(f for _, f in pairs)}")
    for s, d in zip(a.src, a.dst):
        counts = anonymize_tree(Path(s), Path(d), pairs, renames)
        print(f"{s}: {len(counts)} files, {sum(counts.values())} replacements")


if __name__ == "__main__":
    main()
