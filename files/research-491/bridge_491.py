"""Research #491 helpers: AP main-engine safe bridge skeletons (verified on 200da84).

Pure research code; never writes to the repo's business packages.
Run with PYTHONDONTWRITEBYTECODE=1 (or python -B) inside the isolated venv.
"""

from __future__ import annotations

import contextlib
import time
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
import pyarrow as pa
import plotly.io as pio

from alphapurify.FactorAnalyzer import FactorAnalyzer, _load_worker_df

# AP attribute names populated by run() (in exact 19-tuple order).
STAT_ATTR_NAMES = (
    "returns_dict",
    "indus_returns_dict",
    "ls_turnovers_dict",
    "ics_dict",
    "ls_stats_panel",
    "l_stats_panel",
    "s_stats_panel",
    "ic_stats_panel",
    "ls_monthly_panel",
    "l_monthly_panel",
    "s_monthly_panel",
    "ic_monthly_panel",
    "mean_returns_dict",
    "mean_ics_dict",
    "mean_ic_autocorrs_dict",
    "ic_indus_contribs_dict",
    "agg_dfs_dict",
    "heatmap_calendar_dfs_dict",
    "heatmap_calendar_s_dfs_dict",
)

# The four HTML sheets required by #491 (in issue-listed order).
SHEETS = (
    ("ic", "create_single_fac_ic_sheet"),
    ("long_short", "create_long_short_return_sheet"),
    ("long", "create_long_return_sheet"),
    ("short", "create_short_return_sheet"),
)


def write_base_df_arrow(base_df: pl.DataFrame, trade_date_col: str, path: str) -> None:
    df = base_df.clone().with_columns(pl.col(trade_date_col).cast(pl.Datetime))
    table = df.to_arrow()
    with pa.OSFile(path, "wb") as sink:
        writer = pa.RecordBatchFileWriter(sink, table.schema)
        writer.write_table(table)
        writer.close()


@contextlib.contextmanager
def block_plotly_show():
    """100% in-process interception of fig.show() -> plotly.io.show (plotly 5.24.1).

    BaseFigure.show does `import plotly.io as pio; return pio.show(...)` at call
    time, so replacing the attribute on the plotly.io module intercepts every
    Figure.show call in this process and returns None without opening browsers
    or rendering notebooks. Yields a dict with `calls` count (calls made by AP).
    """
    state = {"calls": 0}

    def _blocked(*args, **kwargs):
        state["calls"] += 1
        return None

    orig = pio.show
    pio.show = _blocked
    try:
        yield state
    finally:
        pio.show = orig


def assemble_stats_dict_from_serial(fa: FactorAnalyzer, periods, horizons) -> tuple[dict, dict]:
    """Path (b): explicit serial calls, bypassing run() AND run_stats_parallel().

    Produces a dict of all 19 run() attributes with identical shapes/keys as
    run_stats_parallel(), using only public instance methods.
    """
    t0 = time.perf_counter()
    horizons_res = fa.calc_stats_for_horizons(horizons=list(horizons)) if len(horizons) else {}
    t_ic = time.perf_counter() - t0

    t1 = time.perf_counter()
    results = []
    with tempfile.TemporaryDirectory(prefix="ap491_serial_") as tmp_dir:
        base_df_path = str(Path(tmp_dir) / "base_df.arrow")
        write_base_df_arrow(fa.base_df, fa.trade_date_col, base_df_path)
        for p in periods:
            results.append(fa.calc_stats_for_period((p, base_df_path)))
    t_period = time.perf_counter() - t1
    _load_worker_df.cache_clear()

    if results:
        stats_df_ls = pd.DataFrame([{"period": r[0], **r[1]} for r in results])
        stats_df_l = pd.DataFrame([{"period": r[0], **r[6]} for r in results])
        stats_df_s = pd.DataFrame([{"period": r[0], **r[8]} for r in results])
        ls_rets = {r[0]: r[2].to_pandas() for r in results}
        # calc_stats_for_period 14-tuple (:1327):
        # 0:period, 1:stats_ls, 2:ls, 3:mean_ret, 4:monthly_ls, 5:monthly_l, 6:stats_l,
        # 7:monthly_s, 8:stats_s, 9:df_indus, 10:avg_turnover_ls, 11:df_agg,
        # 12:heatmap_l, 13:heatmap_s
        ls_turnovers = {r[0]: r[10] for r in results}
        mean_rets = {r[0]: r[3] for r in results}
        indus_rets = {r[0]: r[9].to_pandas() for r in results}
        agg_dfs = {r[0]: r[11].to_pandas() for r in results}
        heatmap_ls = {r[0]: r[12] for r in results}
        heatmap_ss = {r[0]: r[13] for r in results}
    else:
        stats_df_ls = stats_df_l = stats_df_s = pd.DataFrame()
        ls_rets = ls_turnovers = mean_rets = indus_rets = agg_dfs = {}
        heatmap_ls = heatmap_ss = {}

    monthly_ls_list = [
        r[4].with_columns(pl.lit(r[0]).alias("period")) for r in results if r[4].height > 0
    ]
    monthly_l_list = [
        r[5].with_columns(pl.lit(r[0]).alias("period")) for r in results if r[5].height > 0
    ]
    monthly_s_list = [
        r[7].with_columns(pl.lit(r[0]).alias("period")) for r in results if r[7].height > 0
    ]
    monthly_pivot_ls = (
        pl.concat(monthly_ls_list).to_pandas().pivot(index="agg_date", columns="period", values="ret_net_ls_agg").sort_index()
        if monthly_ls_list else pd.DataFrame()
    )
    monthly_pivot_l = (
        pl.concat(monthly_l_list).to_pandas().pivot(index="agg_date", columns="period", values="ret_net_qt_agg").sort_index()
        if monthly_l_list else pd.DataFrame()
    )
    monthly_pivot_s = (
        pl.concat(monthly_s_list).to_pandas().pivot(index="agg_date", columns="period", values="ret_net_s_qb_agg").sort_index()
        if monthly_s_list else pd.DataFrame()
    )

    ic_list = list(horizons_res.items())
    ic_dfs = {h: tup[1].to_pandas() for h, tup in ic_list}
    mean_ics = {h: tup[2] for h, tup in ic_list}
    # calc_stats_for_horizon 7-tuple (:1499):
    # 0:period, 1:df, 2:mean_ic, 3:ic_panal, 4:mean_ic_autocorr, 5:monthly_ic_cum, 6:industry_contrib
    mean_ic_autocorrs = {h: tup[4] for h, tup in ic_list}
    ic_panal = pd.DataFrame([{"period": h, **tup[3]} for h, tup in ic_list])
    monthly_ic_list = [
        tup[5].with_columns(pl.lit(h).alias("period"))
        for h, tup in ic_list
        if isinstance(tup[5], pl.DataFrame) and tup[5].height > 0
    ]
    monthly_pivot_ic = (
        pl.concat(monthly_ic_list).to_pandas().pivot(index="agg_date", columns="period", values="monthly_ic_sum").sort_index()
        if monthly_ic_list else pd.DataFrame()
    )
    ic_indus_contribs = {h: tup[6].to_pandas() for h, tup in ic_list}

    return {
        "returns_dict": ls_rets,
        "indus_returns_dict": indus_rets,
        "ls_turnovers_dict": ls_turnovers,
        "ics_dict": ic_dfs,
        "ls_stats_panel": stats_df_ls,
        "l_stats_panel": stats_df_l,
        "s_stats_panel": stats_df_s,
        "ic_stats_panel": ic_panal,
        "ls_monthly_panel": monthly_pivot_ls.T,
        "l_monthly_panel": monthly_pivot_l.T,
        "s_monthly_panel": monthly_pivot_s.T,
        "ic_monthly_panel": monthly_pivot_ic.T,
        "mean_returns_dict": mean_rets,
        "mean_ics_dict": mean_ics,
        "mean_ic_autocorrs_dict": mean_ic_autocorrs,
        "ic_indus_contribs_dict": ic_indus_contribs,
        "agg_dfs_dict": agg_dfs,
        "heatmap_calendar_dfs_dict": heatmap_ls,
        "heatmap_calendar_s_dfs_dict": heatmap_ss,
    }, {"ic_sec": t_ic, "period_sec": t_period}


