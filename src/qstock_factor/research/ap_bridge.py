"""AlphaPurify 隔离 IC 桥（Spec #459 T4 / issue #466 / ADR 0045）。

边界与不变量：
- 本模块**永不**在主进程导入 AlphaPurify，也不依赖 PG / 网络客户端；正式任务先经主进程
  preflight（`direct_url.json` commit 与非 editable、`requirements_lock_sha256`、E1/E2 能力）
  核对 pin，再把完整网格输入与 task JSON 写到任务临时目录，调用仓库外的隔离 venv 解释器
  执行磁盘 `.py` worker（绝不用 `-c` 或 stdin 跑正式批任务）。
- worker 只走 `ic_only` 公开接口：锁定能力 E2 走 `calc_stats_for_horizons`，否则回退循环
  `calc_stats_for_horizon`（Arrow IPC 喂 `fa.base_df`），**绝不**调用 `run()` 或输出 HTML。
- 返回码/降级：pin/commit 不符抛 `FactorCliError`（`ap_commit_mismatch`/`ap_lock_invalid`，exit 1，
  绝不降级掩盖）；参数或 `open` 配 `fac_shift` 0/None 抛 exit 2；其余崩溃/超时降级为
  `ap_ic_only_unavailable` / `ap_ic_only_timeout`（aux 指标，主判不动）。
- `price_col='open'` 时 AP 标签 `L` 对应信号日 `grid[idx(L) - fac_shift]`（默认 lag=1 即 `t-1`
  信号日 = 收益起点开盘日前一交易日），输出裁掉 pre-window 缓冲标签并对齐信号窗口。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import statistics
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.errors import FactorCliError

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LOCK_PATH = REPO_ROOT / "requirements" / "alphapurify.lock.json"
DEFAULT_REQUIREMENTS_LOCK_PATH = REPO_ROOT / "requirements" / "factor-research.lock"
DEFAULT_AP_VENV = Path.home() / ".venvs" / "qstock-factor-research"
DEFAULT_PER_FACTOR_TIMEOUT_S = 30.0
DEFAULT_BATCH_TIMEOUT_CAP_S = 3600.0

DISCREPANCY_REASONS: tuple[str, ...] = (
    "none",
    "suspension_or_nan_drop_rule",
    "rank_tie_method",
    "universe_membership_diff",
    "ap_price_grid_shift",
    "unexplained",
)

LABEL_SEMANTICS_OPEN = "signal_day_t_minus_shift_then_forward_open_return"
LABEL_SEMANTICS_CLOSE = "signal_day_close_to_forward_close_return"

BRIDGE_TASK_MANIFEST_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["horizons", "price_col", "factors"],
    "additionalProperties": True,
    "properties": {
        "horizons": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "integer", "minimum": 1},
        },
        "price_col": {"type": "string", "enum": ["open", "close"]},
        "fac_shift": {"type": ["integer", "null"], "minimum": 0},
        "execution_lag_open_bars": {"type": "integer", "minimum": 0},
        "holding_bars": {"type": "integer", "minimum": 1},
        "rebalance_periods": {
            "type": "array",
            "items": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
        },
        "rebalance_phase_anchor_date": {"type": ["string", "null"]},
        "bins": {"type": "integer", "minimum": 3},
        "rank_ic": {"type": "boolean"},
        "horizon_rolling_period": {"type": "integer", "minimum": 1},
        "min_cross_section_n": {"type": "integer", "minimum": 2},
        "factors": {
            "type": "array",
            "minItems": 1,
            "items": {
                "anyOf": [
                    {"type": "string", "minLength": 1},
                    {
                        "type": "object",
                        "required": ["name", "column"],
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "column": {"type": "string", "minLength": 1},
                        },
                    },
                ]
            },
        },
        "trade_dates": {"type": "array", "items": {"type": "string"}},
        "universe_codes": {"type": "array", "items": {"type": "string"}},
        "signal_start": {"type": "string"},
        "signal_end": {"type": "string"},
        "per_factor_timeout_seconds": {"type": "number", "exclusiveMinimum": 0},
        "batch_timeout_cap_seconds": {"type": "number", "exclusiveMinimum": 0},
        "compare_self_rank_ic": {"type": "boolean"},
    },
}


class _ApUnavailable(Exception):
    """AP 运行环境不可用（对应辅助指标降级，不抛给主门）。"""


@dataclass
class CompleteGridPanel:
    frame: pl.DataFrame
    grid_dates: list[datetime]
    signal_dates: list[datetime]
    buffer_dates: list[datetime]
    rebalance_phase_anchor_date: datetime
    holding_bars: int
    metadata: dict[str, Any]

    def is_rebalance_date(self, d: datetime | date | str) -> bool:
        dt = _to_naive_dt(d)
        idx = {x: i for i, x in enumerate(self.grid_dates)}[dt]
        anchor_idx = self.grid_dates.index(self.rebalance_phase_anchor_date)
        return (idx - anchor_idx) % self.holding_bars == 0


@dataclass
class ApPreflight:
    python: str
    env: dict[str, str]
    ap_source_override: str | None
    formal_acceptance_eligible: bool
    commit_sha: str


# -------------------------------------------------------------------------- helpers


def _to_naive_dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        dt = v
    elif isinstance(v, date):
        dt = datetime(v.year, v.month, v.day)
    elif isinstance(v, str):
        s = v.strip()
        if len(s) == 8 and s.isdigit():
            dt = datetime(int(s[:4]), int(s[4:6]), int(s[6:8]))
        else:
            dt = datetime.fromisoformat(s[:19])
    else:
        raise TypeError(f"无法解析日期: {v!r}")
    if dt.tzinfo is not None:
        raise ValueError(f"trade_date 必须为 tz-naive，收到 {v!r}")
    return datetime(dt.year, dt.month, dt.day)


def _iso(d: Any) -> str:
    return _to_naive_dt(d).strftime("%Y-%m-%d")


def _finite_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        fv = float(v.item() if hasattr(v, "item") else v)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    fv = _finite_float(obj) if isinstance(obj, (int, float)) or hasattr(obj, "item") else None
    if isinstance(obj, bool):
        return obj
    if fv is not None and (
        isinstance(obj, float) or (hasattr(obj, "item") and not isinstance(obj, (str, bytes)))
    ):
        return fv
    if obj is None or isinstance(obj, (str, int)):
        return obj
    return str(obj)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _atomic_write_parquet(df: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp.parquet")
    df.write_parquet(tmp)
    os.replace(tmp, path)


def _safe_name(name: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "_.-") else "_" for ch in name)


def _cap_enabled(lock: Mapping[str, Any], key: str) -> bool:
    caps = lock.get("capabilities") or {}
    if isinstance(caps, Mapping):
        return bool(caps.get(key, False))
    return key in caps


# ------------------------------------------------------------------------ lock utils


def requirements_lock_sha256(lock_path: Path | str = DEFAULT_REQUIREMENTS_LOCK_PATH) -> str:
    return hashlib.sha256(Path(lock_path).read_bytes()).hexdigest()


def load_ap_lock(lock_path: Path | str = DEFAULT_LOCK_PATH) -> dict[str, Any]:
    p = Path(lock_path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise FactorCliError("ap_lock_invalid", f"读取 AlphaPurify lock 失败 {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise FactorCliError("ap_lock_invalid", "alphapurify.lock.json 根节点必须为对象")
    required = (
        "repo_url",
        "commit_sha",
        "base_commit_sha",
        "patch_ids",
        "python_version",
        "requirements_lock_sha256",
    )
    for k in required:
        if k not in data:
            raise FactorCliError("ap_lock_invalid", f"alphapurify.lock.json 缺必填键 {k}")
    for key in ("commit_sha", "base_commit_sha"):
        val = data[key]
        if not (isinstance(val, str) and len(val) == 40 and all(c in "0123456789abcdef" for c in val)):
            raise FactorCliError("ap_lock_invalid", f"{key} 必须是 40 位小写 hex commit SHA")
    sha = data["requirements_lock_sha256"]
    if not (isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        raise FactorCliError("ap_lock_invalid", "requirements_lock_sha256 必须是 64 位 hex")
    if not isinstance(data["patch_ids"], list) or not data["patch_ids"]:
        raise FactorCliError("ap_lock_invalid", "patch_ids 必须为非空列表")
    if "capabilities" not in data:
        raise FactorCliError("ap_lock_invalid", "alphapurify.lock.json 缺 capabilities")
    return data


# --------------------------------------------------------------- manifest & symbol


def validate_bridge_task_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """校验并补默认值；非法参数或 open+0/None shift 抛 `FactorCliError`（exit 2）。"""
    if not isinstance(manifest, Mapping):
        raise FactorCliError("invalid_arguments", "桥 task manifest 必须是 JSON 对象")
    task = json.loads(json.dumps(dict(manifest), ensure_ascii=False))
    price_col = task.get("price_col", "open")
    if price_col == "open":
        # 显式给 0/None 时拒绝；未给时按 execution_lag_open_bars（默认 1）补齐
        if "fac_shift" in task and task["fac_shift"] in (0, None):
            raise FactorCliError(
                "future_function_time_config",
                "price_col='open' 必须使用非 0/None 的 fac_shift（默认 1）以隔离信号与未来收益",
            )
        task.setdefault("execution_lag_open_bars", 1)
        task.setdefault("fac_shift", int(task["execution_lag_open_bars"]))
    else:
        if "fac_shift" in task and task["fac_shift"] is not None and int(task["fac_shift"]) < 0:
            raise FactorCliError("invalid_arguments", "fac_shift 不能为负")
        task["fac_shift"] = int(task.get("fac_shift") or 0)
        task.setdefault("execution_lag_open_bars", int(task["fac_shift"]))
    task.setdefault("price_col", price_col)
    task.setdefault("holding_bars", 2)
    task.setdefault("rebalance_periods", [int(task["holding_bars"])])
    task.setdefault("bins", 5)
    task.setdefault("rank_ic", True)
    task.setdefault("horizon_rolling_period", 20)
    task.setdefault("min_cross_section_n", 250)
    task.setdefault("per_factor_timeout_seconds", DEFAULT_PER_FACTOR_TIMEOUT_S)
    task.setdefault("batch_timeout_cap_seconds", DEFAULT_BATCH_TIMEOUT_CAP_S)

    import jsonschema  # type: ignore[import-untyped]

    try:
        jsonschema.Draft202012Validator(BRIDGE_TASK_MANIFEST_SCHEMA).validate(task)
    except jsonschema.ValidationError as exc:
        raise FactorCliError("invalid_arguments", f"桥 task manifest 不合 schema: {exc.message}") from exc

    norm_factors = []
    for f in task["factors"]:
        if isinstance(f, str):
            norm_factors.append({"name": f, "column": f})
        else:
            norm_factors.append({"name": f["name"], "column": f["column"]})
    task["factors"] = norm_factors
    return task


def map_stock_code_for_ap(code: str, *, symbol_format: str = "prefixed") -> str:
    s = str(code or "").strip()
    if not s:
        raise ValueError("stock_code 不能为空")
    low = s.lower()
    bare: str
    prefix: str | None = None
    if "." in low:
        left, right = low.split(".", 1)
        if left in ("sh", "sz", "bj") and len(right) == 6:
            prefix, bare = left, right
        elif right in ("sh", "sz", "bj") and len(left) == 6:
            bare, prefix = left, right
        else:
            raise ValueError(f"无法识别的证券代码格式: {s}")
    elif len(low) == 6 and low.isdigit():
        bare = low
        if symbol_format == "bare6":
            return bare
        prefix = "sh" if bare.startswith("6") else ("sz" if bare.startswith(("0", "3")) else "bj")
    else:
        raise ValueError(f"无法识别的证券代码: {s}")
    if symbol_format == "bare6":
        return bare
    return f"{prefix}.{bare}" if prefix else bare


# ---------------------------------------------------------------- complete grid


def _normalize_trade_date_expr(dtype: pl.DataType) -> pl.Expr:
    col = pl.col("trade_date")
    if dtype == pl.String:
        return (
            pl.when(col.str.len_chars() == 8)
            .then(col.str.strptime(pl.Datetime("ns"), format="%Y%m%d", strict=True))
            .otherwise(col.str.strptime(pl.Datetime("ns"), format="%Y-%m-%d", strict=True))
        ).alias("trade_date")
    if dtype == pl.Date:
        return col.cast(pl.Datetime("ns")).alias("trade_date")
    return col.dt.replace_time_zone(None).dt.cast_time_unit("ns").alias("trade_date")


def build_complete_grid_panel(
    rows: pl.DataFrame | Sequence[Mapping[str, Any]],
    *,
    trade_dates: Sequence[Any],
    universe_codes: Sequence[str],
    signal_start: Any,
    signal_end: Any,
    price_col: str = "open",
    execution_lag_open_bars: int = 1,
    horizons: Sequence[int] = (1,),
    holding_bars: int = 2,
    rebalance_phase_anchor_date: Any = None,
    symbol_format: str = "prefixed",
    industry_default: str = "UNKNOWN",
    factor_columns: Sequence[str] = ("factor",),
    factor_col: str = "factor",
) -> CompleteGridPanel:
    """把稀疏/截面面板整理为完整网格（缓冲段 + 信号段 + 前瞻收益尾部）× 完整股票池。

    - 缺交易日股票占位行 `factor=null`、价格保持输入或 `null`（不在桥侧 forward-fill 价格）；
    - `industry_code` 空值统一为 `'UNKNOWN'`；价格/因子一律 `Float64`，NaN→null，`trade_date` 为 tz-naive `Datetime(ns)`；
    - `(trade_date, stock_code)` 唯一性强校验；缓冲长度、尾部 horizon 长度不足抛 exit 2。
    """
    raw = rows.clone() if isinstance(rows, pl.DataFrame) else pl.DataFrame(list(rows))
    raw = raw.with_columns(_normalize_trade_date_expr(raw.schema["trade_date"]))
    mapping = {
        s: map_stock_code_for_ap(s, symbol_format=symbol_format)
        for s in raw["stock_code"].unique().to_list()
    }
    raw = raw.with_columns(pl.col("stock_code").replace_strict(mapping, return_dtype=pl.String))

    all_dates = sorted({_to_naive_dt(d) for d in trade_dates})
    if not all_dates:
        raise FactorCliError("invalid_arguments", "trade_dates 不能为空")
    start_dt = _to_naive_dt(signal_start)
    end_dt = _to_naive_dt(signal_end)
    if start_dt not in all_dates or end_dt not in all_dates:
        raise FactorCliError("invalid_arguments", "signal_start/signal_end 必须是给定 trade_dates 中的交易日")
    s_idx = all_dates.index(start_dt)
    e_idx = all_dates.index(end_dt)
    if s_idx > e_idx:
        raise FactorCliError("invalid_arguments", "signal_start 不能晚于 signal_end")
    lag = int(execution_lag_open_bars)
    if lag < 0:
        raise FactorCliError("invalid_arguments", "execution_lag_open_bars 不能为负")
    tail_need = max(lag + max(int(h) for h in horizons), 1)
    if s_idx - lag < 0 or e_idx + tail_need >= len(all_dates):
        raise FactorCliError(
            "invalid_arguments",
            "trade_dates 不足以覆盖 pre-window 缓冲或 horizon 前瞻尾部（不得用不完整网格推算标签）",
        )

    grid_dates = all_dates[s_idx - lag : e_idx + tail_need + 1]
    buffer_dates = all_dates[s_idx - lag : s_idx]
    signal_dates = all_dates[s_idx : e_idx + 1]

    fcols = list(factor_columns) if factor_columns else [factor_col]
    for c in fcols:
        if c not in raw.columns:
            raise FactorCliError("invalid_arguments", f"输入缺少因子列 {c}")

    has_open = "open" in raw.columns
    has_close = "close" in raw.columns
    if price_col == "open" and not has_open:
        raise FactorCliError("invalid_arguments", "输入缺 open 列")
    if price_col == "close" and not has_close and not has_open:
        raise FactorCliError("invalid_arguments", "输入缺价格列")

    select_cols: list[str | pl.Expr] = [
        "trade_date",
        "stock_code",
        *([pl.col("open").cast(pl.Float64).fill_nan(None)] if has_open else []),
        *([pl.col("close").cast(pl.Float64).fill_nan(None)] if has_close else []),
    ]
    proj = raw.select(*[s if isinstance(s, pl.Expr) else pl.col(s) for s in select_cols] + [
        pl.col("industry_code").cast(pl.String) if "industry_code" in raw.columns else pl.lit(industry_default).alias("industry_code"),
        *[pl.col(c).cast(pl.Float64).fill_nan(None) for c in fcols],
    ])
    if not has_close and has_open:
        proj = proj.with_columns(pl.col("open").alias("close"))
    elif not has_open and has_close:
        proj = proj.with_columns(pl.col("close").alias("open"))

    # 同一 (trade_date, stock_code) 多条输入视为上游错误（拒绝静默求和/取首）
    if proj.select(pl.struct(["trade_date", "stock_code"]).is_duplicated().any()).item():
        raise FactorCliError("invalid_arguments", "输入 panel 存在重复 (trade_date, stock_code)")

    base = (
        pl.DataFrame({"trade_date": grid_dates}, schema={"trade_date": pl.Datetime("ns")})
        .join(pl.DataFrame({"stock_code": sorted(set(mapping.values()))}, schema={"stock_code": pl.String}), how="cross")
    )
    joined = (
        base.join(proj, on=["trade_date", "stock_code"], how="left")
        .with_columns(
            pl.col("industry_code").fill_null("").replace("", industry_default).fill_null(industry_default)
        )
        .sort(["trade_date", "stock_code"])
    )

    assert_unique_grid(joined)
    for c in fcols + ["open", "close"]:
        if joined[c].is_nan().sum() != 0:
            raise AssertionError(f"桥内 NaN 双防失败：{c} 仍存在 NaN")
    if joined["industry_code"].null_count() != 0:
        raise AssertionError("industry_code 存在 null")

    anchor = _to_naive_dt(rebalance_phase_anchor_date) if rebalance_phase_anchor_date else signal_dates[0]
    if anchor not in grid_dates:
        raise FactorCliError("invalid_arguments", "rebalance_phase_anchor_date 必须落在完整网格日期内")

    meta = {
        "symbol_format": symbol_format,
        "price_col": price_col,
        "execution_lag_open_bars": lag,
        "holding_bars": int(holding_bars),
        "grid_row_count": joined.height,
        "grid_date_count": len(grid_dates),
        "universe_size": len(set(mapping.values())),
        "rebalance_phase_anchor_date": anchor.strftime("%Y-%m-%d"),
        "industry_default": industry_default,
    }
    return CompleteGridPanel(
        frame=joined,
        grid_dates=grid_dates,
        signal_dates=signal_dates,
        buffer_dates=buffer_dates,
        rebalance_phase_anchor_date=anchor,
        holding_bars=int(holding_bars),
        metadata=meta,
    )


def assert_unique_grid(df: pl.DataFrame) -> None:
    if df.height < 2 or df.select(pl.struct(["trade_date", "stock_code"]).is_duplicated().any()).item():
        raise FactorCliError("invalid_arguments", "完整网格 (trade_date, stock_code) 必须唯一且至少 2 行")


# ------------------------------------------------------------- label & self RankIC


def map_ap_label_to_signal_date(
    label_date: Any,
    grid_dates: Sequence[Any],
    *,
    fac_shift: int = 1,
    price_col: str = "open",
) -> datetime:
    """AP 标签在完整网格的位置 `i` 对应信号位置 `i - fac_shift`（open 与 close 通用：AP 在 init 中 shift(fac_shift)）。"""
    _ = price_col
    grid = [_to_naive_dt(d) for d in grid_dates]
    lt = _to_naive_dt(label_date)
    try:
        idx = grid.index(lt)
    except ValueError as exc:
        raise ValueError(f"标签日期 {lt} 不在完整网格交易日轴上") from exc
    s_idx = idx - int(fac_shift or 0)
    if s_idx < 0:
        raise ValueError(f"标签 {lt} 往前推 {fac_shift} 格超出完整网格（缺 pre-window 缓冲）")
    return grid[s_idx]


def _average_ranks(arr: np.ndarray) -> np.ndarray:
    _uniq, inv, counts = np.unique(arr, return_inverse=True, return_counts=True)
    ends = np.cumsum(counts).astype(np.float64)
    starts = ends - counts
    avg_per_group = (starts + 1.0 + ends) / 2.0
    return avg_per_group[inv]


def compute_self_rank_ic(
    panel: pl.DataFrame,
    *,
    price_col: str = "open",
    fac_shift: int | None = 1,
    horizons: Sequence[int] = (1,),
    min_cross_section_n: int = 250,
    factor_col: str = "factor",
    signal_dates: Sequence[Any] | None = None,
) -> dict[int, dict[str, float | None]]:
    """自研截面 RankIC：原始因子平均秩 vs 未来收益平均秩的 Spearman。

    完整网格槽位前瞻收益：`open` 时 `open(s+lag+d)/open(s+lag)-1`（lag=0 时即当根到 d 根前）；
    截面要求因子与收益均非 NaN/null，样本数 `< min_cross_section_n` 时该日记 `None`（调用方视为 NaN 排除）。
    """
    df = panel.with_columns(_normalize_trade_date_expr(panel.schema["trade_date"]))
    dates = sorted(df["trade_date"].unique().to_list())
    date_keys = [d.strftime("%Y-%m-%d") for d in dates]
    d_pos = {k: i for i, k in enumerate(date_keys)}
    codes = sorted(df["stock_code"].unique().to_list())
    c_pos = {c: i for i, c in enumerate(codes)}

    n_d, n_c = len(dates), len(codes)
    f_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
    p_mat = np.full((n_d, n_c), np.nan, dtype=np.float64)
    row_dates = [d.strftime("%Y-%m-%d") for d in df["trade_date"].to_list()]
    row_codes = df["stock_code"].to_list()
    f_vals = df[factor_col].to_numpy().astype(np.float64)
    p_vals = df[price_col].to_numpy().astype(np.float64)
    for i in range(df.height):
        di = d_pos[row_dates[i]]
        ci = c_pos[row_codes[i]]
        f_mat[di, ci] = f_vals[i]
        p_mat[di, ci] = p_vals[i]

    shift = int(fac_shift or 0)
    if signal_dates is None:
        target_keys = date_keys
    else:
        target_keys = [_iso(d) for d in signal_dates]

    out: dict[int, dict[str, float | None]] = {int(h): {} for h in horizons}
    for h in horizons:
        hi = int(h)
        res_for_h = out[hi]
        for dk in target_keys:
            row_idx = d_pos.get(dk)
            if row_idx is None:
                res_for_h[dk] = None
                continue
            t0 = row_idx + shift
            t1 = row_idx + shift + hi
            if t0 < 0 or t1 >= n_d:
                res_for_h[dk] = None
                continue
            p0 = p_mat[t0]
            p1 = p_mat[t1]
            with np.errstate(divide="ignore", invalid="ignore"):
                ret = np.where((p0 > 0) & (p1 > 0), p1 / p0 - 1.0, np.nan)
            fv = f_mat[row_idx]
            mask = np.isfinite(fv) & np.isfinite(ret)
            if int(mask.sum()) < int(min_cross_section_n):
                res_for_h[dk] = None
                continue
            r1 = _average_ranks(fv[mask])
            r2 = _average_ranks(ret[mask])
            a = r1 - r1.mean()
            b = r2 - r2.mean()
            denom = math.sqrt(float((a * a).sum() * (b * b).sum()))
            res_for_h[dk] = (float((a * b).sum() / denom)) if denom > 0 else None
    return out


def summarize_rank_ic_series(
    values: Sequence[Any],
    *,
    prefix: str = "rank_ic",
    annualization: float = math.sqrt(252.0),
) -> dict[str, Any]:
    """基于非 NaN/non-null IC 序列汇总（std 用 ddof=1）；`annualization` 传入 √252 缩放因子。"""
    vals = [fv for v in values if (fv := _finite_float(v)) is not None]
    n = len(vals)
    out: dict[str, Any] = {f"{prefix}_n": n}
    if n == 0:
        for suf in ("mean", "std", "tstat", "win_rate"):
            out[f"{prefix}_{suf}"] = None
        out[f"{prefix}_ir_unannualized"] = None
        out[f"{prefix}_ir_ann"] = None
        return out

    mean = math.fsum(vals) / n
    std = statistics.stdev(vals) if n >= 2 else None
    win_rate = sum(1 for x in vals if x > 0.0) / n
    tstat = (mean / (std / math.sqrt(n))) if (std and std > 0 and n >= 2) else None
    ir = (mean / std) if (std and std > 0) else None
    ann = (ir * annualization) if ir is not None else None

    if prefix == "rank_ic":
        return {
            "rank_ic_mean": mean,
            "rank_ic_std": std,
            "rank_ic_tstat": tstat,
            "rank_ic_win_rate": win_rate,
            "rank_icir_unannualized": ir,
            "rank_icir_ann": ann,
            "rank_ic_n": n,
        }
    return {
        f"{prefix}_mean": mean,
        f"{prefix}_std": std,
        f"{prefix}_tstat": tstat,
        f"{prefix}_win_rate": win_rate,
        f"{prefix}_ir_unannualized": ir,
        f"{prefix}_ir_ann": ann,
        f"{prefix}_n": n,
    }


def _normalize_ic_map(obj: Any) -> dict[str, float | None]:
    if obj is None:
        return {}
    rows: list[tuple[Any, Any]] = []
    if isinstance(obj, Mapping):
        rows = list(obj.items())
    elif isinstance(obj, pl.DataFrame):
        date_col = "signal_date" if "signal_date" in obj.columns else "trade_date"
        val_col = "ic" if "ic" in obj.columns else "rank_ic"
        rows = list(zip(obj[date_col].to_list(), obj[val_col].to_list()))
    else:
        for item in obj:
            rows.append((item[0], item[1]))
    out: dict[str, float | None] = {}
    for k, v in rows:
        dk = _iso(k)
        out[dk] = _finite_float(v)
    return out


def compare_rank_ic_series(
    self_ic: Any,
    ap_ic: Any,
    *,
    discrepancy_reason: str | None = "none",
    max_abs_diff_threshold: float = 1e-6,
    membership_overlap_ratio: float | None = None,
) -> dict[str, Any]:
    """在双方共同非 NaN 信号日期上比较自研 RankIC 与桥回映射 IC（永不取交集前拼标签）。"""
    s_all = _normalize_ic_map(self_ic)
    a_all = _normalize_ic_map(ap_ic)
    s_val = {d: v for d, v in s_all.items() if v is not None}
    a_val = {d: v for d, v in a_all.items() if v is not None}
    common = sorted(set(s_val) & set(a_val))
    mean_d: float | None
    max_d: float | None
    p95_d: float | None
    if common:
        diffs = [abs(s_val[d] - a_val[d]) for d in common]
        mean_d = math.fsum(diffs) / len(diffs)
        max_d = max(diffs)
        p95_d = float(np.percentile(np.asarray(diffs, dtype=np.float64), 95.0))
        mismatch = bool(max_d > max_abs_diff_threshold)
    else:
        mean_d = max_d = p95_d = None
        mismatch = bool(s_val or a_val)

    if discrepancy_reason is None:
        reason_out: str | None = None
    elif discrepancy_reason in DISCREPANCY_REASONS:
        reason_out = discrepancy_reason
    else:
        reason_out = "unexplained"
    if (
        reason_out == "none"
        and membership_overlap_ratio is not None
        and membership_overlap_ratio < 1.0
    ):
        reason_out = "universe_membership_diff"

    if mismatch and reason_out in (None, "none", "unexplained"):
        status = "warning_unexplained"
    else:
        status = "ok"
    return {
        "common_dates": len(common),
        "self_valid_dates": len(s_val),
        "ap_valid_dates": len(a_val),
        "mean_abs_rank_ic_diff": mean_d,
        "max_abs_rank_ic_diff": max_d,
        "p95_abs_rank_ic_diff": p95_d,
        "mismatch_flag": mismatch,
        "discrepancy_reason": reason_out,
        "ap_consistency_status": status,
        "max_abs_diff_threshold": float(max_abs_diff_threshold),
    }


# --------------------------------------------------------------------- subprocess


def _run_subprocess_group(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    timeout_s: float,
) -> tuple[int, str, str, bool]:
    """以独立 session 启动子进程；超时对整个进程组 `killpg(SIGKILL)`，避免孤儿孙进程。

    ADR 0045 要求 `start_new_session=True` + 超时 `os.killpg`。这里用 `Popen.communicate(timeout=)`
    承载超时后杀整组语义（`subprocess.run(timeout=)` 内部只 kill 直系 child，会泄漏同组孙进程）。
    """
    proc = subprocess.Popen(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env=dict(env),
        cwd=str(cwd),
    )
    try:
        out, err = proc.communicate(timeout=float(timeout_s))
        return int(proc.returncode), out or "", err or "", False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, err = proc.communicate()
        return int(proc.returncode if proc.returncode is not None else -9), out or "", err or "", True


# --------------------------------------------------------------------- preflight

PREFLIGHT_SCRIPT = r"""
import importlib.metadata as md
import inspect
import json
import sys

