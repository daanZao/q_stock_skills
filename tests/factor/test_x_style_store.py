"""X_style 物化、T5 check_files 契约对拍、逐段 SHA256 校验加载器测试。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from qstock_factor import constants as C
from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.x_style_store import (
    X_STYLE_INDEX_SCHEMA,
    load_x_style,
    load_x_style_from_manifest,
    materialize_x_style,
)
from qstock_factor.store.runs import sha256_file
from tests.support.factor_fixtures import make_valid_manifest


def _panel_data(n_stocks: int = 15, n_days: int = 300) -> RiskMarketData:
    from datetime import date, timedelta

    codes = [f"{600000 + i}" for i in range(n_stocks)]
    d0 = date(2019, 1, 2)
    dates = []
    d = d0
    while len(dates) < n_days:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    T, N = n_days, n_stocks
    rng = np.random.default_rng(99)
    close = 20.0 + np.cumsum(rng.normal(0, 0.25, size=(T, N)), axis=0)
    preclose = np.vstack([close[:1], close[:-1]])
    mv = np.tile(np.linspace(2e4, 5e5, N), (T, 1))
    inc = []
    bs = []
    cf = []
    for end_d, ann_d in (("2018-12-31", "2019-03-01"), ("2019-03-31", "2019-04-25"), ("2018-03-31", "2018-04-25"), ("2019-12-31", "2020-03-05"), ("2020-03-31", "2020-04-25"), ("2019-03-31", "2019-04-25"), ("2019-06-30", "2019-08-20"), ("2020-06-30", "2020-08-20"), ("2019-06-30", "2019-08-20")):
        for k, c in enumerate(codes):
            inc.append({"stock_code": c, "end_date": end_d, "f_ann_date": ann_d, "report_type": "1", "total_revenue": 1e8 + k * 1e6, "n_income_attr_p": 1e7 + k * 2e5})
            bs.append({"stock_code": c, "end_date": end_d, "f_ann_date": ann_d, "report_type": "1", "total_assets": 3e8, "total_liab": 1e8 + k * 1e5, "total_ncl": 4e7 + k * 1e5, "total_hldr_eqy_exc_min_int": 2e8, "oth_eqt_tools": None, "total_share": 1e8})
            cf.append({"stock_code": c, "end_date": end_d, "f_ann_date": ann_d, "report_type": "1", "n_cashflow_act": 3e6 + k * 1e5})
    # 去重同 (end_date, f_ann_date) 重复（上面循环产生了重复 2019-03-31/2019-06-30）→ 交给索引自然去重
    return RiskMarketData(
        trade_dates=dates, stock_codes=codes,
        income=_fidx(inc), balancesheet=_fidx(bs), cashflow=_fidx(cf),
        close_raw=close, preclose_raw=preclose, tradestatus=np.ones((T, N)),
        total_mv_wan=mv, turn_pct=np.full((T, N), 2.0),
        index_ret={"000300": rng.normal(0, 0.01, T)},
        list_date_by_code={c: "2010-01-01" for c in codes},
        input_data_version="sha256:" + "a" * 64,
    )


def _fidx(rows: list[dict]):
    from qstock_factor.risk.financials import FinancialStatementIndex

    return FinancialStatementIndex(rows)


def test_materialize_layout_index_and_t5_check_files_interop(tmp_path: Path) -> None:
    store_dir = tmp_path / "store"
    data = _panel_data()
    # 只物化后 40 个交易日，但引擎用全 300 日回看 → 首个输出日 BETA 已就绪
    start = data.trade_dates[-40]
    end = data.trade_dates[-1]
    mat = materialize_x_style(data, store_dir=store_dir, start_date=start, end_date=end)
    assert mat.reused is False
    assert mat.index["schema"] == X_STYLE_INDEX_SCHEMA
    assert mat.directory.parent == (store_dir / "derived_inputs" / "x_style").resolve()
    assert len(mat.index["segments"]) >= 1
    for seg in mat.index["segments"]:
        assert {"path", "sha256", "start_date", "end_date", "rows"} <= set(seg.keys())
        assert sha256_file(mat.directory / seg["path"]) == seg["sha256"]
    assert mat.manifest["start_date"] == start and mat.manifest["end_date"] == end
    assert mat.manifest["style_columns_semantics"] == "persisted_final_scale_no_secondary_zscore"
    for key in ("P_ref", "FY_ref", "size_total_mv_coverage", "coverage_warning", "style_missing_mask", "version_observation_mode", "restatement_bias", "raw_weights", "effective_weights"):
        assert key in mat.manifest

    loaded = load_x_style(mat.style_snapshot_ref)
    assert loaded.trade_dates[0] == start and loaded.trade_dates[-1] == end
    assert loaded.x_style.shape == (40, data.N, 9)
    assert np.all(np.isfinite(loaded.x_style))

    # T5 check_files 对拍（approved_default 与非 approved 两态）
    for status in ("candidate", "approved_default"):
        sub = tmp_path / f"m_{status}"
        sub.mkdir(parents=True, exist_ok=True)
        m = make_valid_manifest(sub)
        m["approval"]["status"] = status
        import os

        m["style_snapshot_ref"] = {
            "uri": os.path.relpath(mat.index_path, sub),
            "sha256": sha256_file(mat.index_path),
        }
        contracts.refresh_hashes(m)
        assert contracts.validate_manifest(m, ref_base_dir=sub, check_files=True) == []
        loaded2 = load_x_style_from_manifest(m, ref_base_dir=sub)
        assert loaded2.trade_dates[0] == start

    # 幂等复用：同输入第二次物化不改写文件、mtime 不变
    seg_file = mat.directory / mat.index["segments"][0]["path"]
    mt_before = seg_file.stat().st_mtime_ns
    mat2 = materialize_x_style(data, store_dir=store_dir, start_date=start, end_date=end)
    assert mat2.reused is True and mat2.derived_input_id == mat.derived_input_id
    assert seg_file.stat().st_mtime_ns == mt_before


def test_loader_rejects_tampered_segment_and_risk_model_mismatch(tmp_path: Path) -> None:
    store_dir = tmp_path / "store"
    data = _panel_data(n_stocks=12, n_days=40)
    mat = materialize_x_style(data, store_dir=store_dir)

    # risk_model_version 不一致 → risk_model_mismatch
    (tmp_path / "m_mm").mkdir()
    m = make_valid_manifest(tmp_path / "m_mm")
    m["style_snapshot_ref"] = dict(mat.style_snapshot_ref)
    m["risk_model_version"] = C.RISK_MODEL_FULL
    m["style_columns"] = list(C.STYLE_9) + ["NLSIZE"]
    with pytest.raises(FactorCliError) as ei:
        load_x_style_from_manifest(m)
    assert ei.value.error_kind == "risk_model_mismatch"

    # 缺 style_snapshot_ref → style_snapshot_not_materialized
    (tmp_path / "m_none").mkdir()
    m2 = make_valid_manifest(tmp_path / "m_none")
    m2["style_snapshot_ref"] = None
    with pytest.raises(FactorCliError) as ei2:
        load_x_style_from_manifest(m2)
    assert ei2.value.error_kind == "style_snapshot_not_materialized"

    # 篡改任一 segment 文件字节 → 加载器拒绝，且 T5 check_files 同样报错
    seg0 = mat.directory / mat.index["segments"][0]["path"]
    raw = bytearray(seg0.read_bytes())
    raw[-10] ^= 0x01
    seg0.write_bytes(bytes(raw))

    with pytest.raises(FactorCliError) as ei3:
        load_x_style(mat.style_snapshot_ref)
    assert ei3.value.error_kind == "snapshot_integrity_mismatch"

    (tmp_path / "m_tamper").mkdir()
    m3 = make_valid_manifest(tmp_path / "m_tamper")
    m3["style_snapshot_ref"] = dict(mat.style_snapshot_ref)
    errs = contracts.validate_manifest(m3, ref_base_dir=tmp_path, check_files=True)
    assert errs

    # 篡改索引文件本身（哪怕 sha256 仍由 ref 提供真值时，改 ref 里的 sha 指向假内容也不行）
    idx_raw = json.loads(mat.index_path.read_text())
    idx_raw["segments"][0]["sha256"] = "sha256:" + "0" * 64
    mat.index_path.write_text(json.dumps(idx_raw), encoding="utf-8")
    with pytest.raises(FactorCliError) as ei4:
        load_x_style(mat.style_snapshot_ref)  # ref 里记录的原 sha 已不匹配
    assert ei4.value.error_kind == "snapshot_integrity_mismatch"


def test_x_style_reuse_rejects_tampered_manifest_and_records_adr_status_string(tmp_path: Path) -> None:
    data = _panel_data(n_stocks=16, n_days=265)
    store = tmp_path / "fs"
    m1 = materialize_x_style(data, store_dir=store, risk_model_version=C.RISK_MODEL_AVAIL)
    assert m1.reused is False
    assert m1.manifest["analyst_subfactors_status"] == "omitted_consistent_across_cross_section"
    assert m1.manifest["analyst_subfactors_detail"]["EPIBS"] == "omitted_cross_section_wide_not_computed_in_v1"
    assert m1.manifest["beta_market_index_code"] == "000300"
    m2 = materialize_x_style(data, store_dir=store, risk_model_version=C.RISK_MODEL_AVAIL)
    assert m2.reused is True
    tampered = dict(m1.manifest)
    tampered["ld_caliber"] = "total_liabilities_tampered"
    m1.manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(FactorCliError) as ei:
        materialize_x_style(data, store_dir=store, risk_model_version=C.RISK_MODEL_AVAIL)
    assert ei.value.error_kind == "snapshot_integrity_mismatch"
