#!/usr/bin/env python3
"""Offline self-check for staging_fetchers & StagingStore (0 network, 0 PG, 0 upstream)."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import HoldoutViolation, StagingStore  # noqa: E402
from staging_fetchers import (  # noqa: E402
    TushareHttpClient,
    codes_missing_prior_factor_at_anchor,
    factor_value_on_dates,
    fetch_balancesheet_untruncated,
)


class FakeBSClient:
    def __init__(self) -> None:
        # Build 230 distinct rows across 2010..2021, each duplicated identically (460 raw rows).
        self.base = []
        for y in range(2010, 2022):
            for m, d in ((3, 10), (4, 20), (8, 25), (10, 30)):
                # annual/quarter end_date approximations
                ed = {3: f"{y-1}1231", 4: f"{y}0331", 8: f"{y}0630", 10: f"{y}0930"}[m]
                self.base.append({"ts_code": "X", "end_date": ed, "f_ann_date": f"{y}{m:02d}{d:02d}", "v": str(len(self.base))})
        self.calls = []

    def call(self, api_name, params, fields):
        self.calls.append(params)
        sd, ed = params["start_date"], params["end_date"]
        out = []
        for r in self.base:
            if sd <= r["f_ann_date"] <= ed:
                out.extend([dict(r), dict(r)])  # Tushare identical duplicate rows
        return out


def test_balancesheet_bisect_and_dedup() -> None:
    fake = FakeBSClient()
    rows, stats = fetch_balancesheet_untruncated(fake, "X", "20100101", "20211231", split_threshold=95)
    assert all(r["end_date"] and r["f_ann_date"] for r in rows)
    assert len(rows) == 48, (len(rows), stats)  # 12 years * 4 reports
    # Every leaf raw response strictly < 95 rows except possible unsplittable
    assert stats["splits"] >= 1 and stats["leaf_max_raw"] < 95, stats
    assert stats["out_of_window_filtered"] == 0
    # Union of leaves must cover every base row exactly once after dedup
    expected = {(r["end_date"], r["f_ann_date"], r["v"]) for r in fake.base if "20100101" <= r["f_ann_date"] <= "20211231"}
    got = {(r["end_date"], r["f_ann_date"], r["v"]) for r in rows}
    assert got == expected, (len(got), len(expected))


def test_factor_step_lookup_and_anchor_gap() -> None:
    # Real 600036 values from probe/#415
    ex_d = ["2016-07-13", "2017-06-14", "2018-07-12"]
    ex_f = [0.672042, 0.694906, 0.717566]
    q = ["2016-07-12", "2016-07-13", "2017-06-14", "2018-07-11", "2018-07-12", "2018-07-20"]
    got = factor_value_on_dates(ex_d, ex_f, q)
    assert got == [None, 0.672042, 0.694906, 0.694906, 0.717566, 0.717566], got
    # Relative factor ratio m(s)/m(t) is invariant to a stock-specific anchor constant K_i
    K = 1.0172236
    got_k = factor_value_on_dates(ex_d, [f * K for f in ex_f], q[1:])
    rel = [v / got_k[-1] for v in got_k]  # anchor at last date
    rel_raw = [v / ex_f[-1] for v in [0.672042, 0.694906, 0.694906, 0.717566, 0.717566]]
    np.testing.assert_allclose(rel, rel_raw, atol=1e-14)

    missing = codes_missing_prior_factor_at_anchor(
        {"A": ["2017-01-01"], "B": ["2019-01-01"], "C": []},
        ["A", "B", "C", "D"],
        "2018-01-01",
    )
    assert missing == ["B", "C", "D"], missing


def test_staging_store_parquet_resume_and_holdout() -> None:
    with tempfile.TemporaryDirectory() as td:
        s = StagingStore(Path(td), artifact_name="t", window_start="20101201", window_end="20211231", source_params={"k": "raw_daily"})
        rows = [{"trade_date": "20190107", "code": "sh.600000", "close": "10.5"}]
        s.put_parquet_shard("d1", "raw_daily/d1.parquet", rows)
        assert s.has_valid_shard("d1")
        try:
            s.put_parquet_shard("bad", "raw_daily/bad.parquet", [{"trade_date": "20220104", "code": "x"}])
            raise AssertionError("Holdout write was not blocked")
        except HoldoutViolation:
            pass
        assert not (Path(td) / "raw_daily/bad.parquet").exists()


def test_tushare_holdout_param_blocked() -> None:
    # Construct without reading token by bypassing __init__
    c = object.__new__(TushareHttpClient)
    c.min_interval_s = 0.5
    try:
        c.call("daily", {"trade_date": "20220104"}, "ts_code,trade_date")
        raise AssertionError("Holdout param not blocked")
    except HoldoutViolation:
        pass




def test_balancesheet_drops_post_2022_restated_rows_without_raising() -> None:
    class RestateClient:
        def call(self, api_name, params, fields):
            return [
                {"ts_code": "Y", "end_date": "20201231", "ann_date": "20210330", "f_ann_date": "20210330", "report_type": "1", "v": "1"},
                # Restated row: server matched by ann_date in window, f_ann_date in Holdout era
                {"ts_code": "Y", "end_date": "20201231", "ann_date": "20210430", "f_ann_date": "20220426", "report_type": "1", "v": "2"},
            ]
    rows, stats = fetch_balancesheet_untruncated(RestateClient(), "Y", "20100101", "20210630", fields_str="ts_code,end_date,ann_date,f_ann_date,report_type,v", split_threshold=95)
    assert len(rows) == 1 and rows[0]["v"] == "1", rows
    assert stats["out_of_window_filtered"] == 1 and stats["dedup_rows"] == 1, stats


if __name__ == "__main__":
    test_balancesheet_bisect_and_dedup()
    test_factor_step_lookup_and_anchor_gap()
    test_staging_store_parquet_resume_and_holdout()
    test_tushare_holdout_param_blocked()
    test_balancesheet_drops_post_2022_restated_rows_without_raising()
    print("ALL OFFLINE SELFCHECKS PASSED")
