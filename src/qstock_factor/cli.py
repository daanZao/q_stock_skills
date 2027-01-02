"""`qstock-factor` CLI 基座（T3 `materialize`/`inspect`，T7 #469 交付 `research`；Spec #459 §6.2）。

铁律：stdout 恒为唯一 JSON（日志/traceback 只走 stderr）；exit 0/1/2；
argparse 参数错误捕获转 `invalid_arguments` JSON（绝不输出非 JSON 到 stdout）。
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from collections.abc import Sequence
from typing import Any

from .domain.engine import CheckpointIntegrityError
from .domain.formula_registry import RegistryValidationError
from .errors import ERROR_KIND_TO_EXIT_CODE, FactorCliError
from .store import snapshots
from .store.inspection import inspect_store

_SENSITIVE_PARTS = ("TOKEN", "KEY", "SECRET")
_KNOWN_COMMANDS = ("materialize", "inspect", "research", "apply")


class _ArgparseError(Exception):
    pass


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        raise _ArgparseError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="qstock-factor",
        description="独立因子域本地命令（零上游、零 PG；交付 materialize、inspect、research 与 apply signal）",
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_JsonArgumentParser)

    p_mat = sub.add_parser("materialize", help="物化不可变因子值 Parquet 快照（幂等封板）")
    p_mat.add_argument("--store-dir", default=None, help="因子工件库根（仓库 git 工作区外）")
    p_mat.add_argument("--input-snapshot", required=True, help="外部冻结输入快照目录或 manifest.json 路径")
    p_mat.add_argument("--factor-set-manifest", default=None, help="Factor Set Manifest 路径（省略走 approved_default）")
    p_mat.add_argument("--start", default=None, help="起始交易日 YYYY-MM-DD（默认 2012-01-04）")
    p_mat.add_argument("--end", default=None, help="结束交易日 YYYY-MM-DD（默认快照非 Holdout 最大日）")
    p_mat.add_argument("--unseal-id", default=None, help="Holdout 解封授权 ID（未授权禁越界）")
    p_mat.add_argument("--max-runtime-seconds", type=int, default=3600, help="运行预算秒数上限（默认 3600）")

    p_ins = sub.add_parser("inspect", help="纯只读查看快照/清单/运行/磁盘视图")
    p_ins.add_argument("--store-dir", default=None, help="因子工件库根（省略按环境变量/默认路径）")
    p_ins.add_argument("--snapshot-id", default=None, help="单个因子值快照 ID")
    p_ins.add_argument("--factor-set-id", default=None, help="按因子集 ID 过滤清单摘要")
    p_ins.add_argument("--factor-set-version", default=None, help="按因子集版本过滤清单摘要")
    p_ins.add_argument("--run-id", default=None, help="查看指定 run 的 Run Manifest 与 receipt")

    p_res = sub.add_parser("research", help="自研主口径因子研究并发布不可变 factor_research_report/v2")
    p_res.add_argument("--store-dir", default=None, help="因子工件库根（仓库 git 工作区外）")
    p_res.add_argument("--input-snapshot", required=True, help="外部冻结输入快照目录或 manifest.json 路径")
    p_res.add_argument("--factor-snapshot", required=True, help="T3 因子值快照 ID 或目录路径")
    p_res.add_argument("--factor-set-manifest", default=None, help="Factor Set Manifest 路径（省略走 approved_default）")
    p_res.add_argument("--start", default=None, help="请求起始日 YYYY-MM-DD（Holdout 默认截断 <2022-01-04）")
    p_res.add_argument("--end", default=None, help="请求结束日 YYYY-MM-DD")
    p_res.add_argument("--unseal-id", default=None, help="T5 已授权 Holdout 解封 ID（一次性 unseal_once）")
    p_res.add_argument("--residual-scale-mode", default=None, help="残差尺度模式（非空须与 manifest 一致，否则 exit 2）")
    p_res.add_argument("--quantile-factors", default=None, help="启用 quantile_html 的因子列表（逗号分隔，与 --all-factors 互斥）")
    p_res.add_argument("--all-factors", action="store_true", help="全部评估因子启用 quantile_html（与 --quantile-factors 互斥）")
    p_res.add_argument("--no-ap", action="store_true", help="跳过全部 AP 辅助块（不产生 ap_aux_ic_daily.parquet）")
    p_res.add_argument("--ap-venv", default=None, help="AP 隔离 venv 根目录（默认 ~/.venvs/qstock-factor-research）")
    p_res.add_argument("--run-selection-rule", default=None, help="本地筛选规则（仅 local_screen_abs_ir_v1）")
    p_res.add_argument("--emit-candidate-manifest", nargs="?", const=True, default=None, help="在指定路径生成 draft 候选清单（须配 --run-selection-rule）")
    p_res.add_argument("--ap-total-timeout-seconds", type=float, default=3600.0, help="AP quantile_html 总超时预算秒数（默认 3600）")

    p_app = sub.add_parser("apply", help="LP 组合构建与应用（T8 交付 signal 目标权重信号）")
    p_app.add_argument("--mode", required=True, choices=["signal", "backtest"], help="应用模式（signal 或 backtest）")
    p_app.add_argument("--store-dir", default=None, help="因子工件库根（仓库 git 工作区外）")
    p_app.add_argument("--input-snapshot", required=True, help="外部冻结输入快照目录或 manifest.json 路径")
    p_app.add_argument("--factor-snapshot", required=True, help="T3 因子值快照 ID 或目录路径")
    p_app.add_argument("--factor-set-manifest", default=None, help="Factor Set Manifest 路径（省略走 approved_default）")
    p_app.add_argument("--risk-model", default=None, help="风险模型版本（须与 X_style 快照一致）")
    p_app.add_argument("--strategy-params-file", default=None, help="strategy_params_v1 JSON 文件（未知键拒绝）")
    p_app.add_argument("--start", default=None, help="回测起始日（signal 模式禁用）")
    p_app.add_argument("--end", default=None, help="回测结束日（signal 模式禁用）")
    p_app.add_argument("--as-of-date", default=None, help="显式历史信号目标日 YYYY-MM-DD（打 historical_signal_as_of）")
    p_app.add_argument("--as-of-open", action="store_true", help="开盘可执行信号（须与 --open-input-snapshot 成对）")
    p_app.add_argument("--open-input-snapshot", default=None, help="开盘输入快照路径（仅与 --as-of-open 成对使用）")
    p_app.add_argument("--portfolio-state", default=None, help="持仓/上期权重文件（默认使用基准权重代理）")
    p_app.add_argument("--initial-capital", type=float, default=1.0, help="初始资金归一化基数（默认 1.0）")
    p_app.add_argument("--delta-ind", type=float, default=None, help="行业偏离容忍 δ_ind")
    p_app.add_argument("--delta-style", type=float, default=None, help="风格偏离容忍 δ_style")
    p_app.add_argument("--lambda-opt", type=float, default=None, help="换手惩罚系数 λ_opt（未显式腿拆分时同步腿值）")
    p_app.add_argument("--slippage-buy", type=float, default=None, help="买入滑点")
    p_app.add_argument("--slippage-sell", type=float, default=None, help="卖出滑点")
    p_app.add_argument("--limit-detection-mode", default=None, choices=["exact_raw_limit_price", "ratio_approx_degraded"], help="涨跌停判别模式")
    p_app.add_argument("--held-missing-alpha-policy", default=None, choices=["zero_neutral_alpha", "lock_sell", "force_sell"], help="持仓缺 alpha 策略")
    p_app.add_argument("--param", action="append", default=None, help="顶层或嵌套点路径参数覆盖 KEY=VALUE（可重复）")
    p_app.add_argument("--tc", type=float, default=None, help="绑成本系数 TC（仅 report_sim）")
    p_app.add_argument("--simulation-mode", default=None, choices=["tradable_sim", "report_sim"], help="模拟口径模式")
    p_app.add_argument("--scenario-matrix", default=None, help="场景矩阵（仅 backtest）")
    p_app.add_argument("--unseal-id", default=None, help="T5 已授权 Holdout 解封 ID")
    p_app.add_argument("--require-main-acceptance", action="store_true", help="要求 main_acceptance_passed 否则 exit 1 main_acceptance_not_met")
    p_app.add_argument("--benchmark-weights", default=None, help="中证500 基准权重 b 快照目录或 manifest 路径")
    return parser


def _is_sensitive(name: str) -> bool:
    up = name.upper()
    return any(part in up for part in _SENSITIVE_PARTS)


def _params_echo_from_argv(argv: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if not tok.startswith("--"):
            i += 1
            continue
        body = tok[2:]
        inline = "=" in body
        key, val = body.split("=", 1) if inline else (body, None)
        sensitive = _is_sensitive(key)
        if inline:
            if not sensitive:
                out[key] = val
        else:
            next_is_val = (i + 1 < n) and not argv[i + 1].startswith("--")
            if next_is_val:
                if not sensitive:
                    out[key] = argv[i + 1]
                i += 1  # 敏感值也必须跳过，不能泄到参数回显里
            elif not sensitive:
                out[key] = True
        i += 1
    return out


def _params_echo_from_namespace(ns: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in vars(ns).items():
        if _is_sensitive(str(k)) or k == "command":
            continue
        if v is None or isinstance(v, (str, int, float, bool, list)):
            out[k] = v
        else:
            out[k] = str(v)
    return out


def _emit(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    first = raw_argv[0] if raw_argv else ""
    cmd_echo = first if first in _KNOWN_COMMANDS else "materialize"
    try:
        parser = build_parser()
        try:
            ns = parser.parse_args(raw_argv)
        except _ArgparseError as exc:
            payload = {
                "status": "error",
                "command": cmd_echo,
                "error_kind": "invalid_arguments",
                "message": str(exc),
                "params_echo": _params_echo_from_argv(raw_argv),
                "run_id": None,
            }
            _emit(payload)
            return 2
        except SystemExit as exc:  # --help 正常 exit 0（argparse 已写 help 到 stdout）
            return int(exc.code or 0)

        cmd = ns.command

        params_echo = _params_echo_from_namespace(ns)
        try:
            if cmd == "materialize":
                result = snapshots.materialize_snapshot(
                    input_snapshot=ns.input_snapshot,
                    store_root=ns.store_dir,
                    factor_set_manifest=ns.factor_set_manifest,
                    start_date=ns.start,
                    end_date=ns.end,
                    unseal_id=ns.unseal_id,
                    max_runtime_seconds=ns.max_runtime_seconds,
                )
            elif cmd == "research":
                from .research.engine import run_factor_research

                result = run_factor_research(
                    input_snapshot=ns.input_snapshot,
                    factor_snapshot=ns.factor_snapshot,
                    factor_set_manifest=ns.factor_set_manifest,
                    store_dir=ns.store_dir,
                    start=ns.start,
                    end=ns.end,
                    unseal_id=ns.unseal_id,
                    residual_scale_mode=ns.residual_scale_mode,
                    quantile_factors=ns.quantile_factors,
                    all_factors=bool(ns.all_factors),
                    no_ap=bool(ns.no_ap),
                    ap_venv=ns.ap_venv,
                    run_selection_rule=ns.run_selection_rule,
                    emit_candidate_manifest=ns.emit_candidate_manifest,
                    ap_total_timeout_seconds=float(ns.ap_total_timeout_seconds),
                )
            elif cmd == "apply":
                from .apply.engine import run_factor_apply

                result = run_factor_apply(
                    mode=ns.mode,
                    input_snapshot=ns.input_snapshot,
                    factor_snapshot=ns.factor_snapshot,
                    store_dir=ns.store_dir,
                    factor_set_manifest=ns.factor_set_manifest,
                    risk_model=ns.risk_model,
                    strategy_params_file=ns.strategy_params_file,
                    start=ns.start,
                    end=ns.end,
                    as_of_date=ns.as_of_date,
                    as_of_open=bool(ns.as_of_open),
                    open_input_snapshot=ns.open_input_snapshot,
                    portfolio_state=ns.portfolio_state,
                    initial_capital=float(ns.initial_capital),
                    delta_ind=ns.delta_ind,
                    delta_style=ns.delta_style,
                    lambda_opt=ns.lambda_opt,
                    slippage_buy=ns.slippage_buy,
                    slippage_sell=ns.slippage_sell,
                    limit_detection_mode=ns.limit_detection_mode,
                    held_missing_alpha_policy=ns.held_missing_alpha_policy,
                    param=ns.param,
                    tc=ns.tc,
                    simulation_mode=ns.simulation_mode,
                    scenario_matrix=ns.scenario_matrix,
                    unseal_id=ns.unseal_id,
                    require_main_acceptance=bool(ns.require_main_acceptance),
                    benchmark_weights=ns.benchmark_weights,
                )
            else:
                result = inspect_store(
                    ns.store_dir,
                    snapshot_id=ns.snapshot_id,
                    factor_set_id=ns.factor_set_id,
                    factor_set_version=ns.factor_set_version,
                    run_id=ns.run_id,
                )
        except FactorCliError as exc:
            print(f"[qstock-factor] {exc.error_kind}: {exc.message}", file=sys.stderr)
            err_payload: dict[str, Any] = {
                "status": "error",
                "command": cmd,
                "error_kind": exc.error_kind,
                "message": exc.message,
                "params_echo": params_echo,
                "run_id": exc.run_id,
            }
            details = getattr(exc, "details", None)
            if isinstance(details, dict):
                for dk, dv in details.items():
                    err_payload.setdefault(dk, dv)
            _emit(err_payload)
            return ERROR_KIND_TO_EXIT_CODE[exc.error_kind]
        except CheckpointIntegrityError as exc:
            kind = "recursion_anchor_violation"
            _emit({
                "status": "error", "command": cmd, "error_kind": kind,
                "message": str(exc), "params_echo": params_echo, "run_id": None,
            })
            return ERROR_KIND_TO_EXIT_CODE[kind]
        except RegistryValidationError as exc:
            kind = "manifest_schema_invalid"
            _emit({
                "status": "error", "command": cmd, "error_kind": kind,
                "message": str(exc), "params_echo": params_echo, "run_id": None,
            })
            return ERROR_KIND_TO_EXIT_CODE[kind]

        result.setdefault("status", "ok")
        result["command"] = cmd
        _emit(result)
        return 0

    except Exception as exc:  # noqa: BLE001 - CLI 边界兜底保证 stdout 唯一 JSON，traceback 只写 stderr
        traceback.print_exc(file=sys.stderr)
        kind = "store_root_invalid"
        _emit({
            "status": "error", "command": cmd_echo, "error_kind": kind,
            "message": f"未预期内部异常: {type(exc).__name__}: {exc}",
            "params_echo": _params_echo_from_argv(raw_argv), "run_id": None,
        })
        return ERROR_KIND_TO_EXIT_CODE[kind]
