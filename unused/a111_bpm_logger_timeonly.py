#!/usr/bin/env python3
import argparse, csv, math, time, warnings
from datetime import datetime

warnings.filterwarnings("ignore", category=RuntimeWarning, module="acconeer.exptool")

from acconeer.exptool.a111 import Client, IQServiceConfig
from acconeer.exptool.a111.algo.sleep_breathing import _processor as sb

def get_bpm(res):
    if not res or not isinstance(res, dict): return None
    for k in ("breathing_rate_bpm","respiratory_rate_bpm","bpm"):
        v = res.get(k)
        if v is not None and math.isfinite(float(v)): return float(v)
    for k in ("breathing_rate_hz","freq_hz","f_hat","resp_rate_hz"):
        v = res.get(k)
        if v is not None and math.isfinite(float(v)): return float(v)*60.0
    return None

ap = argparse.ArgumentParser("A111 sleep-breathing (IQ) logger 1Hz")
ap.add_argument("--host", required=True)
ap.add_argument("--out", default="breathing_log.csv")
ap.add_argument("--r0", type=float, default=0.35)     # 改成 GUI 的 Start range
ap.add_argument("--r1", type=float, default=0.80)     # 改成 GUI 的 End range
ap.add_argument("--rate", type=float, default=12.0)   # 改成 GUI 的 Update rate
ap.add_argument("--duration", type=int, default=0)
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
pc.n_dft = 15.0            # GUI 若是 15 可同步改 15
pc.t_freq_est = 0.2
pc.D = 124
pc.f_low, pc.f_high = 0.05, 0.80   # 与 GUI 频带一致
pc.lambda_p, pc.lambda_05 = 40.0, 1.0
proc = sb.Processor(cfg, pc, sess)

print("time_hms,unix_s,bpm,note")
f = open(args.out, "w", newline="")
w = csv.writer(f); w.writerow(["time_hms","unix_s","bpm","note"])

t0 = time.time(); next_tick = math.floor(t0) + 1
latest_bpm = None
printed_keys = False
try:
    while True:
        info, data = client.get_next()           # IQ: complex128
        res = proc.process(data, info)

        if not printed_keys and isinstance(res, dict):
            print("[DEBUG] keys:", sorted(res.keys()))
            printed_keys = True

        bpm = get_bpm(res)
        if bpm is not None: latest_bpm = bpm

        now = time.time()
        if now >= next_tick:
            hms = datetime.now().strftime("%H:%M:%S"); unix_s = int(next_tick)
            if latest_bpm is None or not math.isfinite(latest_bpm):
                # 解释当前状态：未预热/频带无峰/信号过弱
                warm = (now - t0) < pc.n_dft
                note = "warming" if warm else "no-peak-or-low-SNR"
                # 附带可能的中间量，若存在
                details = []
                for k in ("snr","snr_db","SNR","snr_dB","f_hat","freq_hz","breathing_rate_hz"):
                    if isinstance(res, dict) and res.get(k) is not None:
                        try: details.append(f"{k}={float(res[k]):.3f}")
                        except: pass
                note = note + (";" + ";".join(details) if details else "")
                print(f"{hms},{unix_s},,{note}")
                w.writerow([hms, unix_s, "", note])
            else:
                print(f"{hms},{unix_s},{latest_bpm:.2f},")
                w.writerow([hms, unix_s, f"{latest_bpm:.2f}", ""])
            f.flush()

            next_tick += 1
            if args.duration>0 and (next_tick - math.floor(t0)) > args.duration:
                break
except KeyboardInterrupt:
    pass
finally:
    try: client.stop_session()
    except: pass
    client.disconnect(); f.close(); print(f"[INFO] Saved to {args.out}")