def make_factor_analyzer(
    panel: pl.DataFrame | pd.DataFrame,
    factor_col: str = "factor",
    price_col: str = "open",
    trade_date_col: str = "trade_date",
    symbol_col: str = "symbol",
    research_cfg: dict | None = None,
    analysis_cfg: dict | None = None,
) -> FactorAnalyzer:
    rcfg = {
        "rebalance_periods": (2, 5),
        "return_horizons": (1, 5),
        "bins": 5,
        "fac_shift": 1,
        "base_rate": 0.0,
        "fee_rate": 0.0003,
        "slippage_rate": 0.001,
        "tax_rate": 0.0,
        "tax_rate_direction": "sell",
    }
    if research_cfg:
        rcfg.update(research_cfg)
    acfg = {"rank_ic": True, "agg_freq": None, "group_by": None, "max_workers": 1}
    if analysis_cfg:
        acfg.update(analysis_cfg)
    return FactorAnalyzer(
        base_df=panel,
        trade_date_col=trade_date_col,
        symbol_col=symbol_col,
        price_col=price_col,
        factor_name=factor_col,
        research_cfg=rcfg,
        analysis_cfg=acfg,
    )


def write_four_sheets(fa: FactorAnalyzer, out_dir: Path, include_plotlyjs="inline", staticPlot: bool = False):
    """Call the 4 AP sheet methods with return_fig=True under plotly.io.show block."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    with block_plotly_show() as show_state:
        for stem, method_name in SHEETS:
            method = getattr(fa, method_name)
            t0 = time.perf_counter()
            fig = method(staticPlot=staticPlot, return_fig=True)
            t_call = time.perf_counter() - t0
            assert fig is not None, f"{method_name} returned None"
            t1 = time.perf_counter()
            out_path = out_dir / f"{stem}.html"
            fig.write_html(str(out_path), include_plotlyjs=include_plotlyjs, full_html=True)
            t_write = time.perf_counter() - t1
            rows.append({
                "method": method_name,
                "path": str(out_path),
                "bytes": out_path.stat().st_size,
                "fig_type": type(fig).__name__,
                "n_traces": len(fig.data),
                "call_sec": t_call,
                "write_sec": t_write,
            })
    return rows, show_state["calls"]


def make_index_html(html_dir: Path, sheets=("ic", "long_short", "long", "short")):
    html_dir = Path(html_dir)
    links = "\n".join(f'<li><a href="{s}.html">{s}.html</a></li>' for s in sheets)
    text = f"<!doctype html>\n<html><body><ul>\n{links}\n</ul></body></html>\n"
    out = html_dir / "index.html"
    out.write_text(text, encoding="utf-8")
    return out, out.stat().st_size
