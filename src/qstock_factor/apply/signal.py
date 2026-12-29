"""`apply --mode signal` 公开门面（Spec #459 §5.7 / T8 #470）。

重导出信号引擎公开入口，供 T9 backtest 复用同一 `weight_stage`、退市整理期 PIT 掩码与信号构建实现。
"""

from qstock_factor.apply.engine import (
    SUMMARY_SCHEMA_VERSION,
    in_delist_period_mask,
    resolve_weight_stage,
    run_factor_apply,
)

__all__ = [
    "SUMMARY_SCHEMA_VERSION",
    "in_delist_period_mask",
    "resolve_weight_stage",
    "run_factor_apply",
    "run_signal",
]


def run_signal(**kwargs):
    """执行 `apply --mode signal`（等价 `run_factor_apply(mode="signal", **kwargs)`）。"""
    kwargs["mode"] = "signal"
    return run_factor_apply(**kwargs)
