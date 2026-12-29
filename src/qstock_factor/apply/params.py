"""`strategy_params_v1` 解析合并、覆盖优先级、λ 腿同步、哈希与 manifest 一致性门禁。

优先级：内置默认 < `--strategy-params-file` < 显式 dict 覆盖 < CLI 显式标量覆盖 < `--param KEY=VALUE` < `--tc`。
非有限值（NaN/±inf）直接拒绝（exit 2 `strategy_params_invalid`），绝不静默删键。
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from qstock_factor.domain.contracts import (
    default_strategy_params,
    validate_strategy_params,
)
from qstock_factor.errors import FactorCliError

RESEARCH_LOCK_KEYS = (
    "factor_return_lookback_T",
    "warmup_max_missing_slots",
    "min_cross_section_n",
    "min_joint_residual_df",
    "rebalance_phase_anchor_date",
)
SCHEMA_TOP_KEYS = frozenset(default_strategy_params().keys())
DEFAULT_STRATEGY_PARAMS = default_strategy_params()
STAMP_TAX_OFFICIAL_TEXT_VERIFIED = False
LIMIT_RULE_OFFICIAL_DOC_VERIFIED = False
stamp_tax_official_text_verified = STAMP_TAX_OFFICIAL_TEXT_VERIFIED
limit_rule_official_doc_verified = LIMIT_RULE_OFFICIAL_DOC_VERIFIED


def official_verification_disclosure() -> dict[str, Any]:
    """P0 官方原文文号/URL 未核验前恒 False，披露待核验说明。"""

    return {
        "stamp_tax_official_text_verified": False,
        "stamp_tax_official_doc_p0_ref": "财政部 税务总局 2023 年第 39 号公告（证券交易印花税减半）官方原文 URL 与文号待 P0 核验（库内分段表来自 T6 实测）",
        "limit_rule_official_doc_verified": False,
        "limit_rule_official_doc_p0_ref": "2026-07-06 起主板 ST 10% 涨跌幅切换官方公告文号与原文 URL 待 P0 核验（库内规则表 cn_limit_bands_v1 来自 #397 实测）",
    }


def _finite_float(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _assert_all_finite(obj: Any, path: str = "") -> None:
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise FactorCliError("strategy_params_invalid", f"非有限数值参数 {path}: {obj!r}")
        return
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _assert_all_finite(v, f"{path}.{k}" if path else str(k))
        return
    if isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _assert_all_finite(v, f"{path}[{i}]")
        return
    raise FactorCliError("strategy_params_invalid", f"不支持的参数值类型 {path}: {type(obj).__name__}")


def strategy_params_hash(p: Mapping[str, Any]) -> str:
    """canonical JSON（allow_nan=False）哈希。"""

    try:
        canonical = json.dumps(
            dict(p), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise FactorCliError("strategy_params_invalid", f"strategy_params 无法 canonical 序列化: {exc}") from exc
    import hashlib

    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _diff_leaves(default: Any, resolved: Any, prefix: str, out: dict[str, dict[str, Any]]) -> None:
    if isinstance(default, dict) and isinstance(resolved, dict):
        for k in sorted(set(default) | set(resolved)):
            dk = f"{prefix}.{k}" if prefix else str(k)
            _diff_leaves(default.get(k), resolved.get(k), dk, out)
        return
    if default != resolved:
        out[prefix] = {"default": default, "resolved": resolved}


def compute_override_diff(resolved: Mapping[str, Any], defaults: Mapping[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, dict[str, Any]] = {}
    _diff_leaves(defaults or default_strategy_params(), resolved, "", out)
    return out


def non_default_strategy_params(resolved: Mapping[str, Any]) -> bool:
    return strategy_params_hash(resolved) != strategy_params_hash(default_strategy_params())


def _load_file_overrides(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactorCliError("strategy_params_invalid", f"无法读取参数 JSON 文件 {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise FactorCliError("strategy_params_invalid", f"参数文件根必须为 JSON 对象: {p}")
    unknown = sorted(set(data) - SCHEMA_TOP_KEYS)
    if unknown:
        raise FactorCliError("strategy_params_invalid", f"参数文件包含 Schema 外未知顶层键: {unknown}")
    return data


def _parse_param_value(raw: str) -> Any:
    s = raw.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        if s.lower() == "true":
            return True
        if s.lower() == "false":
            return False
        return raw


def _apply_source(resolved: dict[str, Any], data: Mapping[str, Any], source_name: str) -> set[str]:
    unknown = sorted(set(data) - SCHEMA_TOP_KEYS)
    if unknown:
        raise FactorCliError("strategy_params_invalid", f"{source_name} 含未知顶层参数键: {unknown}")
    for k, v in data.items():
        if v is None:
            continue
        resolved[k] = copy.deepcopy(v)
    return {k for k, v in data.items() if v is not None}


def resolve_strategy_params(
    *,
    overrides: Mapping[str, Any] | None = None,
    params_file: str | Path | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
    param_overrides: Sequence[str] | None = None,
    tc: float | None = None,
    simulation_mode: str | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    defaults = default_strategy_params()

    # --tc 解耦保护优先级最高：tradable_sim 下无论其他参数如何先报 invalid_arguments exit 2
    tc_val: float | None = None
    if tc is not None:
        mode_for_tc = simulation_mode or (
            (cli_overrides or {}).get("simulation_mode_primary")
            or (overrides or {}).get("simulation_mode_primary")
            or defaults["simulation_mode_primary"]
        )
        # 若参数文件中写了 report_sim 而用户显式 tc 但未传 cli simulation_mode，先按文件 mode 判断
        if simulation_mode is None and (cli_overrides or {}).get("simulation_mode_primary") is None and (overrides or {}).get("simulation_mode_primary") is None and params_file is not None:
            f_data = _load_file_overrides(params_file)
            mode_for_tc = f_data.get("simulation_mode_primary", mode_for_tc)
        if mode_for_tc != "report_sim":
            raise FactorCliError("invalid_arguments", "--tc 仅对 report_sim 绑定模式合法，tradable_sim 传 --tc 会破坏解耦")
        if not _finite_float(tc) or float(tc) <= 0:
            raise FactorCliError("invalid_arguments", f"--tc 必须为正有限数值: {tc!r}")
        tc_val = float(tc)

    resolved = copy.deepcopy(defaults)
    explicit_keys: set[str] = set()

    if params_file is not None:
        explicit_keys |= _apply_source(resolved, _load_file_overrides(params_file), "参数文件")
    if overrides is not None:
        explicit_keys |= _apply_source(resolved, overrides, "覆盖参数")
    if cli_overrides is not None:
        explicit_keys |= _apply_source(resolved, cli_overrides, "CLI 覆盖")
    if param_overrides:
        for item in param_overrides:
            if "=" not in item:
                raise FactorCliError("invalid_arguments", f"--param 须为 KEY=VALUE 格式: {item!r}")
            k, raw_v = item.split("=", 1)
            key = k.strip()
            parts = key.split(".")
            if parts[0] not in SCHEMA_TOP_KEYS:
                raise FactorCliError("invalid_arguments", f"--param 未知键不在 Schema 顶层白名单: {key!r}")
            val = _parse_param_value(raw_v)
            if len(parts) == 1:
                resolved[key] = val
                explicit_keys.add(key)
            else:
                # 仅允许向默认对象已有的嵌套子键下钻（整对象替换仍是顶层赋值）
                cur: Any = resolved
                for p_key in parts[:-1]:
                    if not isinstance(cur, dict) or p_key not in cur:
                        raise FactorCliError("invalid_arguments", f"--param 未知嵌套路径不在 Schema 白名单: {key!r}")
                    cur = cur[p_key]
                leaf = parts[-1]
                if not isinstance(cur, dict) or leaf not in cur:
                    raise FactorCliError("invalid_arguments", f"--param 未知嵌套键不在 Schema 白名单: {key!r}")
                if key == "lambda_leg_split.lambda_b" or key == "lambda_leg_split.lambda_s":
                    explicit_keys.add("lambda_leg_split")
                cur[leaf] = val
                explicit_keys.add(key.split(".")[0])

    if simulation_mode is not None:
        if simulation_mode not in ("tradable_sim", "report_sim"):
            raise FactorCliError("invalid_arguments", f"未知 simulation_mode: {simulation_mode!r}")
        resolved["simulation_mode_primary"] = simulation_mode

    # 非显式给 lambda_leg_split 时随 lambda_opt 自动同步
    if "lambda_leg_split" not in explicit_keys:
        lo = resolved.get("lambda_opt")
        if lo is not None and _finite_float(lo):
            resolved["lambda_leg_split"] = {"lambda_b": float(lo) / 2.0, "lambda_s": float(lo) / 2.0}

    # cost_binding_mode 未显式给时随 simulation_mode 自动同步
    if "cost_binding_mode" not in explicit_keys:
        resolved["cost_binding_mode"] = "decoupled" if resolved.get("simulation_mode_primary") == "tradable_sim" else "bound_tc"

    if tc_val is not None:
        resolved["lambda_opt"] = tc_val
        resolved["lambda_leg_split"] = {"lambda_b": tc_val / 2.0, "lambda_s": tc_val / 2.0}
        resolved["slippage_buy"] = 0.0
        resolved["slippage_sell"] = 0.0

    _assert_all_finite(resolved)
    errs = validate_strategy_params(resolved)
    if errs:
        raise FactorCliError("strategy_params_invalid", "; ".join(errs))

    if manifest is not None:
        for k in RESEARCH_LOCK_KEYS:
            mv = manifest.get(k)
            if mv is not None and mv != resolved.get(k):
                raise FactorCliError(
                    "research_config_mismatch",
                    f"strategy_params.{k}={resolved.get(k)!r} 与 Factor Set Manifest {mv!r} 不一致（研究口径 5 键锁定）",
                )

    strategy_params_hash(resolved)
    return resolved


def stamp_tax_rate(params: Mapping[str, Any], trade_date: str) -> float:
    """按印花税分段表计算卖出印花税费率（仅卖出使用）。"""

    d = str(trade_date)[:10]
    sched = sorted(params["stamp_tax_sell_schedule"], key=lambda seg: seg.get("start_inclusive", "0000-01-01"))
    chosen: float | None = None
    for seg in sched:
        s_in = seg.get("start_inclusive")
        e_ex = seg.get("end_exclusive")
        if (s_in is None or d >= s_in) and (e_ex is None or d < e_ex):
            chosen = float(seg["rate"])
    if chosen is None:
        raise FactorCliError("strategy_params_invalid", f"stamp_tax_sell_schedule 未覆盖交易日 {d}")
    return chosen


def lp_leg_penalties(params: Mapping[str, Any]) -> tuple[float, float]:
    """返回 LP 目标中 `b`/`s` 腿的实际惩罚系数 (lambda_b_eff, lambda_s_eff)。

    decoupled: `lambda_b, lambda_s`（默认均 λ_opt/2，使 λ_opt/2·Σ(b+s) 与 λ_opt·(1/2)Σ|Δw| 恒等）；
    bound_tc (`report_sim`): `c_buy = TC/3, c_sell = 2TC/3`（其中 TC = params['lambda_opt']）。
    """

    if params.get("cost_binding_mode") == "bound_tc":
        tc_v = float(params["lambda_opt"])
        return tc_v / 3.0, 2.0 * tc_v / 3.0
    leg = params["lambda_leg_split"]
    return float(leg["lambda_b"]), float(leg["lambda_s"])
