#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A111 Pre-check: Envelope distance detection + respiration dynamics test (enhanced fault-tolerant version)

- Threshold: SC / CFAR / FIXED (SC sensitivity mapping corrected)
- Peak detection + merging of nearby peaks; supports first-above fallback
- Gating: prioritize inside gate; supports one-time gate expansion + weak acceptance of near-gate neighbors
- Dynamics: 0.15–0.45 Hz bandwidth power ratio; supports minimum fraction and soft pass
- Return codes: 0 = pass; 2 = reject; weak pass marked as WEAKPASS

"""

import sys, time, warnings, argparse, numpy as np
warnings.filterwarnings("ignore", category=RuntimeWarning, module="acconeer.exptool")

from acconeer.exptool.a111 import Client, EnvelopeServiceConfig


# ---------------- 工具函数 ----------------
def bin_to_dist(j, B, r0, r1):
    if B <= 1:
        return 0.5 * (r0 + r1)
    return r0 + j * ((r1 - r0) / (B - 1))

def in_gate(d, gmin, gmax, eps):
    return (d >= (gmin - eps)) and (d <= (gmax + eps))

def bandpower_ratio(x, fs, f_lo=0.15, f_hi=0.45, f_ref_lo=0.02, f_ref_hi=2.0):
    """呼吸带宽功率比：band_power / ref_power"""
    x = np.asarray(x, float)
    if x.size < 8:
        return 0.0
    x = x - np.mean(x)
    w = np.hanning(x.size)
    X = np.fft.rfft(x * w)
    freqs = np.fft.rfftfreq(x.size, d=1.0/fs)
    Pxx = (np.abs(X) ** 2)
    fm_band = (freqs >= f_lo) & (freqs <= f_hi)
    fm_ref  = (freqs >= f_ref_lo) & (freqs <= f_ref_hi)
    bp = np.sum(Pxx[fm_band]) if np.any(fm_band) else 0.0
    rp = np.sum(Pxx[fm_ref])  if np.any(fm_ref)  else 1e-12
    return float(bp / (rp + 1e-12))

def find_threshold(env_avg, mode, *,
                   fixed_th=80.0,
                   sc_bg=None, sc_sens=0.7,
                   cfar_guard_bins=4, cfar_win_bins=2, cfar_sens=0.5):
    """
    生成阈值 thr（与 env_avg 同长）
    - FIXED: 常数
    - SC: thr = mean + k(sens)*std，sens∈[0,1]；sens↑ -> 阈值↓（更灵敏）
      k(sens) 线性：K_min=1, K_max=6（可调整）
    - CFAR: 左右邻域均值 × (1/sens)，跳过 guard
    """
    B = env_avg.size
    if mode == "FIXED":
        return np.full(B, float(fixed_th), dtype=float)

    if mode == "SC":
        if sc_bg is None or sc_bg.size == 0:
            return np.full(B, float(fixed_th), dtype=float)
        mu = np.mean(sc_bg, axis=0)
        sigma = np.std(sc_bg, axis=0)
        K_min, K_max = 1.0, 6.0
        k = K_min + (1.0 - float(sc_sens)) * (K_max - K_min)
        return mu + k * sigma

    # CFAR
    thr = np.zeros(B, float)
    for i in range(B):
        lo1 = max(0, i - cfar_guard_bins - cfar_win_bins)
        hi1 = max(0, i - cfar_guard_bins)
        lo2 = min(B, i + cfar_guard_bins + 1)
        hi2 = min(B, i + cfar_guard_bins + 1 + cfar_win_bins)
        neigh = np.concatenate([env_avg[lo1:hi1], env_avg[lo2:hi2]])
        m = np.mean(neigh) if neigh.size else np.mean(env_avg)
        thr[i] = m / max(1e-6, float(cfar_sens))  # sens 越小阈值越高
    return thr

def merge_close_peaks(peaks, values, min_gap_bins=2):
    """合并过近峰：保留幅值更大的索引。"""
    if not peaks:
        return []
    peaks = sorted(peaks)
    out = [peaks[0]]
    for p in peaks[1:]:
        if p - out[-1] <= min_gap_bins:
            out[-1] = p if values[p] >= values[out[-1]] else out[-1]
        else:
            out.append(p)
    return out


def apply_tolerance_presets(args):
    """根据 --tolerance 预设，调整若干宽松参数"""
    tol = args.tolerance
    if tol == "easy":
        # EASY
        if args.sc_sens is None: args.sc_sens = 0.8
        if args.cfar_sens is None: args.cfar_sens = 0.6
        if args.gate_eps is None: args.gate_eps = 0.02
        if args.expand_gate_once is None: args.expand_gate_once = 0.02
        if args.allow_outside_fallback is None: args.allow_outside_fallback = True
        if args.outside_margin is None: args.outside_margin = 0.03
        if args.min_dyn_score is None: args.min_dyn_score = 0.02
        if not args.use_dynamics:
            args.use_dynamics = True
        if args.dynamics_softpass is None:
            args.dynamics_softpass = True
    elif tol == "strict":
        # STRICTS
        if args.sc_sens is None: args.sc_sens = 0.5
        if args.cfar_sens is None: args.cfar_sens = 0.5
        if args.gate_eps is None: args.gate_eps = 0.01
        if args.expand_gate_once is None: args.expand_gate_once = 0.0
        if args.allow_outside_fallback is None: args.allow_outside_fallback = False
        if args.outside_margin is None: args.outside_margin = 0.015
        if args.min_dyn_score is None: args.min_dyn_score = 0.04
        if args.dynamics_softpass is None:
            args.dynamics_softpass = False
     
    else:
        # normal
        if args.sc_sens is None: args.sc_sens = 0.7
        if args.cfar_sens is None: args.cfar_sens = 0.5
        if args.gate_eps is None: args.gate_eps = 0.015
        if args.expand_gate_once is None: args.expand_gate_once = 0.01
        if args.allow_outside_fallback is None: args.allow_outside_fallback = True
        if args.outside_margin is None: args.outside_margin = 0.02
        if args.min_dyn_score is None: args.min_dyn_score = 0.03
        if args.dynamics_softpass is None:
            args.dynamics_softpass = True
        if not args.use_dynamics:
            args.use_dynamics = True


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser("A111 Pre-check: Envelope distance + respiration dynamics (enhanced fault tolerance)")
    ap.add_argument("--host", required=True)
    ap.add_argument("--r0", type=float, default=0.40)
    ap.add_argument("--r1", type=float, default=0.60)
    ap.add_argument("--gate-min", type=float, default=0.40)
    ap.add_argument("--gate-max", type=float, default=0.60)
    ap.add_argument("--gate-eps", type=float, default=None, help="Gating tolerance (meters)")
    ap.add_argument("--expand-gate-once", type=float, default=None,
                    help="若门内无峰，临时向外各扩展该距离（米）再试一次，0 关闭")

    # 采集
    ap.add_argument("--seconds", type=float, default=4.0)       # 3–5 s 建议
    ap.add_argument("--update-rate", type=float, default=40.0)  # 20–40 Hz 建议
    ap.add_argument("--sensor-id", type=int, default=1)

    # 阈值
    ap.add_argument("--threshold", choices=["SC","CFAR","FIXED"], default="SC")
    ap.add_argument("--fixed-th", type=float, default=80.0)
    ap.add_argument("--sc-bg-frames", type=int, default=50)
    ap.add_argument("--sc-sens", type=float, default=None)
    ap.add_argument("--cfar-sens", type=float, default=None)
    ap.add_argument("--cfar-guard-m", type=float, default=0.10)
    ap.add_argument("--cfar-window-m", type=float, default=0.03)

    # 峰处理 & 动态性
    ap.add_argument("--drop-edge", type=int, default=2)
    ap.add_argument("--min-peak-gap-bins", type=int, default=2)
    ap.add_argument("--first-above-as-peak", action="store_true",
                    help="若找不到“形状峰”，使用首个 env>thr 的点作为候选")
    ap.add_argument("--use-dynamics", action="store_true")
    ap.add_argument("--min-dyn-score", type=float, default=None,
                    help="动态性最小分数，低于则视为弱或不通过（结合 dynamics-softpass）")
    ap.add_argument("--dynamics-softpass", action="store_true",
                    help="动态性未达标时仍允许弱通过")
    ap.add_argument("--f-low", type=float, default=0.15)
    ap.add_argument("--f-high", type=float, default=0.45)
    ap.add_argument("--ref-low", type=float, default=0.02)
    ap.add_argument("--ref-high", type=float, default=2.00)

    # 容忍度预设
    ap.add_argument("--tolerance", choices=["easy","normal","strict"], default="easy",
                    help="一键调整为更宽/中/严格的参数")

    # 门外近邻兜底
    ap.add_argument("--allow-outside-fallback", action="store_true", default=None,
                    help="门内无峰时，允许选择距门最近且在 outside-margin 内的候选并弱通过")
    ap.add_argument("--outside-margin", type=float, default=None,
                    help="距门最近候选与门边界的最大距离（米）")

    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--dump", type=str, default="", help="导出 env_avg 与 thr 到 CSV（两列）")
    args = ap.parse_args()

    # 应用容忍度预设
    apply_tolerance_presets(args)

    # 连接 Envelope
    client = Client(protocol="exploration", link="socket", host=args.host)
    cfg = EnvelopeServiceConfig()
    cfg.range_interval = [args.r0, args.r1]
    cfg.update_rate = args.update_rate
    try: cfg.sensor = [args.sensor_id]
    except: pass

    sess = client.setup_session(cfg)
    client.start_session()

    frames = []
    B = None
    t_end = time.time() + max(2.0, args.seconds)
    try:
        while time.time() < t_end:
            info, data = client.get_next()
            arr = np.asarray(data, float).ravel()
            if arr.size == 0 or not np.any(np.isfinite(arr)):
                continue
            if B is None:
                B = arr.size
            elif arr.size != B:
                continue
            frames.append(arr)
    finally:
        try: client.stop_session()
        except: pass
        client.disconnect()

    if not frames or B is None:
        print("[GATE] Sampling failed; exiting....")
        sys.exit(2)

    X = np.vstack(frames)   # [T, B]
    T = X.shape[0]; fs = float(args.update_rate)

    # 丢边 + 平均扫
    drop = max(0, int(args.drop_edge))
    keep_lo, keep_hi = drop, max(drop, B - drop)
    if keep_hi - keep_lo < 5:
        keep_lo, keep_hi = 0, B
    Xk = X[:, keep_lo:keep_hi]
    Bk = Xk.shape[1]
    env_avg = np.mean(Xk, axis=0)

    # 背景（SC 用）
    bg = None
    if args.threshold == "SC":
        nbg = min(int(args.sc_bg_frames), T)
        bg = Xk[:nbg, :] if nbg >= 5 else None

    # CFAR 参数（米->bin）
    bins_per_m = ((Bk - 1) / max(1e-9, (args.r1 - args.r0)))
    cfar_guard_bins = max(1, int(args.cfar_guard_m * bins_per_m))
    cfar_win_bins   = max(1, int(args.cfar_window_m * bins_per_m))

    thr = find_threshold(
        env_avg, args.threshold,
        fixed_th=args.fixed_th,
        sc_bg=bg, sc_sens=args.sc_sens,
        cfar_guard_bins=cfar_guard_bins,
        cfar_win_bins=cfar_win_bins,
        cfar_sens=args.cfar_sens
    )

    if args.dump:
        np.savetxt(args.dump, np.c_[env_avg, thr], delimiter=",", header="env_avg,thr", comments="")
        print(f"[DBG] Export env_avg and thr -> {args.dump}")

    # 阈上找峰 + 合并近峰
    above = env_avg > thr
    peaks = []
    for i in range(1, Bk - 1):
        if above[i] and env_avg[i] >= env_avg[i-1] and env_avg[i] >= env_avg[i+1]:
            peaks.append(i)
    peaks = merge_close_peaks(peaks, env_avg, min_gap_bins=max(1, args.min_peak_gap_bins))

    # 若无峰且允许 first-above 兜底
    if not peaks and args.first_above_as_peak and np.any(above):
        first_idx = int(np.argmax(above))  # 第一个 env>thr 的索引
        peaks = [first_idx]
        if args.debug:
            print(f"[DBG] Using first-above fallback：kept-bin={first_idx}")

    if not peaks:
        print("[GATE] No above-threshold peak found; rejected....")
        sys.exit(2)

    # 构造候选列表并打印
    cand = []
    if args.debug:
        print("[DBG] Above-threshold peak (kept -> full, dist[m], env, thr, in_gate):")
    for p in sorted(peaks):
        full = p + keep_lo
        d = bin_to_dist(full, B, args.r0, args.r1)
        if args.debug:
            print(f"  kept:{p:3d} -> full:{full:3d}, d={d:.4f}, env={env_avg[p]:.1f}, thr={thr[p]:.1f}, in_gate={in_gate(d,args.gate_min,args.gate_max,args.gate_eps)}")
        cand.append((p, full, d))

    # 过滤门内候选
    def filter_gate(cands, gmin, gmax, eps):
        return [p for (p, full, d) in cands if in_gate(d, gmin, gmax, eps)]

    peaks_gate = filter_gate(cand, args.gate_min, args.gate_max, args.gate_eps)

    # 若门内为空，尝试“扩展一次”
    expanded = False
    if not peaks_gate and args.expand_gate_once and args.expand_gate_once > 0:
        gmin2 = args.gate_min - args.expand_gate_once
        gmax2 = args.gate_max + args.expand_gate_once
        peaks_gate = filter_gate(cand, gmin2, gmax2, args.gate_eps)
        expanded = bool(peaks_gate)
        if args.debug:
            print(f"[DBG] Expanded gate once to [{gmin2:.3f},{gmax2:.3f}]，candidates={len(peaks_gate)}")

    weak_pass = False
    chosen_bin_k = None

    # 门内候选优先
    if peaks_gate:
        # 动态性 or 最近
        if args.use_dynamics:
            best_score, best_q = None, None
            for p in sorted(peaks_gate):
                neigh = range(max(0, p-2), min(Bk, p+3))
                local_best = (None, None)
                for q in neigh:
                    sc = bandpower_ratio(
                        Xk[:, q], fs,
                        f_lo=args.f_low, f_hi=args.f_high,
                        f_ref_lo=args.ref_low, f_ref_hi=args.ref_high
                    )
                    if (local_best[0] is None) or (sc > local_best[0]):
                        local_best = (sc, q)
                if args.debug:
                    print(f"[DBG] 动态性. kept:{p} -> best_neigh:{local_best[1]} score={local_best[0]:.4g}")
                if (best_score is None) or (local_best[0] > best_score):
                    best_score, best_q = local_best

            # 动态性达标判定
            if args.min_dyn_score is not None and best_score is not None and best_score < args.min_dyn_score:
                if args.dynamics_softpass:
                    weak_pass = True
                else:
                    print(f"[GATE] 动态性不足（score={best_score:.4g} < {args.min_dyn_score:.4g}）；拒绝。")
                    sys.exit(2)

            chosen_bin_k = best_q if best_q is not None else sorted(peaks_gate)[0]
        else:
            chosen_bin_k = sorted(peaks_gate)[0]
    else:
        # 门内仍为空：门外近邻兜底
        if args.allow_outside_fallback:
            # 选与门边界距离最近的候选，且距离门不超过 outside-margin
            def dist_to_gate(d, gmin, gmax):
                if d < gmin: return gmin - d
                if d > gmax: return d - gmax
                return 0.0
            best = None
            for (p, full, d) in cand:
                dist_margin = dist_to_gate(d, args.gate_min, args.gate_max)
                if dist_margin <= args.outside_margin:
                    if (best is None) or (dist_margin < best[0]):
                        best = (dist_margin, p)
            if best is not None:
                chosen_bin_k = best[1]
                weak_pass = True

        if chosen_bin_k is None:
            print("[GATE] Above-threshold peak found, but outside gate and beyond tolerance; rejected.....")
            sys.exit(2)

    chest_bin_full = int(chosen_bin_k) + keep_lo
    chest_dist = bin_to_dist(chest_bin_full, B, args.r0, args.r1)

    tag = "WEAKPASS" if weak_pass else "PASS"
    src = "expanded" if expanded else "normal"
    print(f"[GATE] Estimated target distance: {chest_dist:.3f} m  (bin={chest_bin_full}/{B-1})  -> {tag} ({src})")
    sys.exit(0)


if __name__ == "__main__":
    main()
