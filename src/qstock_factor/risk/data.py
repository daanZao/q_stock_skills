"""风险模型/派生输入预计算共享的行情、财报与参考数据容器（纯内存，零 IO 依赖语义）。"""
from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from qstock_factor.domain.universe import (
    IndustryRecord,
    bare_stock_code,
    is_hs_a_share_code,
)
from qstock_factor.risk.financials import FinancialStatementIndex, to_iso_date


def norm_index_code(code: Any) -> str:
    """`000905.SH` / `sh000905` / `000905` -> `000905`（6 位数字代码）。"""
    return bare_stock_code(str(code))


@dataclass
class RiskMarketData:
    """T6 计算引擎输入容器：所有数组首维为 `trade_dates`（升序 ISO），次维为 `stock_codes`。"""

    trade_dates: Sequence[str]
    stock_codes: Sequence[str]
    income: FinancialStatementIndex
    balancesheet: FinancialStatementIndex
    cashflow: FinancialStatementIndex
    close_raw: np.ndarray  # (T,N) 未复权收盘价（元）
    preclose_raw: np.ndarray  # (T,N) 前收盘价（元）
    tradestatus: np.ndarray  # (T,N) 1 正常交易 / 0 停牌
    total_mv_wan: np.ndarray  # (T,N) daily_basic 总市值（万元）
    daily_basic_present: np.ndarray | None = None  # (T,N) bool
    close_db: np.ndarray | None = None  # (T,N) daily_basic close（元）
    total_share_wan: np.ndarray | None = None  # (T,N) daily_basic total_share（万股）
    circ_mv_wan: np.ndarray | None = None  # (T,N) daily_basic circ_mv（万元）
    turn_pct: np.ndarray | None = None  # (T,N) 同源换手率百分数（如 2.0 表示 2%）
    turn_source: str = "snapshot_turn_pct"
    ret: np.ndarray | None = None  # 可选显式日简单收益率覆盖 (T,N)
    m_common: np.ndarray | None = None  # (T,N) 输入快照公共锚复权乘数 m_common（非布尔掩码！close_qfq = close_raw * m_common）
    u_mask: np.ndarray | None = None  # 可选 (T,N) bool 截面 U_t 覆盖；默认 = 当日已上市未摘牌沪深 A（非北交所，含 ST）
    is_st: np.ndarray | None = None  # (T,N)
    list_date_by_code: Mapping[str, str] | None = None
    delist_date_by_code: Mapping[str, str] = field(default_factory=dict)
    rf_daily: np.ndarray | None = None  # (T,) 日无风险利率小数（已 /365）
    rf_fallback_zero_by_day: np.ndarray | None = None  # (T,) bool
    rf_unit_assertion: str = "chinabond_y_1y_annual_decimal_divided_by_365"
    index_ret: Mapping[str, np.ndarray] = field(default_factory=dict)  # key 为 6 位指数代码
    beta_market_index_code: str = "000300"  # avail BETA 回归的市场指数代码（默认沪深300 000300）
    adj_factor: np.ndarray | None = None  # (T,N) 后复权因子
    total_shares_s: np.ndarray | None = None  # (T,N) 当日时点总股本（股）覆盖
    shares_change_events: Sequence[Mapping[str, Any]] = field(default_factory=tuple)  # total_shares 股
    industry_records: Sequence[IndustryRecord] = field(default_factory=tuple)
    index_weights: pl.DataFrame | None = None  # index_code(6位), trade_date(ISO), stock_code, weight(%)
    constituent_snapshots: Sequence[tuple[str, Sequence[str]]] = field(default_factory=tuple)
    version_observation_mode: str = "multi_version_f_ann_date"
    restatement_bias: str = "multi_version_pit_filtered"
    report_type_priority: tuple[str, ...] = ("1",)
    input_data_version: str = ""
    source_refs: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.trade_dates = tuple(to_iso_date(d) for d in self.trade_dates)
        self.stock_codes = tuple(bare_stock_code(c) for c in self.stock_codes)
        self.T = len(self.trade_dates)
        self.N = len(self.stock_codes)
        self._code_idx = {c: i for i, c in enumerate(self.stock_codes)}
        self._ret_cache: np.ndarray | None = None
        self._dirty_ret_count: int = 0
        self._shares_cache: np.ndarray | None = None
        self._first_listed_cache: np.ndarray | None = None

        for name in ("close_raw", "preclose_raw", "tradestatus", "total_mv_wan"):
            arr = getattr(self, name)
            if arr is None:
                setattr(self, name, np.full((self.T, self.N), np.nan, dtype=np.float64))
            else:
                setattr(self, name, np.asarray(arr, dtype=np.float64))
        for name in ("close_db", "total_share_wan", "circ_mv_wan", "turn_pct", "is_st"):
            arr = getattr(self, name)
            if arr is not None:
                setattr(self, name, np.asarray(arr, dtype=np.float64))
        if self.daily_basic_present is None:
            self.daily_basic_present = np.isfinite(self.total_mv_wan)
        else:
            self.daily_basic_present = np.asarray(self.daily_basic_present, dtype=bool)
        if self.m_common is not None:
            self.m_common = np.asarray(self.m_common, dtype=np.float64)
        if self.u_mask is not None:
            self.u_mask = np.asarray(self.u_mask, dtype=bool)
        if self.rf_daily is None:
            self.rf_daily = np.zeros(self.T, dtype=np.float64)
        else:
            self.rf_daily = np.asarray(self.rf_daily, dtype=np.float64)
        if self.rf_fallback_zero_by_day is None:
            self.rf_fallback_zero_by_day = np.zeros(self.T, dtype=bool)
        else:
            self.rf_fallback_zero_by_day = np.asarray(self.rf_fallback_zero_by_day, dtype=bool)
        self.index_ret = {
            norm_index_code(k): np.asarray(v, dtype=np.float64) for k, v in self.index_ret.items()
        }
        if self.adj_factor is not None:
            self.adj_factor = np.asarray(self.adj_factor, dtype=np.float64)
        if self.total_shares_s is not None:
            self.total_shares_s = np.asarray(self.total_shares_s, dtype=np.float64)

        # 规范化股本变更事件缓存
        ev_by_code: dict[str, list[tuple[str, float]]] = {}
        for ev in self.shares_change_events:
            code_raw = ev.get("stock_code", ev.get("ts_code"))
            if code_raw is None:
                continue
            code = bare_stock_code(str(code_raw))
            dt = to_iso_date(ev.get("change_date", ev.get("end_date", ev.get("effective_date"))))
            sh = ev.get("total_shares")
            if not dt or sh is None:
                continue
            shf = float(sh)
            if shf > 0:
                ev_by_code.setdefault(code, []).append((dt, shf))
        for ev_list in ev_by_code.values():
            ev_list.sort(key=lambda x: x[0])
        self._events_by_code = ev_by_code
        self._norm_delist = {bare_stock_code(k): to_iso_date(v) for k, v in self.delist_date_by_code.items() if v}

    @property
    def dirty_ret_count(self) -> int:
        self.returns_matrix()
        return self._dirty_ret_count

    def returns_matrix(self) -> np.ndarray:
        if self._ret_cache is not None:
            return self._ret_cache
        if self.ret is not None:
            r = np.array(self.ret, dtype=np.float64, copy=True)
        else:
            r = np.full((self.T, self.N), np.nan, dtype=np.float64)
            ok = (
                np.isfinite(self.close_raw) & np.isfinite(self.preclose_raw)
                & (self.close_raw > 0.0) & (self.preclose_raw > 0.0)
            )
            r[ok] = self.close_raw[ok] / self.preclose_raw[ok] - 1.0
            # 已上市停牌 r=0（即使停牌行 close 缺失也置 0）
            susp = self.tradestatus == 0.0
            listed_mask = np.zeros((self.T, self.N), dtype=bool)
            first_idx = self.first_listed_idx()
            for i in range(self.N):
                if first_idx[i] < self.T:
                    listed_mask[first_idx[i]:, i] = True
            r[susp & listed_mask] = 0.0
        dirty = np.isfinite(r) & (1.0 + r <= 0.0)
        self._dirty_ret_count = int(dirty.sum())
        r[dirty] = np.nan
        self._ret_cache = r
        return r

    def first_listed_idx(self) -> np.ndarray:
        if self._first_listed_cache is not None:
            return self._first_listed_cache
        out = np.full(self.N, self.T, dtype=np.int64)
        if self.list_date_by_code is not None:
            for code, i in self._code_idx.items():
                ld = self.list_date_by_code.get(code)
                if ld:
                    iso = to_iso_date(ld)
                    out[i] = int(np.searchsorted(self.trade_dates, iso, side="left"))
            self._first_listed_cache = out
            return out
        has_quote = np.isfinite(self.close_raw) | (self.tradestatus == 1.0)
        for i in range(self.N):
            idxs = np.flatnonzero(has_quote[:, i])
            if idxs.size > 0:
                out[i] = int(idxs[0])
        self._first_listed_cache = out
        return out

    def listed_days_vector(self, s: int) -> np.ndarray:
        """截至索引 s（含）的连续上市市场交易日数（上市前 <=0）。"""
        return (s - self.first_listed_idx() + 1).astype(np.int64)

    def universe_mask(self, s: int) -> np.ndarray:
        """截面 `U_t`（风险截面与锚覆盖分母）：沪深 A 非北交所、当日已上市且未摘牌（含 ST，不按 Alpha 新买池剔 ST）。"""
        if self.u_mask is not None:
            return self.u_mask[s]
        t_iso = self.trade_dates[s]
        first = self.first_listed_idx()
        out = np.zeros(self.N, dtype=bool)
        for i, code in enumerate(self.stock_codes):
            if not is_hs_a_share_code(code):
                continue
            if first[i] > s:
                continue
            dl = self._norm_delist.get(code)
            if dl and t_iso >= dl:
                continue
            out[i] = True
        return out

    def effective_me_wan(self, s: int) -> np.ndarray:
        """截面 WLS 与 μ_w 市值权重：优先 total_mv，缺失时用有效市值兜底（若有）。"""
        mv = self.total_mv_wan[s]
        out = np.where(np.isfinite(mv) & (mv > 0.0), mv, np.nan)
        dbp = self.daily_basic_present
        assert dbp is not None
        if self.total_share_wan is not None and self.close_db is not None:
            m2 = ~np.isfinite(out) & dbp[s]
            tsw = self.total_share_wan[s]
            cdb = self.close_db[s]
            ok2 = m2 & np.isfinite(tsw) & (tsw > 0) & np.isfinite(cdb) & (cdb > 0)
            out[ok2] = cdb[ok2] * tsw[ok2]
        return out

    def shares_s_vector(self, s: int) -> np.ndarray:
        if self.total_shares_s is not None:
            return self.total_shares_s[s]
        if self._shares_cache is None:
            t_iso = self.trade_dates
            mat = np.full((self.T, self.N), np.nan, dtype=np.float64)
            for code, i in self._code_idx.items():
                evs = self._events_by_code.get(code)
                if not evs:
                    continue
                dates = [d for d, _ in evs]
                vals = [v for _, v in evs]
                for t_idx, d in enumerate(t_iso):
                    j = bisect.bisect_right(dates, d) - 1
                    if j >= 0:
                        mat[t_idx, i] = vals[j]
            self._shares_cache = mat
        return self._shares_cache[s]

    def adj_factor_at_year_end(self, year: int, stock_idx: int) -> float:
        if self.adj_factor is None:
            return 1.0
        target = f"{year}-12-31"
        pos = int(np.searchsorted(self.trade_dates, target, side="right")) - 1
        if pos < 0:
            return float("nan")
        v = self.adj_factor[pos, stock_idx]
        return float(v) if np.isfinite(v) else float("nan")
