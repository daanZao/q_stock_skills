"""T6 (#468) 财报 PIT `row_at` / 版本可见性 / TTM 黄金单测。"""
from __future__ import annotations

import math

import polars as pl

from qstock_factor.risk.financials import (
    RESTATEMENT_BIAS_BY_MODE,
    FinancialStatementIndex,
    to_iso_date,
)


def test_to_iso_date_formats() -> None:
    assert to_iso_date("20200331") == "2020-03-31"
    assert to_iso_date("2020-03-31") == "2020-03-31"
    assert to_iso_date("2020-03-31 00:00:00") == "2020-03-31"


def test_row_at_f_ann_gate_report_type_priority_and_no_report_date_ms() -> None:
    rows = [
        # f_ann_date 早于 t 才可见；report_date_ms 晚于 t 不得用来门控
        {
            "ts_code": "600519.SH", "end_date": "20200331", "f_ann_date": "20200428",
            "ann_date": "20200425", "report_date_ms": 1893456000000, "report_type": "1",
            "n_income_attr_p": 100.0,
        },
        # report_type='4' 优先级低，即使 f_ann_date 更新也不混入合并报表优先路径
        {
            "ts_code": "600519", "end_date": "2020-03-31", "f_ann_date": "20200501",
            "report_type": "4", "n_income_attr_p": 999.0,
        },
        # 同 report_type 更晚公告版（t 之后才可见）
        {
            "ts_code": "600519", "end_date": "2020-03-31", "f_ann_date": "20200828",
            "report_type": 1, "n_income_attr_p": 120.0,
        },
        # f_ann_date 缺失、只有 ann_date：主路径不得用 ann_date 单独替代
        {
            "ts_code": "600519", "end_date": "2020-03-31", "ann_date": "20200401",
            "report_type": "1", "n_income_attr_p": 555.0,
        },
    ]
    idx = FinancialStatementIndex(pl.DataFrame(rows), report_type_priority=["1", "4"])
    assert idx.row_at("600519", "2020-03-31", "2020-04-27") is None
    r_vis = idx.row_at("600519", "2020-03-31", "2020-04-28")
    assert r_vis is not None and r_vis["n_income_attr_p"] == 100.0
    # report_type 优先级：默认只 ["1"] 时 4 类不可见
    idx_1 = FinancialStatementIndex(pl.DataFrame(rows), report_type_priority=["1"])
    assert idx_1.row_at("600519", "20200331", "2020-05-02")["n_income_attr_p"] == 100.0
    # 同一优先级内取 f_ann_date 最大且 <= t
    r_after = idx_1.row_at("600519", "20200331", "2020-08-28")
    assert r_after is not None and r_after["n_income_attr_p"] == 120.0
    # 优先级列表含 4 时仍先选优先级 1（优先级顺序优先于 f_ann_date 新旧）
    assert idx.row_at("600519", "2020-03-31", "2020-08-28")["n_income_attr_p"] == 120.0
    # 只有 report_type=4 可见时，priority=["1"] 返回 None（不盲混母公司/单季表）
    idx_only4 = FinancialStatementIndex(
        pl.DataFrame([r for r in rows if str(r["report_type"]) == "4"]),
        report_type_priority=["1"],
    )
    assert idx_only4.row_at("600519", "2020-03-31", "2020-06-01") is None


def test_row_at_duplicate_dedup_and_canonical_tiebreak() -> None:
    base = {"ts_code": "000001.SZ", "end_date": "2020-12-31", "f_ann_date": "2021-03-20", "report_type": "1", "v": 10.0}
    # 业务字段完全相同的两行（含 report_date_ms 不同也不制造冲突）
    dup1 = dict(base, report_date_ms=1)
    dup2 = dict(base, report_date_ms=2)
    # 同键不同业务值：canonical JSON 按字段名排序后字符串升序第一行胜出
    alt_a = dict(base, v=20.0, extra="a")
    alt_b = dict(base, v=-5.0, extra="b")
    df = pl.DataFrame([dup1, dup2, alt_a, alt_b])
    idx = FinancialStatementIndex(df)
    r = idx.row_at("000001", "2020-12-31", "2021-03-20")
    assert r is not None
    # 用同函数 canonical 排序键验证哪一行排第一
    from qstock_factor.risk.financials import canonical_business_json

    cands = [canonical_business_json(x) for x in (alt_a, alt_b)]
    expected = alt_a if cands[0] < cands[1] else alt_b
    assert r["v"] == expected["v"]
    # 4 行只有 3 个不同业务载荷 -> 冲突桶 1 个
    assert idx.n_duplicate_key_conflicts == 1
    # 调用顺序无关：重复查询不重复累加冲突计数
    for _ in range(5):
        idx.row_at("000001", "2020-12-31", "2021-03-20")
    assert idx.n_duplicate_key_conflicts == 1


