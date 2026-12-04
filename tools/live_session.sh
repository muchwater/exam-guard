#!/usr/bin/env bash
# Live demo with the board as the uploading team device: demo.live (dongle sniffer, BlockAck reconstruction,
# count_rule, browser view) runs while the board's Wi-Fi runs a tools/ota_session plan; demo.live stops at the end.
#   bash tools/live_session.sh <name> <plan: demo|calib|smoke> <seed> <eth_if|auto> [[host:]port]   # -> data/runs/<name>/
#   remote client: ssh -N -L 8765:127.0.0.1:8765 rubik   then http://localhost:8765   (default: 127.0.0.1:8765)
#   tailnet client: pass "$(tailscale ip -4):8765", then http://<board tailnet name>:8765
# <eth_if> is the board's wired port that hosts the upload server netns (`ip -br link`; auto = the wired default
# route). The viewer's traffic must take that port, not wlan0 (checked below). Configs: configs/site_rubik.yaml
# (not committed: dongle interface, channel, team MAC), configs/real_dongle_v1_derived.yaml, configs/rubik_live.yaml.
# Ground truth of the plan is written to data/runs/<name>/session/ (uploads.labels.jsonl, board clock = sniffer clock).
set -eu
cd ~/exam-guard
R=data/runs/$1; PLAN=$2; SEED=$3; ETH=$4; WEB=${5:-8765}
case $WEB in *:*) ;; *) WEB=127.0.0.1:$WEB ;; esac    # PORT alone: loopback only (ssh -L)
if [ "$ETH" = auto ]; then ETH=$(ip -4 route show default | awk '$5 != "wlan0" {print $5; exit}'); fi
[ -n "$ETH" ] || { echo "no wired default route: plug in the board's wired port or name it" >&2; exit 1; }
VIA=$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1)}')
if [ "$VIA" = wlan0 ]; then        # ssh and the browser view would cross the air as this device's uplink
  echo "the board's default route is wlan0: viewer traffic would count as uploads; use the wired port" >&2; exit 1
fi
P=.venv/bin/python
CFG="--config configs/site_rubik.yaml --config configs/real_dongle_v1_derived.yaml --config configs/rubik_live.yaml"
mkdir -p "$R"
CH=$($P -c "from common.config import load_config; print(load_config('configs/site_rubik.yaml')['capture']['channel'])")
AP_FREQ=$(iw dev wlan0 link | awk '/freq/{print int($2)}')
if [ -z "$AP_FREQ" ]; then echo "wlan0 is not associated" >&2; exit 1; fi
if [ "$AP_FREQ" != "$((2407 + 5 * CH))" ]; then
  echo "wlan0 is on ${AP_FREQ} MHz but capture.channel $CH is $((2407 + 5 * CH)) MHz: update configs/site_rubik.yaml" >&2; exit 1
fi
GW=$(ip -4 route show default dev wlan0 | awk '{print $3; exit}')
ping -I wlan0 -c 2 -W 2 "$GW" > /dev/null || { echo "no traffic over wlan0 (reconnect: nmcli connection up <ssid> ifname wlan0)" >&2; exit 1; }
# shellcheck disable=SC2086
$P -m demo.live --run "$R" $CFG --monitor --no-video --web "$WEB" > "$R/live.log" 2>&1 &
LIVE=$!
trap 'kill -TERM $LIVE 2>/dev/null || true; bash tools/ota_netns.sh down 2>/dev/null || true' EXIT
sleep 8           # monitor mode + tcpdump start
SRV=$(bash tools/ota_netns.sh up "$ETH" $($P -m tools.ota_session --print-blob-sizes) | tail -1)
$P -m tools.ota_session --server "$SRV" --plan "$PLAN" --seed "$SEED" --out "$R/session" > "$R/session.log" 2>&1
bash tools/ota_netns.sh down
sleep 3           # let the last burst close
kill -TERM $LIVE
wait $LIVE || true
trap - EXIT
tail -4 "$R/live.log"
