"""统一截面报告期锚 `P_ref(t)` / `FY_ref(t)`（Spec 03 §5.1.4 item 5）。"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.financials import FinancialStatementIndex

VALID_ANCHOR_STRATEGIES = ("dominant_coverage", "statutory_deadline")


def statutory_anchor_pair(t: str) -> tuple[str, str]:
    """法定披露截止日参考锚：返回 `(statutory_P_ref, statutory_FY_ref)`。

    - `01-01`–`04-30` → 上年 `09-30`；`04-30` 后 → 当年 `03-31`；`08-31` 后 → `06-30`；`10-31` 后 → `09-30`。
    - 年度参考锚：`04-30` 及以前 `(Y-2)-12-31`，`04-30` 之后 `(Y-1)-12-31`。
    """
    y = int(t[:4])
    md = t[5:]
    if md <= "04-30":
        p = f"{y - 1}-09-30"
        fy = f"{y - 2}-12-31"
    elif md <= "08-31":
        p = f"{y}-03-31"
        fy = f"{y - 1}-12-31"
    elif md <= "10-31":
        p = f"{y}-06-30"
        fy = f"{y - 1}-12-31"
    else:
        p = f"{y}-09-30"
        fy = f"{y - 1}-12-31"
    return p, fy


def _quarter_candidates(max_date_iso: str, start_year: int = 2005) -> list[str]:
    out: list[str] = []
    end_y = int(max_date_iso[:4])
    for y in range(start_year, end_y + 1):
        for md in ("03-31", "06-30", "09-30", "12-31"):
            d = f"{y}-{md}"
            if d <= max_date_iso and d >= "2005-03-31":
                out.append(d)
    return out


def _annual_candidates(max_date_iso: str, start_year: int = 2004) -> list[str]:
    end_y = int(max_date_iso[:4])
    return [f"{y}-12-31" for y in range(start_year, end_y + 1) if f"{y}-12-31" <= max_date_iso]


def select_report_anchors(
    income: FinancialStatementIndex,
    trade_dates: Sequence[str],
    *,
    data: RiskMarketData | None = None,
    stock_codes: Sequence[str] | None = None,
    min_cov: float = 0.90,
    report_anchor_strategy: str = "dominant_coverage",
) -> list[dict[str, Any]]:
    """按交易日序列计算每日锚与审计字段（单调不回退，P_ref 与 FY_ref 独立计算）。"""
    if report_anchor_strategy not in VALID_ANCHOR_STRATEGIES:
        raise ValueError(f"unknown report_anchor_strategy: {report_anchor_strategy}")
    t_dates = [str(d)[:10] for d in trade_dates]
    if not t_dates:
        return []

    q_cands = _quarter_candidates(t_dates[-1])
    a_cands = _annual_candidates(t_dates[-1])

    # 预转整数 ordinal 序号，向量化覆盖计算（支撑全市场长历史）
    if data is not None:
        codes_axis = list(data.stock_codes)
    else:
        codes_axis = list(stock_codes) if stock_codes is not None else sorted(income.all_codes())
    code_pos = {c: i for i, c in enumerate(codes_axis)}

    def to_ord_array(amap: dict[str, str]) -> np.ndarray:
        arr = np.full(len(codes_axis), 99_999_999, dtype=np.int64)  # 大于一切 YYYYMMDD 整数序号
        for c, d in amap.items():
            j = code_pos.get(c)
            if j is not None:
                # 转为与 trade_dates 可比较的整数序号（YYYYMMDD 整数单调等价于日期序）
                arr[j] = int(d[:4]) * 10000 + int(d[5:7]) * 100 + int(d[8:10])
        return arr

    q_ord = {p: to_ord_array(income.first_visible_ann_map(p)) for p in q_cands}
    a_ord = {p: to_ord_array(income.first_visible_ann_map(p)) for p in a_cands}
    all_u_idx = np.arange(len(codes_axis), dtype=np.int64)

    prev_p: str | None = None
    prev_fy: str | None = None
    out: list[dict[str, Any]] = []

    for s, t in enumerate(t_dates):
        if data is not None:
            u_idx = np.flatnonzero(data.universe_mask(s))
        else:
            u_idx = all_u_idx
        n_u = int(u_idx.shape[0])
        t_ord = int(t[:4]) * 10000 + int(t[5:7]) * 100 + int(t[8:10])

        def cov_of(arr_ord: np.ndarray, _u_idx: np.ndarray = u_idx, _n_u: int = n_u, _t_ord: int = t_ord) -> float:
            if _n_u == 0:
                return 0.0
            return float(np.count_nonzero(arr_ord[_u_idx] <= _t_ord)) / float(_n_u)

        p_star_q: str | None = None
        p_star_cov = 0.0
        for p in q_cands:
            if p > t:
                break
            c = cov_of(q_ord[p])
            if c >= min_cov - 1e-12 and (p_star_q is None or p > p_star_q):
                p_star_q = p
                p_star_cov = c

        fy_star: str | None = None
        fy_star_cov = 0.0
        for p in a_cands:
            if p > t:
                break
            c = cov_of(a_ord[p])
            if c >= min_cov - 1e-12 and (fy_star is None or p > fy_star):
                fy_star = p
                fy_star_cov = c

        p_ref_dom: str | None = prev_p if (prev_p is not None and (p_star_q is None or prev_p > p_star_q)) else p_star_q
        fy_ref_dom: str | None = prev_fy if (prev_fy is not None and (fy_star is None or prev_fy > fy_star)) else fy_star

        prev_p = p_ref_dom
        prev_fy = fy_ref_dom

        st_p, st_fy = statutory_anchor_pair(t)
        p_use: str | None
        fy_use: str | None
        if report_anchor_strategy == "statutory_deadline":
            p_use, fy_use = st_p, st_fy
        else:
            p_use, fy_use = p_ref_dom, fy_ref_dom

        out.append({
            "trade_date": t,
            "P_ref": p_use,
            "FY_ref": fy_use,
            "P_ref_dominant": p_ref_dom,
            "FY_ref_dominant": fy_ref_dom,
            "P_star_q": p_star_q,
            "FY_star": fy_star,
            "P_ref_coverage": cov_of(q_ord[p_use]) if p_use in q_ord else 0.0,
            "FY_ref_coverage": cov_of(a_ord[fy_use]) if fy_use in a_ord else 0.0,
            "P_star_q_coverage": p_star_cov if p_star_q else 0.0,
            "FY_star_coverage": fy_star_cov if fy_star else 0.0,
            "statutory_P_ref": st_p,
            "statutory_FY_ref": st_fy,
            "n_universe": n_u,
        })
    return out
