"""T4 #466 AlphaPurify 隔离桥离线测试（tests/factor：零 PG、零网络、不读墙钟日期）。

真实 AP 在测试中绝不进入主进程；子进程桥测试使用临时磁盘上的 fake `alphapurify`
包 + 指向当前解释器的 fake venv python wrapper + 显式 `source_override`，以真实
子进程、真实磁盘 `.py` worker、真实 Parquet/JSON I/O 与真实进程组管理验证桥契约。
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from qstock_factor.errors import DEGRADATION_KINDS, FactorCliError
from qstock_factor.research.ap_bridge import (
    DISCREPANCY_REASONS,
    build_complete_grid_panel,
    compare_rank_ic_series,
    compute_self_rank_ic,
    load_ap_lock,
    map_ap_label_to_signal_date,
    requirements_lock_sha256,
    run_ap_ic_only_bridge,
    run_worker_batch,
    summarize_rank_ic_series,
    validate_bridge_task_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_JSON = REPO_ROOT / "requirements" / "alphapurify.lock.json"
REQ_LOCK = REPO_ROOT / "requirements" / "factor-research.lock"
SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup_factor_research_env.py"

PIN_COMMIT = "200da84fa3442ee8a839d0394e5d07d2ce984440"
BASE_COMMIT = "ca5aa85553f343f66b864b5ea0387ecaeff2b6c5"
SOURCE_LOCK_COMMIT = "541a465213e261b72bce9b7b56fc3025f40c2ebb"

EXPECTED_18_PINS = {
    "duckdb": "1.1.3",
    "joblib": "1.4.2",
    "numpy": "1.26.4",
    "packaging": "26.4",
    "pandas": "2.2.3",
    "plotly": "5.24.1",
    "polars": "1.35.2",
    "polars-runtime-32": "1.35.2",
    "pyarrow": "17.0.0",
    "python-dateutil": "2.9.0.post0",
    "pytz": "2026.6",
    "scikit-learn": "1.5.2",
    "scipy": "1.14.1",
    "six": "1.17.0",
    "tenacity": "9.2.1",
    "threadpoolctl": "3.8.0",
    "tqdm": "4.67.1",
    "tzdata": "2026.6",
}


def _weekdays(n: int, start: datetime = datetime(2024, 1, 1)) -> list[datetime]:
    out: list[datetime] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _make_panel(
    dates: list[datetime],
    codes: list[str],
    *,
    n_cols_factor: bool = True,
    inject_nan: bool = False,
    drop_suspended: bool = False,
) -> pl.DataFrame:
    rows: list[dict] = []
    for t_i, d in enumerate(dates):
        for c_i, c in enumerate(codes):
            if drop_suspended and t_i == 8 and c_i == 1:
                continue
            f = float(((c_i * 7 + t_i * 3) % 13) - 6) + 0.01 * c_i
            if inject_nan and t_i == 7 and c_i == 2:
                f = float("nan")
            row = {
                "trade_date": d,
                "stock_code": c,
                "open": 10.0 + 0.3 * c_i + 0.15 * t_i + 0.11 * ((c_i * t_i) % 5),
                "close": 10.2 + 0.3 * c_i + 0.15 * t_i + 0.09 * ((c_i * (t_i + 1)) % 5),
                "factor": f,
                "industry_code": None if c_i % 3 == 0 else f"IND{c_i % 3}",
            }
            if n_cols_factor:
                row["alpha_a"] = f
                row["alpha_b"] = -0.7 * f + 0.02 * c_i
            rows.append(row)
    return pl.DataFrame(rows)


FAKE_AP_INIT = """
from .FactorAnalyzer import FactorAnalyzer
__version__ = "0.0.0-x1-test"
"""

# 纯 polars/numpy 实现的 fake FactorAnalyzer（不依赖 plotly/scipy），保持真实 AP 的
# __init__ shift(fac_shift)、7 元组返回、ic_panal 键名和 null-IC 边界（测桥侧 null+NaN 双滤）。
FAKE_AP_FA = '''
import json
import math
import os
import subprocess
import time
from pathlib import Path
import numpy as np
import polars as pl


def _rec(event):
    p = os.environ.get("FAKE_AP_TRACE_FILE")
    if p:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event) + "\\n")


class FactorAnalyzer:
    last_base_df_len = 0

    def __init__(self, base_df, trade_date_col, symbol_col, price_col, factor_name,
                 research_cfg=None, analysis_cfg=None):
        _rec({"event": "init", "factor_name": factor_name, "pid": os.getpid()})
        behavior = os.environ.get("FAKE_AP_BEHAVIOR", "")
        if behavior == "timeout_sleep":
            child = subprocess.Popen(["sleep", "30"])
            pid_file = os.environ.get("FAKE_AP_GRANDCHILD_PID_FILE")
            if pid_file:
                Path(pid_file).write_text(str(child.pid), encoding="utf-8")
            time.sleep(30)
        self.price_col = price_col
        self.trade_date_col = trade_date_col
        self.symbol_col = symbol_col
        self.factor_name = factor_name
        self.research_cfg = research_cfg or {}
        self.analysis_cfg = analysis_cfg or {}
        self.fac_shift = self.research_cfg.get("fac_shift")
        self.bins = self.research_cfg.get("bins", 5)
        if self.bins < 3:
            raise ValueError("bins must be >= 3")
        self.rank_ic = self.analysis_cfg.get("rank_ic", True)
        self.max_workers = self.analysis_cfg.get("max_workers")
        df = base_df.clone().sort([symbol_col, trade_date_col])
        if self.fac_shift:
            df = df.with_columns(pl.col(factor_name).shift(self.fac_shift).over(symbol_col))
        self.base_df = df

    def run(self):
        _rec({"event": "run_forbidden"})
        raise AssertionError("ic_only 桥禁止调用 FactorAnalyzer.run()")

    def _compute(self, period):
        ic_col = "rank_ic" if self.rank_ic else "ic"
        df = self.base_df.with_columns([
            pl.when(pl.col(self.price_col) == 0).then(None).otherwise(pl.col(self.price_col)).alias(self.price_col),
            pl.when(pl.col(self.price_col).shift(-period).over(self.symbol_col) == 0)
            .then(None).otherwise(pl.col(self.price_col).shift(-period).over(self.symbol_col)).alias("price_fut"),
        ]).with_columns(((pl.col("price_fut") / pl.col(self.price_col)) - 1).alias("fut_ret"))
        method = "spearman" if self.rank_ic else "pearson"
        ic = (df.group_by(self.trade_date_col)
              .agg(pl.corr(self.factor_name, "fut_ret", method=method).alias(ic_col))
              .sort(self.trade_date_col))
        # 故意追加一行 null IC（AP .drop_nans() 不会删 null，桥必须过滤 is_not_null & ~is_nan）
        null_row = ic.select(pl.col("trade_date")).head(1).with_columns(pl.lit(None, dtype=pl.Float64).alias(ic_col))
        ic = pl.concat([ic, null_row], how="diagonal").sort(self.trade_date_col)
        vals = [v for v in ic[ic_col].to_list() if v is not None and not math.isnan(v)]
        n = len(vals)
        mean_ic = sum(vals) / n if n else float("nan")
        std = float(np.std(vals, ddof=1)) if n >= 2 else float("nan")
        panel = {
            "Mean Rank IC" if self.rank_ic else "Mean IC": mean_ic,
            "Std": std,
            "Skewness": 0.0,
            "Kurtosis": 0.0,
            "t-stat": (mean_ic / (std / math.sqrt(n))) if n >= 2 and std else float("nan"),
            "p-Value": 0.05 if n >= 2 else float("nan"),
            "IR": (mean_ic / std) if n >= 2 and std else float("nan"),
        }
        df = df if False else ic.with_columns([
            pl.col(ic_col).cum_sum().alias("ic_cum")
        ])
        return (period, df, mean_ic, panel, None, pl.DataFrame(), pl.DataFrame())

    def calc_stats_for_horizons(self, horizons=None):
        _rec({"event": "calc_stats_for_horizons", "horizons": list(horizons or [])})
        self.base_df = self.base_df.with_columns(pl.col(self.factor_name).fill_nan(None))
        hs = list(horizons) if horizons is not None else list(self.research_cfg.get("return_horizons", (1,)))
        return {int(h): self._compute(int(h)) for h in hs}

    def calc_stats_for_horizon(self, args):
        period, path = args
        self.base_df = self.base_df.with_columns(pl.col(self.factor_name).fill_nan(None))
        _rec({"event": "calc_stats_for_horizon", "period": int(period), "arrow_path": str(path)})
        # 确认桥传的是真实 Arrow IPC 文件
        import pyarrow as pa
        with pa.memory_map(str(path), "r") as src:
            pa.ipc.open_file(src).read_all()
        return self._compute(int(period))
'''


def _write_fake_ap_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dist_commit: str = PIN_COMMIT,
    editable: bool = False,
) -> tuple[Path, Path]:
    site = tmp_path / "fake_site"
    pkg = site / "alphapurify"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(FAKE_AP_INIT, encoding="utf-8")
    (pkg / "FactorAnalyzer.py").write_text(FAKE_AP_FA, encoding="utf-8")
    dist_info = site / "alphapurify-0.0.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: alphapurify\nVersion: 0.0.0\n", encoding="utf-8"
    )
    direct: dict = {
        "url": "ssh://git@github.com/daanZao/AlphaPurify.git",
        "vcs_info": {"vcs": "git", "commit_id": dist_commit, "requested_revision": dist_commit},
    }
    if editable:
        direct["dir_info"] = {"editable": True}
    (dist_info / "direct_url.json").write_text(json.dumps(direct), encoding="utf-8")
    (dist_info / "INSTALLER").write_text("uv\n", encoding="utf-8")

    venv = tmp_path / "ap_venv"
    (venv / "bin").mkdir(parents=True)
    py = venv / "bin" / "python"
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py.chmod(0o755)

    trace = tmp_path / "fake_ap_trace.jsonl"
    monkeypatch.setenv("FAKE_AP_TRACE_FILE", str(trace))
    monkeypatch.delenv("FAKE_AP_BEHAVIOR", raising=False)
    return venv, site


def _base_task(trade_dates: list[datetime], codes: list[str]) -> dict:
    return {
        "horizons": [1, 3],
        "price_col": "open",
        "fac_shift": 1,
        "execution_lag_open_bars": 1,
        "holding_bars": 2,
        "rebalance_periods": [2],
        "bins": 5,
        "rank_ic": True,
        "min_cross_section_n": 3,
        "factors": ["alpha_a", "alpha_b"],
        "trade_dates": [d.strftime("%Y-%m-%d") for d in trade_dates],
        "universe_codes": codes,
        "signal_start": trade_dates[6].strftime("%Y-%m-%d"),
        "signal_end": trade_dates[19].strftime("%Y-%m-%d"),
        "per_factor_timeout_seconds": 20.0,
        "batch_timeout_cap_seconds": 60.0,
    }


# --------------------------------------------------------------------------- locks


def test_lock_files_exact_pins_and_hash() -> None:
    lock = load_ap_lock()
    assert lock["commit_sha"] == PIN_COMMIT
    assert lock["base_commit_sha"] == BASE_COMMIT
    assert lock["patch_ids"] == ["F1", "F2", "F3", "F4", "E1", "E2"]
    assert "E3" not in lock["patch_ids"]
    assert lock["python_version"] == "3.11"
    assert lock["capabilities"]["E2"] is True and lock["capabilities"]["E1"] is True
    assert lock["capabilities"]["E3"] is False
    assert LOCK_JSON.is_file() and REQ_LOCK.is_file()
    expected_sha = hashlib.sha256(REQ_LOCK.read_bytes()).hexdigest()
    assert lock["requirements_lock_sha256"] == expected_sha
    assert requirements_lock_sha256() == expected_sha

    raw = REQ_LOCK.read_text(encoding="utf-8")
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(lines) == 18
    pins = dict(ln.split("==", 1) for ln in lines)
    assert pins == EXPECTED_18_PINS
    assert lock.get("requirements_lock_source", {}).get("commit_sha") == SOURCE_LOCK_COMMIT
    for pg_pkg in ("psycopg", "psycopg2", "psycopg2-binary", "asyncpg", "pg8000"):
        assert pg_pkg not in raw.lower()


def test_setup_env_dry_run_two_step_and_external_venv() -> None:
    proc = subprocess.run(
        [sys.executable, str(SETUP_SCRIPT), "--dry-run"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is True and out["dry_run"] is True
    venv = Path(out["venv"])
    assert venv == Path.home() / ".venvs" / "qstock-factor-research"
    assert venv.resolve() != (REPO_ROOT / ".venv").resolve()
    assert REPO_ROOT not in venv.resolve().parents

    steps = out["steps"]
    venv_steps = [s for s in steps if isinstance(s, list) and "pip" in s]
    assert len(venv_steps) == 2, steps
    step1, step2 = venv_steps
    assert "-r" in step1 and "--no-deps" not in step1
    assert "--no-deps" in step2
    assert "-e" not in step2 and "--editable" not in step2
    assert f"git+https://github.com/daanZao/AlphaPurify.git@{PIN_COMMIT}" in step2
    assert "uv" in Path(step1[0]).name or Path(step1[0]).name == "uv"


def test_setup_env_rejects_repo_or_main_venv_target() -> None:
    for bad in (REPO_ROOT / ".venv", REPO_ROOT / "some_inner_venv"):
        proc = subprocess.run(
            [sys.executable, str(SETUP_SCRIPT), "--venv", str(bad), "--dry-run"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode != 0
        assert json.loads(proc.stdout)["ok"] is False


# ------------------------------------------------------------------- manifest/grid


def test_manifest_validation_and_open_zero_fac_shift_rejected() -> None:
    dates = _weekdays(30)
    codes = ["600000", "000001"]
    good = _base_task(dates, codes)
    validated = validate_bridge_task_manifest(good)
    assert validated["price_col"] == "open"

    for bad_shift in (0, None):
        t = dict(good, fac_shift=bad_shift)
        with pytest.raises(FactorCliError) as ei:
            validate_bridge_task_manifest(t)
        assert ei.value.exit_code == 2

    with pytest.raises(FactorCliError) as ei2:
        validate_bridge_task_manifest({"price_col": "open"})
    assert ei2.value.exit_code == 2 and ei2.value.error_kind == "invalid_arguments"

    with pytest.raises(FactorCliError) as ei3:
        validate_bridge_task_manifest(dict(good, bins=2))
    assert ei3.value.exit_code == 2


def test_build_complete_grid_types_placeholders_nan_and_symbols() -> None:
    dates = _weekdays(30)
    codes = ["600000", "000001", "300001", "600519"]
    raw = _make_panel(dates, codes, inject_nan=True, drop_suspended=True)
    raw = raw.with_columns(
        pl.col("stock_code").replace({"600519": "sh.600519"}).alias("stock_code")
    )
    built = build_complete_grid_panel(
        raw,
        trade_dates=dates,
        universe_codes=["600000", "000001", "300001", "sh.600519"],
        signal_start=dates[6].strftime("%Y-%m-%d"),
        signal_end=dates[19].strftime("%Y-%m-%d"),
        price_col="open",
        execution_lag_open_bars=1,
        horizons=(1, 3),
        symbol_format="prefixed",
    )
    df = built.frame
    assert df.schema["trade_date"] == pl.Datetime("ns")
    assert df.schema["open"] == pl.Float64 and df.schema["close"] == pl.Float64
    assert df.schema["factor"] == pl.Float64 and df.schema["stock_code"] == pl.String
    assert df["trade_date"].n_unique() < len(df)
    assert df.select(pl.struct(["trade_date", "stock_code"]).is_duplicated().sum()).item() == 0
    assert df.select(pl.struct(["trade_date", "stock_code"]).is_duplicated().sum()).item() == 0
    assert df["factor"].is_nan().sum() == 0 and df["factor"].null_count() >= 2
    ph = df.filter(
        (pl.col("trade_date") == dates[8]) & (pl.col("stock_code") == "sz.000001")
    )
    assert ph.height == 1 and ph["factor"][0] is None and ph["open"][0] is None
    assert df["industry_code"].null_count() == 0
    assert set(df["industry_code"].unique().to_list()) >= {"UNKNOWN", "IND1"}
    assert len(built.buffer_dates) == 1 and built.buffer_dates[0] == dates[5]
    assert built.signal_dates[0] == dates[6] and built.signal_dates[-1] == dates[19]
    assert all(s in built.grid_dates for s in built.signal_dates)
    assert len(df) == len(built.grid_dates) * len(codes)
    assert "sh.600000" in df["stock_code"].unique().to_list() and "sz.300001" in df["stock_code"].unique().to_list()
    assert "sz.000001" in df["stock_code"].unique().to_list()
    assert built.metadata["symbol_format"] == "prefixed"
    # holding_bars=2 phase check anchored on signal_start
    assert built.is_rebalance_date(built.signal_dates[0]) is True
    if len(built.signal_dates) > 1:
        assert built.is_rebalance_date(built.signal_dates[1]) is False


# ---------------------------------------------------------- self RankIC & labels


def test_self_rank_ic_ties_min_n_and_summary_ddof1() -> None:
    # 4 只股票 6 个交易日：手算平均秩 Spearman
    dates = _weekdays(6)
    codes = ["sh.600001", "sh.600002", "sz.000001", "sz.000002"]
    fvals = {0: 1.0, 1: 2.0, 2: 2.0, 3: 4.0}
    ret_targets = [0.01, 0.03, 0.05, 0.02]
    specific = {}
    for t_i in range(6):
        for c_i in range(4):
            if t_i == 0:
                o = 10.0
            elif t_i == 1:
                o = 10.0 * (1.0 + ret_targets[c_i])
            else:
                o = 10.0 * (1.0 + ret_targets[c_i]) + (t_i - 1) * 0.05
            specific[(t_i, c_i)] = o
    rows2 = []
    for t_i, d in enumerate(dates):
        for c_i, c in enumerate(codes):
            rows2.append({"trade_date": d, "stock_code": c, "open": specific[(t_i, c_i)],
                          "close": specific[(t_i, c_i)], "factor": fvals[c_i], "industry_code": "UNKNOWN"})
    df2 = pl.DataFrame(rows2)
    res = compute_self_rank_ic(df2, price_col="open", fac_shift=0, horizons=(1,), min_cross_section_n=4)
    # 手算：a=[1,2,2,4] average ranks = [1, 2.5, 2.5, 4]；b=[0.01,0.03,0.05,0.02] average ranks=[1,3,4,2]
    a = np.array([1.0, 2.5, 2.5, 4.0])
    b = np.array([1.0, 3.0, 4.0, 2.0])
    expected = float(np.corrcoef(a, b)[0, 1])
    got = res[1][dates[0].strftime("%Y-%m-%d")]
    assert got is not None and abs(got - expected) < 1e-12
    # min_cross_section_n 比有效样本大 → 全部 None（NaN 等价）
    res_min = compute_self_rank_ic(df2, price_col="open", fac_shift=0, horizons=(1,), min_cross_section_n=5)
    assert all(v is None for v in res_min[1].values())

    s = summarize_rank_ic_series([0.1, -0.1, 0.3], prefix="rank_ic")
    assert abs(s["rank_ic_mean"] - 0.1) < 1e-12
    assert abs(s["rank_ic_std"] - 0.2) < 1e-12
    assert abs(s["rank_ic_tstat"] - (0.1 / (0.2 / math.sqrt(3)))) < 1e-12
    assert abs(s["rank_ic_win_rate"] - (2 / 3)) < 1e-12
    assert abs(s["rank_icir_unannualized"] - 0.5) < 1e-12
    assert abs(s["rank_icir_ann"] - math.sqrt(252.0) * 0.5) < 1e-12


def test_label_mapping_uses_trading_grid_prev_day() -> None:
    grid = [datetime(2024, 1, 5), datetime(2024, 1, 8), datetime(2024, 1, 9)]
    assert map_ap_label_to_signal_date(grid[1], grid, fac_shift=1) == datetime(2024, 1, 5)
    assert map_ap_label_to_signal_date(grid[2], grid, fac_shift=1) == datetime(2024, 1, 8)
    with pytest.raises(ValueError):
        map_ap_label_to_signal_date(datetime(2024, 1, 6), grid, fac_shift=1)


def test_compare_rank_ic_fields_and_discrepancy_rules() -> None:
    assert set(DISCREPANCY_REASONS) == {
        "none",
        "suspension_or_nan_drop_rule",
        "rank_tie_method",
        "universe_membership_diff",
        "ap_price_grid_shift",
        "unexplained",
    }
    self_ic = {"2024-01-02": 0.2, "2024-01-03": None, "2024-01-04": 0.5, "2024-01-05": 0.1}
    ap_ic = {"2024-01-02": 0.2, "2024-01-03": 0.4, "2024-01-04": 0.5000000005, "2024-01-08": 0.3}
    r = compare_rank_ic_series(self_ic, ap_ic)
    assert r["common_dates"] == 2
    assert r["self_valid_dates"] == 3 and r["ap_valid_dates"] == 4
    assert r["mismatch_flag"] is False and r["discrepancy_reason"] == "none"
    assert r["ap_consistency_status"] == "ok"
    assert r["max_abs_rank_ic_diff"] < 1e-6

    ap_bad = dict(ap_ic, **{"2024-01-04": 0.55})
    for reason in ("none", "unexplained", None):
        rb = compare_rank_ic_series(self_ic, ap_bad, discrepancy_reason=reason)
        assert rb["mismatch_flag"] is True
        assert rb["ap_consistency_status"] == "warning_unexplained"
    for reason in ("suspension_or_nan_drop_rule", "rank_tie_method", "universe_membership_diff", "ap_price_grid_shift"):
        rb = compare_rank_ic_series(self_ic, ap_bad, discrepancy_reason=reason)
        assert rb["mismatch_flag"] is True and rb["ap_consistency_status"] == "ok"


# ------------------------------------------------------------- preflight & locks


def _bridge_call(task, panel, out_dir, venv, site, **kw):
    params = {
        "out_dir": out_dir,
        "ap_venv": venv,
        "source_override": str(site),
        "allow_source_override": True,
    }
    params.update(kw)
    return run_ap_ic_only_bridge(task, panel, **params)


def test_lock_mismatch_never_degrades_and_source_override_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch, dist_commit="0" * 40)
    dates = _weekdays(30)
    codes = ["600000", "000001", "300001"]
    panel = _make_panel(dates, codes)
    task = _base_task(dates, codes)

    with pytest.raises(FactorCliError) as e1:
        _bridge_call(task, panel, tmp_path / "out1", venv, site)
    assert e1.value.error_kind == "ap_commit_mismatch" and e1.value.exit_code == 1

    # editable 安装也不符合非 editable 契约
    venv2, site2 = _write_fake_ap_env(
        tmp_path / "ed", monkeypatch, dist_commit=PIN_COMMIT, editable=True
    )
    with pytest.raises(FactorCliError) as e2:
        _bridge_call(task, panel, tmp_path / "out_ed", venv2, site2)
    assert e2.value.error_kind == "ap_commit_mismatch" and e2.value.exit_code == 1

    # requirements_lock_sha256 篡改 → ap_lock_invalid exit 1
    bad_lock = dict(load_ap_lock(), requirements_lock_sha256="f" * 64)
    with pytest.raises(FactorCliError) as e3:
        run_ap_ic_only_bridge(
            task,
            panel,
            out_dir=tmp_path / "out3",
            ap_venv=venv,
            lock=bad_lock,
            source_override=str(site),
            allow_source_override=True,
        )
    assert e3.value.error_kind == "ap_lock_invalid" and e3.value.exit_code == 1

    # 未显式允许 source_override → exit 2
    venv_ok, site_ok = _write_fake_ap_env(tmp_path / "ok", monkeypatch)
    with pytest.raises(FactorCliError) as e4:
        run_ap_ic_only_bridge(
            task,
            panel,
            out_dir=tmp_path / "out4",
            ap_venv=venv_ok,
            source_override=str(site_ok),
            allow_source_override=False,
        )
    assert e4.value.exit_code == 2

    # 显式允许 → 非空 ap_source_override 且 formal_acceptance_eligible=False
    res = run_ap_ic_only_bridge(
        task,
        panel,
        out_dir=tmp_path / "out5",
        ap_venv=venv_ok,
        source_override=str(site_ok),
        allow_source_override=True,
    )
    assert res["status"] == "ok"
    assert isinstance(res["ap_source_override"], str) and res["ap_source_override"]
    assert res["formal_acceptance_eligible"] is False


# ------------------------------------------------------------------- bridge E2E


def test_e2_ic_only_end_to_end_self_rankic_match_and_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    dates = _weekdays(32)
    codes = ["600000", "000001", "300001", "600519", "000002"]
    panel = _make_panel(dates, codes, inject_nan=True)
    task = _base_task(dates, codes)
    task["compare_self_rank_ic"] = True
    task["rebalance_phase_anchor_date"] = task["signal_start"]
    out_dir = tmp_path / "bridge_out"
    work_dir = tmp_path / "bridge_work"

    res = _bridge_call(task, panel, out_dir, venv, site, work_dir=work_dir)
    assert res["status"] == "ok"
    assert res["degradation_kind"] is None and res["skipped_reason"] is None
    assert res["bridge_ic_entry_mode"] == "public_batch_api"
    assert res["t_stat_method"] == "ttest_1samp_no_nw"
    assert res["ir_definition"] == "mean/std_unannualized"
    assert res["std_ddof"] == 1
    assert res["label_semantics"]
    assert res["alphapurify_lock"]["commit_sha"] == PIN_COMMIT
    assert res["ap_consistency_status"] == "ok"
    assert (work_dir / "ap_ic_worker.py").is_file()
    assert (work_dir / "task.json").is_file()

    trace_events = [
        json.loads(line) for line in (tmp_path / "fake_ap_trace.jsonl").read_text().splitlines()
    ]
    assert sum(1 for e in trace_events if e["event"] == "calc_stats_for_horizons") == 2
    assert not any(e["event"] == "calc_stats_for_horizon" for e in trace_events)
    assert not any(e["event"] == "run_forbidden" for e in trace_events)
    assert not list(out_dir.rglob("*.html"))

    sig_s = datetime.fromisoformat(task["signal_start"])
    sig_e = datetime.fromisoformat(task["signal_end"])
    for fname in ("alpha_a", "alpha_b"):
        f_res = res["factors"][fname]
        assert f_res["status"] == "ok"
        for h in ("1", "3"):
            h_res = f_res["horizons"][h]
            ic_path = Path(h_res["files"]["signal_ic_parquet"])
            assert ic_path.is_file()
            idf = pl.read_parquet(ic_path)
            assert idf["ic"].null_count() == 0 and idf["ic"].is_nan().sum() == 0
            assert idf["signal_date"].min() >= sig_s and idf["signal_date"].max() <= sig_e
            assert "return_start_date" in idf.columns
            # signal_date < return_start_date（open fac_shift=1 时信号日为收益起点前一交易日）
            assert all(s < r for s, r in zip(idf["signal_date"], idf["return_start_date"]))
            skeys = h_res["summary"]
            assert "ap_rank_ic_mean" in skeys and "ap_rank_ic_std" in skeys
            assert "mean_ic" not in skeys
            comp = h_res["rank_ic_comparison"]
            assert comp["common_dates"] >= 5
            assert comp["max_abs_rank_ic_diff"] < 1e-9, comp
            assert comp["mismatch_flag"] is False and comp["discrepancy_reason"] == "none"
            assert "t_stat_method" in h_res and h_res["t_stat_method"] == "ttest_1samp_no_nw"
            assert "autocorr" in h_res
            stats_p = Path(h_res["files"]["stats_json"])
            assert stats_p.is_file()
            st_obj = json.loads(stats_p.read_text(encoding="utf-8"))
            assert st_obj["t_stat_method"] == "ttest_1samp_no_nw"
            assert st_obj["ir_definition"] == "mean/std_unannualized" and st_obj["std_ddof"] == 1


def test_fallback_loop_entry_mode_used_without_e2_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    lock = load_ap_lock()
    caps = dict(lock["capabilities"], E2=False)
    lock2 = dict(lock, capabilities=caps)

    dates = _weekdays(30)
    codes = ["600000", "000001", "300001", "600519"]
    panel = _make_panel(dates, codes)
    task = _base_task(dates, codes)
    task["compare_self_rank_ic"] = True
    task["factors"] = ["alpha_a"]

    res = run_ap_ic_only_bridge(
        task,
        panel,
        out_dir=tmp_path / "loop_out",
        ap_venv=venv,
        lock=lock2,
        source_override=str(site),
        allow_source_override=True,
    )
    assert res["status"] == "ok"
    assert res["bridge_ic_entry_mode"] == "calc_stats_for_horizon_loop"
    events = [
        json.loads(line) for line in (tmp_path / "fake_ap_trace.jsonl").read_text().splitlines()
    ]
    assert not any(e["event"] == "calc_stats_for_horizons" for e in events)
    loop_calls = [e for e in events if e["event"] == "calc_stats_for_horizon"]
    assert len(loop_calls) == len(task["horizons"])
    assert all(Path(e["arrow_path"]).suffix == ".arrow" for e in loop_calls)
    comp = res["factors"]["alpha_a"]["horizons"]["1"]["rank_ic_comparison"]
    assert comp["max_abs_rank_ic_diff"] < 1e-9 and comp["mismatch_flag"] is False


def test_timeout_kills_process_group_and_degrades_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    dates = _weekdays(30)
    codes = ["600000", "000001", "300001"]
    panel = _make_panel(dates, codes)
    task = _base_task(dates, codes)
    task["per_factor_timeout_seconds"] = 0.6
    task["batch_timeout_cap_seconds"] = 2.0
    pid_file = tmp_path / "grandchild.pid"
    monkeypatch.setenv("FAKE_AP_BEHAVIOR", "timeout_sleep")
    monkeypatch.setenv("FAKE_AP_GRANDCHILD_PID_FILE", str(pid_file))

    t0 = time.monotonic()
    res = _bridge_call(task, panel, tmp_path / "timeout_out", venv, site)
    elapsed = time.monotonic() - t0
    assert elapsed < 12.0
    assert res["status"] != "ok"
    assert res["degradation_kind"] == "ap_ic_only_timeout"
    assert res["degradation_kind"] in DEGRADATION_KINDS
    assert res["skipped_reason"] and res["ap_consistency_status"] == "not_run"
    assert res["formal_acceptance_eligible"] is False

    assert pid_file.is_file(), "fake worker 应已 spawn 孙进程"
    gpid = int(pid_file.read_text().strip())
    deadline = time.monotonic() + 3.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(gpid, 0)
        except ProcessLookupError:
            alive = False
            break
        except PermissionError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive, f"超时 killpg 后孙进程 {gpid} 仍存活"


def test_nonzero_exit_and_missing_venv_degrade_aux_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    dates = _weekdays(30)
    codes = ["600000", "000001", "300001"]
    panel = _make_panel(dates, codes)
    task = _base_task(dates, codes)

    monkeypatch.setenv("FAKE_AP_BEHAVIOR", "crash_nonzero")
    # crash_nonzero 在 fake 中未定义时按未知行为正常跑——直接在 fake FA 里补一个分支测试：
    # 用 monkeypatch 改写 fake FA 源文件注入崩溃分支
    fa_path = site / "alphapurify" / "FactorAnalyzer.py"
    txt = fa_path.read_text()
    marker = '        if behavior == "timeout_sleep":'
    inject = (
        '        if behavior == "crash_nonzero":\n'
        '            raise RuntimeError("boom non-zero simulated")\n'
    )
    fa_path.write_text(txt.replace(marker, inject + marker), encoding="utf-8")

    res = _bridge_call(task, panel, tmp_path / "crash_out", venv, site)
    assert res["status"] != "ok"
    assert res["degradation_kind"] == "ap_ic_only_unavailable"
    assert res["degradation_kind"] in DEGRADATION_KINDS
    assert res["returncode"] != 0
    assert res["skipped_reason"] and "boom non-zero" in str(res.get("stderr_tail", "")) + str(res["skipped_reason"])
    assert res["ap_consistency_status"] == "not_run"

    # 不存在的 venv python → 降级 ap_ic_only_unavailable，不抛异常
    res2 = run_ap_ic_only_bridge(
        task,
        panel,
        out_dir=tmp_path / "missing_venv_out",
        ap_venv=tmp_path / "nonexistent_venv",
        lock_path=LOCK_JSON,
    )
    assert res2["degradation_kind"] == "ap_ic_only_unavailable"
    assert res2["skipped_reason"]


def test_worker_own_direct_url_guard_rejects_mismatch_exit1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    dates = _weekdays(30)
    codes = ["600000", "000001", "300001"]
    panel = _make_panel(dates, codes)
    task = _base_task(dates, codes)
    work = tmp_path / "w_direct"
    out_dir = tmp_path / "w_direct_out"
    work.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    built = build_complete_grid_panel(
        panel,
        trade_dates=dates,
        universe_codes=codes,
        signal_start=task["signal_start"],
        signal_end=task["signal_end"],
        price_col="open",
        execution_lag_open_bars=1,
        horizons=tuple(task["horizons"]),
    )
    panel_pq = work / "input_panel.parquet"
    built.frame.write_parquet(panel_pq)
    worker_task = {
        "panel_parquet": str(panel_pq),
        "out_dir": str(out_dir),
        "work_tmp_dir": str(work / "wtmp"),
        "factors": [{"name": "alpha_a", "column": "alpha_a"}],
        "horizons": [1],
        "price_col": "open",
        "fac_shift": 1,
        "bins": 5,
        "rebalance_periods": [2],
        "horizon_rolling_period": 20,
        "fees": {},
        "rank_ic": True,
        "entry_mode": "public_batch_api",
        "expected_commit_sha": "1" * 40,  # 故意错误
    }
    env = dict(os.environ, PYTHONPATH=str(site), PYTHONDONTWRITEBYTECODE="1")
    with pytest.raises(FactorCliError) as ei:
        run_worker_batch(
            work_dir=work,
            worker_task=worker_task,
            python_executable=venv / "bin" / "python",
            env=env,
            timeout_s=20.0,
        )
    assert ei.value.error_kind == "ap_commit_mismatch" and ei.value.exit_code == 1


# ---------------------------------------------------------------- static gates


def test_static_gates_no_main_import_ap_no_forbidden_tokens_clean_subprocess() -> None:
    mod_path = REPO_ROOT / "src" / "qstock_factor" / "research" / "ap_bridge.py"
    text = mod_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all("alphapurify" not in a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module and "alphapurify" in node.module)
    for bad in ("DataBase", "Exposures", "PureExposures", "PortfolioExposures", "syn_price"):
        assert bad not in text, bad
    assert "trace" not in text.lower().replace("retrace", "")  # 严格禁 trace 标记（含 trace 字样检查从简）

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            ("import sys, qstock_factor, qstock_factor.research.ap_bridge; "
            "assert 'alphapurify' not in sys.modules; "
            "print('ok')"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_heavy_nan_negative_control_without_fill_nan_row_preservation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2：大 NaN 面板正式双防线与自研一致；故意去掉防线（删缺因子行）负面对照复现偏差。"""
    venv, site = _write_fake_ap_env(tmp_path, monkeypatch)
    dates = _weekdays(32)
    codes = ["600000", "000001", "300001", "600519", "000002", "600036"]
    rng = np.random.default_rng(20261229)
    base = _make_panel(dates, codes)
    # 合成约 32% 的随机缺失（NaN/null）
    mask = rng.random(len(base)) < 0.32
    fac_a = np.where(mask, np.nan, base["alpha_a"].to_numpy())
    panel = base.with_columns(pl.Series("alpha_a", fac_a))
    task = _base_task(dates, codes)
    task["compare_self_rank_ic"] = True
    task["min_cross_section_n"] = 2
    task["factors"] = ["alpha_a"]

    good = _bridge_call(task, panel, tmp_path / "good_out", venv, site)
    assert good["status"] == "ok"
    for h in ("1", "3"):
        comp = good["factors"]["alpha_a"]["horizons"][h]["rank_ic_comparison"]
        assert comp["common_dates"] >= 3
        assert comp["max_abs_rank_ic_diff"] < 1e-9, comp
        assert comp["mismatch_flag"] is False

    bad = _bridge_call(
        task,
        panel,
        tmp_path / "bad_out",
        venv,
        site,
        unsafe_drop_nan_rows_for_test=True,
    )
    assert bad["formal_acceptance_eligible"] is False
    assert bad["negative_control_unsafe_drop_nan_rows"] is True
    mismatches = [
        bad["factors"]["alpha_a"]["horizons"][h]["rank_ic_comparison"]["mismatch_flag"]
        for h in ("1", "3")
    ]
    max_diffs = [
        bad["factors"]["alpha_a"]["horizons"][h]["rank_ic_comparison"]["max_abs_rank_ic_diff"]
        for h in ("1", "3")
    ]
    assert any(mismatches), bad["factors"]
    assert max(d for d in max_diffs if d is not None) > 1e-4


