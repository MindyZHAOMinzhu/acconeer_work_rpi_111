
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live/Static visualization for Belt (~10s) vs Radar (1s) BPM series.

Improvements:
- --start-align to control x-axis start:
    * both    : start at the first timestamp where BOTH series have data (default)
    * earliest: start at the earliest timestamp across either series
    * overlap : restrict to the strict overlapping interval (start=max(mins), end=min(maxes))
- Colors per spec: radar = blue, belt = gray
- Avoids misleading "missing" dots before overlap when using 'both'/'overlap'.

Examples (static):
  python3 live_align_plot.py \
    --belt data/belt.csv \
    --radar data/radar.csv \
    --belt-bpm-col bpm \
    --radar-bpm-col win30_bpm \
    --mode mean --window-sec 10 --trailing \
    --x-window-sec 600 --interval-ms 1000 \
    --start-align both \
    vibe_plot.png

Examples (live/refreshing):
  python3 live_align_plot.py ... --live

Visualization rules:
  - Belt new values (every ~10s): gray triangles
  - Belt forward-filled per-second between new values: small gray circles
  - Radar each second: small blue circles
  - Optional: Missing per-second samples (any series): light pink circles at y=0

Note:
  - If --live is set, the script re-reads the CSVs every --interval-ms and
    redraws the last --x-window-sec seconds.
