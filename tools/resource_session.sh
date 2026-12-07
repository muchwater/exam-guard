#!/usr/bin/env bash
# One condition of the board resource measurement (docs/resource_use.md): tools.resource_monitor samples the board
# every second for <duration_s> while the condition's workload runs; then the workload stops.
#   bash tools/resource_session.sh a <name> <duration_s>                               # idle: monitor only
#   bash tools/resource_session.sh b <name> <duration_s> <device site config>          # network only (--no-video)
#   bash tools/resource_session.sh c <name> <duration_s> - <camera config>             # vision only (--no-net)
#   bash tools/resource_session.sh d <name> <duration_s> <device site config> <camera config>   # network + vision
# -> data/runs/<name>/res/{system.csv, procs.csv, meta.json} and, for b-d, the demo.live run in data/runs/<name>/.
# b and d run tools/remote_session.sh: the uploads come from another team device (tools/remote_uploads.sh with an
# exported plan; start it once data/runs/<name>/server_addr exists), so the board carries only what it carries in
# deployment plus the test upload server. All four use the same configs; c and d add the camera config and
# configs/b2_derived.yaml and the seat config (EG_SEAT_CFG, default configs/seat_full_frame.yaml). The web view runs on 127.0.0.1:8765 in b-d (it encodes the annotated video with a camera).
set -eu
cd ~/exam-guard
COND=$1; NAME=$2; DUR=$3; DEV=${4:--}; CAM=${5:-}; SEAT=${EG_SEAT_CFG:-configs/seat_full_frame.yaml}
R=data/runs/$NAME
P=.venv/bin/python
mkdir -p "$R"
case $COND in a|b|c|d) ;; *) echo "condition must be a, b, c or d" >&2; exit 1 ;; esac
case $COND in b|d) [ -f "$DEV" ] || { echo "condition $COND needs a device site config" >&2; exit 1; } ;; esac
case $COND in c|d) [ -f "$CAM" ] && [ -f "$SEAT" ] || { echo "condition $COND needs a camera config and $SEAT" >&2; exit 1; } ;; esac
LABEL=$COND; case $COND in a) LABEL=a_idle ;; b) LABEL=b_network ;; c) LABEL=c_vision ;; d) LABEL=d_network_vision ;; esac
COMMIT=$(git rev-parse --short HEAD)$(git diff --quiet HEAD -- . || echo +dirty)
$P -m tools.resource_monitor record --out "$R/res" --duration "$DUR" --label "$LABEL" --commit "$COMMIT" \
    --proc live=demo.live --proc tcpdump=tcpdump --proc upload_server=capture.upload_server \
    --proc http_server=http.server --proc trial_server=tools.trial_server --proc tailscaled=tailscaled --note "condition $COND, device ${DEV}, camera ${CAM:-none}, seats ${SEAT}${EG_NOTE:+, $EG_NOTE}" \
    > "$R/monitor.log" 2>&1 &
MON=$!
trap 'kill -TERM $MON 2>/dev/null || true' EXIT
case $COND in
  a)
    wait $MON ;;
  b|d)
    ( wait_for() { while kill -0 "$1" 2>/dev/null; do sleep 1; done; }; wait_for $MON; touch "$R/STOP" ) &
    if [ "$COND" = d ]; then export EG_VIDEO_CFG="$CAM configs/b2_derived.yaml $SEAT ${EG_EXTRA_CFG:-}"; fi
    bash tools/remote_session.sh "$NAME" "${EG_UPLOAD_PATH:-auto}" "$DEV" 127.0.0.1:8765 $((${DUR%.*} + 120))
    wait $MON || true ;;
  c)
    if [ -n "${EG_TRIAL_IMAGES:-}" ]; then   # trial pages (QR clock, B2 cues) on the tailnet during the vision run
      $P -m tools.trial_server --run "$R" --host "$(tailscale ip -4 | head -1)" --images "$EG_TRIAL_IMAGES" \
          > "$R/trial_server.log" 2>&1 &
      TRIAL=$!
      trap 'kill -TERM $MON $TRIAL 2>/dev/null || true' EXIT
    fi
    # shellcheck disable=SC2086
    $P -m demo.live --run "$R" --config configs/site_rubik.yaml --config configs/real_dongle_v1_derived.yaml \
        --config configs/rubik_live.yaml --config "$CAM" --config configs/b2_derived.yaml --config "$SEAT" \
        --no-net --no-show --web 127.0.0.1:8765 --duration "$DUR" > "$R/live.log" 2>&1 \
        || { echo "failed: demo.live exited $? (see $R/live.log)"; kill -TERM $MON 2>/dev/null || true; }
    wait $MON || true
    if [ -n "${TRIAL:-}" ]; then kill -TERM "$TRIAL" 2>/dev/null || true; fi ;;
esac
trap - EXIT
tail -2 "$R/monitor.log" 2>/dev/null || true
echo "done: $R/res"
