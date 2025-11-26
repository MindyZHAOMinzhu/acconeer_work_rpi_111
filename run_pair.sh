#!/usr/bin/env bash
# run_pair.sh — Precheck A111 distance, then launch belt + radar together.
# Includes a minimal watchdog: after warmup and after we've seen at least one non-empty BPM,
# if the radar CSV shows MISSN consecutive seconds with empty BPM, stop BOTH processes.
#
# Usage examples:
#   ./run_pair.sh -t log0911 -s
#   ./run_pair.sh -d ./data -p python3 -H 127.0.0.1

set -euo pipefail

# ========== Config ==========
DATA_DIR="./data"
PYTHON="python3"
HOST="127.0.0.1"
R0="0.40"
R1="0.60"
TAG=""
USE_SEQ=false

# Your scripts
BELT_PY="gdx_usb_0902.py"
RADAR_PY="a111_breathing_rasp_0902_v2.py"
PRECHECK_PY="precheck_distance.py"

# Precheck params (CFAR) — adjust if needed
PRE_SECONDS="4"
PRE_FS="40"
PRE_ARGS=( --r0 "$R0" --r1 "$R1"
           --gate-min "$R0" --gate-max "$R1" --gate-eps 0.015
           --seconds "$PRE_SECONDS" --update-rate "$PRE_FS"
           --threshold CFAR --cfar-sens 0.6 --cfar-guard-m 0.12 --cfar-window-m 0.03
           --use-dynamics --first-above-as-peak --tolerance normal )

# Watchdog knobs
WATCHDOG_WARMUP=20   # seconds ignored at the start (handled via unix_s)
WATCHDOG_MISS=40     # consecutive seconds with empty BPM to trigger stop
# ===========================

# Options: -d data_dir, -p python, -H host, -t tag, -s use sequential filenames
while getopts ":d:p:H:t:s" opt; do
  case $opt in
    d) DATA_DIR="$OPTARG" ;;
    p) PYTHON="$OPTARG" ;;
    H) HOST="$OPTARG" ;;
    t) TAG="$OPTARG" ;;
    s) USE_SEQ=true ;;
    \?) echo "Unknown option: -$OPTARG" >&2; exit 1 ;;
  esac
done

mkdir -p "$DATA_DIR"

# -------- Filenames --------
if $USE_SEQ; then
  base=${TAG:-run}
  maxn=0
  shopt -s nullglob
  for f in "$DATA_DIR"/belt_"$base"_v*.csv; do
    n=$(basename "$f" | sed -E 's/.*_v([0-9]+)\.csv/\1/')
    [[ "$n" =~ ^[0-9]+$ ]] && (( n>maxn )) && maxn=$n
  done
  shopt -u nullglob
  nextn=$(printf "%02d" $((maxn+1)))
  BELT_OUT="$DATA_DIR/belt_${base}_v${nextn}.csv"
  RADAR_OUT="$DATA_DIR/radar_${base}_v${nextn}.csv"
else
  ts=$(date +%Y%m%d_%H%M%S)
  suffix=${TAG:+${TAG}_}
  BELT_OUT="$DATA_DIR/belt_${suffix}${ts}.csv"
  RADAR_OUT="$DATA_DIR/radar_${suffix}${ts}.csv"
fi

echo ">>> Output files:"
echo "    BELT : $BELT_OUT"
echo "    RADAR: $RADAR_OUT"
echo ">>> DATA_DIR: $DATA_DIR  PYTHON: $PYTHON  HOST: $HOST"
echo ">>> Pre-check parameters: CFAR(sens=0.6, guard=0.12m, window=0.03m), seconds=$PRE_SECONDS, fs=$PRE_FS"


# -------- Precheck (CFAR gate/dynamics) --------
set +e
$PYTHON "$PRECHECK_PY" --host "$HOST" "${PRE_ARGS[@]}"
pre_rc=$?
set -e
if [[ $pre_rc -ne 0 ]]; then
  echo ">>> Pre-check failed (rc=$pre_rc): chest target not within ${R0}–${R1} m or insufficient dynamics. Terminating..."
  exit 2
fi
echo ">>> Pre-check passed, starting data collection..."

# -------- Cleanup trap --------
pids=()
cleanup() {
  echo ">>> Exit signal received — terminating all processes..."
  for pid in "${pids[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
  done
  exit 0
}
trap cleanup SIGINT SIGTERM

# -------- Launch belt + radar --------
$PYTHON "$BELT_PY" --out "$BELT_OUT" &
pids+=($!)
$PYTHON "$RADAR_PY" --host "$HOST" --r0 "$R0" --r1 "$R1" --out "$RADAR_OUT" &
pids+=($!)

# -------- Launch LCD display (non-blocking) --------
$PYTHON "serlcd_bpm_time_display.py" --csv "$RADAR_OUT" --interval 10 &
pids+=($!)

echo ">>> Two processes started. Press Ctrl+C to force stop."

# -------- Watchdog (improved, unix_s-based) --------
(
  # Start following immediately; do warmup and counting inside awk using unix_s
  # Radar CSV schema: time_hms,unix_s,bpm,win30_bpm,note
  tail -n +2 -F "$RADAR_OUT" | \
  awk -F',' -v belt_pid="${pids[0]}" -v radar_pid="${pids[1]}" \
             -v WARMUP="$WATCHDOG_WARMUP" -v MISSN="$WATCHDOG_MISS" '
    function trim(s){ gsub(/^ +| +$/,"",s); return s }
    BEGIN { had=0; miss=0; t0=-1; warm_end=-1; last_s=-1 }
    {
      bpm = trim($3)
      s   = $2 + 0  # unix_s as number

      # First seen timestamp anchors warmup window
      if (t0 < 0 && s > 0) {
        t0 = s
        warm_end = t0 + WARMUP
      }

      # Still warming up: sync last_s and collect had-bpm signal, but skip counting
      if (s < warm_end) { last_s = s; if (bpm != "") had=1; next }

      # Past warmup: if there is a time gap, optionally attribute it to missing
      if (last_s >= 0 && s > last_s + 1) {
        gap = s - last_s - 1
        # Only if we have already had BPMs and current second is still empty
        if (had==1 && bpm=="") { miss += gap }
      }

      # Current second
      if (bpm != "") { had=1; miss=0 }
      else if (had==1) { miss++ }

      # Trigger
      if (miss >= MISSN) {
        ts = strftime("%Y-%m-%d %H:%M:%S")
        printf("[WARNING] %s No BPM for %ds — stopping radar(%d) & belt(%d)\n", ts, MISSN, radar_pid, belt_pid) >> "/dev/stderr"
        system("kill " radar_pid " >/dev/null 2>&1")
        system("kill " belt_pid  " >/dev/null 2>&1")
        exit 0
      }

      last_s = s
    }'
) &
pids+=($!)

# -------- Wait for children --------
wait
