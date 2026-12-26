"""THROWAWAY PROTOTYPE (#407, adapted from #454) frozen Parquet input loader -> dense numpy matrices.

No psycopg2 / network / qstock imports.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import polars as pl

FIXED_39 = [
    "110000", "210000", "220000", "230000", "240000", "250000", "260000", "270000", "280000",
    "310000", "320000", "330000", "340000", "350000", "360000", "370000", "410000", "420000",
    "430000", "440000", "450000", "460000", "470000", "480000", "490000", "510000", "610000",
    "620000", "630000", "640000", "650000", "710000", "720000", "730000", "740000", "750000",
    "760000", "770000", "UNKNOWN",
]
IND_CODE_TO_IDX = {c: i for i, c in enumerate(FIXED_39)}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


class InputPanel:
    def __init__(self, snapshot_dir: str | Path, verify_hashes: bool = True):
        self.dir = Path(snapshot_dir)
        self.manifest = json.loads((self.dir / "input_manifest.json").read_text(encoding="utf-8"))
        for k, info in self.manifest["files"].items():
            if verify_hashes:
                got = sha256_file(self.dir / info["path"])
                assert got == info["sha256"], f"input hash drift on {k}: {got} != {info['sha256']}"
        daily = pl.read_parquet(self.dir / "daily.parquet")
        assert daily["trade_date"].max() <= "20170428" and daily["trade_date"].max() < "20220104"

        dates = sorted(daily["trade_date"].unique().to_list())
        codes = sorted(daily["stock_code"].unique().to_list())
        self.dates = dates
        self.codes = codes
        self.T, self.N = len(dates), len(codes)
        didx = {d: i for i, d in enumerate(dates)}
        sidx = {c: i for i, c in enumerate(codes)}
        di = np.array([didx[x] for x in daily["trade_date"].to_list()], dtype=np.int64)
        si = np.array([sidx[x] for x in daily["stock_code"].to_list()], dtype=np.int64)
        flat = di * self.N + si
        assert len(np.unique(flat)) == len(flat), "duplicate (trade_date, stock_code)"

        def mat(col: str) -> np.ndarray:
            m = np.full(self.T * self.N, np.nan, dtype=np.float64)
            vals = daily[col].to_list()
            arr = np.array([np.nan if v is None else float(v) for v in vals], dtype=np.float64)
            m[flat] = arr
            return m.reshape(self.T, self.N)

        self.close = mat("close")
        preclose = mat("preclose")
        self.preclose = preclose
        self.turnover_rate = mat("turnover_rate")
        ts = np.full(self.T * self.N, -1, dtype=np.int64)
        ts_vals = daily["tradestatus"].to_list()
        ts[flat] = np.array([-1 if v is None else int(v) for v in ts_vals], dtype=np.int64)
        self.tradestatus = ts.reshape(self.T, self.N)
        is_st = np.full(self.T * self.N, -1, dtype=np.int64)
        is_st[flat] = np.array([-1 if v is None else int(v) for v in daily["is_st"].to_list()], dtype=np.int64)
        self.is_st = is_st.reshape(self.T, self.N)
        adj = np.full(self.T * self.N, -1, dtype=np.int64)
        adj[flat] = np.array([0 if v is None else 1 for v in daily["adjustment_status"].to_list()], dtype=np.int64)
        anchor = np.full(self.T * self.N, 0, dtype=bool)
        anchor[flat] = np.array([False if v is None else True for v in daily["qfq_anchor_date"].to_list()], dtype=bool)
        self.present = np.zeros(self.T * self.N, dtype=bool)
        self.present[flat] = True
        self.present = self.present.reshape(self.T, self.N)

        code_arr = np.array(codes)
        hs_prefix = np.array([(c[0] in ("0", "6")) for c in code_arr])[None, :] & np.ones((self.T, 1), dtype=bool)
        self.univ = (
            hs_prefix
            & self.present
            & (self.is_st == 0)
            & (self.tradestatus == 1)
            & (adj.reshape(self.T, self.N) == 0)
            & anchor.reshape(self.T, self.N)
        )
        self.ret = np.where((preclose > 0) & np.isfinite(self.close) & np.isfinite(preclose), self.close / preclose - 1.0, np.nan)

        # Index series on the panel's trading calendar.
        idx_df = pl.read_parquet(self.dir / "index_daily.parquet")
        bench_close_905 = np.full(self.T, np.nan)
        bench_open_905 = np.full(self.T, np.nan)
        close_300 = np.full(self.T, np.nan)
        for code_name, o_arr, c_arr in (
            ("000905", bench_open_905, bench_close_905),
            ("000300", None, close_300),
        ):
            sub = idx_df.filter(pl.col("index_code") == code_name)
            for d, o, c in zip(sub["trade_date"].to_list(), sub["open"].to_list(), sub["close"].to_list()):
                t = didx.get(d)
                if t is not None:
                    if o_arr is not None and o is not None:
                        o_arr[t] = float(o)
                    if c_arr is not None and c is not None:
                        c_arr[t] = float(c)
        self.bench_open_905 = bench_open_905
        self.bench_close_905 = bench_close_905
        self.close_300 = close_300

        self.base = {
            "OPEN": mat("open"),
            "HIGH": mat("high"),
            "LOW": mat("low"),
            "CLOSE": self.close,
            "VOLUME": mat("volume"),
            "AMOUNT": mat("amount"),
            "RET": self.ret,
            "BENCH_CLOSE": np.broadcast_to(bench_close_905[:, None], (self.T, self.N)).copy(),
            "BENCH_OPEN": np.broadcast_to(bench_open_905[:, None], (self.T, self.N)).copy(),
        }

        # Industry assignment: latest effective_date <= t, fixed 39 col index (0..38).
        ind_df = pl.read_parquet(self.dir / "industry_history.parquet").sort(["stock_code", "effective_date"])
        l1_expr = pl.when(pl.col("board_code") == "801890").then(pl.lit("640000")).otherwise(
            pl.col("board_code").str.slice(0, 2) + pl.lit("0000")
        )
        ind_df = ind_df.with_columns(l1_expr.alias("l1"))
        bad_codes = [x for x in ind_df["l1"].unique().to_list() if x not in IND_CODE_TO_IDX]
        assert not bad_codes, f"unexpected L1 codes: {bad_codes}"
        by_stock: dict[int, list[tuple[str, int]]] = {}
        for sc, eff, l1 in zip(ind_df["stock_code"].to_list(), ind_df["effective_date"].to_list(), ind_df["l1"].to_list()):
            si_i = sidx.get(sc)
            if si_i is not None:
                by_stock.setdefault(si_i, []).append((eff, IND_CODE_TO_IDX[l1]))
        self.ind_idx = np.full((self.T, self.N), 38, dtype=np.int64)  # default UNKNOWN=38
        for si_i, rows in by_stock.items():
            ptr = 0
            cur = 38
            for t, d in enumerate(dates):
                while ptr < len(rows) and rows[ptr][0] <= d:
                    cur = rows[ptr][1]
                    ptr += 1
                self.ind_idx[t, si_i] = cur

        self.universe_stats = {
            "mean_daily_universe": float(self.univ.sum(axis=1).mean()),
            "max_date": dates[-1],
            "min_date": dates[0],
            "excluded_suspended_stock_days": int(((self.tradestatus == 0) & self.present).sum()),
            "excluded_st_stock_days": int((self.is_st == 1).sum()),
            "excluded_non_a_prefix_stock_days": int((self.present & ~hs_prefix).sum()),
            "excluded_pending_or_null_anchor_stock_days": int(((adj.reshape(self.T, self.N) != 0) | ~anchor.reshape(self.T, self.N)).sum()),
        }

    def industry_onehot(self, t: int, col_indices: np.ndarray) -> np.ndarray:
        out = np.zeros((len(col_indices), len(FIXED_39)), dtype=np.float64)
        out[np.arange(len(col_indices)), self.ind_idx[t, col_indices]] = 1.0
        return out