def test_ttm_and_first_disclosure_fallback() -> None:
    rows = [
        {"ts_code": "600000", "end_date": "2019-12-31", "f_ann_date": "2020-04-20", "report_type": "1", "np": 80.0},
        {"ts_code": "600000", "end_date": "2020-03-31", "f_ann_date": "2020-04-28", "report_type": "1", "np": 20.0},
        {"ts_code": "600000", "end_date": "2019-03-31", "f_ann_date": "2019-04-25", "report_type": "1", "np": 15.0},
        {"ts_code": "600000", "end_date": "2020-06-30", "f_ann_date": "2020-08-30", "report_type": "1", "np": 50.0},
        {"ts_code": "600000", "end_date": "2020-12-31", "f_ann_date": "2021-04-01", "report_type": "1", "np": 110.0},
    ]
    idx = FinancialStatementIndex(rows)
    # P_ref = 2020-03-31: TTM = FY2019 + Q1_2020 - Q1_2019 = 80 + 20 - 15 = 85
    assert math.isclose(idx.ttm_at("600000", "2020-03-31", "2020-05-01", "np"), 85.0)
    # P_ref = 2020-06-30: TTM = 80 + 50 - H1_2019(缺) -> NaN
    assert math.isnan(idx.ttm_at("600000", "2020-06-30", "2020-09-01", "np"))
    # P_ref = 12-31: 直接 Cum(2020-12-31) = 110
    assert math.isclose(idx.ttm_at("600000", "2020-12-31", "2021-04-02", "np"), 110.0)

    latest_only = [
        {"ts_code": "600000", "end_date": "2020-12-31", "first_disclosure_date": "2021-03-01", "report_type": "1", "np": 100.0},
    ]
    idx_ld = FinancialStatementIndex(latest_only)
    assert idx_ld.row_at("600000", "2020-12-31", "2021-02-28") is None
    assert idx_ld.row_at("600000", "2020-12-31", "2021-03-01") is not None
    assert RESTATEMENT_BIAS_BY_MODE["multi_version_f_ann_date"] == "multi_version_pit_filtered"
    assert RESTATEMENT_BIAS_BY_MODE["single_f_ann_date_observed_only"] == "possible_unobserved_in_place_revision"


def test_financials_statutory_deadline_fallback_and_duplicate_counts() -> None:
    rows = [
        # 单值表完全无 f_ann_date 列：有 first_disclosure_date 用首披露日
        {"stock_code": "600001", "end_date": "2020-03-31", "first_disclosure_date": "2020-04-20", "report_type": "1", "np": 10.0},
        # 缺 first_disclosure_date → 法定截止日次日兜底：Q1→05-01、中报→09-01、Q3→11-01、年报→次年 05-01
        {"stock_code": "600001", "end_date": "2020-06-30", "report_type": "1", "np": 20.0},
        {"stock_code": "600001", "end_date": "2020-09-30", "report_type": "1", "np": 30.0},
        {"stock_code": "600001", "end_date": "2020-12-31", "report_type": "1", "np": 40.0},
        # 同 key 完全相同行两条（去重增 1 行计数，但不增 value conflict）+ 冲突行一条（再增 1 行计数与 1 个冲突组）
        {"stock_code": "600001", "end_date": "2021-03-31", "first_disclosure_date": "2021-04-20", "report_type": "1", "np": 50.0},
        {"stock_code": "600001", "end_date": "2021-03-31", "first_disclosure_date": "2021-04-20", "report_type": "1", "np": 50.0},
        {"stock_code": "600001", "end_date": "2021-03-31", "first_disclosure_date": "2021-04-20", "report_type": "1", "np": 99.0},
    ]
    idx = FinancialStatementIndex(rows)
    assert idx.using_first_disclosure_fallback is True
    assert idx.row_at("600001", "2020-03-31", "2020-04-19") is None
    assert idx.row_at("600001", "2020-03-31", "2020-04-20")["np"] == 10.0
    assert idx.row_at("600001", "2020-06-30", "2020-08-31") is None
    assert idx.row_at("600001", "2020-06-30", "2020-09-01")["np"] == 20.0
    assert idx.row_at("600001", "2020-09-30", "2020-10-31") is None
    assert idx.row_at("600001", "2020-09-30", "2020-11-01")["np"] == 30.0
    assert idx.row_at("600001", "2020-12-31", "2021-04-30") is None
    assert idx.row_at("600001", "2020-12-31", "2021-05-01")["np"] == 40.0
    assert idx.duplicate_value_conflict_count == idx.n_duplicate_key_conflicts == 1
    assert idx.duplicate_same_key_rows_count == 2  # 3 行同 (key, ann) → 2 行被折叠
