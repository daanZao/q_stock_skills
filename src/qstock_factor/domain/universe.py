"""Universe 掩码与 39 列申万一级行业哑变量矩阵（Spec #459 §3.4，ADR 0043）。

- 沪深 A 股（代码 `6`/`0`/`3` 开头），显式排除北交所（`4`/`8`/`92`/`920` 前缀）与 B 股（`900`/`200`）等。
- `is_st == True` 剔除；停牌（`tradestatus == 0`，未提供 tradestatus 时按快照口径回退 `volume <= 0`）剔除；
  被剔除股票不进当日 `RANK` 分母、不 LOCF。
- 行业取 `source_system == "sw"` 且 `effective_date <= t` 的最新生效行（允许 `<2012` 回看行），
  同 `effective_date` 多码按 `board_code DESC`；`801890` 映射 `640000`，其余 `left(board_code,2)+'0000'`；
  仅无有效归属者 `UNKNOWN` 置 1；字典外非空 `level1_code` 立即 `ValueError` fail fast。
"""
from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .. import constants


@dataclass(frozen=True, slots=True)
class UniverseResult:
    mask: np.ndarray
    bj_excluded_count: int
    excluded_suspended_stock_days: int
    is_st_excluded_stock_days: int


@dataclass(frozen=True, slots=True)
class IndustryRecord:
    stock_code: str
    board_code: str | None
    effective_date: str
    source_system: str = "sw"


@dataclass(frozen=True, slots=True)
class IndustryAssignment:
    x_industry: np.ndarray
    level1_codes: np.ndarray


def bare_stock_code(stock_code: str) -> str:
    s = str(stock_code).strip().lower()
    if len(s) > 2 and s[:2] in ("sh", "sz", "bj") and s[2:].isdigit():
        s = s[2:]
    if "." in s:
        s = s.split(".")[0]
    if len(s) != 6 or not s.isdigit():
        raise ValueError(f"无法规范化为 6 位股票代码: {stock_code!r}")
    return s


def is_bse_code(stock_code: str) -> bool:
    b = bare_stock_code(stock_code)
    return b.startswith(("4", "8", "92"))


def is_hs_a_share_code(stock_code: str) -> bool:
    b = bare_stock_code(stock_code)
    if is_bse_code(b):
        return False
    return b.startswith(("6", "0", "3"))


def compute_universe_mask(
    stock_codes: Sequence[str],
    *,
    is_st: np.ndarray | None = None,
    tradestatus: np.ndarray | None = None,
    volume: np.ndarray | None = None,
    listed_mask: np.ndarray | None = None,
    n_rows: int | None = None,
) -> UniverseResult:
    N = len(stock_codes)
    sample = next((a for a in (is_st, tradestatus, volume, listed_mask) if a is not None), None)
    T = n_rows if n_rows is not None else (np.asarray(sample).shape[0] if sample is not None else 0)
    if T <= 0 or N <= 0:
        raise ValueError("universe 矩阵行列必须为正")

    a_cols = np.array([is_hs_a_share_code(c) for c in stock_codes], dtype=bool)
    bj_cols = np.array([is_bse_code(c) for c in stock_codes], dtype=bool)
    mask = np.tile(a_cols, (T, 1))

    st_arr = np.zeros((T, N), dtype=bool) if is_st is None else np.asarray(is_st, dtype=bool)
    is_st_excluded = int((mask & st_arr).sum())
    mask &= ~st_arr

    if tradestatus is not None:
        susp = np.asarray(tradestatus, dtype=np.float64) == 0.0
    elif volume is not None:
        susp = np.asarray(volume, dtype=np.float64) <= 0.0
    else:
        susp = np.zeros((T, N), dtype=bool)
    excluded_susp = int((mask & susp).sum())
    mask &= ~susp

    if listed_mask is not None:
        mask &= np.asarray(listed_mask, dtype=bool)

    return UniverseResult(
        mask=mask,
        bj_excluded_count=int(bj_cols.sum()),
        excluded_suspended_stock_days=excluded_susp,
        is_st_excluded_stock_days=is_st_excluded,
    )


def _norm_ymd(date_text: str) -> str:
    digits = "".join(ch for ch in str(date_text) if ch.isdigit())[:8]
    if len(digits) != 8:
        raise ValueError(f"非法日期格式: {date_text!r}")
    return digits


def compute_x_industry(
    trade_dates: Sequence[str],
    stock_codes: Sequence[str],
    industry_records: Sequence[IndustryRecord],
) -> IndustryAssignment:
    col_to_idx = {code: i for i, code in enumerate(constants.INDUSTRY_39)}
    unknown_idx = len(constants.INDUSTRY_39) - 1
    assert constants.INDUSTRY_39[unknown_idx] == "UNKNOWN"

    hist: dict[str, list[tuple[str, str]]] = {}
    for r in industry_records:
        if r.source_system != "sw":
            continue
        c6 = bare_stock_code(r.stock_code)
        bc = str(r.board_code or "").strip()
        if not bc:
            continue
        eff = _norm_ymd(r.effective_date)
        hist.setdefault(c6, []).append((eff, bc))
    for rows in hist.values():
        rows.sort(key=lambda item: (item[0], item[1]))

    T, N = len(trade_dates), len(stock_codes)
    level1_codes = np.full((T, N), "UNKNOWN", dtype="<U7")
    t_norm = [_norm_ymd(d) for d in trade_dates]
    c6_list = [bare_stock_code(c) for c in stock_codes]

    for j, c6 in enumerate(c6_list):
        rows = hist.get(c6, [])
        if not rows:
            continue
        effs = [e for e, _ in rows]
        for t, dt in enumerate(t_norm):
            # 二分找最后一个 effective_date <= t 的位置（允许早于 2012 的回看生效行）
            pos = bisect.bisect_right(effs, dt) - 1
            if pos < 0:
                continue
            eff_t = rows[pos][0]
            bc = max(b for e, b in rows if e == eff_t)  # 同生效日 board_code DESC
            if bc.startswith("801890"):
                level1 = "640000"
            else:
                level1 = bc[:2] + "0000"
            if level1 not in col_to_idx or level1 == "UNKNOWN":
                raise ValueError(
                    f"unknown level1 code {level1} derived from board_code {bc} for {c6} on {trade_dates[t]} (fail fast)"
                )
            level1_codes[t, j] = level1

    x = np.zeros((T, N, len(constants.INDUSTRY_39)), dtype=np.float64)
    for t in range(T):
        for j in range(N):
            x[t, j, col_to_idx[level1_codes[t, j]]] = 1.0
    return IndustryAssignment(x_industry=x, level1_codes=level1_codes)
