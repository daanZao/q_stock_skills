"""T6 端到端：从合成冻结输入快照（含分片 SHA 与 input_data_version 校验）计算并物化 X_style / FF3 / 基准 b。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from qstock_factor import constants as C
from qstock_factor.domain import contracts
from qstock_factor.domain.universe import compute_x_industry
from qstock_factor.errors import FactorCliError
from qstock_factor.risk import (
    MODE_L1,
    compute_b_ind,
    compute_benchmark_weights,
    compute_d_s,
    compute_x_style,
    load_benchmark_weights,
    load_risk_market_data,
    load_x_style_from_manifest,
    materialize_benchmark_weights,
    materialize_ff3,
    materialize_x_style,
)
from qstock_factor.store.runs import sha256_file
from tests.support.factor_fixtures import make_valid_manifest
from tests.support.factor_store_fixtures import build_input_snapshot_fixture


def _write_shard(base: Path, rel: str, rows: list[dict], kind: str) -> dict:
    df = pl.DataFrame(rows)
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p, compression="zstd")
    return {
        "path": rel,
        "rows": df.height,
        "sha256": sha256_file(p),
        "columns": df.columns,
        "kind": kind,
        "date_start": None,
        "date_end": None,
    }


def _build_full_synthetic_snapshot(root: Path) -> Path:
    build_input_snapshot_fixture(root, n_stocks=20, n_days=560, m_break=True)
    m_path = root / "manifest.json"
    m = json.loads(m_path.read_text(encoding="utf-8"))

    dates = sorted({r["trade_date"] for r in pl.read_parquet(root / "panel/daily.parquet").select("trade_date").to_dicts()})
    codes = [f"60{str(1000 + i).zfill(4)}" for i in range(20)]

    # 财报分片：2005–2012 年报 + 2008–2012 季报；601001 模拟银行 total_ncl=NULL
    inc_rows, bs_rows, cf_rows = [], [], []
    periods: list[tuple[str, str]] = []
    for y in range(2005, 2013):
        periods.append((f"{y}-12-31", f"{y + 1}-03-25"))
    for y in range(2008, 2013):
        periods += [(f"{y}-03-31", f"{y}-04-20"), (f"{y}-06-30", f"{y}-08-20"), (f"{y}-09-30", f"{y}-10-20")]
    for i, c in enumerate(codes):
        for k, (p, f_ann) in enumerate(periods):
            md = p[5:]
            q_factor = 1.0 if md == "12-31" else 0.25
            mult = (1.06 + 0.01 * i) ** (k / 4.0)
            base_row = {"stock_code": c, "end_date": p, "f_ann_date": f_ann, "report_type": "1",
                        "ann_date": f_ann, "report_date_ms": 946684800000}
            inc_rows.append({**base_row, "total_revenue": 1.5e9 * mult * q_factor, "n_income_attr_p": 1.8e8 * mult * q_factor})
            cf_rows.append({**base_row, "n_cashflow_act": 2.0e8 * mult * q_factor})
            assets = 6.0e9
            bs_rows.append({
                **base_row,
                "total_ncl": None if i == 1 else 4.0e8,
                "total_liab": (0.4 + 0.015 * i) * assets,
                "total_assets": assets,
                "total_hldr_eqy_exc_min_int": 2.0e9,
                "oth_eqt_tools": None,
                "total_share": 2.0e8,
            })

    # daily_basic 分片：close 列命名为 close_price，避免被快照加载器误判为价格面板
    db_rows = []
    panel = pl.read_parquet(root / "panel/daily.parquet").to_dicts()
    for r in panel:
        rc = r["raw_close"] if r["raw_close"] is not None else r["preclose_raw"]
        db_rows.append({
            "trade_date": r["trade_date"], "stock_code": r["stock_code"],
            "close_price": rc, "total_mv": rc * 20000.0 * (1.0 + 0.001 * int(r["stock_code"][-2:])),
            "circ_mv": rc * 15000.0, "total_share": 20000.0, "turn": 1.5 + 0.05 * (int(r["stock_code"][-2:]) % 7),
        })

    # 指数权重（每月最后一个交易日）与指数日行情
    month_ends = sorted({d for d in dates if not any(other[:7] == d[:7] and other > d for other in dates)})
    iw_rows = []
    for me in month_ends:
        for j, c in enumerate(codes):
            w = 6.0 if j == 0 else (4.0 if j == 1 else 5.0)
            iw_rows.append({"index_code": "000905.SH", "con_code": c, "trade_date": me, "weight": w})

    idx_rows = []
    c300, c500 = 3000.0, 5000.0
    for t, d in enumerate(dates):
        c300 *= 1.0 + 0.0004 + 0.003 * np.sin(t * 0.3)
        c500 *= 1.0 + 0.0005 + 0.004 * np.cos(t * 0.27)
        idx_rows.append({"index_code": "000300.SH", "trade_date": d, "close": c300})
        idx_rows.append({"index_code": "000905.SH", "trade_date": d, "close": c500})

    rf_rows = [{"trade_date": d, "y_1y": 2.35} for d in dates]
    sb_rows = [{"stock_code": c, "list_date": "2005-01-04", "delist_date": None} for c in codes]
    sw_rows = [
        {"stock_code": c, "board_code": "801890" if i % 7 == 0 else "110100", "in_date": "2005-01-01"}
        for i, c in enumerate(codes)
    ]

    extra = [
        _write_shard(root, "income/part0.parquet", inc_rows, "income"),
        _write_shard(root, "balancesheet/part0.parquet", bs_rows, "balancesheet"),
        _write_shard(root, "cashflow/part0.parquet", cf_rows, "cashflow"),
        _write_shard(root, "daily_basic/part0.parquet", db_rows, "daily_basic"),
        _write_shard(root, "index_weight/part0.parquet", iw_rows, "index_weight"),
        _write_shard(root, "index_daily/part0.parquet", idx_rows, "index_daily"),
        _write_shard(root, "bond_china_yield/part0.parquet", rf_rows, "bond_china_yield"),
        _write_shard(root, "stock_basic/part0.parquet", sb_rows, "stock_basic"),
        _write_shard(root, "sw_industry_class/part0.parquet", sw_rows, "sw_industry_class"),
    ]
    m["files"] = sorted(m["files"] + extra, key=lambda item: item["path"])
    m["input_data_version"] = contracts.compute_input_data_version(m)
    m_path.write_text(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return root


def test_load_from_snapshot_and_materialize_all_three_derived_inputs(tmp_path: Path) -> None:
    snap_dir = _build_full_synthetic_snapshot(tmp_path / "snap")
    data = load_risk_market_data(snap_dir)

    # m_common 保持浮点复权乘数（fixture t>=90 为 0.5），而非被误当布尔截面掩码
    assert data.m_common is not None
    assert data.m_common.dtype == np.float64
    assert data.m_common[100, 0] == 0.5
    assert data.universe_mask(0).dtype == bool
    assert data.universe_mask(0).all()
    assert data.input_data_version and len(data.input_data_version) > 10
    assert data.version_observation_mode == "single_f_ann_date_observed_only"
    assert data.restatement_bias == "possible_unobserved_in_place_revision"

    store = tmp_path / "store"
    # 1) X_style 物化 → T5 Manifest check_files 校验 + 加载逐位一致
    comp = compute_x_style(data, risk_model_version=C.RISK_MODEL_AVAIL)
    mat_x = materialize_x_style(data, store_dir=store, risk_model_version=C.RISK_MODEL_AVAIL)
    sub = tmp_path / "mfest"
    sub.mkdir()
    m = make_valid_manifest(sub)
    m["risk_model_version"] = C.RISK_MODEL_AVAIL
    m["style_columns"] = list(C.STYLE_9)
    m["style_snapshot_ref"] = dict(mat_x.style_snapshot_ref)
    m["approval"]["status"] = "approved_default"
    contracts.refresh_hashes(m)
    assert contracts.validate_manifest(m, ref_base_dir=sub, check_files=True) == []
    loaded_x = load_x_style_from_manifest(m, ref_base_dir=sub)
    np.testing.assert_array_equal(loaded_x.x_style, comp.x_style)

    # 2) FF3 物化（y_1y 从快照中债分片原值取得）→ 2011-07 起已越过 2011-06 形成日
    mat_f = materialize_ff3(
        data, store_dir=store, y_1y=data.source_refs["y_1y_percent_by_date"], start_date="2011-07-05"
    )
    assert mat_f.manifest["start_shifted"] in (True, False)
    assert mat_f.external_input_binding["ff_spec_version"] == "ff3_classic_bm_v1"
    assert mat_f.manifest["ff_parquet_sha256"].startswith("sha256:")

    # 3) 基准 b 物化与加载（小样本参数仅适配 20 只股票合成快照；L1 权重和为 1 且不缩 U_t）
    b_res = compute_benchmark_weights(
        data, min_anchor_rows=15, expected_constituents=20
    )
    assert MODE_L1 in b_res.mode_shares and b_res.mode_shares[MODE_L1] > 0
    l1_rows = np.flatnonzero(b_res.available)
    np.testing.assert_allclose(b_res.weights[l1_rows].sum(axis=1), 1.0, rtol=0, atol=1e-12)

    mat_b = materialize_benchmark_weights(
        data, store_dir=store, min_anchor_rows=15, expected_constituents=20
    )
    lb = load_benchmark_weights({"uri": str(mat_b.manifest_path), "sha256": mat_b.manifest_sha256})
    np.testing.assert_allclose(lb.weights, b_res.weights, rtol=0, atol=0)
    first_ok_date = lb.trade_dates[int(np.flatnonzero(lb.available)[0])]
    assert lb.require_available_on(first_ok_date).shape == (20,)
    if not bool(lb.available[0]):
        with pytest.raises(FactorCliError) as l4_exc:
            lb.require_available_on(lb.trade_dates[0])
        assert l4_exc.value.error_kind == "benchmark_constraints_unavailable"

    # b_ind / d_S 在完整成分向量上聚合；UNKNOWN 单列保留
    x_ind = compute_x_industry(data.trade_dates, data.stock_codes, data.industry_records)
    b_i0 = int(np.flatnonzero(b_res.available)[0])
    s_out = b_res.trade_dates[b_i0]
    t_global = data.trade_dates.index(s_out)
    b_ind, unknown_w = compute_b_ind(b_res.weights[b_i0], x_ind.x_industry[t_global])
    assert b_ind.shape == (39,) and unknown_w >= 0.0
    assert abs(float(b_ind.sum()) - 1.0) < 1e-12
    assert np.isfinite(compute_d_s(b_res.weights[b_i0], loaded_x.x_style[t_global])).all()


def test_snapshot_shard_tampering_rejected_before_compute(tmp_path: Path) -> None:
    snap_dir = _build_full_synthetic_snapshot(tmp_path / "snap_t")
    inc_p = snap_dir / "income/part0.parquet"
    raw = bytearray(inc_p.read_bytes())
    raw[len(raw) // 2] ^= 0xFF  # 篡改分片字节
    inc_p.write_bytes(bytes(raw))

    with pytest.raises(FactorCliError) as exc:
        load_risk_market_data(snap_dir)
    assert exc.value.error_kind == "input_snapshot_integrity_error"
