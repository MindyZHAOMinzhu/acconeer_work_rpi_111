#!/usr/bin/env python3
# -*- coding: utf-8 -*-


"""
A111 breathing logger (strict-missing version)
- 每秒对齐输出 1Hz；
- 当秒若没有 API “新鲜值”，CSV 该秒留空（相当于 None）；
- 30s 滑窗均值 win30_bpm 也只统计当秒新鲜值（不前向填充）。

CSV 列：time_hms,unix_s,bpm,win30_bpm,snr,init,note
"""

import argparse
import math
import os
import time
import warnings
from collections import deque
from datetime import datetime

warnings.filterwarnings("ignore", category=RuntimeWarning, module="acconeer.exptool")

import numpy as np
from acconeer.exptool.a111 import Client, IQServiceConfig
from acconeer.exptool.a111.algo.sleep_breathing import _processor as sb


def safe_float(x):
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except Exception:
        return None


def bpm_from_res(res):
    """优先使用 Hz 频率估计并转 bpm，其次兜底 *_bpm 字段。"""
    if not isinstance(res, dict):
        return None
    for k in ("f_est", "f_dft_est", "breathing_rate_hz", "freq_hz", "f_hat", "resp_rate_hz"):
        v = safe_float(res.get(k))
        if v is not None:
            return v * 60.0
    for k in ("breathing_rate_bpm", "respiratory_rate_bpm", "bpm"):
        v = safe_float(res.get(k))
        if v is not None:
            return v
    return None


def norm_init_progress(res):
    """规范化 init_progress 到 [0,1]；缺省视为完成(1.0)。"""
    raw = res.get("init_progress") if isinstance(res, dict) else None
    ip = safe_float(raw)
    if ip is None:
        return 1.0
    return ip / 100.0 if ip > 1.0 else ip


def ensure_header(path, header_line):
    """仅在文件不存在或为空时写入表头。"""
    need_header = (not os.path.exists(path)) or (os.path.getsize(path) == 0)
    fh = open(path, "a", buffering=1)
    if need_header:
        fh.write(header_line)
    return fh

# 放在 argparse 定义上方或文件顶部工具函数区
def _opt_float(s):
    return None if str(s).strip().lower() in {"none", "null", ""} else float(s)