expected_commit = sys.argv[1]
out = {"ok": False, "reason_kind": None, "commit_id": None, "has_e2": False, "has_e1_fill_nan": False, "detail": None}
try:
    dist = md.distribution("alphapurify")
    raw = dist.read_text("direct_url.json")
    direct = json.loads(raw) if raw else {}
except Exception as exc:
    out["reason_kind"] = "ap_commit_mismatch"
    out["detail"] = f"direct_url.json unavailable: {exc}"
    print(json.dumps(out))
    sys.exit(3)

commit_id = (direct.get("vcs_info") or {}).get("commit_id")
editable = bool((direct.get("dir_info") or {}).get("editable"))
out["commit_id"] = commit_id
if editable or commit_id != expected_commit:
    out["reason_kind"] = "ap_commit_mismatch"
    out["detail"] = f"installed commit={commit_id}, editable={editable}, expected={expected_commit}"
    print(json.dumps(out))
    sys.exit(3)

try:
    import alphapurify  # noqa: F401
    from alphapurify import FactorAnalyzer
    out["has_e2"] = hasattr(FactorAnalyzer, "calc_stats_for_horizons")
    out["has_e1_fill_nan"] = "fill_nan" in inspect.getsource(FactorAnalyzer.calc_stats_for_horizon)
