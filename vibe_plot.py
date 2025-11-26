#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Vibe Plot: Belt (~10s) vs Radar (1s) BPM visualization

Usage:
  python vibe_plot.py --belt "/path/to/belt.csv" --radar "/path/to/radar.csv" --out "/path/to/out.png"

CSV expectations:
  - Must include a time column (one of: datetime, timestamp, time, t, unix_s[, epoch/ms]).
  - Must include a BPM column (tries: bpm, BPM, hr, HR). If not, the first numeric column is used.
  - Time can be human-readable or unix epoch (s/ms).

Plotting conventions:
  - Radar: small blue circles for every second.
  - Belt new values: gray triangles at each new measurement time (~10s).
  - Between new belt measurements: forward-fill value and plot as small gray circles.

"""
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from pathlib import Path
import argparse

def load_timeseries(csv_path: Path, bpm_col_guess=("bpm","BPM","hr","HR"),
                    time_cols=("datetime","timestamp","time","t","unix_s")):
    df = pd.read_csv(csv_path)
    df.columns = [c.strip() for c in df.columns]
    # BPM
    bpm_col = None
    for c in bpm_col_guess:
        if c in df.columns:
            bpm_col = c
            break
    if bpm_col is None:
        num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        if not num_cols:
            raise ValueError(f"No numeric columns found in {csv_path} for BPM.")
        bpm_col = num_cols[0]
    # Time
    tcol = None
    for c in time_cols:
        if c in df.columns:
            tcol = c
            break
    if tcol is None:
        epoch_like = [c for c in df.columns if "unix" in c.lower() or "epoch" in c.lower()]
        if epoch_like:
            tcol = epoch_like[0]
        else:
            raise ValueError("No recognizable time column found.")
    # Parse time
    if "unix" in tcol.lower() or "epoch" in tcol.lower():
        vals = pd.to_numeric(df[tcol], errors="coerce")
        if vals.dropna().median() > 1e12:
            tindex = pd.to_datetime(vals, unit="ms", errors="coerce", utc=True).dt.tz_convert(None)
        else:
            tindex = pd.to_datetime(vals, unit="s", errors="coerce", utc=True).dt.tz_convert(None)
    else:
        tindex = pd.to_datetime(df[tcol], errors="coerce")
        if getattr(tindex.dt, 'tz', None) is not None:
            tindex = tindex.dt.tz_convert(None)
    mask = tindex.notna() & pd.to_numeric(df[bpm_col], errors="coerce").notna()
    s = pd.Series(pd.to_numeric(df[bpm_col][mask], errors="coerce").astype(float).values, index=tindex[mask])
    s.index.name = "timestamp"
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s, s.index

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--belt", type=str, required=True, help="Path to belt CSV")
    p.add_argument("--radar", type=str, required=True, help="Path to radar CSV")
    p.add_argument("--out", type=str, default="vibe_plot.png", help="Output PNG path")
    args = p.parse_args()

    belt_raw, belt_new_indices = load_timeseries(Path(args.belt))
    radar_raw, _ = load_timeseries(Path(args.radar))

    if len(belt_raw) and len(radar_raw):
        t0 = min(belt_raw.index.min(), radar_raw.index.min())
        t1 = max(belt_raw.index.max(), radar_raw.index.max())
    elif len(belt_raw):
        t0, t1 = belt_raw.index.min(), belt_raw.index.max()
    elif len(radar_raw):
        t0, t1 = radar_raw.index.min(), radar_raw.index.max()
    else:
        raise SystemExit("No data found in either CSV.")

    full_seconds = pd.date_range(t0.floor("S"), t1.ceil("S"), freq="1S")

    belt_per_s = belt_raw.resample("1S").ffill().reindex(full_seconds) if len(belt_raw) else pd.Series(index=full_seconds, dtype=float)
    radar_per_s = radar_raw.resample("1S").mean().reindex(full_seconds) if len(radar_raw) else pd.Series(index=full_seconds, dtype=float)

    belt_new_on_grid = pd.DatetimeIndex(sorted(set(belt_new_indices.floor("S")))).intersection(full_seconds)
    belt_ff_mask = belt_per_s.index.isin(belt_new_on_grid)
    belt_ff_points = belt_per_s[~belt_ff_mask]
    belt_new_points = belt_per_s[belt_per_s.index.isin(belt_new_on_grid)]

    fig = plt.figure(figsize=(10,5))
    ax = plt.gca()

    ax.plot(radar_per_s.index, radar_per_s.values, linestyle='None', marker='o', markersize=3, color='blue', label='Radar BPM (1s)')
    ax.plot(belt_ff_points.index, belt_ff_points.values, linestyle='None', marker='o', markersize=3, color='gray', label='Belt BPM (forward-filled 1s)')
    ax.plot(belt_new_points.index, belt_new_points.values, linestyle='None', marker='^', markersize=7, color='gray', label='Belt BPM (new ~10s)')

    ax.set_xlabel("Time")
    ax.set_ylabel("BPM")
    ax.set_title("Belt vs. Radar BPM")
    ax.legend(loc='best')
    ax.grid(True, which='both', linestyle='--', linewidth=0.5, alpha=0.5)

    plt.tight_layout()
    plt.savefig(args.out)
    print(f"Saved figure to: {args.out}")

if __name__ == "__main__":
    main()