def main():
    ap = argparse.ArgumentParser("A111 IQ sleep-breathing (strict-missing 1Hz logging)")
    ap.add_argument("--host", required=True, help="A111 exploration server 的主机/IP")
    # 若目标在 0.4–0.6 m 之外（太近或太远），会导致信号强度下降 → SNR 不稳 → bpm 偶现。
    ap.add_argument("--r0", type=float, default=0.40, help="量测距离下限 (m)")
    ap.add_argument("--r1", type=float, default=0.60, help="量测距离上限 (m)")
    ap.add_argument("--rate", type=float, default=12.0, help="IQ 更新率 (Hz)")
    ap.add_argument("--n-dft", type=int, default=15, help="DFT 估计长度")
    ap.add_argument("--f-low", type=float, default=0.05, help="呼吸频带下限 (Hz)")
    ap.add_argument("--f-high", type=float, default=0.70, help="呼吸频带上限 (Hz)")
    
    
    # ap.add_argument("--snr-min", type=float, default=10.0, help="自定义 SNR 阈值 (dB)")
    # ap.add_argument("--smooth-window", type=int, default=5, help="中值/均值平滑窗口（样本数）") 
    ap.add_argument("--smooth-window",   type=int, default=5, help="平滑窗口（样本数），1=基本不平滑") # 1106
    ap.add_argument("--smooth", choices=["mean", "median"], default="median", help="平滑方式")
    # ap.add_argument("--prominence-min", type=float, default=1.6, help="主峰/次峰能量比阈值")
    # ap.add_argument("--max-step-bpm", type=float, default=6.0, help="相邻有效 BPM 最大跳变（绝对值）") # 1106
    # ap.add_argument("--max-ratio", type=float, default=1.5, help="相邻有效 BPM 最大倍数变化") # 1106
    ap.add_argument("--snr-min",         type=_opt_float, default=8, help="自定义 SNR 阈值 (dB), none=不启用") # 去掉极端噪声帧- 还是稍微约束
    ap.add_argument("--prominence-min",  type=_opt_float, default=1.6, help="主峰/次峰能量比阈值, none=不启用")
    ap.add_argument("--max-step-bpm",    type=_opt_float, default=6.0, help="相邻 BPM 最大跳变，none=不启用")
    ap.add_argument("--max-ratio",       type=_opt_float, default=1.5, help="相邻 BPM 最大倍数变化，none=不启用")
    
    ap.add_argument("--debug", action="store_true", help="打印调试字段")
    ap.add_argument("--out", type=str, default=None, help="path for CSV 路径")
    ap.add_argument("--duration", type=int, default=300, help="N 秒后自动停止；0=无限")
    ap.add_argument("--phys-bpm-min", type=_opt_float, default=8,
                help="额外生理下限（bpm），none=不启用，比如 6")
    ap.add_argument("--phys-bpm-max", type=_opt_float, default=30,
                help="额外生理上限（bpm），none=不启用，比如 30")

    args = ap.parse_args()

    if args.r1 <= args.r0:
        raise ValueError("--r1 必须大于 --r0")
    if args.f_high <= args.f_low:
        raise ValueError("--f-high 必须大于 --f-low")

    # —— 连接与会话 ——
    client = Client(protocol="exploration", link="socket", host=args.host)
    client.connect()

    cfg = IQServiceConfig()
    cfg.range_interval = [args.r0, args.r1]
    cfg.update_rate = args.rate
    cfg.hw_accelerated_average_samples = 10
    try:
        cfg.sensor = [1]
    except Exception:
        pass
    try:
        cfg.profile = cfg.Profile.PROFILE_2
    except Exception:
        pass

    sess = client.setup_session(cfg)
    client.start_session()

    # —— 算法处理器配置（Acconeer 官方 sleep_breathing） ——
    # 你没有重新实现算法本身（_processor.py 里的核心逻辑仍在用），
    # 但你通过这几行配置和外围逻辑，“重写了算法的运行模式”。
    pc = sb.ProcessingConfiguration()
    pc.n_dft = int(args.n_dft)
    pc.t_freq_est = 0.2
    pc.D = 124
    pc.f_low, pc.f_high = args.f_low, args.f_high
    pc.lambda_p, pc.lambda_05 = 40.0, 1.0
    
    # acconeer.exptool.a111.algo.sleep_breathing import _processor as sb
    proc = sb.Processor(cfg, pc, sess)

    # header = "time_hms,unix_s,bpm,win30_bpm,note\n"
    header = "time_hms,unix_s,bpm,win30_bpm,snr,init,note\n"
    print(header.strip())

    csv_fh = None
    if args.out:
        csv_fh = ensure_header(args.out, header)

    # 平滑队列（只存“有效估计”），30s 滑窗（按秒推进，存当秒新鲜值或 None）
    q = deque(maxlen=args.smooth_window)
    win30 = deque(maxlen=30)

    stop = False
    last_good_bpm = None
    last_good_t = 0.0  # 上一次“有效估计”生成的 time.time()

    t0 = time.time()
    next_tick = math.floor(t0) + 1
    debug_keys_printed = False

    try:
        while True:
            info, data = client.get_next()
            res = proc.process(data, info)

            if args.debug and (not debug_keys_printed) and isinstance(res, dict):
                print("[DEBUG] keys:", sorted(res.keys()))
                debug_keys_printed = True

            # —— 提取估计量 ——
            ip = norm_init_progress(res)           # 初始化进度（0~1）
            raw_bpm = bpm_from_res(res)            # 原始 BPM 估计
            ps = res.get("power_spectrum") if isinstance(res, dict) else None

            # —— 自定义 SNR：仅在“带内/中间能量区”取主峰/噪声中位数 ——
            snr = None
            if ps is not None:
                ps = np.asarray(ps, dtype=float)
                if np.all(np.isfinite(ps)) and ps.size > 8 and np.any(ps > 0):
                    n = ps.size
                    lo = max(0, int(0.05 * n))     # 避开直流与边沿
                    hi = min(n, int(0.95 * n))
                    band_ps = ps[lo:hi]
                    if band_ps.size > 8 and np.any(band_ps > 0):
                        peak_i_rel = int(np.nanargmax(band_ps))
                        peak_i = lo + peak_i_rel
                        nb_lo = max(lo, peak_i - 2)
                        nb_hi = min(hi, peak_i + 3)
                        mask = np.ones(ps.shape[0], dtype=bool)
                        mask[nb_lo:nb_hi] = False
                        noise = ps[mask]
                        noise = noise[noise > 0]
                        if noise.size > 0 and ps[peak_i] > 0:
                            snr = 10.0 * math.log10(ps[peak_i] / np.median(noise))

            if snr is None:
                snr = safe_float(isinstance(res, dict) and res.get("snr"))

            # —— 1106 -  有效性门限 ——
            # now = time.time()
            # bpm_lo, bpm_hi = 60.0 * args.f_low, 60.0 * args.f_high
            # valid = (
                
            #     (ip is None or ip >= 0.99) and
            #     (raw_bpm is not None)
            #     # (snr is None or snr >= args.snr_min) and
            #     # (raw_bpm is not None and bpm_lo <= raw_bpm <= bpm_hi)
            # )

            # # 峰显著性门：仅比较带内能量的主峰与次峰
            # if valid and ps is not None:
            #     n = ps.size
            #     lo = max(0, int(0.05 * n))
            #     hi = min(n, int(0.95 * n))
            #     band_ps = ps[lo:hi]
            #     if band_ps.size >= 3:
            #         idx = np.argpartition(band_ps, -3)[-3:]
            #         tops = np.sort(band_ps[idx])
            #         if tops.size >= 2 and tops[-2] > 0:
            #             if (tops[-1] / tops[-2]) < args.prominence_min:
            #                 valid = False

            # # 突变抑制门：限制与上一有效值的绝对/相对跳变
            # if valid and (last_good_bpm is not None):
            #     r = raw_bpm / max(1e-6, last_good_bpm)
            #     if (abs(raw_bpm - last_good_bpm) > args.max_step_bpm) or (r > args.max_ratio) or (r < 1 / args.max_ratio):
            #         valid = False
            # —— 有效性门限（硬门 + 可选门，只在阈值非 None 时启用）——
            now = time.time()
            bpm_lo, bpm_hi = 60.0 * args.f_low, 60.0 * args.f_high

            # 先算一个 peak_ratio（主/次峰能量比），后面可选门可能用到
            peak_ratio = None
            if ps is not None:
                try:
                    ps_arr = np.asarray(ps, dtype=float)
                    n = ps_arr.size
            # if ps is not None:
            #     try:
            #         n = ps.size
                    lo = max(0, int(0.05 * n))
                    hi = min(n, int(0.95 * n))
                    # band_ps = ps[lo:hi]
                    band_ps = ps_arr[lo:hi]
                    if band_ps.size >= 3:
                        idx = np.argpartition(band_ps, -3)[-3:]
                        tops = np.sort(band_ps[idx])
                        if tops.size >= 2 and tops[-2] > 0:
                            peak_ratio = float(tops[-1] / tops[-2])
                except Exception:
                    peak_ratio = None

            # 硬门：init 完成 + 频带范围 + 有原始估计
            valid = True
            fail_reason = "none"
            if not (ip is None or ip >= 0.99):
                valid, fail_reason = False, "init"
            elif not (raw_bpm is not None and bpm_lo <= raw_bpm <= bpm_hi):
                valid, fail_reason = False, "band"
                
            if valid and (args.phys_bpm_min is not None or args.phys_bpm_max is not None):
                lo = args.phys_bpm_min if args.phys_bpm_min is not None else -float("inf")
                hi = args.phys_bpm_max if args.phys_bpm_max is not None else  float("inf")
                if not (lo <= raw_bpm <= hi):
                    valid, fail_reason = False, "phys"

            # 可选门：仅当阈值被设定（非 None）时才应用
            if valid and (args.snr_min is not None):
                if (snr is None) or (snr < float(args.snr_min)):
                    valid, fail_reason = False, "snr"

            if valid and (args.prominence_min is not None):
                if (peak_ratio is None) or (peak_ratio < float(args.prominence_min)):
                    valid, fail_reason = False, "peak"

            if valid and (last_good_bpm is not None):
                if (args.max_step_bpm is not None):
                    if abs(raw_bpm - last_good_bpm) > float(args.max_step_bpm):
                        valid, fail_reason = False, "step"
                if valid and (args.max_ratio is not None):
                    r = raw_bpm / max(last_good_bpm, 1e-6)
                    if (r > float(args.max_ratio)) or (r < 1.0 / float(args.max_ratio)):
                        valid, fail_reason = False, "ratio"

                    
            

            # 若本帧有效，则更新平滑输出与时间戳
            if valid:
                q.append(raw_bpm)
                if args.smooth == "median":
                    last_good_bpm = float(np.median(q))
                else:
                    last_good_bpm = float(np.mean(q))
                last_good_t = now

            # —— 每秒对齐输出（严格缺失：当秒无值 => None/空）——
            while now >= next_tick:
                unix_s = int(next_tick)
                hms = datetime.fromtimestamp(unix_s).strftime("%H:%M:%S")
                note = []
                

                # “当秒新鲜值”判定：上一次有效值时间，是否落在 [unix_s-1, unix_s)
                fresh_this_sec = (last_good_t >= (unix_s - 1)) and (last_good_t < unix_s)

                if fresh_this_sec and (last_good_bpm is not None):
                    out_bpm = f"{last_good_bpm:.2f}"
                    sec_bpm = last_good_bpm     # 进入 30s 窗
                else:
                    out_bpm = ""                # CSV 留空 => None
                    sec_bpm = None              # 不计入 30s 均值

                # 30s 窗均值（仅统计非 None）
                win30.append(sec_bpm)
                vals = [v for v in win30 if v is not None]
                out_win30 = f"{(math.fsum(vals) / len(vals)):.2f}" if vals else ""

                # if snr is not None:
                #     note.append(f"snr={snr:.2f}")
                # if ip is not None:
                #     note.append(f"init={ip:.2f}")
                
                # 独立列输出 snr / init
                out_snr = f"{snr:.2f}" if snr is not None else ""
                out_init = f"{ip:.2f}" if ip is not None else ""
                #（可选）不再把 snr/init 放到 note，避免重复
                # 如果你仍想在 note 里保留，保留下面两行并删掉上面的可选注释
                # if snr is not None: note.append(f"snr={snr:.2f}")
                # if ip is not None:  note.append(f"init={ip:.2f}")

                # 如果原始值在带内但被门限拒绝，附带 raw 便于事后调参
                if raw_bpm is not None and not valid and (bpm_lo <= raw_bpm <= bpm_hi):
                    note.append(f"raw={raw_bpm:.2f}")
                    note.append(f"fail={fail_reason}")

                if args.debug:
                    fe = safe_float(isinstance(res, dict) and res.get("f_est"))
                    fd = safe_float(isinstance(res, dict) and res.get("f_dft_est"))
                    if fe is not None:
                        note.append(f"f_est={fe*60:.2f}")
                    if fd is not None:
                        note.append(f"f_dft={fd*60:.2f}")

                # line = f"{hms},{unix_s},{out_bpm},{out_win30},{'/'.join(note)}"
                line = f"{hms},{unix_s},{out_bpm},{out_win30},{out_snr},{out_init},{'/'.join(note)}"
                print(line)
                if csv_fh:
                    csv_fh.write(line + "\n")

                # 自动停止
                if args.duration and args.duration > 0 and ((next_tick - int(t0)) >= args.duration):
                    stop = True

                next_tick += 1

            if stop:
                break

    except KeyboardInterrupt:
        pass
    finally:
        try:
            client.stop_session()
        except Exception:
            pass
        try:
            client.disconnect()
        except Exception:
            pass
        if csv_fh:
            csv_fh.close()


if __name__ == "__main__":
    main()