"""
import argparse
from pathlib import Path
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation

def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--belt", required=True, type=str, help="Path to belt CSV")
    p.add_argument("--radar", required=True, type=str, help="Path to radar CSV")
    p.add_argument("--belt-bpm-col", required=False, type=str, default=None, help="Belt BPM column name (e.g., bpm)")
    p.add_argument("--radar-bpm-col", required=False, type=str, default=None, help="Radar BPM column name (e.g., win30_bpm)")
    p.add_argument("--belt-time-col", required=False, type=str, default=None, help="Optional belt time column override")
    p.add_argument("--radar-time-col", required=False, type=str, default=None, help="Optional radar time column override")
    p.add_argument("--mode", choices=["mean","median","none"], default="mean", help="Aggregation for radar after 1s resample")
    p.add_argument("--window-sec", type=int, default=10, help="Window size (seconds) for radar rolling aggregation")
    p.add_argument("--trailing", action="store_true", help="Use trailing rolling window (center=False). If not set, centered window is used.")
    p.add_argument("--x-window-sec", type=int, default=600, help="Width of time window to show (seconds)")
    p.add_argument("--interval-ms", type=int, default=1000, help="Refresh interval (ms) for live mode")
    p.add_argument("--start-align", choices=["both","earliest","overlap"], default="both",
                   help="Where plotting starts: 'both' = first time both have data; 'earliest' = earliest of either; 'overlap' = strict overlap (also trims end).")
    # Backward-compatible flag plus positional output filename (positional takes precedence if provided)
    p.add_argument("--out", type=str, default=None, help="Output image path for static mode (deprecated in favor of positional PNG argument)")
    p.add_argument("png", nargs="?", default=None, help="Output PNG filename")
    p.add_argument("--live", action="store_true", help="Enable live refreshing view")
    return p.parse_args()

def _detect_time_col(df, override=None):
    if override and override in df.columns:
        return override
    candidates = ["datetime","timestamp","time","t","unix_s","epoch","epoch_ms","unix_ms"]
    for c in candidates:
        if c in df.columns:
            return c
    return None

def _parse_time(df, tcol):
    if tcol is None:
        idx = pd.RangeIndex(len(df), name="timestamp")
        return pd.to_datetime(idx, unit="s")
    lc = tcol.lower()
    if "unix" in lc or "epoch" in lc:
        vals = pd.to_numeric(df[tcol], errors="coerce")
        if vals.dropna().median() > 1e12:
            tindex = pd.to_datetime(vals, unit="ms", errors="coerce", utc=True).dt.tz_convert(None)
        else:
            tindex = pd.to_datetime(vals, unit="s", errors="coerce", utc=True).dt.tz_convert(None)
    else:
        tindex = pd.to_datetime(df[tcol], errors="coerce")
        if getattr(tindex.dt, 'tz', None) is not None:
            tindex = tindex.dt.tz_convert(None)
    return tindex

def load_series(csv_path: Path, bpm_col=None, time_col_override=None):
    if not csv_path.exists():
        return pd.Series(dtype=float), pd.DatetimeIndex([], name="timestamp")
    df = pd.read_csv(csv_path)
    df.columns = [c.strip() for c in df.columns]
    # BPM column
    if bpm_col is None or bpm_col not in df.columns:
        bpm_candidates = [c for c in df.columns if "bpm" in c.lower()]
        if bpm_candidates and pd.api.types.is_numeric_dtype(df[bpm_candidates[0]]):
            bpm_col = bpm_candidates[0]
        else:
            num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
            if not num_cols:
                return pd.Series(dtype=float), pd.DatetimeIndex([], name="timestamp")
            bpm_col = num_cols[0]

    tcol = _detect_time_col(df, time_col_override)
    tindex = _parse_time(df, tcol)
    mask = tindex.notna() & pd.to_numeric(df[bpm_col], errors="coerce").notna()
    s = pd.Series(pd.to_numeric(df.loc[mask, bpm_col], errors="coerce").astype(float).values,
                  index=tindex[mask])
    s.index.name = "timestamp"
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s, s.index

def radar_aggregate_1s(radar_raw: pd.Series, mode: str, window_sec: int, trailing: bool):
    if radar_raw.empty:
        return radar_raw
    per_s = radar_raw.resample("1S").mean()
    if mode == "none" or window_sec <= 1:
        return per_s
    win = window_sec
    if mode == "mean":
        return per_s.rolling(window=win, min_periods=1, center=not trailing).mean()
    elif mode == "median":
        return per_s.rolling(window=win, min_periods=1, center=not trailing).median()
    return per_s

def build_belt_ff_per_s(belt_raw: pd.Series, full_seconds: pd.DatetimeIndex):
    if belt_raw.empty:
        return pd.Series(index=full_seconds, dtype=float), pd.DatetimeIndex([], name="timestamp")
    belt_per_s = belt_raw.resample("1S").ffill().reindex(full_seconds)
    belt_new_on_grid = pd.DatetimeIndex(sorted(set(belt_raw.index.floor("S")))).intersection(full_seconds)
    return belt_per_s, belt_new_on_grid

def compute_axis_range(belt_raw, radar_raw, align_mode: str, x_window_sec: int):
    mins, maxs = [], []
    if not belt_raw.empty:
        mins.append(belt_raw.index.min())
        maxs.append(belt_raw.index.max())
    if not radar_raw.empty:
        mins.append(radar_raw.index.min())
        maxs.append(radar_raw.index.max())

    if not mins or not maxs:
        return None, None, None

    earliest = min(mins)
    latest = max(maxs)
    common_start = max(mins)
    common_end = min(maxs)

    if align_mode == "earliest":
        t0, t1 = earliest, latest
    elif align_mode == "overlap":
        t0, t1 = common_start, common_end
        if t1 < t0:
            t0, t1 = common_start, latest  # no overlap → fall back
    else:  # both
        t0, t1 = common_start, latest

    total = (t1 - t0).total_seconds() if (t0 is not None and t1 is not None) else 0
    if total <= x_window_sec:
        left, right = t0, t1
    else:
        right = t1
        left = t1 - pd.to_timedelta(x_window_sec, unit="s")
    return t0, t1, (left, right)

def render_once(ax, belt_raw, radar_raw, args):
    ax.clear()
    if belt_raw.empty and radar_raw.empty:
        ax.text(0.5, 0.5, "No data", transform=ax.transAxes, ha="center", va="center")
        ax.set_axis_off()
        return

    # Axis range & 1s grid
    t0, t1, window = compute_axis_range(belt_raw, radar_raw, args.start_align, args.x_window_sec)
    if t0 is None or t1 is None or window is None:
        ax.text(0.5, 0.5, "No valid timestamps", transform=ax.transAxes, ha="center", va="center")
        ax.set_axis_off()
        return
    left, right = window
    full_seconds = pd.date_range(t0.floor("S"), t1.ceil("S"), freq="1S")

    # Radar pipeline
    radar_series = radar_aggregate_1s(radar_raw, args.mode, args.window_sec, args.trailing).reindex(full_seconds)
    radar_missing = radar_series.index[radar_series.isna()]

    # Belt pipeline
    belt_per_s, belt_new_on_grid = build_belt_ff_per_s(belt_raw, full_seconds)
    belt_missing = belt_per_s.index[belt_per_s.isna()]

    belt_is_new = belt_per_s.index.isin(belt_new_on_grid)
    belt_ff_points = belt_per_s[~belt_is_new & belt_per_s.notna()]
    belt_new_points = belt_per_s[belt_is_new]

    # Plot
    if radar_series.notna().any():
        ax.plot(radar_series.index[radar_series.notna()], radar_series.dropna().values,
                linestyle="None", marker="o", markersize=2, color="red", label="Radar BPM (per second)")
    if len(radar_missing):
        ax.plot(radar_missing, np.zeros(len(radar_missing)), linestyle="None", marker="o",
                markersize=2, color="lightpink", label="Radar Missing (per second)")

    if len(belt_ff_points):
        ax.plot(belt_ff_points.index, belt_ff_points.values, linestyle="None", marker="o",
                markersize=2, color="#7f7f7f", label="Belt BPM (forward-filled 1s)")
    if len(belt_new_points):
        ax.plot(belt_new_points.index, belt_new_points.values, linestyle="None", marker="^",
                markersize=4, color="#7f7f7f", markeredgecolor="black", markeredgewidth=0.4,
                label="Belt BPM (new ~10s)")
    if len(belt_missing):
        ax.plot(belt_missing, np.zeros(len(belt_missing)), linestyle="None", marker="o",
                markersize=2, color="lightgreen", label="Missing 1s (Belt)")

    ax.set_xlim(left, right)
    ax.set_xlabel("Time")
    ax.set_ylabel("BPM")
    ax.set_title("Belt vs. Radar BPM")
    ax.grid(True, which="both", linestyle="--", linewidth=0.5, alpha=0.5)

    # Legend de-dup
    handles, labels = ax.get_legend_handles_labels()
    seen, new_h, new_l = set(), [], []
    for h, l in zip(handles, labels):
        if l not in seen:
            seen.add(l)
            new_h.append(h)
            new_l.append(l)
    if new_h:
        ax.legend(new_h, new_l, loc="best")
    plt.tight_layout()

def main():
    args = parse_args()
    out_name = args.png or args.out or "vibe_plot.png"

    belt_path = Path(args.belt)
    radar_path = Path(args.radar)

    fig = plt.figure(figsize=(10,5))
    ax = plt.gca()

    def load_both():
        belt_raw, _ = load_series(belt_path, bpm_col=args.belt_bpm_col, time_col_override=args.belt_time_col)
        radar_raw, _ = load_series(radar_path, bpm_col=args.radar_bpm_col, time_col_override=args.radar_time_col)
        return belt_raw, radar_raw

    if args.live:
        def _update(_frame):
            belt_raw, radar_raw = load_both()
            render_once(ax, belt_raw, radar_raw, args)
            return ax,
        FuncAnimation(fig, _update, interval=args.interval_ms, blit=False)
        plt.show()
    else:
        belt_raw, radar_raw = load_both()
        render_once(ax, belt_raw, radar_raw, args)
        plt.savefig(out_name)
        print(f"Saved figure to: {out_name}")

if __name__ == "__main__":
    main()
