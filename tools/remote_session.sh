#!/usr/bin/env bash
# Live demo with ANOTHER team device as the uploader (e.g. a lab machine's Wi-Fi running tools/remote_uploads.sh):
# the board runs demo.live (dongle, BlockAck reconstruction, count_rule, browser view) and the upload server
# (tools/ota_netns.sh) until <run dir>/STOP exists or max_s pass.
#   bash tools/remote_session.sh <name> <eth_if> <device site config> [port] [max_s]   # -> data/runs/<name>/
# <device site config>: not committed, sets capture.allowed_macs to the uploading device's MAC only.
# Prints the server's link-local address (give it to remote_uploads.sh); afterwards <run dir>/server_log.jsonl holds
# the upload server's receive times on the board clock (the ground truth for tools/remote_labels.py).
set -eu
cd ~/exam-guard
R=data/runs/$1; ETH=$2; DEV=$3; PORT=${4:-8765}; MAX=${5:-1500}
P=.venv/bin/python
CFG="--config configs/site_rubik.yaml --config $DEV --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml"
mkdir -p "$R"
rm -f "$R/STOP"
T0=$(date +%s.%N)
# shellcheck disable=SC2086
$P -m demo.live --run "$R" $CFG --monitor --no-video --web "127.0.0.1:$PORT" > "$R/live.log" 2>&1 &
LIVE=$!
trap 'kill -TERM $LIVE 2>/dev/null || true; bash tools/ota_netns.sh down 2>/dev/null || true' EXIT
sleep 8
SRV=$(bash tools/ota_netns.sh up "$ETH" $($P -m tools.ota_session --print-blob-sizes) | tail -1)
echo "$SRV" > "$R/server_addr"
echo "server $SRV (run: bash remote_uploads.sh $SRV <wifi iface> <plan dir>; stop: touch $R/STOP)"
for _ in $(seq "$MAX"); do [ -e "$R/STOP" ] && break; sleep 1; done
sleep 3
# the server log lives in /tmp/eg_dl, which `ota_netns.sh down` deletes: copy this run's receptions first
$P -c "
import json, os, sys
t0, src = float(sys.argv[1]), '/tmp/eg_dl/server_log.jsonl'
rows = [json.loads(l) for l in open(src)] if os.path.exists(src) else []
rows = [r for r in rows if r['t_recv_start'] >= t0]
open(sys.argv[2], 'w').write(''.join(json.dumps(r) + '\\n' for r in rows))
print(len(rows), 'uploads in the server log')" "$T0" "$R/server_log.jsonl"
cp /tmp/eg_http_server.log "$R/http_server.log" 2>/dev/null || true
bash tools/ota_netns.sh down
kill -TERM $LIVE
wait $LIVE || true
trap - EXIT
tail -3 "$R/live.log"