def test_setup_script_builds_in_temp_home_and_records_lock_sha(tmp_path: Path) -> None:
    """AC1：在临时 HOME（不传 --venv）跑真实安装脚本编排 + 自检，落盘 build record 与 lock sha。"""
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    req_lock = REPO_ROOT / "requirements" / "factor-research.lock"
    uv_log = tmp_path / "uv_calls.jsonl"

    wrapper_py = "#!" + sys.executable + "\n" + r'''import sys, pathlib
here = pathlib.Path(__file__).resolve()
venv = here.parent.parent
site = venv / "fake_site"
sys.path.insert(0, str(site))
sys.version_info = (3, 11, 15, "final", 0)
import importlib.metadata as md
class _Dist:
    def __init__(self, root): self._root = root
    def read_text(self, name):
        p = self._root / name
        return p.read_text(encoding="utf-8") if p.is_file() else None
def _dist(name):
    infos = sorted(site.glob("*.dist-info"))
    if not infos: raise md.PackageNotFoundError(name)
    return _Dist(infos[0])
pins = {}
for line in pathlib.Path(__REQ_LOCK__).read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "==" in line:
        k, v = line.split("==", 1); pins[k.strip().lower()] = v.strip()
def _ver(name):
    v = pins.get(name.lower())
    if v is None: raise md.PackageNotFoundError(name)
    return v
md.distribution = _dist
md.version = _ver
argv = sys.argv[1:]
if argv and argv[0] == "-B": argv = argv[1:]
script = argv[0]
sys.argv = [script] + argv[1:]
g = {"__name__": "__main__", "__file__": script}
exec(compile(open(script, encoding="utf-8").read(), script, "exec"), g, g)
'''.replace("__REQ_LOCK__", repr(str(req_lock)))

    fake_uv_src = (
        "#!" + sys.executable + "\n"
        + '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_UV_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
if args[0] == "venv":
    venv = Path(args[-1])
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    (venv / "fake_site").mkdir(parents=True, exist_ok=True)
    py = venv / "bin" / "python"
    py.write_text(__WRAPPER__, encoding="utf-8")
    py.chmod(0o755)
elif args[0] == "pip" and "--no-deps" in args:
    venv = Path(args[args.index("--python") + 1]).parent.parent
    site = venv / "fake_site"
    pkg = site / "alphapurify"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("from .FactorAnalyzer import FactorAnalyzer\\n", encoding="utf-8")
    (pkg / "FactorAnalyzer.py").write_text(__FAKE_FA__, encoding="utf-8")
    info = site / "alphapurify-0.1.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "direct_url.json").write_text(json.dumps({
        "url": "https://github.com/daanZao/AlphaPurify",
        "vcs_info": {"vcs": "git", "commit_id": "__PIN__"},
        "dir_info": {},
    }), encoding="utf-8")
