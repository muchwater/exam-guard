"""Browser-only test pages for the camera delay and the alert trials (docs/resource_use.md section 2).

    python -m tools.trial_server --run data/runs/<name> --host <board tailnet IPv4> --images <dir of JPEGs>

The team laptop needs only a browser on the same tailnet (nothing installed). Pages:
  /clock    full-screen QR of "EG<board time in ms>" (tools/camera_latency.py analyze, --offset 0), redrawn every
            display refresh. The page estimates board - laptop clock itself: GET /time probes, the probe with the
            smallest round trip wins (its error is at most half that round trip); the estimates go to
            <run>/clock_offset_browser.jsonl.
  /trials   N trials (default: every image in --images, sorted). Each trial: re-estimate the offset, count down COUNTDOWN_S,
            then show the B2 cue ("press the glasses temple") for --cue-s seconds while POSTing the next image to
            /upload, then rest until --period-s has passed since the trial started.
            -> <run>/b2_labels.jsonl   one {"t_start", "t_end"} per cue on the board clock (the B2 ground truth;
                                         the actor's reaction time is not removed: see docs)
            -> <run>/trials.jsonl      everything the page measured per trial
  /upload   POST sink; <run>/server_log.jsonl gets t_recv_start, t_recv_end (board clock), the upload ground truth
            used by tools/alert_latency.py, as with capture/upload_server.py.
All images are fetched once when /trials loads, so no download crosses the air during the trials.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CUE_S = 3.0      # source: docs/b2_dataset.md recording protocol (one cue: 2 s ready, 3 s action, 2 s rest)
COUNTDOWN_S = 3  # source: user, 2026-12-07 (5 s was longer than needed)
PERIOD_S = 10.0  # source: trial run res_d_trials 2026-12-07: uploads took at most 1.86 s (client side), the cue 3 s;
                 #   with a 3 s pairing tolerance (configs/fusion_trial_window.yaml) a trial's events end by ~4 s and
                 #   the next trial's start at 10 s, more than 3 s apart. The user asked for shorter rests.
QR_JS = "https://cdnjs.cloudflare.com/ajax/libs/qrcode-generator/1.4.4/qrcode.min.js"

COMMON_JS = """
let off = 0, rtt = null;
async function probe(n) {
  let best = null;
  for (let i = 0; i < n; i++) {
    const t0 = Date.now();
    const j = await (await fetch('/time', {cache: 'no-store'})).json();
    const t1 = Date.now();
    const r = t1 - t0, o = j.t * 1000 - (t0 + t1) / 2;
    if (!best || r < best.rtt) best = {rtt: r, off: o};
  }
  off = best.off; rtt = best.rtt;
  fetch('/offset', {method: 'POST', body: JSON.stringify({laptop_ms: Date.now(), board_minus_laptop_ms: off,
                                                          rtt_ms: rtt, probes: n, page: location.pathname})});
  return best;
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
"""

CLOCK_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>QR clock</title>
<style>html,body{margin:0;height:100%;background:#fff}canvas{display:block;margin:0 auto}
#s{position:fixed;left:8px;bottom:6px;font:14px sans-serif;color:#555}</style>
<script src="__QR_JS__"></script></head><body><canvas id="c"></canvas><div id="s"></div><script>
__COMMON_JS__
const c = document.getElementById('c'), g = c.getContext('2d');
function fit() { c.width = c.height = Math.floor(Math.min(innerWidth, innerHeight) * 0.98); }
addEventListener('resize', fit); fit();
function draw() {
  const ms = Math.round(Date.now() + off);
  const q = qrcode(0, 'L'); q.addData('EG' + ms); q.make();
  const n = q.getModuleCount(), S = c.width, cell = Math.floor(S * 0.86 / (n + 8));
  g.fillStyle = '#fff'; g.fillRect(0, 0, S, S); g.fillStyle = '#000';
  const x0 = Math.floor((S - cell * n) / 2), y0 = Math.floor(S * 0.04) + 4 * cell;
  for (let r = 0; r < n; r++) for (let k = 0; k < n; k++) if (q.isDark(r, k)) g.fillRect(x0 + k * cell, y0 + r * cell, cell, cell);
  g.font = Math.floor(S * 0.07) + 'px monospace'; g.textAlign = 'center';
  g.fillText(String(ms % 100000).padStart(5, '0'), S / 2, S * 0.97);
  requestAnimationFrame(draw);
}
(async () => { await probe(30); draw(); setInterval(async () => {
  await probe(10); document.getElementById('s').textContent = 'offset ' + off.toFixed(1) + ' ms, rtt ' + rtt + ' ms';
}, 5000); })();
</script></body></html>"""

TRIALS_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>B2 trials</title>
<style>body{margin:0;font-family:sans-serif;text-align:center;background:#111;color:#eee}
#big{font-size:14vw;margin-top:18vh}#small{font-size:3vw;color:#aaa}button{font-size:4vw;margin-top:10vh}</style>
</head><body><div id="big">준비</div><div id="small"></div><button id="go" disabled>시작</button><script>
__COMMON_JS__
const N = __N__, CUE = __CUE_MS__, PERIOD = __PERIOD_MS__, COUNTDOWN = __COUNTDOWN__;
const big = document.getElementById('big'), small = document.getElementById('small');
let blobs = [];
(async () => {
  small.textContent = '이미지 받는 중...';
  for (let k = 0; k < N; k++) blobs.push(await (await fetch('/img/' + k)).blob());
  small.textContent = N + '회. 시작을 누르면 시작합니다';
  document.getElementById('go').disabled = false;
})();
document.getElementById('go').onclick = async (e) => {
  e.target.style.display = 'none';
  for (let k = 0; k < N; k++) {
    const t0 = Date.now();
    const b = await probe(10);
    for (let s = COUNTDOWN; s > 0; s--) { big.textContent = s; small.textContent = (k + 1) + ' / ' + N + ' 준비'; await sleep(1000); }
    const cueStart = Date.now();
    big.textContent = '안경 누르기!'; big.style.color = '#ffcc00'; small.textContent = '업로드 중';
    const up = fetch('/upload', {method: 'POST', body: blobs[k], headers: {'Content-Type': 'image/jpeg'}})
                 .then(r => ({ok: r.ok, t: Date.now()}), () => ({ok: false, t: Date.now()}));
    await sleep(CUE);
    const cueEnd = Date.now();
    big.textContent = '쉬기'; big.style.color = '#eee';
    const u = await up;
    await fetch('/trial', {method: 'POST', body: JSON.stringify({k: k, board_minus_laptop_ms: b.off, rtt_ms: b.rtt,
      cue_start: (cueStart + b.off) / 1000, cue_end: (cueEnd + b.off) / 1000,
      upload_client_start: (cueStart + b.off) / 1000, upload_client_end: (u.t + b.off) / 1000, upload_ok: u.ok,
      bytes: blobs[k].size})});
    small.textContent = '업로드 ' + (u.ok ? '완료' : '실패') + ' (' + ((u.t - cueStart) / 1000).toFixed(1) + ' s)';
    const left = PERIOD - (Date.now() - t0);
    if (left > 0) await sleep(left);
  }
  big.textContent = '끝'; small.textContent = N + '회 완료';
};
</script></body></html>"""


def make_handler(run: Path, images: list[Path], cue_s: float, period_s: float):
    lock = threading.Lock()

    def append(name: str, rec: dict) -> None:
        with lock, open(run / name, "a") as f:
            f.write(json.dumps(rec) + "\n")

    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            p = self.path.split("?")[0]
            if p == "/time":
                self._send(200, json.dumps({"t": time.time()}).encode(), "application/json")
            elif p in ("/", "/clock"):
                html = CLOCK_HTML.replace("__QR_JS__", QR_JS).replace("__COMMON_JS__", COMMON_JS)
                self._send(200, html.encode(), "text/html; charset=utf-8")
            elif p == "/trials":
                html = (TRIALS_HTML.replace("__COMMON_JS__", COMMON_JS).replace("__N__", str(len(images)))
                        .replace("__CUE_MS__", str(int(cue_s * 1000))).replace("__PERIOD_MS__", str(int(period_s * 1000)))
                        .replace("__COUNTDOWN__", str(COUNTDOWN_S)))
                self._send(200, html.encode(), "text/html; charset=utf-8")
            elif p.startswith("/img/") and p[5:].isdigit() and int(p[5:]) < len(images):
                self._send(200, images[int(p[5:])].read_bytes(), "image/jpeg")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            t0 = time.time()
            n = int(self.headers.get("Content-Length", 0))
            left, body = n, []
            keep = self.path != "/upload"
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 16))
                if not chunk:
                    break
                left -= len(chunk)
                if keep:
                    body.append(chunk)
            t1 = time.time()
            if self.path == "/upload":
                append("server_log.jsonl", {"t_recv_start": t0, "t_recv_end": t1, "bytes": n - left,
                                            "client": self.client_address[0]})
            elif self.path == "/offset":
                append("clock_offset_browser.jsonl", {"t_board": t1, **json.loads(b"".join(body))})
            elif self.path == "/trial":
                rec = json.loads(b"".join(body))
                append("trials.jsonl", {"t_board": t1, **rec})
                append("b2_labels.jsonl", {"t_start": rec["cue_start"], "t_end": rec["cue_end"],
                                           "label": "glasses_touch", "source": "browser cue (reaction time not removed)"})
            self._send(200, b"ok", "text/plain")

        def log_message(self, *args):
            pass

    return H


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--host", required=True, help="address to listen on (the board's tailnet IPv4)")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--images", required=True, help="directory of JPEGs, one per trial (tools.ota_session --export)")
    ap.add_argument("--cue-s", type=float, default=CUE_S)
    ap.add_argument("--period-s", type=float, default=PERIOD_S)
    a = ap.parse_args()
    run = Path(a.run)
    run.mkdir(parents=True, exist_ok=True)
    images = sorted(Path(a.images).glob("*.jpg"))
    if not images:
        raise SystemExit(f"no .jpg in {a.images}")
    print(f"http://{a.host}:{a.port}/clock and /trials ({len(images)} trials) -> {run}", flush=True)
    ThreadingHTTPServer((a.host, a.port), make_handler(run, images, a.cue_s, a.period_s)).serve_forever()


if __name__ == "__main__":
    main()
