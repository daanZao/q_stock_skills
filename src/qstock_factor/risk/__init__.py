"""风险与派生输入层：CNE5 描述符、`X_style` 物化索引、FF3 与中证500 基准 `b`（Spec #459 T6）。"""
from qstock_factor.risk.benchmark import (
    BENCHMARK_MODES,
    MODE_L1,
    MODE_L2,
    MODE_L3,
    MODE_L4,
    compute_b_ind,
    compute_benchmark_weights,
    compute_d_s,
    load_benchmark_weights,
    materialize_benchmark_weights,
    resolve_unavailable_benchmark_action,
)
from qstock_factor.risk.data import RiskMarketData
from qstock_factor.risk.engine import compute_x_style
from qstock_factor.risk.ff3 import (
    FF_SPEC_VERSION,
    check_ff3_against_ch3,
    compute_ff3,
    materialize_ff3,
)
from qstock_factor.risk.snapshot_data import load_risk_market_data
from qstock_factor.risk.x_style_store import (
    X_STYLE_INDEX_SCHEMA,
    load_x_style,
    load_x_style_from_manifest,
    materialize_x_style,
)

__all__ = [
    "BENCHMARK_MODES",
    "FF_SPEC_VERSION",
    "MODE_L1",
    "MODE_L2",
    "MODE_L3",
    "MODE_L4",
    "X_STYLE_INDEX_SCHEMA",
    "RiskMarketData",
    "check_ff3_against_ch3",
    "compute_b_ind",
    "compute_benchmark_weights",
    "compute_d_s",
    "compute_ff3",
    "compute_x_style",
    "load_benchmark_weights",
    "load_risk_market_data",
    "load_x_style",
    "load_x_style_from_manifest",
    "materialize_benchmark_weights",
    "materialize_ff3",
    "materialize_x_style",
    "resolve_unavailable_benchmark_action",
]
