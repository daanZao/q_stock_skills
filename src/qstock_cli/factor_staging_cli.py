"""外部数据获取侧 Parquet staging 与输入快照封板 CLI（#462 D0）。

入口：`python -m qstock_cli.factor_staging_cli <subcommand>`（不新增 console script、不扩展 `qstock-scheduler`）。
输出契约：stdout 仅打印单个 JSON（`{"ok": ...}`），退出码 `0` 成功、`1` 运行/完整性失败、`2` 参数错误；
所有错误与日志脱敏 token / DSN 口令。
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .factor_staging.common import (
    ContentValidationError,
    ContentValidationRefusalError,
    FactorStagingError,
    SnapshotIntegrityError,
    mask_secret,
)


class _CliUsageError(ValueError):
    pass


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _CliUsageError(message)


def _csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [x.strip() for x in str(raw).split(",") if x.strip()]


def _load_lines_or_json(path_str: str) -> list[str]:
    p = Path(path_str)
    text = p.read_text(encoding="utf-8").strip()
    if text.startswith("["):
        return [str(x) for x in json.loads(text)]
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


def _parse_shard_arg(val: str) -> tuple[Path, str, str | None]:
    parts = val.split(":", 2)
    if len(parts) == 2:
        return Path(parts[0]), parts[1], f"{parts[1]}/{Path(parts[0]).name}"
    if len(parts) == 3 and parts[1]:
        return Path(parts[0]), parts[1], parts[2]
    raise _CliUsageError(f"--shard 格式应为 SRC:KIND 或 SRC:KIND:REL，收到: {val}")


def build_parser() -> argparse.ArgumentParser:
    p = _JsonArgumentParser(prog="python -m qstock_cli.factor_staging_cli", description="外部数据侧 Parquet staging 与输入快照封板工具（#462 D0）")
    sub = p.add_subparsers(dest="subcommand", required=True)

    s_pg = sub.add_parser("export-pg-snapshot", help="PG 只读事务导出交易日历/指数日线/申万行业及可选 retired raw")
    s_pg.add_argument("--dsn", default=None, help="PG 连接串（默认取环境变量 PG_DSN）")
    s_pg.add_argument("--out-dir", required=True)
    s_pg.add_argument("--index-codes", default="000905,000300", help="逗号分隔指数代码（库内 index_code 如 000905）")
    s_pg.add_argument("--calendar-index-code", default="000905", help="推导交易日历所用指数代码")
    s_pg.add_argument("--start-date", default=None)
    s_pg.add_argument("--end-date", default=None)
    s_pg.add_argument("--statement-timeout-ms", type=int, default=120000)
    s_pg.add_argument("--raw-source-dsn", default=None, help="外部 retired stock_daily_raw 所在库只读 DSN（需 --approve-raw-source）")
    s_pg.add_argument("--approve-raw-source", action="store_true", help="显式批准连接 --raw-source-dsn 指定的外部源库")

    s_ts = sub.add_parser("fetch-tushare-staging", help="Tushare Parquet staging（窄窗+二分+canonical去重+收据恢复）")
    s_ts.add_argument("--out-dir", required=True)
    s_ts.add_argument("--apis", required=True, help="逗号分隔 API 列表（income/balancesheet/cashflow/daily_basic/adj_factor/index_weight/namechange/stock_basic）")
    s_ts.add_argument("--start-date", default="20050101")
    s_ts.add_argument("--end-date", default="20211231")
    s_ts.add_argument("--window-years", type=int, default=4)
    s_ts.add_argument("--window-days", type=int, default=None)
    s_ts.add_argument("--ts-codes", default=None, help="逗号分隔 ts_code（不传则按全市场单次查询，适合 index_weight/daily_basic）")
    s_ts.add_argument("--trade-dates", default=None, help="daily_basic/adj_factor 用逗号分隔交易日（YYYYMMDD）")
    s_ts.add_argument("--trade-dates-file", default=None, help="交易日列表文件（每行一个或 JSON 数组）")
    s_ts.add_argument("--index-code", default="000905.SH")
    s_ts.add_argument("--list-statuses", default="L,D", help="Tushare stock_basic list_status 列表")
    s_ts.add_argument("--report-type-priority", default="1")
    s_ts.add_argument("--min-interval-s", type=float, default=0.5)
    s_ts.add_argument("--max-consecutive-failures", type=int, default=5)
    s_ts.add_argument("--retry-content-validation-failed", action="store_true", help="人工核查后显式重抓 content_validation_failed 收据单元")
    s_ts.add_argument("--allow-holdout", action="store_true")

    s_bs = sub.add_parser("fetch-baostock-raw-staging", help="Baostock raw 14列/adjust_factor/stock_basic staging（需显式 --approve-lease）")
    s_bs.add_argument("--out-dir", required=True)
    s_bs.add_argument("--tasks", default="stock_basic,raw_daily,adjust_factor")
    s_bs.add_argument("--codes", default=None, help="逗号分隔股票代码（sh.600000 或 600000）；缺省可由 stock_basic 派生")
    s_bs.add_argument("--start-date", default="20090105")
    s_bs.add_argument("--end-date", default="20211231")
    s_bs.add_argument("--adjust-start-date", default="20090105")
    s_bs.add_argument("--approve-lease", action="store_true", help="显式批准本命令 acquire baostock 实例租约")
    s_bs.add_argument("--lock-dir", default=None)
    s_bs.add_argument("--no-manage-lease", action="store_true", help="外部已持有有效租约时不由本工具 acquire/release")
    s_bs.add_argument("--ignore-quiet-window", action="store_true")
    s_bs.add_argument("--no-delisted-codes", action="store_true", help="由 stock_basic 派生代码池时不含 status='0'")
    s_bs.add_argument("--retry-content-validation-failed", action="store_true")
    s_bs.add_argument("--allow-holdout", action="store_true")

    s_fz = sub.add_parser("freeze-input-snapshot", help="组合已核验 staging 分片原子封板为 factor_input_snapshot_manifest/v1，或 --verify 纯只读核验")
    s_fz.add_argument("--verify", action="store_true", help="纯只读复核 manifest 与全部文件 SHA256/行数/input_data_version")
    s_fz.add_argument("--out-dir", required=True)
    s_fz.add_argument("--shard", action="append", default=[], help="可重复：SRC:KIND 或 SRC:KIND:REL")
    s_fz.add_argument("--staging-dir", action="append", default=[], help="可重复：已核验 staging 目录（含 manifest.json）")
    s_fz.add_argument("--panel-npz", default=None, help="可选：#413 格式 panel_full.npz 转成长表 panel/daily.parquet")
    s_fz.add_argument("--date-start", default=None)
    s_fz.add_argument("--date-end", default=None)
    s_fz.add_argument("--price-common-anchor-date", default="2021-12-31")
    s_fz.add_argument("--snapshot-version", default="1.0.0")
    s_fz.add_argument("--universe-codes", default=None)
    s_fz.add_argument("--universe-rule-version", default="hs_a_non_st_bj_excl_pit_sw_v1")
    s_fz.add_argument("--universe-includes-delisted", action="store_true")
    s_fz.add_argument("--delisted-staging-file", default=None)
    s_fz.add_argument("--delisted-as-of-date", default=None)
    s_fz.add_argument("--version-observation-mode", default="single_f_ann_date_observed_only")
    s_fz.add_argument("--report-type-priority", default="1")
    s_fz.add_argument("--partial-test-mode", action="store_true")
    s_fz.add_argument("--allow-holdout-window", action="store_true")
    return p


def _run_command(args: argparse.Namespace) -> dict[str, Any]:
    if args.subcommand == "export-pg-snapshot":
        from .factor_staging.pg_export import export_pg_snapshot

        dsn = args.dsn or os.environ.get("PG_DSN")
        if not dsn:
            raise _CliUsageError("export-pg-snapshot 需要 --dsn 或环境变量 PG_DSN")
        return export_pg_snapshot(
            dsn=dsn, out_dir=args.out_dir,
            index_codes=_csv_list(args.index_codes), calendar_index_code=args.calendar_index_code,
            start_date=args.start_date, end_date=args.end_date,
            statement_timeout_ms=args.statement_timeout_ms,
            raw_source_dsn=args.raw_source_dsn, approve_raw_source=args.approve_raw_source,
        )

    if args.subcommand == "fetch-tushare-staging":
        from .factor_staging.tushare import run_tushare_staging

        trade_dates = _csv_list(args.trade_dates) or (_load_lines_or_json(args.trade_dates_file) if args.trade_dates_file else None)
        return run_tushare_staging(
            out_dir=args.out_dir, apis=_csv_list(args.apis),
            start_date=args.start_date, end_date=args.end_date,
            window_years=args.window_years, window_days=args.window_days,
            ts_codes=_csv_list(args.ts_codes) or None, trade_dates=trade_dates,
            index_code=args.index_code, list_statuses=_csv_list(args.list_statuses) or ["L", "D"],
            report_type_priority=tuple(_csv_list(args.report_type_priority) or ["1"]),
            min_interval_s=args.min_interval_s, max_consecutive_transport_failures=args.max_consecutive_failures,
            retry_content_validation_failed=args.retry_content_validation_failed,
            allow_holdout=args.allow_holdout,
        )

    if args.subcommand == "fetch-baostock-raw-staging":
        from .factor_staging.baostock_staging import run_baostock_raw_staging

        return run_baostock_raw_staging(
            out_dir=args.out_dir, tasks=_csv_list(args.tasks), codes=_csv_list(args.codes) or None,
            start_date=args.start_date, end_date=args.end_date, adjust_start_date=args.adjust_start_date,
            approve_lease=args.approve_lease, lock_dir=args.lock_dir,
            manage_lease=not args.no_manage_lease, ignore_quiet_window=args.ignore_quiet_window,
            include_delisted_codes=not args.no_delisted_codes,
            retry_content_validation_failed=args.retry_content_validation_failed,
            allow_holdout=args.allow_holdout,
        )

    if args.subcommand == "freeze-input-snapshot":
        from .factor_staging.freeze import freeze_input_snapshot, verify_input_snapshot

        if args.verify:
            return verify_input_snapshot(args.out_dir)
        return freeze_input_snapshot(
            out_dir=args.out_dir,
            shards=[_parse_shard_arg(s) for s in args.shard],
            staging_dirs=args.staging_dir, panel_npz=args.panel_npz,
            date_start=args.date_start, date_end=args.date_end,
            price_common_anchor_date=args.price_common_anchor_date,
            snapshot_version=args.snapshot_version,
            universe_codes=_csv_list(args.universe_codes) or None,
            universe_rule_version=args.universe_rule_version,
            universe_includes_delisted=args.universe_includes_delisted,
            delisted_staging_file=args.delisted_staging_file,
            delisted_as_of_date=args.delisted_as_of_date,
            version_observation_mode=args.version_observation_mode,
            report_type_priority=tuple(_csv_list(args.report_type_priority) or ["1"]),
            partial_test_mode=args.partial_test_mode,
            allow_holdout_window=args.allow_holdout_window,
        )

    raise _CliUsageError(f"未知子命令: {args.subcommand}")


def main(argv: Sequence[str] | None = None) -> int:
    token = os.environ.get("TUSHARE_TOKEN")
    try:
        parser = build_parser()
        try:
            args = parser.parse_args(list(argv) if argv is not None else None)
        except SystemExit as se:
            return int(se.code or 0)
        result = _run_command(args)
        if "manifest" in result and args.subcommand == "freeze-input-snapshot" and not args.verify:
            summary = {k: v for k, v in result.items() if k != "manifest"}
        else:
            summary = result
        out_text = json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str)
        out_text = mask_secret(out_text, token)
        print(out_text)
        return 0 if summary.get("ok", True) else 1
    except (_CliUsageError, ValueError) as exc:
        err = {"ok": False, "error": {"code": "invalid_arguments", "message": mask_secret(str(exc), token)}}
        print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 2
    except SnapshotIntegrityError as exc:
        err = {"ok": False, "error": {"code": "input_snapshot_integrity_error", "message": mask_secret(str(exc), token)}}
        print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 1
    except (ContentValidationRefusalError, ContentValidationError) as exc:
        err = {"ok": False, "error": {"code": "content_validation_failed", "message": mask_secret(str(exc), token)}}
        print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 1
    except FactorStagingError as exc:
        err = {"ok": False, "error": {"code": "factor_staging_error", "message": mask_secret(str(exc), token)}}
        print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI 顶层统一收口为单 JSON
        from qstock_core.runtime.baostock_errors import BaostockError

        if isinstance(exc, BaostockError):
            err = {"ok": False, "error": {"code": str(getattr(exc, "kind", "baostock_error")), "message": mask_secret(str(exc), token)}}
            print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 1
        err = {"ok": False, "error": {"code": "internal_error", "message": mask_secret(f"{type(exc).__name__}: {exc}", token)}}
        print(json.dumps(err, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
