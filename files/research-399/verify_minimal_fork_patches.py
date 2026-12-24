"""验证本报告 §7 推荐的最小 fork 补丁清单（不修改 AlphaPurify 原仓库！）。

做法：把 $AP_SRC/alphapurify 复制到系统临时目录（或 PROBE_OUT）下的临时文件夹，只在这份临时副本上
应用补丁字符串（每处替换断言恰好匹配 1 次），然后切 sys.path 与 AP_SRC 导入副本运行手算对拍与 bug 回归测试，
最后 shutil.rmtree 清理临时副本。

运行（外部任意工作目录）：
    PYTHONDONTWRITEBYTECODE=1 AP_SRC=/path/to/AlphaPurify PROBE_OUT=/path/to/out \
        /path/to/venv/bin/python verify_minimal_fork_patches.py
"""
import sys
sys.dont_write_bytecode = True

import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile

AP_SRC = os.environ.get("AP_SRC", "/Users/noasasme/Documents/workspace/github/AlphaPurify")
OUT_BASE = os.environ.get("PROBE_OUT", tempfile.gettempdir())
os.makedirs(OUT_BASE, exist_ok=True)
tmp_root = tempfile.mkdtemp(prefix="ap399_patch_verify_", dir=OUT_BASE)
pkg_dir = os.path.join(tmp_root, "alphapurify")

# 原仓库绝对不被写入：把 sys.dont_write_bytecode 保持 True
shutil.copytree(os.path.join(AP_SRC, "alphapurify"), pkg_dir)


def apply_patches(py_path: str):
    s = open(py_path, encoding="utf-8").read()

    def rep1(old, new):
        nonlocal s
        assert s.count(old) == 1, f"expected unique match, got {s.count(old)} for: {old[:80]}"
        s = s.replace(old, new, 1)

    # [必打 P0-1a] ResearchConfig 默认值去尾随逗号（FactorAnalyzer.py:22-26）
    rep1(
        "    base_rate: float = 0.02,\n"
        "    fee_rate: float = 0.0003,\n"
        "    slippage_rate: float = 0.001,\n"
        "    tax_rate:float = 0.0,\n"
        "    tax_rate_direction: str = \"sell\",",
        "    base_rate: float = 0.02\n"
        "    fee_rate: float = 0.0003\n"
        "    slippage_rate: float = 0.001\n"
        "    tax_rate: float = 0.0\n"
        "    tax_rate_direction: str = \"sell\"",
    )

    # [必打 P0-1b] __init__ 标量/tuple 兼容解包（FactorAnalyzer.py:192-199）
    rep1(
        "        self.base_rate =  self.research_cfg.base_rate[0]\n"
        "        self.overnight = self.research_cfg.overnight\n"
        "        self.bins = self.research_cfg.bins\n"
        "        self.fac_shift = self.research_cfg.fac_shift\n"
        "        self.fee_rate = self.research_cfg.fee_rate[0]\n"
        "        self.slippage_rate = self.research_cfg.slippage_rate[0]\n"
        "        self.tax_rate = self.research_cfg.tax_rate[0]\n"
        "        self.tax_rate_direction = self.research_cfg.tax_rate_direction[0]",
        "        _one = lambda v: v[0] if isinstance(v, (tuple, list)) else v\n"
        "        self.base_rate = _one(self.research_cfg.base_rate)\n"
        "        self.overnight = self.research_cfg.overnight\n"
        "        self.bins = self.research_cfg.bins\n"
        "        self.fac_shift = self.research_cfg.fac_shift\n"
        "        self.fee_rate = _one(self.research_cfg.fee_rate)\n"
        "        self.slippage_rate = _one(self.research_cfg.slippage_rate)\n"
        "        self.tax_rate = _one(self.research_cfg.tax_rate)\n"
        "        self.tax_rate_direction = _one(self.research_cfg.tax_rate_direction)",
    )

    # [必打 P0-2] calc_stats_for_period 三处 PL 除零/None 保护（:1080/:1230/:1269）及三处负净值 ann_ret 保护（:1081/:1231/:1270）
    for pl_line, mr_var in [
        ("        PL = mean_ret / mean_loss\n", "mean_ret"),
        ("        PL = mean_ret_l / mean_loss\n", "mean_ret_l"),
        ("        PL = mean_ret_s / mean_loss\n", "mean_ret_s"),
    ]:
        old = pl_line + "        ann_ret = cum_nv[-1]** (365.25 / self.days) - 1"
        new = (
            pl_line.replace(pl_line.strip(), f"PL = ({mr_var} / mean_loss) if (mean_loss is not None and mean_loss != 0) else np.nan")
            + "\n        ann_ret = (cum_nv[-1] ** (365.25 / self.days) - 1) if (cum_nv is not None and len(cum_nv) > 0 and cum_nv[-1] > 0 and self.days > 0) else np.nan"
        )
        rep1(old, new)

    # [推荐 P1-1] returns_dict 末行标签 NaT 修复（:1062-1064）；用 replace_strict 以同时兼容 polars 1.x/2.x
    rep1(
        "        df_result = df_result.with_columns(\n"
        "            pl.col(self.trade_date_col).shift(-1) \n"
        "        )\n"
        "        \n"
        "        if df_result.height == 0:",
        "        _pd_dates = self.base_df.select(pl.col(self.trade_date_col)).unique().sort(self.trade_date_col)[self.trade_date_col].to_list()\n"
        "        _next_map = {_pd_dates[i]: _pd_dates[i + 1] for i in range(len(_pd_dates) - 1)}\n"
        "        df_result = df_result.with_columns(\n"
        "            pl.col(self.trade_date_col).replace_strict(_next_map, default=None).alias(self.trade_date_col)\n"
        "        ).filter(pl.col(self.trade_date_col).is_not_null())\n"
        "        \n"
        "        if df_result.height == 0:",
    )

    # [推荐 P1-2] 分箱前先剔除因子 null/NaN（calc_stats_for_period 行 538 后插入；避免 NaN 进最高分组、null 占坑错位分箱）
    rep1(
        "    def calc_stats_for_period(self,args):\n"
        "        period, base_df_path = args\n"
        "        ###########################################贴标签分箱\n"
        "        df = _load_worker_df(base_df_path).clone()",
        "    def calc_stats_for_period(self,args):\n"
        "        period, base_df_path = args\n"
        "        ###########################################贴标签分箱\n"
        "        df = _load_worker_df(base_df_path).clone().filter(\n"
        "            pl.col(self.factor_name).is_not_null() & ~pl.col(self.factor_name).is_nan()\n"
        "        )",
    )
    open(py_path, "w", encoding="utf-8").write(s)


