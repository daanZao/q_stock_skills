"""`qstock-factor` 统一错误/降级词表与异常（Spec #459 §6.2.3，闭包机检）。"""
from __future__ import annotations

from typing import Any

EXIT_CODES: dict[str, int] = {"ok": 0, "gate_or_business_error": 1, "invalid_arguments": 2}

ERROR_KIND_TO_EXIT_CODE: dict[str, int] = {
    # exit 2（4）
    "invalid_arguments": 2,
    "strategy_params_invalid": 2,
    "research_config_mismatch": 2,
    "future_function_time_config": 2,
    # exit 1（28）
    "manifest_schema_invalid": 1,
    "manifest_hash_mismatch": 1,
    "factor_set_version_conflict": 1,
    "no_approved_default": 1,
    "approved_default_gate_failed": 1,
    "input_snapshot_not_ready": 1,
    "input_snapshot_integrity_error": 1,
    "external_input_blocked": 1,
    "partial_snapshot_forbidden": 1,
    "snapshot_not_found": 1,
    "snapshot_integrity_mismatch": 1,
    "factor_not_in_snapshot": 1,
    "input_data_version_mismatch": 1,
    "recursion_anchor_violation": 1,
    "risk_model_mismatch": 1,
    "style_snapshot_not_materialized": 1,
    "benchmark_constraints_unavailable": 1,
    "signal_target_not_closed": 1,
    "ap_commit_mismatch": 1,
    "ap_lock_invalid": 1,
    "holdout_sealed": 1,
    "holdout_broken": 1,
    "holdout_already_unsealed": 1,
    "unseal_grant_invalid": 1,
    "ledger_integrity_error": 1,
    "recompute_check_failed": 1,
    "main_acceptance_not_met": 1,
    "store_root_invalid": 1,
}

DEGRADATION_KINDS: tuple[str, ...] = (
    "ap_ic_only_unavailable",
    "ap_ic_only_timeout",
    "ap_quantile_html_partial_timeout",
    "preprocess_x_style_missing",
)

ARTIFACT_SCHEMA_VERSIONS: dict[str, str] = {
    "factor_input_snapshot_manifest": "factor_input_snapshot_manifest/v1",
    "factor_value_snapshot_manifest": "factor_value_snapshot_manifest/v1",
    "factor_run_manifest": "factor_run_manifest/v1",
    "factor_set_manifest": "factor_set_manifest/v1",
    "factor_research_report": "factor_research_report/v2",
    "local_screen_abs_ir_gate_snapshot": "local_screen_abs_ir_gate_snapshot/v1",
    "strategy_params": "strategy_params_v1",
    "qstock_factor_contract": "qstock-factor-contract/v1",
}


class FactorCliError(Exception):
    """携带闭包 `error_kind` 的业务/参数异常；不在闭包表内的 `error_kind` 构造即拒绝。"""

    def __init__(self, error_kind: str, message: str, *, run_id: str | None = None) -> None:
        if error_kind not in ERROR_KIND_TO_EXIT_CODE:
            raise ValueError(f"非法闭包 error_kind: {error_kind!r}")
        super().__init__(message)
        self.error_kind = error_kind
        self.message = message
        self.exit_code = ERROR_KIND_TO_EXIT_CODE[error_kind]
        self.run_id: str | None = run_id
        self.details: dict[str, Any] | None = None