else:
    pass
'''
    ).replace("__WRAPPER__", repr(wrapper_py)).replace("__FAKE_FA__", repr(FAKE_AP_FA)).replace("__PIN__", PIN_COMMIT)

    uv_file = fake_bin / "uv"
    uv_file.write_text(fake_uv_src, encoding="utf-8")
    uv_file.chmod(0o755)

    env = dict(os.environ)
    env["HOME"] = str(tmp_path / "home")
    env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
    env["FAKE_UV_LOG"] = str(uv_log)
    script = REPO_ROOT / "scripts" / "setup_factor_research_env.py"
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + "\n" + proc.stdout
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    expected_sha = requirements_lock_sha256()
    assert out["ok"] is True and out["requirements_lock_sha256"] == expected_sha
    venv_expected = Path(env["HOME"]) / ".venvs" / "qstock-factor-research"
    assert Path(out["venv"]) == venv_expected
    rec = json.loads(Path(out["build_record_path"]).read_text(encoding="utf-8"))
    assert rec["requirements_lock_sha256"] == expected_sha and rec["commit_sha"] == PIN_COMMIT
    calls = [json.loads(line) for line in uv_log.read_text(encoding="utf-8").splitlines()]
    assert [c[0] for c in calls] == ["venv", "pip", "pip"]
    assert "--no-deps" in calls[2] and calls[2][-1].endswith("@" + PIN_COMMIT)


def test_docs_and_requirements_referenced_in_knowledge_graph() -> None:
    kg = (REPO_ROOT / "docs" / "knowledge-graph.md").read_text(encoding="utf-8")
    assert "ap_bridge.py" in kg
    assert "factor-research.lock" in kg
    assert "setup_factor_research_env.py" in kg
