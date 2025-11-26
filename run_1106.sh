#!/usr/bin/env bash
# Minimal runner: start radar + belt, write to data_1106, run until Ctrl+C.

set -euo pipefail

# ========== Config ==========

DATA_DIR="./data_1106"
PYTHON="python3"
HOST="127.0.0.1"                     # 改成你的 exploration server IP（如需）


# Your scripts
RADAR_PY="a111_breathing_rasp_0902_v2.py"
BELT_PY="gdx_usb_0902.py"      # 你的 belt 脚本文件名



TS="$(date +%Y%m%d_%H%M%S)"
RADAR_OUT="${DATA_DIR}/radar_${TS}.csv"
BELT_OUT="${DATA_DIR}/belt_${TS}.csv"

# 启动两个进程（无限运行，直到 Ctrl+C）
$PYTHON "$RADAR_PY" --host "$HOST" --out "$RADAR_OUT" --duration 0 &
RADAR_PID=$!

$PYTHON "$BELT_PY" --out "$BELT_OUT" &
BELT_PID=$!

# Ctrl+C 时一起终止
trap 'kill "$RADAR_PID" "$BELT_PID" 2>/dev/null || true; wait; exit 0' INT TERM

wait
