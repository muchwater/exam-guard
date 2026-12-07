#!/usr/bin/env bash
# Live demo with ANOTHER team device as the uploader (e.g. a lab machine's Wi-Fi running tools/remote_uploads.sh):
# the board runs demo.live (dongle, BlockAck reconstruction, count_rule, browser view) and the upload server
# (tools/ota_netns.sh) until <run dir>/STOP exists or max_s pass.
#   bash tools/remote_session.sh <name> <eth_if|auto|trial> <device site config> [[host:]port] [max_s]   # -> data/runs/<name>/
# <device site config>: not committed, sets capture.allowed_macs to the uploading device's MAC only
# (configs/site_rubik.yaml: the board itself; upload on demand with tools.ota_session --server $(cat <run>/server_addr)).
# [host:]port and auto: as in tools/live_session.sh.
# Prints the server's link-local address (give it to remote_uploads.sh); afterwards <run dir>/server_log.jsonl holds
# the upload server's receive times on the board clock (the ground truth for tools/remote_labels.py).
# EG_VIDEO_CFG="<camera config> [more configs]": run the camera too (no --no-video; headless, --no-show).
set -eu
cd ~/exam-guard
R=data/runs/$1; ETH=$2; DEV=$3; WEB=${4:-8765}; MAX=${5:-1500}
case $WEB in *:*) ;; *) WEB=127.0.0.1:$WEB ;; esac    # PORT alone: loopback only (ssh -L)
# <eth_if> = trial: no wired port. The uploads go to tools/trial_server.py on the board's tailnet address (pages for
# the camera delay clock and the B2 + upload trials, images from $EG_TRIAL_IMAGES). The board's own Wi-Fi traffic
# is then not an upload candidate because <device site config> lists only the uploading device's MAC.
if [ "$ETH" = trial ]; then
  TIP=$(tailscale ip -4 | head -1)
  [ -n "$TIP" ] && [ -d "${EG_TRIAL_IMAGES:-}" ] || { echo "trial mode needs tailscale and EG_TRIAL_IMAGES" >&2; exit 1; }
else
  if [ "$ETH" = auto ]; then ETH=$(ip -4 route show default | awk '$5 != "wlan0" {print $5; exit}'); fi
  [ -n "$ETH" ] || { echo "no wired default route: plug in the board's wired port or name it" >&2; exit 1; }
  VIA=$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1)}')
  if [ "$VIA" = wlan0 ]; then        # ssh and the browser view would cross the air as this device's uplink
    echo "the board's default route is wlan0: viewer traffic would count as uploads; use the wired port" >&2; exit 1
  fi
fi
P=.venv/bin/python
CFG="--config configs/site_rubik.yaml --config $DEV --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml"
VID=--no-video
if [ -n "${EG_VIDEO_CFG:-}" ]; then VID="--no-show"; for c in $EG_VIDEO_CFG; do VID="$VID --config $c"; done; fi
mkdir -p "$R"
rm -f "$R/STOP"
T0=$(date +%s.%N)
# shellcheck disable=SC2086
$P -m demo.live --run "$R" $CFG --monitor $VID --web "$WEB" > "$R/live.log" 2>&1 &
LIVE=$!
if [ "$ETH" = trial ]; then
  $P -m tools.trial_server --run "$R" --host "$TIP" --images "$EG_TRIAL_IMAGES" > "$R/trial_server.log" 2>&1 &
  TRIAL=$!
  trap 'kill -TERM $LIVE $TRIAL 2>/dev/null || true' EXIT
  sleep 8
  SRV="http://$TIP:8770"
  echo "$SRV" > "$R/server_addr"
  echo "pages $SRV/clock and $SRV/trials (stop: touch $R/STOP)"
else
  trap 'kill -TERM $LIVE 2>/dev/null || true; bash tools/ota_netns.sh down 2>/dev/null || true' EXIT
  sleep 8
  SRV=$(bash tools/ota_netns.sh up "$ETH" $($P -m tools.ota_session --print-blob-sizes) | tail -1)
  echo "$SRV" > "$R/server_addr"
  echo "server $SRV (run: bash remote_uploads.sh $SRV <wifi iface> <plan dir>; stop: touch $R/STOP)"
fi
for _ in $(seq "$MAX"); do [ -e "$R/STOP" ] && break; sleep 1; done
sleep 3
if [ "$ETH" = trial ]; then
  kill -TERM $TRIAL 2>/dev/null || true
  echo "$(wc -l < "$R/server_log.jsonl" 2>/dev/null || echo 0) uploads in the server log"
else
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
fi
kill -TERM $LIVE
wait $LIVE || true
trap - EXIT
tail -3 "$R/live.log"
