#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse, csv, math, time, warnings
from datetime import datetime
import numpy as np

warnings.filterwarnings("ignore", category=RuntimeWarning, module="acconeer.exptool")

from acconeer.exptool.a111 import Client, IQServiceConfig
from acconeer.exptool.a111.algo.sleep_breathing import _processor as sb

def safe_float(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except:
        return None

def get_bpm_from_result(res):
    """优先从处理器给的字段取 BPM；若没有则返回 None。"""
    if not res or not isinstance(res, dict): 
        return None
    # 直接以 bpm 暴露
    for k in ("breathing_rate_bpm","respiratory_rate_bpm","bpm"):
        v = safe_float(res.get(k))
        if v is not None:
            return v
    # 以 Hz 暴露
    for k in ("breathing_rate_hz","freq_hz","f_hat","resp_rate_hz"):
        v = safe_float(res.get(k))
        if v is not None:
            return v * 60.0
    return None

def fallback_bpm_from_spectrum(res, f_low, f_high):
    """当处理器不给 bpm 时，尝试用它返回的谱自己找峰；返回 (bpm, reason)。"""
    if not isinstance(res, dict):
        return (None, "no-result")
    P = res.get("spectrum")
    F = res.get("freqs_hz") or res.get("freq_hz") or res.get("frequencies_hz")
    if P is None or F is None:
        return (None, "no-spectrum")
    try:
        P = np.asarray(P, dtype=float)
        F = np.asarray(F, dtype=float)
    except Exception:
        return (None, "spectrum-parse-failed")
    if P.ndim != 1 or F.ndim != 1 or P.size != F.size or P.size == 0:
        return (None, "spectrum-shape-mismatch")
    if not np.all(np.isfinite(P)) or not np.all(np.isfinite(F)):
        return (None, "spectrum-nonfinite")

    # 带内峰
    band = (F >= f_low) & (F <= f_high)
    if not np.any(band):
        return (None, "band-empty")
    P_band = P[band]
    F_band = F[band]
    if P_band.size == 0:
        return (None, "band-empty-2")

    idx = int(np.argmax(P_band))
    f_peak = float(F_band[idx])
    p_peak = float(P_band[idx])
    if not math.isfinite(p_peak) or p_peak <= 0:
        return (None, "band-peak-nonpositive")

    # 可选：看看带外峰是否更大（提示用户需要扩大频带）
    idx_all = int(np.argmax(P))
    f_peak_all = float(F[idx_all])
    if f_peak_all < f_low or f_peak_all > f_high:
        return (None, f"peak-out-of-band:{f_peak_all:.3f}Hz({f_peak_all*60:.1f}bpm)")

    return (f_peak * 60.0, "fallback-peak")

def main():
    ap = argparse.ArgumentParser("A111 IQ sleep-breathing logger with spectrum fallback")
    ap.add_argument("--host", required=True)
    ap.add_argument("--out", default="breathing_log.csv")
    ap.add_argument("--duration", type=int, default=0)
    ap.add_argument("--r0", type=float, default=0.35)
    ap.add_argument("--r1", type=float, default=0.65)
    ap.add_argument("--rate", type=float, default=12.0)
    # 频带与 n_dft 可与 GUI 对齐
    ap.add_argument("--f-low", type=float, default=0.05)
    ap.add_argument("--f-high", type=float, default=0.80)
    ap.add_argument("--n-dft", type=float, default=10.0)
    args = ap.parse_args()

    print(f"[INFO] Connect {args.host}")
    client = Client(protocol="exploration", link="socket", host=args.host)

    cfg = IQServiceConfig()
    cfg.range_interval = [args.r0, args.r1]
    cfg.update_rate = args.rate
    cfg.hw_accelerated_average_samples = 8
    for attr, val in (("sensor",[1]),):
        try: setattr(cfg, attr, val)
        except: pass
    try: cfg.profile = cfg.Profile.PROFILE_2
    except: pass

    print("[INFO] Setup session (IQ)")
    sess = client.setup_session(cfg)
    client.start_session()

    pc = sb.ProcessingConfiguration()
    pc.n_dft = args.n_dft
    pc.t_freq_est = 0.2
    pc.D = 124
    pc.f_low, pc.f_high = args.f_low, args.f_high
    pc.lambda_p, pc.lambda_05 = 40.0, 1.0
    proc = sb.Processor(cfg, pc, sess)

    # CSV
    f = open(args.out, "w", newline="")
    w = csv.writer(f)
    w.writerow(["time_hms","unix_s","bpm","note"])

    print("time_hms,unix_s,bpm,note")
    t0 = time.time()
    next_tick = math.floor(t0) + 1
    latest_bpm = None
    printed_keys = False

    try:
        while True:
            info, data = client.get_next()
            res = proc.process(data, info)

            if not printed_keys and isinstance(res, dict):
                print("[DEBUG] keys:", sorted(res.keys()))
                printed_keys = True

            bpm = get_bpm_from_result(res)
            note_bits = []

            # 附带 snr / f_hat 等（若存在）
            for k in ("snr","snr_db","SNR","snr_dB","f_hat","freq_hz","breathing_rate_hz"):
                v = safe_float(isinstance(res, dict) and res.get(k))
                if v is not None:
                    unit = "Hz" if "hz" in k.lower() else ""
                    note_bits.append(f"{k}={v:.3f}{unit}")

            if bpm is None:
                # 用谱兜底
                fb_bpm, fb_reason = fallback_bpm_from_spectrum(res, args.f_low, args.f_high)
                if fb_bpm is not None:
                    bpm = fb_bpm
                    note_bits.append(f"fallback={fb_reason}")
                else:
                    note_bits.append(f"no-bpm({fb_reason})")

            if bpm is not None and math.isfinite(bpm):
                latest_bpm = bpm

            now = time.time()
            if now >= next_tick:
                hms = datetime.now().strftime("%H:%M:%S")
                unix_s = int(next_tick)
                if latest_bpm is None:
                    # 预热逻辑
                    warm = (now - t0) < pc.n_dft
                    note = "warming" if warm else "no-peak-or-low-SNR"
                    if note_bits: note += ";" + ";".join(note_bits)
                    print(f"{hms},{unix_s},,{note}")
                    w.writerow([hms, unix_s, "", note])
                else:
                    print(f"{hms},{unix_s},{latest_bpm:.2f}," + (";".join(note_bits) if note_bits else ""))
                    w.writerow([hms, unix_s, f"{latest_bpm:.2f}", ";".join(note_bits)])
                f.flush()
                next_tick += 1
                if args.duration>0 and (next_tick - math.floor(t0)) > args.duration:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        try: client.stop_session()
        except: pass
        client.disconnect()
        f.close()
        print(f"[INFO] Saved to {args.out}")

if __name__ == "__main__":
    main()
