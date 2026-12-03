"""tools/remote_labels: device-clock client log + board-clock server log -> board-clock labels. Times are FIXTURES."""
import json
import subprocess
import sys


def test_labels_use_server_times_and_shift_background(tmp_path):
    run, off = tmp_path / "run", 100.0                     # board clock = device clock + 100 s (+ 5 ms setup)
    run.mkdir()
    client = ["idle\t1.0\t3.0\t0",
              "upload\t3.000\t3.400\t5000\t1920x1080\t0\t200",
              "page_load\t5.0\t5.5\t7000",
              "upload\t9.000\t9.300\t6000\t4000x3000\t1\t200"]
    (tmp_path / "client_log.tsv").write_text("\n".join(client) + "\n")
    server = [{"t_recv_start": 103.005, "t_recv_end": 103.390, "bytes": 5000, "client": "fe80::1"},
              {"t_recv_start": 109.005, "t_recv_end": 109.290, "bytes": 6000, "client": "fe80::1"}]
    (run / "server_log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in server))
    subprocess.run([sys.executable, "-m", "tools.remote_labels", "--run", str(run),
                    "--client-log", str(tmp_path / "client_log.tsv")], check=True, capture_output=True)
    ups = [json.loads(line) for line in open(run / "session" / "uploads.labels.jsonl")]
    bg = [json.loads(line) for line in open(run / "session" / "background.jsonl")]
    assert [(u["t_start"], u["t_end"], u["resolution"]) for u in ups] == [
        (103.005, 103.390, "1920x1080"), (109.005, 109.290, "4000x3000")]
    assert [(b["kind"], round(b["t_start"], 3)) for b in bg] == [("idle", off + 1.005), ("page_load", off + 5.005)]


def test_labels_follow_a_drifting_device_clock(tmp_path):
    run = tmp_path / "run"                                   # device clock runs 500 ppm fast; one slow connection
    run.mkdir()
    dev = [10.0 * k for k in range(8)]
    board = [1000.0 + t / 1.0005 + (4.0 if k == 3 else 0.002) for k, t in enumerate(dev)]
    client = [f"upload\t{t}\t{t + 0.1}\t100\t1920x1080\t{k}\t200" for k, t in enumerate(dev)] + ["idle\t75.0\t76.0\t0"]
    (tmp_path / "c.tsv").write_text("\n".join(client) + "\n")
    (run / "server_log.jsonl").write_text("".join(json.dumps({"t_recv_start": b, "t_recv_end": b + 0.05, "bytes": 100})
                                                   + "\n" for b in board))
    subprocess.run([sys.executable, "-m", "tools.remote_labels", "--run", str(run), "--client-log", str(tmp_path / "c.tsv")],
                   check=True, capture_output=True)
    bg = [json.loads(line) for line in open(run / "session" / "background.jsonl")]
    assert abs(bg[0]["t_start"] - (1000.0 + 75.0 / 1.0005 + 0.002)) < 1e-3