except Exception as exc:
    out["detail"] = f"import FactorAnalyzer failed: {type(exc).__name__}: {exc}"
    print(json.dumps(out))
    sys.exit(4)

out["ok"] = True
print(json.dumps(out))
"""


def preflight_ap_environment(
    lock: Mapping[str, Any],
    *,
    ap_venv: Path | str | None = None,
    python_executable: Path | str | None = None,
    requirements_lock_path: Path | str = DEFAULT_REQUIREMENTS_LOCK_PATH,
    source_override: str | None = None,
    allow_source_override: bool = False,
) -> ApPreflight:
    """启动前核对 lock 文件 sha、目标 venv `direct_url.json` commit 与 E1/E2 能力。

    - commit 不符或 editable 安装 → 抛 `FactorCliError('ap_commit_mismatch')`（exit 1，绝不降级）；
    - lock 哈希或能力声明不符 → `FactorCliError('ap_lock_invalid')`（exit 1）；
    - 调试 `source_override` 必须显式 `allow_source_override=True`，产出非空 `ap_source_override`
      且 `formal_acceptance_eligible=False`，正式运行禁止携带它充当验收证据。
    """
    for k in ("commit_sha", "requirements_lock_sha256"):
        if k not in lock:
            raise FactorCliError("ap_lock_invalid", f"lock 缺 {k}")
    req_p = Path(requirements_lock_path)
    if not req_p.is_file():
        raise FactorCliError("ap_lock_invalid", f"requirements lock 文件不存在: {req_p}")
    actual_sha = requirements_lock_sha256(req_p)
    if actual_sha != lock["requirements_lock_sha256"]:
        raise FactorCliError(
            "ap_lock_invalid",
            f"requirements_lock_sha256 不匹配: file={actual_sha} lock={lock['requirements_lock_sha256']}",
        )

    py = Path(python_executable) if python_executable is not None else Path(ap_venv or DEFAULT_AP_VENV) / "bin" / "python"
    if not py.is_file():
        raise _ApUnavailable(f"AlphaPurify 隔离 venv 解释器不存在: {py}（先运行 setup_factor_research_env.py）")

    env = dict(os.environ)
    # 正式子进程不得意外继承主进程 PYTHONPATH 里的未 pin 源码
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["MPLBACKEND"] = "Agg"

    if source_override is not None:
        if not allow_source_override:
            raise FactorCliError(
                "invalid_arguments",
                "调试 PYTHONPATH source_override 必须显式 allow_source_override=True 才允许使用",
            )
        sp = str(Path(source_override).expanduser().resolve())
        env["PYTHONPATH"] = sp
        ap_source_override = f"debug PYTHONPATH override -> {sp} (非正式验收路径)"
        formal_ok = False
    else:
        ap_source_override = None
        formal_ok = True

    with tempfile.TemporaryDirectory(prefix="ap_preflight_") as td:
        probe = Path(td) / "probe.py"
        probe.write_text(PREFLIGHT_SCRIPT, encoding="utf-8")
        rc, out, err, timed_out = _run_subprocess_group(
            [str(py), "-B", str(probe), str(lock["commit_sha"])],
            env=env,
            cwd=Path(td),
            timeout_s=45.0,
        )

    info: dict[str, Any] = {}
    for line in reversed(out.strip().splitlines() if out else []):
        try:
            cand = json.loads(line)
            if isinstance(cand, dict):
                info = cand
                break
        except json.JSONDecodeError:
            continue

    if info.get("reason_kind") == "ap_commit_mismatch":
        raise FactorCliError("ap_commit_mismatch", str(info.get("detail") or "AlphaPurify commit 不匹配"))
    if timed_out or rc not in (0, 4) or not info.get("ok"):
        detail = info.get("detail") or err[-400:] or f"rc={rc}, timeout={timed_out}"
        raise _ApUnavailable(f"AlphaPurify 环境不可用: {detail}")
    if _cap_enabled(lock, "E1") and not info.get("has_e1_fill_nan"):
        raise FactorCliError("ap_lock_invalid", "lock 声明 E1 能力，但安装的 AP 缺 fill_nan 处理")
    if _cap_enabled(lock, "E2") and not info.get("has_e2"):
        raise FactorCliError("ap_lock_invalid", "lock 声明 E2 能力，但安装的 AP 缺 calc_stats_for_horizons")

    return ApPreflight(
        python=str(py),
        env=env,
        ap_source_override=ap_source_override,
        formal_acceptance_eligible=formal_ok,
        commit_sha=str(lock["commit_sha"]),
    )


# ------------------------------------------------------------------ worker script

# 字符串模板：只在隔离子进程执行，主模块 AST 中不出现对 AP 的 import。
# 禁词注意：本模板内绝不出现 .run( 调用、HTML 输出、或任何 SQL 写/DDL 词。
ISOLATED_WORKER_SCRIPT = r'''"""Isolated AlphaPurify IC worker (disk .py, spawned in its own session)."""
from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.metadata as md
import json
import math
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

try:
    import plotly.io as _pio
    _pio.show = lambda *a, **k: None
except Exception:
    pass

import polars as pl
import pyarrow as pa


def _finite_or_none(v):
    if v is None:
        return None
    try:
        fv = float(v.item() if hasattr(v, "item") else v)
    except Exception:
        return None
    return fv if math.isfinite(fv) else None


def _clean_obj(obj):
    if isinstance(obj, dict):
        return {str(k): _clean_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean_obj(v) for v in obj]
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float) or hasattr(obj, "item"):
        return _finite_or_none(obj)
    return str(obj)


def _safe_name(name):
    return "".join(ch if (ch.isalnum() or ch in "_.-") else "_" for ch in name)


def _atomic_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _check_install(task):
    try:
        dist = md.distribution("alphapurify")
        raw = dist.read_text("direct_url.json")
        direct = json.loads(raw) if raw else {}
    except Exception as exc:
        return ("ap_commit_mismatch", f"direct_url.json unreadable: {exc}")
    commit_id = (direct.get("vcs_info") or {}).get("commit_id")
    editable = bool((direct.get("dir_info") or {}).get("editable"))
    if editable or commit_id != task["expected_commit_sha"]:
        return ("ap_commit_mismatch", f"worker direct_url commit={commit_id} editable={editable} != {task['expected_commit_sha']}")
    req_path = task.get("requirements_lock_path")
    if req_path:
        sha = hashlib.sha256(Path(req_path).read_bytes()).hexdigest()
        if sha != task.get("expected_requirements_lock_sha256"):
            return ("ap_lock_invalid", "worker requirements lock sha256 mismatch")
    return None


def _build_configs(task):
    fees = task.get("fees") or {}
    research_cfg = {
        "rebalance_periods": tuple(task.get("rebalance_periods") or (2,)),
        "return_horizons": tuple(int(h) for h in task["horizons"]),
        "horizon_rolling_period": int(task.get("horizon_rolling_period") or 20),
        "bins": int(task.get("bins") or 5),
        "fac_shift": task.get("fac_shift"),
        "base_rate": fees.get("base_rate", 0.02),
        "fee_rate": fees.get("fee_rate", 0.0003),
        "slippage_rate": fees.get("slippage_rate", 0.0),
        "tax_rate": fees.get("tax_rate", 0.001),
        "tax_rate_direction": fees.get("tax_rate_direction", "sell"),
        "overnight": "on",
    }
    analysis_cfg = {
        "rank_ic": bool(task.get("rank_ic", True)),
        "log_scale": False,
        "agg_freq": None,
        "group_by": None,
        "max_workers": 1,
    }
    return research_cfg, analysis_cfg


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", required=True)
    args = parser.parse_args()
    task = json.loads(Path(args.task).read_text(encoding="utf-8"))
    out_dir = Path(task["out_dir"])
    work_tmp = Path(task["work_tmp_dir"])
    work_tmp.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_file = out_dir / "worker_result.json"

    pin_err = _check_install(task)
    if pin_err is not None:
        kind, msg = pin_err
        _atomic_json(result_file, {"ok": False, "fatal_error_kind": kind, "fatal_message": msg})
        print(json.dumps({"ok": False, "error_kind": kind}))
        return 3

    from alphapurify import FactorAnalyzer

    base = pl.read_parquet(task["panel_parquet"])
    if not isinstance(base.schema["trade_date"], pl.Datetime):
        raise RuntimeError("trade_date must be Polars Datetime")
    if base.schema["trade_date"].time_zone is not None:
        raise RuntimeError("trade_date must be tz-naive")
    base = base.with_columns(pl.col("trade_date").dt.cast_time_unit("ns"))
    dup_cnt = int(base.select(pl.struct(["trade_date", "stock_code"]).is_duplicated().sum()).item())
    if dup_cnt != 0:
        raise RuntimeError(f"duplicate (trade_date, stock_code) count={dup_cnt}")

    industry_base = base["industry_code"] if "industry_code" in base.columns else None
    industry_null_cnt = int(industry_base.is_null().sum()) if industry_base is not None else 0
    base = base.with_columns(
        (pl.col("industry_code").fill_null("") if "industry_code" in base.columns else pl.lit("UNKNOWN"))
        .replace("", "UNKNOWN")
        .fill_null("UNKNOWN")
        .alias("industry_code")
    )
    industry_null_cnt = int(base["industry_code"].null_count())
    price_col = task["price_col"]
    common_cols = [c for c in ["trade_date", "stock_code", "open", "close", "industry_code"] if c in base.columns]
    rank_ic = bool(task.get("rank_ic", True))
    entry_mode = task.get("entry_mode") or "public_batch_api"

    result = {
        "ok": True,
        "entry_mode": entry_mode,
        "input_checks": {
            "unique_keys": True,
            "datetime_tz_naive": True,
            "industry_null_count": industry_null_cnt,
            "nan_policy": "factor NaN->null twice (main + worker); full grid rows retained",
        },
        "factors": {},
    }

    for item in task["factors"]:
        name = item["name"]
        col = item["column"]
        fa = None
        try:
            sub = base.select(
                *[pl.col(c) for c in common_cols],
                pl.col(col).cast(pl.Float64).fill_nan(None).alias("factor"),
            )
            if int(sub["factor"].is_nan().sum()) != 0:
                raise RuntimeError("worker second-pass NaN defense failed")
            research_cfg, analysis_cfg = _build_configs(task)
            fa = FactorAnalyzer(
                base_df=sub.clone(),
                trade_date_col="trade_date",
                symbol_col="stock_code",
                price_col=price_col,
                factor_name="factor",
                research_cfg=research_cfg,
                analysis_cfg=analysis_cfg,
            )
            horizons = [int(h) for h in task["horizons"]]
            arrow_path = None
            if entry_mode == "public_batch_api":
                raw_res = fa.calc_stats_for_horizons(horizons)
            else:
                raw_res = {}
                arrow_path = work_tmp / f"{_safe_name(name)}_{os.getpid()}.arrow"
                table = fa.base_df.clone().with_columns(
                    pl.col("trade_date").cast(pl.Datetime)
                ).to_arrow()
                with pa.OSFile(str(arrow_path), "wb") as sink:
                    writer = pa.ipc.RecordBatchFileWriter(sink, table.schema)
                    writer.write_table(table)
                    writer.close()
                for h in horizons:
                    raw_res[h] = fa.calc_stats_for_horizon((h, str(arrow_path)))

            ic_col = "rank_ic" if rank_ic else "ic"
            f_res = {"status": "ok", "horizons": {}}
            for h in horizons:
                tup = raw_res.get(h) if isinstance(raw_res, dict) else None
                if tup is None and isinstance(raw_res, dict):
                    tup = raw_res.get(str(h))
                if not isinstance(tup, (tuple, list)) or len(tup) < 7:
                    raise RuntimeError(f"unexpected AP horizon result shape for h={h}")
                _, df_ic, mean_ic, ic_panal, mean_autocorr, _, _ = tup
                if ic_col not in df_ic.columns:
                    cand = [c for c in df_ic.columns if c != "trade_date"]
                    ic_col_use = cand[0]
                else:
                    ic_col_use = ic_col
                has_autocorr = "autocorr" in df_ic.columns
                select_exprs = [
                    pl.col("trade_date").dt.cast_time_unit("ns").alias("trade_date"),
                    pl.col(ic_col_use).cast(pl.Float64).alias("ic"),
                ]
                if has_autocorr:
                    select_exprs.append(pl.col("autocorr").cast(pl.Float64).alias("autocorr"))
                clean = (
                    df_ic.filter(
                        pl.col(ic_col_use).is_not_null()
                        & (~pl.col(ic_col_use).is_nan())
                        & pl.col("trade_date").is_not_null()
                    )
                    .select(*select_exprs)
                    .sort("trade_date")
                )
                if int(clean["ic"].is_nan().sum()) != 0 or int(clean["ic"].null_count()) != 0:
                    raise RuntimeError("clean IC parquet still contains NaN/null")

                fdir = out_dir / _safe_name(name) / f"h{h}"
                fdir.mkdir(parents=True, exist_ok=True)
                ic_file = fdir / "ic.parquet"
                tmp_pq = fdir / f".ic.{os.getpid()}.tmp.parquet"
                clean.write_parquet(tmp_pq)
                os.replace(tmp_pq, ic_file)

                f_res["horizons"][str(h)] = {
                    "files": {"ic_parquet": str(ic_file)},
                    "ic_row_count": int(clean.height),
                    "ap_ic_panal": _clean_obj(ic_panal),
                    "autocorr": {
                        "autocorr_dense_rank": _finite_or_none(mean_autocorr),
                        "null_reason": None if _finite_or_none(mean_autocorr) is not None else "ap_mean_autocorr_non_finite",
                        "rank_method": "dense",
                        "lag_rows_within_symbol": int(h),
                    },
                    "mean_ic_raw": _finite_or_none(mean_ic),
                }
            result["factors"][name] = f_res
            if arrow_path is not None:
                try:
                    arrow_path.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception as exc:
            result["factors"][name] = {
                "status": "failed",
                "error_summary": f"{type(exc).__name__}: {str(exc)[:600]}",
            }
        finally:
            fa = None
            gc.collect()

    ok_factors = [k for k, v in result["factors"].items() if v["status"] == "ok"]
    if not ok_factors and task["factors"]:
        first_err = next(iter(result["factors"].values())).get("error_summary")
        result["ok"] = False
        result["fatal_message"] = f"all {len(task['factors'])} AP factors failed: {first_err}"
        _atomic_json(result_file, result)
        print(json.dumps({"ok": False, "reason": "all_factors_failed"}))
        return 2

    _atomic_json(result_file, result)
    print(json.dumps({"ok": True, "result_file": str(result_file)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def run_worker_batch(
    *,
    work_dir: Path | str,
    worker_task: Mapping[str, Any],
    python_executable: Path | str,
    env: Mapping[str, str],
    timeout_s: float,
) -> dict[str, Any]:
    """在磁盘写 `ap_ic_worker.py` 与 `task.json`，以独立进程组执行并解析结果。

    - 超时返回 `{"timed_out": True, ...}`（由上层转 `ap_ic_only_timeout` 降级，不抛异常）；
    - worker 自身 pin/commit 校验失败（`fatal_error_kind`）抛 `FactorCliError`（exit 1，不降级）；
    - 其他非零退出返回给上层转 `ap_ic_only_unavailable`。
    """
    wdir = Path(work_dir)
    wdir.mkdir(parents=True, exist_ok=True)
    out_dir = Path(worker_task["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    worker_file = wdir / "ap_ic_worker.py"
    worker_file.write_text(ISOLATED_WORKER_SCRIPT, encoding="utf-8")
    task_file = wdir / "task.json"
    _atomic_write_json(task_file, dict(worker_task))
    # 清掉上一轮可能残留的 worker_result.json，避免读到陈旧文件
    stale_result = out_dir / "worker_result.json"
    if stale_result.exists():
        stale_result.unlink()

    rc, out, err, timed_out = _run_subprocess_group(
        [str(python_executable), "-B", str(worker_file), "--task", str(task_file)],
        env=env,
        cwd=wdir,
        timeout_s=timeout_s,
    )
    wres: dict[str, Any] = {}
    res_file = out_dir / "worker_result.json"
    if res_file.is_file():
        try:
            loaded = json.loads(res_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                wres = loaded
        except (ValueError, OSError):
            wres = {}

    if not timed_out:
        fatal = wres.get("fatal_error_kind")
        if fatal in ("ap_commit_mismatch", "ap_lock_invalid") or rc == 3:
            msg = wres.get("fatal_message") or err[-500:] or "AlphaPurify pin/commit 校验失败"
            raise FactorCliError(str(fatal or "ap_commit_mismatch"), str(msg))

    return {
        "timed_out": timed_out,
        "returncode": rc,
        "stdout": out,
        "stderr": err,
        "stderr_tail": (err or "")[-3000:],
        "worker_result": wres,
    }


# ------------------------------------------------------------------- bridge main


def _degraded_result(
    *,
    kind: str,
    skipped_reason: str,
    lock: Mapping[str, Any],
    task: Mapping[str, Any],
    ap_source_override: str | None,
    stderr_tail: str | None = None,
    returncode: int | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    entry = "public_batch_api" if _cap_enabled(lock, "E2") else "calc_stats_for_horizon_loop"
    res = {
        "status": "skipped",
        "degradation_kind": kind,
        "skipped_reason": skipped_reason,
        "stderr_tail": stderr_tail,
        "returncode": returncode,
        "timeout_seconds": timeout_seconds,
        "formal_acceptance_eligible": False,
        "ap_source_override": ap_source_override,
        "bridge_ic_entry_mode": entry,
        "t_stat_method": "ttest_1samp_no_nw",
        "ir_definition": "mean/std_unannualized",
        "std_ddof": 1,
        "label_semantics": LABEL_SEMANTICS_OPEN if task.get("price_col") == "open" else LABEL_SEMANTICS_CLOSE,
        "alphapurify_lock": _json_safe(dict(lock)),
        "ap_consistency_status": "not_run",
        "main_verdict_impact": "none_auxiliary_only",
        "factors": {},
    }
    return res


def _coerce_panel(panel: pl.DataFrame | str | Path) -> pl.DataFrame:
    if isinstance(panel, pl.DataFrame):
        return panel.clone()
    return pl.read_parquet(panel)


def _already_grid_frame(panel: pl.DataFrame, factor_cols: Sequence[str]) -> pl.DataFrame:
    df = panel.with_columns(_normalize_trade_date_expr(panel.schema["trade_date"]))
    exprs: list[pl.Expr] = [pl.col("trade_date"), pl.col("stock_code")]
    for c in ("open", "close"):
        if c in df.columns:
            exprs.append(pl.col(c).cast(pl.Float64).fill_nan(None))
    exprs.append(
        pl.col("industry_code").cast(pl.String).fill_null("UNKNOWN").replace("", "UNKNOWN")
        if "industry_code" in df.columns
        else pl.lit("UNKNOWN").alias("industry_code")
    )
    for c in factor_cols:
        exprs.append(pl.col(c).cast(pl.Float64).fill_nan(None))
    out = df.select(*exprs).sort(["trade_date", "stock_code"])
    assert_unique_grid(out)
    return out


def run_ap_ic_only_bridge(
    task: Mapping[str, Any] | str | Path,
    panel: pl.DataFrame | str | Path,
    *,
    out_dir: Path | str,
    ap_venv: Path | str | None = None,
    lock: Mapping[str, Any] | None = None,
    lock_path: Path | str = DEFAULT_LOCK_PATH,
    requirements_lock_path: Path | str = DEFAULT_REQUIREMENTS_LOCK_PATH,
    self_rank_ic: Any = None,
    discrepancy_reason: str | None = "none",
    unsafe_drop_nan_rows_for_test: bool = False,
    python_executable: Path | str | None = None,
    source_override: str | None = None,
    allow_source_override: bool = False,
    work_dir: Path | str | None = None,
) -> dict[str, Any]:
    """执行 AlphaPurify 隔离 `ic_only` 桥并返回可落盘的桥结果字典。

    `self_rank_ic`：可选 callable `(factor_name, horizon, signal_ic_df) -> dict/date-map` 或按
    `{factor_name: {horizon: {date: ic}}}` / `{horizon: {date: ic}}` 组织的映射；若传 `"compute"`
    或 task `compare_self_rank_ic=True` 则直接在同一完整网格上按 Spec 4.8 自算自比。
    """
    raw_task = json.loads(Path(task).read_text(encoding="utf-8")) if isinstance(task, (str, Path)) else dict(task)
    t = validate_bridge_task_manifest(raw_task)
    lk = dict(lock) if lock is not None else load_ap_lock(lock_path)
    # 锁自身合法性先验（格式 + lock sha 在 preflight 再核），格式坏为 exit 1
    load_ap_lock_dict_validated(lk)
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    try:
        pf = preflight_ap_environment(
            lk,
            ap_venv=ap_venv,
            python_executable=python_executable,
            requirements_lock_path=requirements_lock_path,
            source_override=source_override,
            allow_source_override=allow_source_override,
        )
    except _ApUnavailable as exc:
        sp_tag = (
            f"debug PYTHONPATH override -> {Path(source_override).expanduser().resolve()}"
            if (source_override and allow_source_override)
            else None
        )
        return _degraded_result(
            kind="ap_ic_only_unavailable",
            skipped_reason=str(exc),
            lock=lk,
            task=t,
            ap_source_override=sp_tag,
        )

    factor_specs: list[dict[str, str]] = t["factors"]
    factor_cols = [f["column"] for f in factor_specs]
    raw_panel = _coerce_panel(panel)
    price_col = t["price_col"]
    fac_shift = int(t["fac_shift"] or 0)

    has_grid_spec = all(k in raw_task for k in ("trade_dates", "universe_codes", "signal_start", "signal_end"))
    built: CompleteGridPanel | None = None
    if has_grid_spec:
        built = build_complete_grid_panel(
            raw_panel,
            trade_dates=raw_task["trade_dates"],
            universe_codes=raw_task["universe_codes"],
            signal_start=raw_task["signal_start"],
            signal_end=raw_task["signal_end"],
            price_col=price_col,
            execution_lag_open_bars=int(t["execution_lag_open_bars"]),
            horizons=tuple(t["horizons"]),
            holding_bars=int(t["holding_bars"]),
            rebalance_phase_anchor_date=raw_task.get("rebalance_phase_anchor_date"),
            symbol_format=raw_task.get("symbol_format", "prefixed"),
            factor_columns=factor_cols,
        )
        grid_frame = built.frame
        grid_dates = built.grid_dates
        sig_start = built.signal_dates[0]
        sig_end = built.signal_dates[-1]
        rebalance_anchor = built.rebalance_phase_anchor_date
        buffer_dates_iso = [_iso(d) for d in built.buffer_dates]
    else:
        grid_frame = _already_grid_frame(raw_panel, factor_cols)
        grid_dates = sorted(grid_frame["trade_date"].unique().to_list())
        sig_start = _to_naive_dt(raw_task["signal_start"]) if raw_task.get("signal_start") else grid_dates[0]
        sig_end = _to_naive_dt(raw_task["signal_end"]) if raw_task.get("signal_end") else grid_dates[-1]
        rebalance_anchor = (
            _to_naive_dt(raw_task["rebalance_phase_anchor_date"])
            if raw_task.get("rebalance_phase_anchor_date")
            else sig_start
        )
        buffer_dates_iso = []

    entry_mode = "public_batch_api" if _cap_enabled(lk, "E2") else "calc_stats_for_horizon_loop"
    timeout_s = min(
        float(t["batch_timeout_cap_seconds"]),
        len(factor_specs) * float(t["per_factor_timeout_seconds"]),
    )
    label_semantics = LABEL_SEMANTICS_OPEN if price_col == "open" else LABEL_SEMANTICS_CLOSE
    rank_ic = bool(t["rank_ic"])
    metric_prefix = "ap_rank_ic" if rank_ic else "ap_ic"

    def _run_in_workdir(wdir: Path) -> dict[str, Any]:
        panel_pq = wdir / "input_panel.parquet"
        write_frame = grid_frame
        if unsafe_drop_nan_rows_for_test:
            # 仅用于「故意去掉 fill_nan(None) 行保留防线」负面对照：删缺因子行后
            # 子进程内 shift(-period) 会错位到别的日期价格，从而复现偏差；绝不可用于正式验收。
            keep = pl.all_horizontal(*[pl.col(c).is_not_null() for c in factor_cols])
            write_frame = write_frame.filter(keep)
        _atomic_write_parquet(write_frame, panel_pq)
        wtmp = wdir / "worker_tmp"
        wtmp.mkdir(parents=True, exist_ok=True)
        worker_task = {
            "panel_parquet": str(panel_pq.resolve()),
            "out_dir": str(out_p.resolve()),
            "work_tmp_dir": str(wtmp.resolve()),
            "factors": factor_specs,
            "horizons": [int(h) for h in t["horizons"]],
            "price_col": price_col,
            "fac_shift": t["fac_shift"],
            "bins": int(t["bins"]),
            "rebalance_periods": t["rebalance_periods"],
            "horizon_rolling_period": int(t["horizon_rolling_period"]),
            "fees": raw_task.get("fees") or {},
            "rank_ic": rank_ic,
            "entry_mode": entry_mode,
            "expected_commit_sha": lk["commit_sha"],
            "expected_requirements_lock_sha256": lk["requirements_lock_sha256"],
            "requirements_lock_path": str(Path(requirements_lock_path).resolve()),
        }
        return run_worker_batch(
            work_dir=wdir,
            worker_task=worker_task,
            python_executable=pf.python,
            env=pf.env,
            timeout_s=timeout_s,
        )

    if work_dir is not None:
        wdir_obj = Path(work_dir)
        wdir_obj.mkdir(parents=True, exist_ok=True)
        batch_out = _run_in_workdir(wdir_obj)
    else:
        with tempfile.TemporaryDirectory(prefix="ap_bridge_work_") as td:
            batch_out = _run_in_workdir(Path(td))

    if batch_out["timed_out"]:
        res = _degraded_result(
            kind="ap_ic_only_timeout",
            skipped_reason=(
                f"AlphaPurify ic_only 批次超过预算 {timeout_s:.3f}s（{len(factor_specs)} 因子 × "
                f"{t['per_factor_timeout_seconds']}s，封顶 {t['batch_timeout_cap_seconds']}s），已 killpg 整个进程组"
            ),
            lock=lk,
            task=t,
            ap_source_override=pf.ap_source_override,
            stderr_tail=batch_out["stderr_tail"],
            returncode=batch_out["returncode"],
            timeout_seconds=timeout_s,
        )
        _atomic_write_json(out_p / "bridge_result.json", res)
        return res

    wres = batch_out.get("worker_result") or {}
    if batch_out["returncode"] != 0 or not wres.get("ok"):
        err_tail = batch_out.get("stderr_tail") or ""
        res = _degraded_result(
            kind="ap_ic_only_unavailable",
            skipped_reason=(
                f"AlphaPurify worker 非零退出 rc={batch_out['returncode']}"
                if batch_out["returncode"] != 0
                else "AlphaPurify worker 未产出有效 worker_result.json"
            ) + f": {wres.get('fatal_message') or err_tail[-400:]}",
            lock=lk,
            task=t,
            ap_source_override=pf.ap_source_override,
            stderr_tail=err_tail,
            returncode=batch_out["returncode"],
            timeout_seconds=timeout_s,
        )
        _atomic_write_json(out_p / "bridge_result.json", res)
        return res

    grid_idx_map = {dt: i for i, dt in enumerate(grid_dates)}
    self_cache: dict[tuple[str, int], dict[str, float | None]] = {}
    compare_requested = self_rank_ic is not None or bool(raw_task.get("compare_self_rank_ic"))

    def _get_self_ic(fname: str, h: int, sig_df: pl.DataFrame) -> dict[str, float | None]:
        if callable(self_rank_ic):
            return _normalize_ic_map(self_rank_ic(fname, h, sig_df))
        if isinstance(self_rank_ic, Mapping) and self_rank_ic != "compute":
            node = self_rank_ic.get(fname, self_rank_ic)
            if isinstance(node, Mapping):
                for key in (h, str(h)):
                    if key in node and isinstance(node[key], Mapping):
                        return _normalize_ic_map(node[key])
            return _normalize_ic_map(node)
        # 默认自算自比：把当前因子列命名成 `factor` 传给 compute_self_rank_ic
        col_name = next(f["column"] for f in factor_specs if f["name"] == fname)
        cache_key = (fname, h)
        if cache_key not in self_cache:
            sub_df = grid_frame.select(
                pl.col("trade_date"),
                pl.col("stock_code"),
                pl.col(price_col),
                pl.col(col_name).alias("factor"),
            )
            computed = compute_self_rank_ic(
                sub_df,
                price_col=price_col,
                fac_shift=fac_shift,
                horizons=t["horizons"],
                min_cross_section_n=int(t["min_cross_section_n"]),
            )
            self_cache[cache_key] = computed[int(h)]
        return dict(self_cache[cache_key])

    out_factors: dict[str, Any] = {}
    for fname, fobj in (wres.get("factors") or {}).items():
        if fobj.get("status") != "ok":
            out_factors[fname] = {
                "status": "failed",
                "error_summary": fobj.get("error_summary"),
                "horizons": {},
                "ap_consistency_status": "not_run",
            }
            continue
        horizons_out: dict[str, Any] = {}
        any_worried = False
        for h in t["horizons"]:
            hs = str(int(h))
            h_info = (fobj.get("horizons") or {}).get(hs)
            if not h_info:
                raise FactorCliError("ap_lock_invalid", f"worker 声称成功但缺 horizon {hs} 输出")
            raw_ic_path = Path(h_info["files"]["ic_parquet"])
            idf = pl.read_parquet(raw_ic_path).sort("trade_date")
            if idf["ic"].is_nan().sum() != 0 or idf["ic"].null_count() != 0:
                raise FactorCliError("ap_lock_invalid", f"{fname} h={hs} AP IC 文件残留 NaN/null")

            label_dates = idf["trade_date"].to_list()
            ic_vals = idf["ic"].to_list()
            mapped_rows: list[dict[str, Any]] = []
            for ld, iv in zip(label_dates, ic_vals):
                ldt = _to_naive_dt(ld)
                lidx = grid_idx_map.get(ldt)
                if lidx is None:
                    raise FactorCliError("ap_lock_invalid", f"AP 标签 {ldt} 不在完整网格交易日轴")
                sidx = lidx - fac_shift
                if sidx < 0:
                    # 缓冲段标签（pre-window shift 产生）直接裁掉
                    continue
                sdt = grid_dates[sidx]
                if sig_start <= sdt <= sig_end and _finite_float(iv) is not None:
                    mapped_rows.append(
                        {"signal_date": sdt, "return_start_date": ldt, "ic": float(iv)}
                    )
            sig_df = (
                pl.DataFrame(mapped_rows)
                .sort("signal_date")
                if mapped_rows
                else pl.DataFrame(schema={"signal_date": pl.Datetime("ns"), "return_start_date": pl.Datetime("ns"), "ic": pl.Float64})
            )
            sig_pq_path = out_p / _safe_name(fname) / f"h{int(h)}" / "signal_ic.parquet"
            _atomic_write_parquet(sig_df, sig_pq_path)

            summary = summarize_rank_ic_series(sig_df["ic"].to_list(), prefix=metric_prefix)
            ap_panal = h_info.get("ap_ic_panal") or {}
            # 补充 AP 原口径 t/p（样本口径为未裁缓冲的 AP 原始序列，单独字段不混同裁窗 summary）
            summary_extra = {
                f"{metric_prefix}_ap_p_value": _finite_float(ap_panal.get("p-Value")),
            }
            summary.update(summary_extra)

            comp = None
            ap_status = "not_run"
            if compare_requested:
                ap_map = {r["signal_date"].strftime("%Y-%m-%d"): r["ic"] for r in sig_df.to_dicts()}
                self_map_full = _get_self_ic(fname, int(h), sig_df)
                s_lo, s_hi = sig_start.strftime("%Y-%m-%d"), sig_end.strftime("%Y-%m-%d")
                self_map = {d: v for d, v in self_map_full.items() if s_lo <= d <= s_hi}
                comp = compare_rank_ic_series(
                    self_map,
                    ap_map,
                    discrepancy_reason=discrepancy_reason,
                )
                ap_status = comp["ap_consistency_status"]
                if ap_status == "warning_unexplained":
                    any_worried = True

            stats_json = {
                "factor": fname,
                "horizon": int(h),
                "t_stat_method": "ttest_1samp_no_nw",
                "ir_definition": "mean/std_unannualized",
                "std_ddof": 1,
                "bridge_ic_entry_mode": entry_mode,
                "label_semantics": label_semantics,
                "summary": summary,
                "ap_ic_panal": ap_panal,
            }
            stats_pq_json = out_p / _safe_name(fname) / f"h{int(h)}" / "stats.json"
            _atomic_write_json(stats_pq_json, stats_json)

            horizons_out[hs] = {
                "status": "ok",
                "horizon": int(h),
                "summary": summary,
                "ap_ic_panal": ap_panal,
                "t_stat_method": "ttest_1samp_no_nw",
                "ir_definition": "mean/std_unannualized",
                "std_ddof": 1,
                "bridge_ic_entry_mode": entry_mode,
                "label_semantics": label_semantics,
                "label_to_signal_rule": {
                    "rule": "signal_date = grid_dates[grid_index(label_date) - fac_shift]",
                    "fac_shift": fac_shift,
                    "price_col": price_col,
                    "buffer_labels_trimmed": True,
                },
                "autocorr": h_info.get("autocorr"),
                "ic_row_count": sig_df.height,
                "files": {
                    "ic_parquet": str(raw_ic_path),
                    "signal_ic_parquet": str(sig_pq_path),
                    "stats_json": str(stats_pq_json),
                },
                "rank_ic_comparison": comp,
                "ap_consistency_status": ap_status,
            }

        f_ap_status = (
            "warning_unexplained"
            if any_worried
            else ("ok" if compare_requested else "not_run")
        )
        out_factors[fname] = {
            "status": "ok",
            "horizons": horizons_out,
            "ap_consistency_status": f_ap_status,
            "buffer_labels_trimmed": True,
            "label_semantics": label_semantics,
            "metric_prefix": metric_prefix,
        }

    all_statuses = [f["ap_consistency_status"] for f in out_factors.values() if f.get("status") == "ok"]
    if "warning_unexplained" in all_statuses:
        top_ap_status = "warning_unexplained"
    elif compare_requested and all_statuses and all(s == "ok" for s in all_statuses):
        top_ap_status = "ok"
    else:
        top_ap_status = "not_run"

    failed_factors = [k for k, v in out_factors.items() if v.get("status") != "ok"]
    result = {
        "status": "partial" if failed_factors else "ok",
        "degradation_kind": None,
        "skipped_reason": None,
        "negative_control_unsafe_drop_nan_rows": bool(unsafe_drop_nan_rows_for_test),
        "formal_acceptance_eligible": bool(
            pf.formal_acceptance_eligible and not failed_factors and not unsafe_drop_nan_rows_for_test
        ),
        "ap_source_override": pf.ap_source_override,
        "bridge_ic_entry_mode": entry_mode,
        "t_stat_method": "ttest_1samp_no_nw",
        "ir_definition": "mean/std_unannualized",
        "std_ddof": 1,
        "rank_ic_enabled": rank_ic,
        "label_semantics": label_semantics,
        "label_to_signal_rule": {
            "rule": "signal_date = grid_dates[grid_index(label_date) - fac_shift]",
            "fac_shift": fac_shift,
            "price_col": price_col,
            "buffer_labels_trimmed": True,
        },
        "alphapurify_lock": _json_safe(lk),
        "batch_timeout_seconds": timeout_s,
        "returncode": batch_out["returncode"],
        "rebalance_phase_anchor_date": _iso(rebalance_anchor),
        "holding_bars": int(t["holding_bars"]),
        "execution_lag_open_bars": int(t["execution_lag_open_bars"]),
        "buffer_dates": buffer_dates_iso,
        "signal_start": sig_start.strftime("%Y-%m-%d"),
        "signal_end": sig_end.strftime("%Y-%m-%d"),
        "input_checks": wres.get("input_checks"),
        "ap_consistency_status": top_ap_status,
        "main_verdict_impact": "none_auxiliary_only",
        "factors": out_factors,
    }
    _atomic_write_json(out_p / "bridge_result.json", result)
    return result


def load_ap_lock_dict_validated(lk: Mapping[str, Any]) -> None:
    for key in ("commit_sha", "base_commit_sha"):
        val = lk.get(key)
        if not (isinstance(val, str) and len(val) == 40 and all(c in "0123456789abcdef" for c in val)):
            raise FactorCliError("ap_lock_invalid", f"lock {key} 非法")
    if "patch_ids" not in lk or "requirements_lock_sha256" not in lk or "capabilities" not in lk:
        raise FactorCliError("ap_lock_invalid", "lock 缺必要字段")