def main():
    results = {}
    try:
        apply_patches(os.path.join(pkg_dir, "FactorAnalyzer.py"))
        os.environ["AP_SRC"] = tmp_root
        sys.path.insert(0, tmp_root)

        import plotly.io as pio
        pio.show = lambda *a, **k: None
        import pandas as pd
        import polars as pl
        import alphapurify
        from alphapurify import FactorAnalyzer, ResearchConfig

        assert alphapurify.__file__.startswith(tmp_root), alphapurify.__file__
        results["env"] = {"polars": pl.__version__, "pandas": pd.__version__, "python": sys.version.split()[0],
                          "patched_copy_file": alphapurify.__file__}

        # 加载同目录 probe_2 的纯 Python 手算函数（此时 probe_2 内的 AP_SRC 断言与 FactorAnalyzer 均指向临时补丁副本）
        probe2_path = Path(__file__).resolve().with_name("probe_2_t2_open_handcheck.py")
        spec = importlib.util.spec_from_file_location("probe2_for_patch_check", probe2_path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)

        # 1. 标量 float/str 配置与 tuple 配置均可构造并 run
        rc_scalar = ResearchConfig(rebalance_periods=(2,), return_horizons=(1, 2, 3, 4, 5), bins=3, fac_shift=1,
                                   base_rate=0.02, fee_rate=0.0, slippage_rate=0.0, tax_rate=0.0,
                                   tax_rate_direction="sell", overnight="on")
        fa_scalar = FactorAnalyzer(m.make_panel(), "trade_date", "symbol", "open", "f",
                                   research_cfg=rc_scalar, analysis_cfg={"rank_ic": True, "max_workers": 1})
        assert fa_scalar.tax_rate_direction == "sell" and fa_scalar.base_rate == 0.02
        fa_scalar.run()

        fa_tuple = m.make_fa(m.make_panel(), fac_shift=1, bins=3)
        fa_tuple.run()
        om, rm = m.maps_from_df(m.make_panel(), list(m.DATES))
        res_h, _ = m.hand_backtest(list(m.DATES), om, rm, 1, 3, 2, 0.0, 0.0, m.SYMS)

        for name, fa in (("scalar_cfg", fa_scalar), ("tuple_cfg", fa_tuple)):
            rd = fa.returns_dict[2]
            max_d = 0.0
            for i, hr in enumerate(res_h):
                for c in rd.columns:
                    if c == "trade_date":
                        continue
                    if c in hr:
                        max_d = max(max_d, abs(float(rd.iloc[i][c]) - float(hr[c])))
            last_label = pd.Timestamp(rd["trade_date"].iloc[-1]).strftime("%Y-%m-%d")
            results[f"handcheck_{name}"] = {"max_abs_diff_vs_pure_python": max_d, "rows": len(rd), "last_label": last_label}
            assert max_d < 1e-12 and last_label == "2026-01-23" and len(rd) == 13

        # 2. 三组全胜率样本（原代码分别在 1080 / 1230 / 1269 抛 TypeError）现在全部正常返回且 P/L 为 NaN
        def small_run(px_dict, f_dict):
            n = len(next(iter(px_dict.values())))
            dts = pd.date_range("2026-01-05", periods=n, freq="B")
            df = pd.DataFrame([{"trade_date": dt, "symbol": s, "p": px_dict[s][t], "f": f_dict[s][t]}
                               for s in px_dict for t, dt in enumerate(dts)])
            fa = FactorAnalyzer(df, "trade_date", "symbol", "p", "f",
                                research_cfg=dict(rebalance_periods=(1,), return_horizons=(1,), bins=4, fac_shift=None,
                                                  base_rate=0.02, fee_rate=0.0, slippage_rate=0.0, tax_rate=0.0, tax_rate_direction="sell"),
                                analysis_cfg={"rank_ic": False, "max_workers": 1})
            fa.run()
            return fa

        n_d = 20
        pxA = [100.0 * (1.03 ** t) for t in range(n_d)]
        pxB = [100.0 * (1.02 ** t) for t in range(n_d)]
        pxC = [100.0 * (1.01 ** t) for t in range(n_d)]
        pxD = [100.0 * (1.005 ** t) for t in range(n_d)]
        fa_ls = small_run({"A": pxA, "B": pxB, "C": pxC, "D": pxD}, {"A": [40.0]*n_d, "B": [30.0]*n_d, "C": [20.0]*n_d, "D": [10.0]*n_d})
        v = 100.0
        pxD2 = [v]
        for t in range(n_d - 1):
            v *= (1.03 if t % 2 == 0 else 0.98)
            pxD2.append(v)
        fa_l = small_run({"A": pxA, "B": pxB, "C": pxC, "D": pxD2}, {"A": [40.0]*n_d, "B": [30.0]*n_d, "C": [20.0]*n_d, "D": [10.0]*n_d})
        pxA3 = [100.0]
        for t in range(n_d - 1):
            pxA3.append(pxA3[-1] * (0.96 if t % 2 == 0 else 1.01))
        fa_s = small_run({"A": pxA3, "B": [100.0*(0.99**t) for t in range(n_d)], "C": [100.0*(0.985**t) for t in range(n_d)], "D": [100.0*(0.98**t) for t in range(n_d)]},
                         {"A": [40.0]*n_d, "B": [30.0]*n_d, "C": [20.0]*n_d, "D": [10.0]*n_d})
        assert fa_ls.ls_stats_panel["P/L"].isna().iloc[0]
        assert fa_l.l_stats_panel["P/L"].isna().iloc[0]
        assert fa_s.s_stats_panel["P/L"].isna().iloc[0]
        results["all_win_three_cases"] = "all 3 run() succeeded with P/L=NaN (no TypeError)"

        # 3. Polars NaN 因子不再混入顶分位
        df_nan = pl.from_pandas(m.make_panel()).with_columns(
            pl.when((pl.col("symbol") == "B") & (pl.col("trade_date") == m.DATES[4])).then(pl.lit(float("nan"))).otherwise(pl.col("f")).alias("f")
        )
        fa_nan = FactorAnalyzer(df_nan, "trade_date", "symbol", "open", "f",
                                research_cfg=dict(rebalance_periods=(2,), return_horizons=(1,), bins=3, fac_shift=1,
                                                  base_rate=0.02, fee_rate=0.0, slippage_rate=0.0, tax_rate=0.0, tax_rate_direction="sell", overnight="on"),
                                analysis_cfg={"rank_ic": True, "max_workers": 1})
        fa_nan.run()
        r3 = float(fa_nan.returns_dict[2].iloc[0]["ret_3"])
        assert abs(r3 - (-1.0 / 12.0)) < 1e-12
        results["polars_NaN_top_bin_blocked"] = True

        # 4. 字符串周期 ("W",) 下标签补丁同样无 NaT
        fa_w = FactorAnalyzer(m.make_panel(), "trade_date", "symbol", "open", "f",
                              research_cfg=dict(rebalance_periods=("W",), return_horizons=(1,), bins=3, fac_shift=1,
                                                base_rate=0.02, fee_rate=0.0, slippage_rate=0.0, tax_rate=0.0, tax_rate_direction="sell", overnight="on"),
                              analysis_cfg={"rank_ic": True, "max_workers": 1})
        fa_w.run()
        assert not fa_w.returns_dict["W"]["trade_date"].isna().any()
        results["string_period_W_no_NaT"] = True

        out_dir = os.environ.get("PROBE_OUT")
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "patch_verify_result.json"), "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2, ensure_ascii=False)
        print(json.dumps(results, indent=2, ensure_ascii=False))
        print("\n[verify_minimal_fork_patches] ALL ASSERTIONS PASSED (original repo untouched)")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
