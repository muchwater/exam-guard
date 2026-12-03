#!/usr/bin/env bash
# Run an exported tools/ota_session plan on a team device that has only bash, curl and ping (e.g. a lab machine's
# own Wi-Fi): uploads and page loads go to the board's upload server (tools/remote_session.sh) over <wifi iface>.
#   python -m tools.ota_session --plan calib --seed 6 --export <plan dir>      # on the board, then copy the dir
#   bash remote_uploads.sh <server IPv6 link-local> <wifi iface> <plan dir>    # -> <plan dir>/client_log.tsv
# Log times are this device's clock; tools/remote_labels.py moves them onto the board clock using the upload server's
# receive times, so the device needs no clock sync. "Expect:" is cleared: curl otherwise waits up to 1 s for
# "100 Continue" before sending a body over 1 MB, which would put a pause in the middle of an upload.
set -eu
SRV=$1; IF=$2; D=$3
H="[$SRV%25$IF]"                       # URL form of a link-local address with its zone (RFC 6874)
LOG=$D/client_log.tsv
: > "$LOG"
now() { date +%s.%N; }
while IFS=$'\t' read -r kind a b c d; do
  case $kind in
    upload)
      t0=$(now)
      st=$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 -H 'Expect:' -H 'Content-Type: image/jpeg' \
           --data-binary @"$D/$a" "http://$H:8080/upload" || echo 000)
      t1=$(now)
      printf 'upload\t%s\t%s\t%s\t%s\t%s\t%s\n' "$t0" "$t1" "$(stat -c %s "$D/$a")" "$b" "$c" "$st" >> "$LOG" ;;
    page)
      t0=$(now)
      n=$(curl -s -o /dev/null -w '%{size_download}' --max-time 120 "http://$H:8081/$a.bin" || echo 0)
      t1=$(now)
      printf 'page_load\t%s\t%s\t%s\n' "$t0" "$t1" "$n" >> "$LOG" ;;
    ping)
      t0=$(now)
      ping -6 -q -s "$b" -i "$c" -w "${d%.*}" "$SRV%$IF" > /dev/null 2>&1 || true
      t1=$(now)
      printf '%s\t%s\t%s\t%s\n' "$a" "$t0" "$t1" "$b" >> "$LOG" ;;
    idle)
      t0=$(now); sleep "$a"; t1=$(now)
      printf 'idle\t%s\t%s\t0\n' "$t0" "$t1" >> "$LOG" ;;
    sleep)
      sleep "$a" ;;
  esac
done < "$D/plan.tsv"
echo "done: $(grep -c '^upload' "$LOG") uploads, $(awk -F'\t' '$1=="upload" && $7!=200' "$LOG" | wc -l) failed -> $LOG"
