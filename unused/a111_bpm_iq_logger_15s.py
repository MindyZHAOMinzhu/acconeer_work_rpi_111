#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A111 IQ Sleep-Breathing Logger (1 Hz)
- Service: IQ (phase-sensitive)
- Logs once per real second: HH:MM:SS, unix_s, bpm
- Uses a 30 s analysis window (n_dft = 30.0) for stable estimates
- Robust to transient unlock: short-term smoothing + hold-last
- Ignores 'snr' (some SDK variants keep it zero); relies on init_progress + band check

Usage example:
  python a111_bpm_iq_logger_30s.py --host 127.0.0.1 \
    --r0 0.40 --r1 0.60 --rate 12 \
    --f-low 0.08 --f-high 0.70 \
    --hold-last-for 8 --smooth 7 \
    --out breathing_log.csv

Notes:
- Use the same Exploration Server host as you use with the GUI.
- Make sure IQ service is used (the GUI’s Sleep Breath uses IQ).
- Align the range interval so your chest sits near the middle.
"""

import argparse
import math
import time
import warnings
from collections import deque
from datetime import datetime

warnings.filterwarnings("ignore", category=RuntimeWarning, module="acconeer.exptool")

from acconeer.exptool.a111 import Client, IQServiceConfig
from acconeer.exptool.a111.algo.sleep_breathing import _processor as sb


# ---------- Utilities ----------

def safe_float(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def bpm_from_res(res):
    """
    Extract BPM from processor result dict, supporting multiple SDK key names.
    Priority: f_est (Hz) -> f_dft_est (Hz) -> other *_hz -> direct *_bpm.
    """
    if not isinstance(res, dict):
        return None

    for k in ("f_est", "f_dft_est", "breathing_rate_hz", "freq_hz", "f_hat", "resp_rate_hz"):
        v = safe_float(res.get(k))
        if v is not None:
            return v * 60.0  # Hz -> BPM

    for k in ("breathing_rate_bpm", "respiratory_rate_bpm", "bpm"):
        v = safe_float(res.get(k))
        if v is not None:
            return v

    return None


def norm_init_progress(res):
    """
    Some SDK variants expose init_progress in [0..1], others as percent (0..100).
    Normalize to 0..1; if absent, fall back to 'ready'.
    """
    ip = safe_float(isinstance(res, dict) and res.get("init_progress"))
    if ip is None:
        return 1.0
    return ip / 100.0 if ip > 1.0 else ip


# ---------- Main ----------

def main():
    ap = argparse.ArgumentParser("A111 IQ sleep-breathing logger (1 Hz, 30 s window)")
    # Connection
    ap.add_argument("--host", required=True, help="Exploration Server host (e.g., 127.0.0.1 / RPi IP)")

    # Geometry & rate
    ap.add_argument("--r0", type=float, default=0.40, help="Range start [m] (place chest near mid-window)")
    ap.add_argument("--r1", type=float, default=0.60, help="Range end [m]")
    ap.add_argument("--rate", type=float, default=12.0, help="Update rate [Hz] (typ. 10–15)")

    # Algorithm band & window (30 s default window)
    ap.add_argument("--f-low", type=float, default=0.08, help="Low cutoff [Hz] (e.g., 0.08 ≈ 5 bpm)")
    ap.add_argument("--f-high", type=float, default=0.70, help="High cutoff [Hz] (e.g., 0.70 ≈ 42 bpm)")
    ap.add_argument("--n-dft", type=float, default=15.0, help="DFT window length [s] (analysis window)")

    # Output shaping
    ap.add_argument("--smooth", type=int, default=7, help="Smoothing window (valid BPM samples)")
    ap.add_argument("--hold-last-for", type=float, default=8.0,
                    help="Hold last valid BPM up to N seconds during brief unlocks")

    # Logging
    ap.add_argument("--out", default="breathing_log.csv", help="CSV output filename")
    ap.add_argument("--duration", type=int, default=0,
                    help="Seconds to run (0 = until Ctrl-C). Logging is 1 Hz.")

    args = ap.parse_args()

    # ---- Connect to Exploration Server ----
    client = Client(protocol="exploration", link="socket", host=args.host)

    # ---- IQ service configuration ----
    cfg = IQServiceConfig()
    cfg.range_interval = [args.r0, args.r1]
    cfg.update_rate = args.rate
    cfg.hw_accelerated_average_samples = 10  # modest averaging improves SNR without much lag

    # Optional but often helpful:
    for attr, val in (("sensor", [1]),):  # single sensor on port 1
        try:
            setattr(cfg, attr, val)
        except Exception:
            pass
    try:
        cfg.profile = cfg.Profile.PROFILE_2
    except Exception:
        pass

    # ---- Session ----
    sess = client.setup_session(cfg)
    client.start_session()

    # ---- Sleep-breathing processor (30 s analysis window) ----
    pc = sb.ProcessingConfiguration()
    pc.n_dft = float(args.n_dft)      # 30 s window for stable rate estimates
    pc.t_freq_est = 0.2               # frequency estimate refresh cadence (s)
    pc.D = 124
    pc.f_low = float(args.f_low)
    pc.f_high = float(args.f_high)
    pc.lambda_p = 40.0
    pc.lambda_05 = 1.0

    proc = sb.Processor(cfg, pc, sess)

    # ---- Per-second logging w/ smoothing and hold-last ----
    print("time_hms,unix_s,bpm,note")

    from collections import deque
    smooth_buf = deque(maxlen=max(1, int(args.smooth)))
    last_good_bpm = None
    last_good_t = 0.0

    start = time.time()
    next_tick = math.floor(start) + 1
    first_keys_printed = False

    try:
        while True:
            info, data = client.get_next()        # IQ: complex; SDK handles data shape internally
            res = proc.process(data, info)

            # Print result keys once (helps future debugging/version changes)
            if not first_keys_printed and isinstance(res, dict):
                print("[DEBUG] keys:", sorted(res.keys()))
                first_keys_printed = True

            ip = norm_init_progress(res)          # normalized init_progress 0..1
            raw_bpm = bpm_from_res(res)           # from f_est/f_dft_est/...

            # Validation: require warm-up complete + in-band BPM
            in_band = (raw_bpm is not None) and (60.0 * args.f_low <= raw_bpm <= 60.0 * args.f_high)
            valid = (ip is None or ip >= 0.99) and in_band

            now = time.time()
            if valid:
                smooth_buf.append(raw_bpm)
                # Simple smoothing: mean of last K valid samples (K = --smooth)
                last_good_bpm = sum(smooth_buf) / len(smooth_buf)
                last_good_t = now

            # 1 Hz aligned output
            if now >= next_tick:
                hms = datetime.now().strftime("%H:%M:%S")
                unix_s = int(next_tick)

                # During brief unlocks, hold last valid BPM for up to hold-last-for seconds
                if last_good_bpm is not None and (now - last_good_t) <= args.hold_last_for:
                    out_bpm = f"{last_good_bpm:.2f}"
                    note_parts = []
                else:
                    out_bpm = ""
                    note_parts = []

                # Include warm-up state and raw estimate for visibility
                if ip is not None:
                    note_parts.append(f"init={ip:.2f}")
                if raw_bpm is not None and not valid:
                    note_parts.append(f"raw={raw_bpm:.2f}")

                print(f"{hms},{unix_s},{out_bpm},{'/'.join(note_parts)}")

                next_tick += 1
                if args.duration > 0 and (next_tick - math.floor(start)) > args.duration:
                    break

    except KeyboardInterrupt:
        pass
    finally:
        try:
            client.stop_session()
        except Exception:
            pass
        client.disconnect()


if __name__ == "__main__":
    main()
