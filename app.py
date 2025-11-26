from flask import Flask, jsonify, render_template, request
import pandas as pd
from pathlib import Path
import re
import os
from typing import Optional, Tuple, List
import math
import numpy as np

app = Flask(__name__)

# ========== 配置 ==========
# 优先取环境变量 DATA_DIR；否则默认使用项目目录下的 ./data
DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).parent / "data")).resolve()
# 允许的文件名模式示例（兼容 run_pair.sh）：
# - belt_<TAG_?>YYYYmmdd_HHMMSS.csv 与 radar_<TAG_?>YYYYmmdd_HHMMSS.csv
# - belt_<base>_vNN.csv 与 radar_<base>_vNN.csv
BELT_PAT = re.compile(r"^belt_(.+)\.csv$")
RADAR_PAT = re.compile(r"^radar_(.+)\.csv$")
# =========================

def _nan_to_none(obj):
    """递归把 NaN/±Inf 转为 None，numpy/pandas 标量也处理。"""
    if isinstance(obj, dict):
        return {k: _nan_to_none(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_nan_to_none(v) for v in obj]

    # pandas/numpy 标量兼容
    try:
        # 注意：pd.isna(np.inf) 为 False，所以先判 isfinite
        if isinstance(obj, (float, np.floating)) and not math.isfinite(float(obj)):
            return None
        # 处理 NaN（包括 numpy/pandas 的 NaN）
        import pandas as pd  # 局部导入避免顶层依赖顺序
        if pd.isna(obj):
            return None
    except Exception:
        pass
    return obj

def list_csvs(dir_path: Path, prefix: str) -> List[Path]:
    """列出目录里以 prefix 开头且 .csv 结尾的文件（按修改时间降序）。"""
    if not dir_path.exists():
        return []
    files = [p for p in dir_path.iterdir() if p.is_file() and p.name.startswith(prefix) and p.suffix == ".csv"]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def suffix_of(filename: str, kind: str) -> Optional[str]:
    """
    抽取后缀（belt_ 或 radar_ 之后直到 .csv 的部分）。
    kind = 'belt' 或 'radar'
    """
    pat = BELT_PAT if kind == "belt" else RADAR_PAT
    m = pat.match(filename)
    return m.group(1) if m else None


def find_latest_pair(data_dir: Path) -> Optional[Tuple[Path, Path, str]]:
    """
    在 data_dir 中自动匹配“最新的一对”CSV：
      1) 先找最新的 belt_*.csv
      2) 把它的后缀（如 TAG_20251027_131500 或 base_v03）抽出来
      3) 匹配 radar_同样后缀 的文件
    成功返回 (belt_path, radar_path, suffix)，找不到返回 None
    """
    belt_files = list_csvs(data_dir, "belt_")
    radar_files = list_csvs(data_dir, "radar_")
    radar_by_suffix = {suffix_of(p.name, "radar"): p for p in radar_files}

    for b in belt_files:
        suf = suffix_of(b.name, "belt")
        if suf and suf in radar_by_suffix:
            return (b, radar_by_suffix[suf], suf)

    # 兼容：若上面没匹配上，退化为“各自最新”但后缀不一致（不推荐，只在没有成对文件时应急）
    if belt_files and radar_files:
        return (belt_files[0], radar_files[0], "UNPAIRED")
    return None


def load_and_merge(belt_csv: Path, radar_csv: Path):
    """读取并对齐两个 CSV（belt 为主，±1s 最近邻），并返回 (merged_df, errors, meta)。"""
    belt_df = pd.read_csv(belt_csv)
    radar_df = pd.read_csv(radar_csv)

    # 规范列类型
    for df in (belt_df, radar_df):
        if "unix_s" in df.columns:
            df["unix_s"] = pd.to_numeric(df["unix_s"], errors="coerce")
        if "bpm" in df.columns:
            df["bpm"] = pd.to_numeric(df["bpm"], errors="coerce")
        if "time_hms" in df.columns:
            df["time_hms"] = df["time_hms"].astype(str)

    # belt_df = belt_df.dropna(subset=["unix_s"]).sort_values("unix_s").reset_index(drop=True)
    # radar_df = radar_df.dropna(subset=["unix_s"]).sort_values("unix_s").reset_index(drop=True)

    # # 最近邻对齐（±1 秒）
    # merged = pd.merge_asof(
    #     left=belt_df,
    #     right=radar_df[["unix_s", "bpm", "time_hms", "note"]],
    #     left_on="unix_s",
    #     right_on="unix_s",
    #     direction="nearest",
    #     tolerance=1.0,
    #     suffixes=("_belt", "_radar"),
    # ).rename(columns={
    #     "bpm_x": "bpm_belt",
    #     "bpm_y": "bpm_radar",
    #     "time_hms_x": "time_hms_belt",
    #     "time_hms_y": "time_hms_radar",
    # })

# 转成 datetime64[ns]
    belt_df["ts"]  = pd.to_datetime(pd.to_numeric(belt_df["unix_s"], errors="coerce"), unit="s", errors="coerce")
    radar_df["ts"] = pd.to_datetime(pd.to_numeric(radar_df["unix_s"], errors="coerce"), unit="s", errors="coerce")

    belt_df = belt_df.dropna(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    radar_df = radar_df.dropna(subset=["ts"]).sort_values("ts").reset_index(drop=True)

    merged = pd.merge_asof(
        belt_df,
        radar_df[["ts", "bpm", "time_hms", "note"]],
        left_on="ts",
        right_on="ts",
        direction="nearest",
        tolerance=pd.Timedelta(seconds=1),  # 容差用 Timedelta
        suffixes=("_belt", "_radar"),
    ).rename(columns={
        "bpm_x": "bpm_belt",
        "bpm_y": "bpm_radar",
        "time_hms_x": "time_hms_belt",
        "time_hms_y": "time_hms_radar",
    })

    errors = []
    # radar note 告警
    if "note" in merged.columns:
        notes = merged["note"].dropna().astype(str)
        notes = [n for n in notes if ("error" in n.lower() or "warn" in n.lower())]
        if notes:
            errors.append(f"Radar notes: {', '.join(sorted(set(notes)))}")
    # 缺失
    # if merged["bpm_belt"].isna().any():
    #     errors.append("Missing belt BPM samples.")
    # if "bpm_radar" in merged.columns and merged["bpm_radar"].isna().any():
    #     errors.append("Missing radar BPM samples or no close timestamp match (±1s).")

    meta = {
        "belt_csv": str(belt_csv),
        "radar_csv": str(radar_csv),
        "data_dir": str(data_dir_of(belt_csv)),
    }
    # merged.replace([np.inf, -np.inf], np.nan, inplace=True)

    return merged, errors, meta


def data_dir_of(p: Path) -> Path:
    return p.parent


def choose_pair_via_query_or_auto() -> Tuple[Path, Path, str]:
    """
    支持三种方式选择文件对：
      A) 指定参数 ?belt=<path>&radar=<path>
      B) 指定参数 ?dir=<dir>&suffix=<suffix>  —— 精确选择后缀
      C) 都不传 —— 自动在 DATA_DIR 寻找“最新一对”
    """
    q_belt = request.args.get("belt")
    q_radar = request.args.get("radar")
    if q_belt and q_radar:
        belt_p = Path(q_belt)
        radar_p = Path(q_radar)
        return belt_p, radar_p, "QUERY_PAIR"

    q_dir = request.args.get("dir")
    q_suffix = request.args.get("suffix")
    base_dir = Path(q_dir).resolve() if q_dir else DATA_DIR
    if q_suffix:
        belt_p = base_dir / f"belt_{q_suffix}.csv"
        radar_p = base_dir / f"radar_{q_suffix}.csv"
        if belt_p.exists() and radar_p.exists():
            return belt_p, radar_p, q_suffix

    # 自动匹配
    pair = find_latest_pair(base_dir)
    if not pair:
        # 再尝试：没有 ./data 就用项目根目录
        fallback = find_latest_pair(Path(__file__).parent)
        if fallback:
            return fallback
        # 都找不到，抛错
        raise FileNotFoundError(f"No CSV pair found in {base_dir}. Expecting belt_*.csv and radar_*.csv")

    return pair


# ----------------- 路由 -----------------

@app.route("/")
def index():
    # 仅渲染网页，实际选文件在 API 内处理；这样你可以通过 URL 参数切换不同 run
    return render_template("index.html")

@app.route("/api/latest")
def api_latest():
    belt_p, radar_p, suffix = choose_pair_via_query_or_auto()
    merged, errors, meta = load_and_merge(belt_p, radar_p)
    row = merged.iloc[-1].to_dict() if not merged.empty else {}
    payload = {
        "time_hms": row.get("time_hms_belt"),
        "unix_s": row.get("unix_s"),
        "bpm_belt": row.get("bpm_belt"),
        "bpm_radar": row.get("bpm_radar"),
        "errors": errors,
        "meta": meta,
        "suffix": suffix,
    }
    return jsonify(_nan_to_none(payload))

@app.route("/api/samples")
def api_samples():
    belt_p, radar_p, suffix = choose_pair_via_query_or_auto()
    merged, errors, meta = load_and_merge(belt_p, radar_p)
    cols = ["unix_s", "time_hms_belt", "bpm_belt", "bpm_radar"]
    tmp = merged[cols].tail(120).copy()

    # 先把 ±Inf 变成 NaN，再让 NaN 变成 None（JSON 的 null）
    tmp = tmp.replace([np.inf, -np.inf], np.nan)
    out = tmp.where(pd.notna(tmp), None).to_dict(orient="records")

    return jsonify(_nan_to_none({"samples": out, "errors": errors, "meta": meta, "suffix": suffix}))


@app.route("/api/runs")
def api_runs():
    """
    列出可用的“成对后缀”（方便你调试/切换）：
      返回形如 [{"suffix":"TAG_20251027_131500","belt":"...","radar":"..."}, ...]
    """
    base_dir = Path(request.args.get("dir")).resolve() if request.args.get("dir") else DATA_DIR
    belt_files = list_csvs(base_dir, "belt_")
    radar_files = list_csvs(base_dir, "radar_")
    radar_suffixes = {suffix_of(p.name, "radar"): p for p in radar_files}

    items = []
    for b in belt_files:
        suf = suffix_of(b.name, "belt")
        if suf and suf in radar_suffixes:
            items.append({
                "suffix": suf,
                "belt": str(b),
                "radar": str(radar_suffixes[suf]),
            })
    return jsonify({"dir": str(base_dir), "pairs": items})

if __name__ == "__main__":
    # 确保 data 目录存在（没有也不报错，只是便于默认场景）
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="0.0.0.0", port=8000, debug=False)
