"""qstock-scheduler：调度 CLI（直调 tools_* 核心层，不经 MCP 协议层）。

子命令：
  close [--date YYYYMMDD]    收盘后批：盘面五 section（boards/zt_pool/
                             strong_stocks/lhb/indices）快照采集，各 section
                             独立成败报告、逐 section 落采集台账（台账由
                             tools_board 内联记录，本层不重复落账）。
                             boards 行业段走申万官网单源链（issue #118，
                             spec #111），申万不发布字段以
                             planned_absent_fields 声明；概念成分积累已摘除
                             （概念维度退役，issue #119 准入闸未过，#106
                             弃用方案：em 成分字典存量行保留只读）。在册
                             planned_absent（第四态，issue #113）的 section
                             占位通过：响应
                             status=planned_absent、不计失败、不影响退出码。
                             lhb section 走专用链（交易所官方单源，issue #114/
                             #121；新浪互补校验走 lhb --check 对拍）。
  morning [--date YYYYMMDD]  次晨批：baostock 一把抓前一交易日全市场 raw
                             + 逐日累计因子与 hfq/anchor 重建（issue #161）
                             + 7 大指数尾行补漏 + 申万板块分析报表估值维度。
                             默认目标日为前一交易日；仅全部校验通过才 verified。
  backfill [--start D] [--end D] [--source sw]
                             板块历史回补（issue #121 定稿申万单源）：申万官网
                             trend 指数全历史回补申万双级口径行（issue #118，
                             默认窗口 19990101~前一交易日，历史深至 1999），
                             回补行 source='swsresearch'。东财 push2his 回补
                             已随 issue #121 摘除。CLI 专用路径，不经历史
                             日期防线。
  adj-backfill [--start D] [--end D | --trading-days N] [--limit N] [--force]
                             复权回填（issue #163，spec #158 §6.1/§6.2）：
                             逐日全市场累计因子事件 + 全市场 baostock raw，
                             本地反推事件票 B0、无事件票 B0=1 并重建 hfq/state。
                             断点续跑读采集台账；--force 整窗重抓；--limit 仅
                             限制事件票本地重建，供小样本冒烟。
                             官方手册见 docs/adj-backfill-cli.md。
  adj-acceptance --migration-dir DIR [--smoke-days 3|4|5]
                             复权迁移八项硬验收（issue #165，spec #158 §7）：
                             本地全量结构/事件 + Golden/样本 + 四表哈希；默认
                             零上游只读，显式 smoke 才请求 3–5 个连续交易日。
                             官方手册见 docs/adj-acceptance-cli.md。
  adj-switch status|cutover|rollback|roll-forward [--report-dir DIR]
                             复权全局切读、立即/修复回滚与 roll-forward（#166）；
                             开发演练仅限 qstock_test，生产执行归 #184。零上游请求，
                             手册见 docs/adj-switch-cli.md。
  sw-boards [--date D] [--check] [--level 1|2|all] [--limit N]
                             申万板块固定入口（issue #118）：默认抓申万
                             双级实时快照落 market_boards（收盘后调用即当日
                             收盘截面；与 close 的 boards 段同链，供 boards
                             单段重跑/冒烟）；--check 三方位对拍（申万官网
                             vs 库内落库行 vs 库内自算，不落库），--limit
                             只对拍前 N 个板块（冒烟用）。
  sw-dict [--url U]          申万成分字典在线刷新（issue #118）：官网分类
                             xls 直链下载 → 解析 → 清空重载 'sw' 体系
                             （含北交所归属），复用 import_board_classification
                             事务语义，幂等可重复。
  daily [--codes A,B] [--all] [--limit N] [--date D | --start D --end D]
        [--adj qfq|hfq|none] [--check] [--throttle SEC]
                             个股日线固定入口（issue #112，spec #111）：
                             默认走 腾讯→新浪→baostock fallback 链抓取落库；
                             --check 三源直取对拍（不落库）。--all 从
                             stock_list 取全市场（建议配 --throttle 1 避风控）。
  fundamentals --codes A,B   基本面透传固定入口（issue #115，spec #111）：
                             逐 code 走 get_fundamentals 链（akshare→baostock，
                             估值走百度股市通、base_info planned_absent）出
                             状态报告；proxy 面不落库，可挂定时任务做链路巡检。
  snapshot [--date D] [--check] [--limit N]
                             全市场快照固定入口（issue #116，spec #111）：
                             默认走 腾讯批量报价→腾讯 rank→新浪 三层链抓取
                             落库；--check 三源直取对拍（不落库）。
  index [--codes A,B] [--date D | --start D --end D] [--verify]
                             指数日线固定入口（issue #117，spec #111）：
                             默认走 腾讯→baostock 链抓取落库（断档回填/T+0
                             当日行补采）；--verify 纯读覆盖核验（对照交易日历
                             列缺口），不写库。缺省代码 = 7 大指数白名单。
  lhb [--date D] [--start D --end D | --trading-days N] [--check]
       [--fallback ths] [--force]
                             龙虎榜固定入口：单日实时抓取；历史仅 basic/statistic，
                             深圳同花顺主采、完整官方日保留，--force 整窗重抓；
                             staging 优先复用库内数据（ADR 0016）。
  coverage [--start D --end D | --trading-days N] [--adj qfq|none]
                             历史分析窗口覆盖核验，纯读不触发抓取；缺省 qfq，none=raw。
  limitpool [--date D] [--probe]
                             涨停池固定入口（issue #120，spec #111）：zt_pool
                             三池经同花顺涨停揭秘低频纪律抓取落库（每日每池
                             一次、长退避、封禁探测；当日已采集即跳过），
                             strong_stocks 库内自算（60日新高 ∪ 近10日多次
                             涨停）。--probe 只做封禁探测（单次页面请求，不打
                             dataapi），不落库。
  parity [--date D] [--faces LIST] [--window N] [--limit N] [--no-probe]
                             迁移总验收对拍（issue #122，spec #111）：五核心面
                             （boards/snapshot/indices/lhb/zt_pool）逐面对拍 +
                             库内历史连续性检查，全程不落库（纯读 + 逐源直取 +
                             THS 页面级探测）。复用各面 parity 工具；zt_pool
                             跨源对拍不可行（ADR 0012）以探测 + 连续性为证据；
                             手册见 docs/parity-cli.md。
  stock-list [--check]       股票清单固定入口（issue #122 长尾验收）：默认经
                             fallback 链（akshare 交易所官网 →
                             baostock，efinance 已随 issue #121 退役）
                             抓取按 code 幂等落 stock_list 并落台账
                             （清单链健康巡检/冒烟）；--check 逐源独立抓取互证
                             （行数/代码集合差集/北交所覆盖），不落库；手册见
                             docs/stock-list-cli.md。
  baostock-lock status
                release --force
                             baostock 实例租约（issue #173，ADR 0019）：数据命令
                             首次实际抓取时自动 acquire，整个命令复用并在 finally
                             关会话、release。公开锁命令仅 status 与人工确认 stale
                             后的 force；status 显示 entry/PID/instance_id、持有者、
                             token 与预算。锁操作不登录、不查询 baostock。
                             详见 docs/baostock-lease.md。

退出码：0 = 全部 section/part 成功（含 empty 无数据，非故障）；1 = 任一
section/part 失败或输入非法（失败明细在 stdout JSON）；2 = 参数错误
（argparse）。异常收敛为结构化 JSON 错误输出，不向调用方抛栈。
"""

import argparse
import logging
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Sequence

from .adapters import BoardAdapter, SnapshotAdapter
from .baostock_api import BaostockApi
from .baostock_breaker import ConnectionFailureBreaker
from .baostock_errors import BaostockError
from .baostock_lease import BaostockLease, LeaseContext, use_lease_context
from .adjustment_acceptance import run_adjustment_acceptance
from .adjustment_backfill import run_adjustment_backfill
from .adjustment_switch import run_adjustment_switch
from .cli_output import CliOutput
from .daily_parity import compare_daily_sources
from .dates import normalize_date, today_str, trading_day_window
from .db import connect
from .fetch_chain import (
    AllSourcesFailed,
    aggregate_error_kind,
    fetch_stock_list_with_fallback,
)
from .ledger import record_collection, summarize_attempted
from .output import aggregate_batch_status
from .direct_delivery import run_direct_export, run_direct_restore
from .derived_replay import run_derived_replay
from .qfq_acceptance import run_incremental_acceptance, run_qfq_acceptance
from .qfq_backfill import finalize_qfq_backfill_cleanup, run_qfq_backfill
from .qfq_cutover import run_qfq_cutover_acceptance
from .qfq_mixed_import import run_qfq_mixed_import
from .qfq_refresh import run_qfq_refresh
from .parity_acceptance import run_parity_acceptance
from .repository import select_all_qfq_pending, select_stock_codes, upsert_stock_list
from .runtime_policy import DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS
from .snapshot_parity import compare_snapshot_sources
from .stock_list_parity import compare_stock_list_sources
from .sw_board_parity import compare_sw_board_sources
from .tools_backfill import fetch_sw_boards_backfill
from .tools_baostock import (
    BAOSTOCK_BATCH_STOP_ERRORS,
    BAOSTOCK_ERROR_FIELDS,
    baostock_error,
    baostock_lock,
)
from .tools_board import fetch_board_snapshot
from .tools_coverage import verify_history_coverage
from .tools_daily import fetch_daily
from .tools_init import init_database
from .tools_lhb import compare_lhb_sources, fetch_lhb_backfill, fetch_lhb_day
from .tools_morning import fetch_morning_batch
from .tools_snapshot import fetch_market_snapshot

CLOSE_SECTIONS = ("indices", "boards", "zt_pool", "strong_stocks", "lhb")

cli_output = CliOutput()
_EMIT_CAPTURE: ContextVar[list[dict] | None] = ContextVar(
    "qstock_cli_emit_capture", default=None
)


def _emit(payload: dict) -> None:
    captured = _EMIT_CAPTURE.get()
    if captured is None:
        cli_output.emit(payload)
    else:
        captured.append(payload)


def cmd_baostock_lock(
    action: str,
    *,
    owner: str | None = None,
    reason: str | None = None,
    force: bool = False,
    command: str | None = None,
) -> int:
    """baostock 显式租约：只读写本地文件，无活动会话时不触 baostock。"""
    payload = baostock_lock(
        action,
        owner=owner,
        reason=reason,
        force=force,
        command=command,
    )
    payload["job"] = "baostock-lock"
    payload.setdefault("action", action)
    _emit(payload)
    return 0 if payload.get("status") == "ok" else 1


def cmd_init(*, adapters=None, snapshot_adapters=None, index_adapters=None) -> int:
    """首次安装与轻量初始化：schema、股票清单、快照和主要指数日线。"""
    result = init_database(
        adapters=adapters,
        snapshot_adapters=snapshot_adapters,
        index_adapters=index_adapters,
    )
    _emit({"job": "init", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_close(date_arg: str | None,
              adapters: Sequence[BoardAdapter] | None = None,
              lhb_adapters: Sequence[BoardAdapter] | None = None) -> int:
    """收盘后批：五 section 盘面快照。任一 section 失败 exit 1。"""
    result = fetch_board_snapshot(
        trade_date=date_arg, sections=list(CLOSE_SECTIONS), adapters=adapters,
        lhb_adapters=lhb_adapters)
    failed = result.get("failed_sections")
    if failed is None:
        # 参数解析等前置失败（fetch_board_snapshot 的 error 契约，无 sections）
        _emit({"status": "error", "job": "close",
               "error": result.get("error", "未知错误")})
        return 1
    partial = [
        name for name, section in result["sections"].items()
        if name == "lhb" and section.get("detail_status") in ("partial", "missing")
    ]
    pending: dict = {"count": 0, "items": []}
    conn, db_err = connect()
    if db_err:
        pending = {
            "count": None, "items": [], "status": "error", "error": db_err,
        }
    else:
        try:
            pending_items = select_all_qfq_pending(conn)
            pending = {"count": len(pending_items), "items": pending_items}
        except Exception as exc:
            pending = {
                "count": None, "items": [], "status": "error",
                "error": f"qfq pending 查询失败: {exc}",
            }
        finally:
            conn.close()
    out = {
        "status": "ok" if not failed else "error",
        "job": "close",
        "trade_date": result["trade_date"],
        "sections": result["sections"],
        "failed_sections": failed,
        "partial_sections": partial,
        "adjustment_pending": pending,
    }
    if failed and result.get("error"):
        out["error"] = result["error"]
        if result.get("error_kind"):
            out["error_kind"] = result["error_kind"]
    _emit(out)
    return 0 if not failed else 1


def cmd_morning(date_arg: str | None) -> int:
    """次晨批：内部 raw + 日常 qfq 增量、指数与申万估值。失败时 exit 1。"""
    result = fetch_morning_batch(trade_date=date_arg)
    out = {"job": "morning", **result}
    _emit(out)
    return 0 if result.get("status") == "ok" else 1


def cmd_backfill(
    start: str | None,
    end: str | None,
    source: str = "sw",
    trading_days: int | None = None,
    force: bool = False,
) -> int:
    """板块历史回补；N 交易日窗口与显式起止日二选一。"""
    if source != "sw":
        _emit({"status": "error", "job": "backfill",
               "error": f"未知 source: {source}（可选: sw）"})
        return 1
    if trading_days is not None:
        if start:
            _emit({"status": "error", "job": "backfill",
                   "error": "--trading-days 与 --start 互斥；可用 --end 指定截止日"})
            return 1
        try:
            start, end = trading_day_window(trading_days, end)
        except ValueError as e:
            _emit({"status": "error", "job": "backfill", "error": str(e)})
            return 1
    result = fetch_sw_boards_backfill(start=start, end=end, force=force)
    out = {
        "job": "backfill", "source": source,
        "trading_days": trading_days, **result,
    }
    _emit(out)
    return 0 if result.get("status") == "ok" else 1


def cmd_adj_backfill(
    start: str | None = None,
    end: str | None = None,
    trading_days: int | None = None,
    limit: int | None = None,
    force: bool = False,
    report_dir: str | None = None,
    throttle: float | None = None,
) -> int:
    """复权回填（issue #163）：N 交易日窗口与显式起止日二选一。"""
    tool = "adj-backfill"
    if trading_days is not None:
        if start:
            _emit({"status": "error", "job": tool,
                   "error": "--trading-days 与 --start 互斥；可用 --end 指定截止日"})
            return 1
        try:
            start, end = trading_day_window(trading_days, end)
        except ValueError as e:
            _emit({"status": "error", "job": tool, "error": str(e)})
            return 1
    result = run_adjustment_backfill(
        start=start, end=end, limit=limit, force=force,
        report_dir=report_dir, throttle=throttle,
    )
    out = {"job": tool, "trading_days": trading_days, **result}
    _emit(out)
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_backfill(
    *,
    all_market: bool = False,
    codes: str | None = None,
    start: str = "20120101",
    end: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    limit: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    migrate_throttle: bool = False,
) -> int:
    """qfq 全市场初始化/续跑（issue #211，ADR 0021）。"""
    tool = "qfq-backfill"
    code_list = [part.strip() for part in (codes or "").split(",") if part.strip()]
    if resume:
        if (
            all_market or code_list or limit is not None
            or end is not None or start != "20120101"
            or throttle is not None or backup_dir is not None
        ):
            _emit({"status": "error", "job": tool,
                   "error": "--resume 只能配 --report-dir；运行参数从 manifest 读取"})
            return 2
        if not report_dir:
            _emit({"status": "error", "job": tool,
                   "error": "--resume 必须提供 --report-dir"})
            return 2
    else:
        if bool(all_market) == bool(code_list):
            _emit({"status": "error", "job": tool,
                   "error": "必须且只能选择 --all 或 --codes"})
            return 2
        if limit is not None and limit <= 0:
            _emit({"status": "error", "job": tool, "error": "--limit 必须为正整数"})
            return 2
    result = run_qfq_backfill(
        all_market=all_market,
        codes=code_list or None,
        start=start,
        end=end,
        report_dir=report_dir,
        throttle=throttle,
        max_runtime_seconds=max_runtime_seconds,
        limit=limit,
        resume=resume,
        backup_dir=backup_dir,
        budget_provider=lambda: BaostockApi.get().budget.snapshot(),
        migrate_throttle=migrate_throttle,
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    if result.get("error_kind") == "invalid_args":
        return 2
    return 1


def cmd_qfq_acceptance(
    *,
    source_report: str,
    retry_report: str,
    mixed_report: str,
    report_dir: str,
    backup_path: str,
    incremental_start: str,
    incremental_end: str,
) -> int:
    """#217 原始响应、事件、隔离恢复与真实增量硬验收。"""
    import os

    result = run_qfq_acceptance(
        source_report=source_report,
        retry_report=retry_report,
        mixed_report=mixed_report,
        report_dir=report_dir,
        backup_path=backup_path,
        incremental_start=incremental_start,
        incremental_end=incremental_end,
        work_dsn=os.environ.get("QSTOCK_ACCEPTANCE_WORK_DSN"),
    )
    _emit(result)
    return 0 if result.get("verified") else 1


def cmd_qfq_catchup(
    *,
    start: str,
    end: str,
    report_dir: str,
    backup_path: str,
    acceptance_report: str,
    source_manifest: str,
    max_runtime_seconds: int | None,
    resume: bool = False,
) -> int:
    """#218 生产冻结后有界追赶，复用 #217 增量核心。"""
    import json
    from pathlib import Path

    try:
        acceptance_dir = Path(acceptance_report)
        final_summary = json.loads((acceptance_dir / "final-summary.json").read_text())
        postflight = json.loads((acceptance_dir / "postflight.json").read_text())
        source = json.loads(Path(source_manifest).read_text())
        source_qfq = source["families"]["qfq"]
        prerequisites_ok = (
            final_summary.get("verified") is True
            and final_summary.get("allow_223") is True
            and postflight.get("status") == "ok"
            and postflight.get("pending_rows") == 0
            and source.get("status") == "ok"
            and source.get("delivery_complete") is True
            and source_qfq.get("archive_complete") is True
            and source_qfq.get("production_candidate") is True
            and source_qfq["window"]["start"] == "20120101"
            and source_qfq["window"]["end"] < start
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        _emit({
            "status": "error", "job": "qfq-catchup",
            "error": f"前序验收或来源 manifest 不可读: {exc}",
            "error_kind": "prerequisites_failed",
        })
        return 1
    if not prerequisites_ok:
        _emit({
            "status": "error", "job": "qfq-catchup",
            "error": "#217 硬验收或 #223 完整冻结交付未通过，禁止生产追赶",
            "error_kind": "prerequisites_failed",
        })
        return 1
    result = run_incremental_acceptance(
        start=start,
        end=end,
        report_dir=report_dir,
        backup_path=backup_path,
        prerequisites_ok=True,
        max_runtime_seconds=max_runtime_seconds,
        allow_production=True,
        resume=resume,
        source_manifest=source_manifest,
    )
    _emit({"job": "qfq-catchup", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_cutover_acceptance(
    *, source_manifest: str, production_report: str, derived_manifest: str,
    report_dir: str,
) -> int:
    """#219 生产切读数据库侧只读验收。"""
    result = run_qfq_cutover_acceptance(
        source_manifest=source_manifest,
        production_report=production_report,
        derived_manifest=derived_manifest,
        report_dir=report_dir,
    )
    if "snapshot" in result:
        from pathlib import Path

        derived = result["derived"]
        result = {
            key: value for key, value in result.items()
            if key not in ("snapshot", "derived")
        }
        result["snapshot_path"] = str(Path(report_dir) / "snapshot.json")
        result["derived"] = {
            "verify_passed": derived.get("verify", {}).get("all_passed"),
            "sample_passed": derived.get("sample", {}).get("all_passed"),
        }
    _emit({"job": "qfq-cutover-acceptance", **result})
    return 0 if result.get("verified") else 1


def cmd_qfq_mixed_import(
    *, source_report: str, report_dir: str, backup_dir: str | None = None
) -> int:
    """既有混合响应的零上游暂存导入（issue #226）。"""
    result = run_qfq_mixed_import(
        source_report=source_report,
        report_dir=report_dir,
        backup_dir=backup_dir,
    )
    _emit(result)
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_refresh(
    *,
    code: str | None = None,
    end: str | None = None,
    reason: str | None = None,
    start: str = "20120101",
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
) -> int:
    """人工单票 qfq 恢复（issue #214，ADR 0021）。"""
    tool = "qfq-refresh"
    if resume:
        if (
            code or reason or end is not None or start != "20120101"
            or throttle is not None or backup_dir is not None
        ):
            _emit({"status": "error", "job": tool,
                   "error": "--resume 只能配 --report-dir；运行参数从 manifest 读取"})
            return 2
        if not report_dir:
            _emit({"status": "error", "job": tool,
                   "error": "--resume 必须提供 --report-dir"})
            return 2
    elif not code or not reason:
        _emit({"status": "error", "job": tool,
               "error": "新建 refresh 必须提供 --code 和 --reason"})
        return 2
    result = run_qfq_refresh(
        code=code or "", end=end, reason=reason, start=start,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, resume=resume,
        backup_dir=backup_dir,
        budget_provider=lambda: BaostockApi.get().budget.snapshot(),
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    if result.get("error_kind") == "invalid_args":
        return 2
    return 1


def cmd_qfq_restore(*, backup: str, dry_run: bool = False) -> int:
    """从 qfq-backfill 逻辑备份恢复 stock_daily_qfq（issue #211）。"""
    from pathlib import Path

    from .db import connect
    from .qfq_backfill import _is_test_database, database_name
    from .qfq_backup import restore_qfq
    from .runtime_policy import is_production_enabled

    tool = "qfq-restore"
    path = Path(backup)
    if path.is_dir():
        candidates = sorted(path.glob("qfq_backup_*.json.gz"))
        if len(candidates) != 1:
            _emit({
                "status": "error", "job": tool,
                "error": "备份目录必须恰好包含一个 qfq_backup_*.json.gz；请显式指定文件",
            })
            return 2
        path = candidates[0]
    conn, err = connect()
    if err:
        _emit({"status": "error", "job": tool, "error": err})
        return 1
    try:
        db = database_name(conn)
        if not _is_test_database(db) and not is_production_enabled():
            _emit({
                "status": "error", "job": tool,
                "error": f"目标库 {db} 不是 qstock_test*，且未设置 "
                         "QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true；零写入退出",
            })
            return 1
        result = restore_qfq(conn, path, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        _emit({"status": "error", "job": tool,
               "error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        conn.close()
    _emit({"job": tool, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_direct_export(
    *,
    family: str,
    report_dir: str,
    lineage_reports: list[str],
    acceptance_report: str | None,
    start: str | None,
    end: str | None,
    allow_partial: bool,
) -> int:
    """直接接口数据结果冻结导出（issue #223）。"""
    result = run_direct_export(
        family=family, report_dir=report_dir, lineage_reports=lineage_reports,
        acceptance_report=acceptance_report, start=start, end=end,
        allow_partial=allow_partial,
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    return 2 if result.get("error_kind") == "invalid_args" else 1


def cmd_direct_restore(*, family: str, report_dir: str, dry_run: bool, allow_partial: bool) -> int:
    """独立核验并恢复直接数据冻结产物（issue #223）。"""
    result = run_direct_restore(
        family=family, report_dir=report_dir, dry_run=dry_run,
        allow_partial=allow_partial,
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    return 2 if result.get("error_kind") == "invalid_args" else 1


def cmd_derived_replay(
    *, start: str, end: str, force: bool, report_dir: str | None,
    input_manifest: str | None, export: bool, backup_path: str | None = None,
) -> int:
    """固定口径派生重放、机检与工件导出（issue #224/#218）。"""
    result = run_derived_replay(
        start=start, end=end, force=force, report_dir=report_dir,
        input_manifest=input_manifest, export=export, allow_production=True,
        backup_path=backup_path,
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    return 2 if result.get("error_kind") == "invalid_args" else 1


def cmd_adj_acceptance(
    migration_dir: str,
    smoke_days: int | None = None,
    smoke_end: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
) -> int:
    result = run_adjustment_acceptance(
        migration_dir=migration_dir, smoke_days=smoke_days, smoke_end=smoke_end,
        report_dir=report_dir, throttle=throttle,
    )
    _emit({"job": "adj-acceptance", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_adj_switch(action: str, report_dir: str | None = None) -> int:
    result = run_adjustment_switch(action, report_dir=report_dir)
    _emit({"job": "adj-switch", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_lhb(
    date_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    check: bool = False,
    trading_days: int | None = None,
    fallback: str | None = None,
    force: bool = False,
    lhb_adapters: Sequence[BoardAdapter] | None = None,
) -> int:
    """龙虎榜单日抓取、区间回溯或新浪对拍。"""
    tool = "lhb"
    if force and not (start_arg or end_arg or trading_days is not None):
        _emit({"status": "error", "job": tool,
               "error": "--force 仅用于历史回溯"})
        return 1
    if fallback and not (start_arg or end_arg or trading_days is not None):
        _emit({"status": "error", "job": tool,
               "error": "--fallback 仅用于历史回溯"})
        return 1
    if fallback and check:
        _emit({"status": "error", "job": tool,
               "error": "--fallback 不用于 --check 对拍"})
        return 1
    if force and check:
        _emit({"status": "error", "job": tool,
               "error": "--force 不用于 --check 对拍"})
        return 1
    if date_arg and (start_arg or end_arg or trading_days is not None):
        _emit({"status": "error", "job": tool,
               "error": "--date 与 --start/--end/--trading-days 互斥"})
        return 1
    if trading_days is not None and start_arg:
        _emit({"status": "error", "job": tool,
               "error": "--trading-days 与 --start 互斥；可用 --end 指定截止日"})
        return 1
    if check:
        with cli_output.logs("lhb.check"):
            result = compare_lhb_sources(trade_date=date_arg)
        _emit({"job": tool, "mode": "check", **result})
        return 0 if result.get("status") == "ok" else 1
    if trading_days is not None:
        try:
            start_arg, end_arg = trading_day_window(trading_days, end_arg)
        except ValueError as e:
            _emit({"status": "error", "job": tool, "error": str(e)})
            return 1
    if start_arg or end_arg:
        if not (start_arg and end_arg):
            _emit({"status": "error", "job": tool,
                   "error": "--start 与 --end 需成对提供"})
            return 1
        with cli_output.logs("lhb.backfill"):
            result = fetch_lhb_backfill(
                start_arg, end_arg, lhb_adapters=lhb_adapters, fallback=fallback,
                force=force, cli_output=cli_output,
            )
        _emit({"job": tool, "mode": "backfill", "trading_days": trading_days, **result})
        return 0 if result.get("status") == "ok" else 1
    with cli_output.logs("lhb.fetch"):
        result = fetch_lhb_day(date_arg, lhb_adapters=lhb_adapters)
    _emit({"job": tool, "mode": "fetch", **result})
    lhb = result.get("lhb") or {}
    return 0 if lhb.get("status") == "ok" else 1


def cmd_sw_boards(
    date_arg: str | None = None,
    check: bool = False,
    level: str = "1",
    limit: int | None = None,
    adapters: Sequence[BoardAdapter] | None = None,
) -> int:
    """申万板块固定入口（issue #118）：快照落库 / 三方位对拍。

    默认（fetch）：抓申万双级实时快照落 market_boards（收盘后调用即当日
    收盘截面，收盘后批 boards 段同链——申万官网单源，东财已退出 boards 链）；
    --check：申万官网 vs 库内落库行 vs 库内自算逐板块字段级对拍，不落库
    （差异列于报告非失败；official 抓取失败才 exit 1）。
    """
    tool = "sw-boards"
    lv: int | str = int(level) if str(level).isdigit() else level
    if check:
        result = compare_sw_board_sources(
            trade_date=date_arg, level=lv, limit=limit, adapters=adapters
        )
        _emit({"job": tool, "mode": "check", **result})
        return 0 if result.get("status") == "ok" else 1
    result = fetch_board_snapshot(
        trade_date=date_arg, sections=["boards"], adapters=adapters
    )
    failed = result.get("failed_sections")
    if failed is None:
        _emit({"status": "error", "job": tool,
               "error": result.get("error", "未知错误")})
        return 1
    out = {
        "status": "ok" if not failed else "error",
        "job": tool,
        "mode": "fetch",
        "trade_date": result["trade_date"],
        "boards": result["sections"].get("boards"),
    }
    if failed and result.get("error"):
        out["error"] = result["error"]
        if result.get("error_kind"):
            out["error_kind"] = result["error_kind"]
    _emit(out)
    return 0 if not failed else 1


def cmd_sw_dict(url: str | None = None) -> int:
    """申万成分字典在线刷新（issue #118）：官网分类 xls → 清空重载 'sw'。"""
    from .tools_init import refresh_sw_dict

    result = refresh_sw_dict(url=url)
    _emit({"job": "sw-dict", **result})
    return 0 if result.get("status") == "ok" else 1


def _parse_codes(codes_arg: str | None) -> list[str]:
    """逗号分隔代码 → 去空去重（保持输入顺序）。"""
    seen: set[str] = set()
    codes: list[str] = []
    for raw in (codes_arg or "").split(","):
        code = raw.strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _daily_range(
    date_arg: str | None,
    start_arg: str | None,
    end_arg: str | None,
    trading_days: int | None = None,
) -> tuple[tuple[str, str] | None, str | None]:
    """解析单日、显式区间或 N 个交易日窗口。"""
    if date_arg and (start_arg or end_arg or trading_days is not None):
        return None, "--date 与 --start/--end/--trading-days 互斥"
    if trading_days is not None and start_arg:
        return None, "--trading-days 与 --start 互斥；可用 --end 指定截止日"
    try:
        if trading_days is not None:
            return trading_day_window(trading_days, end_arg), None
        if date_arg:
            day = normalize_date(date_arg)
            return (day, day), None
        if start_arg or end_arg:
            first = start_arg if start_arg is not None else end_arg
            last = end_arg if end_arg is not None else start_arg
            assert first is not None and last is not None
            start = normalize_date(first)
            end = normalize_date(last)
            if start > end:
                return None, f"起始日 {start} 晚于结束日 {end}"
            return (start, end), None
        today = today_str()
        return (today, today), None
    except ValueError as e:
        return None, str(e)


def cmd_daily(
    codes_arg: str | None = None,
    all_codes: bool = False,
    limit: int | None = None,
    date_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    adj: str = "qfq",
    check: bool = False,
    throttle: float | None = None,
    trading_days: int | None = None,
    force: bool = False,
    daily_adapters: Sequence | None = None,
) -> int:
    """个股日线固定入口：单票 raw+B 采集 / 全市场逐日重刷 / 三源对拍。

    单票 baostock 优先；--all 复用逐日全市场回填且禁止替代源；--check 不写库。
    """
    tool = "daily"
    rng, err = _daily_range(date_arg, start_arg, end_arg, trading_days)
    if err:
        _emit({"status": "error", "job": tool, "error": err})
        return 1
    assert rng is not None
    start, end = rng
    codes = _parse_codes(codes_arg)
    if codes and all_codes:
        _emit({"status": "error", "job": tool,
               "error": "--codes 与 --all 互斥"})
        return 1
    if not codes and not all_codes:
        _emit({"status": "error", "job": tool,
               "error": "需要 --codes 或 --all 指定标的"})
        return 1
    if all_codes:
        conn, db_err = connect()
        if db_err:
            _emit({"status": "error", "job": tool, "error": db_err})
            return 1
        try:
            codes = select_stock_codes(conn)
        finally:
            conn.close()
        if limit is not None:
            codes = codes[:limit]
        if not codes:
            _emit({"status": "error", "job": tool,
                   "error": "股票清单为空（先运行 qstock-scheduler init）"})
            return 1
    if check:
        result = compare_daily_sources(
            codes, end, adj=adj, adapters=daily_adapters
        )
        _emit({"job": tool, "mode": "check", **result})
        return 0 if result.get("status") == "ok" else 1
    if all_codes:
        if daily_adapters is None:
            from .adapters import default_adjustment_adapters

            daily_adapters = default_adjustment_adapters()
            adapter = daily_adapters[0]
        else:
            adapter = daily_adapters[0]
        result = run_adjustment_backfill(
            start=start,
            end=end,
            adapter=adapter,
            limit=limit,
            force=True,
            throttle=throttle,
        )
        summary = result.get("summary", {})
        raw_days = summary.get("raw_day_processing", {})
        status = result.get("status", "error")
        if raw_days.get("error") and not raw_days.get("ok"):
            status = "error"
        out = {
            "status": status,
            "job": tool,
            "mode": "fetch",
            "range": {"start": start, "end": end},
            "adj": adj,
            "trading_days": trading_days,
            "force": True,
            "failed": 0 if status == "ok" else 1,
            "stage": result.get("stage"),
            "summary": summary,
            "artifacts": result.get("artifacts"),
            "error": result.get("error"),
        }
        for key in BAOSTOCK_ERROR_FIELDS:
            if key in result:
                out[key] = result[key]
        _emit(out)
        return 0 if status == "ok" else 1
    if daily_adapters is None:
        from .adapters import default_adjustment_adapters

        daily_adapters = default_adjustment_adapters()
    if throttle is not None and throttle > 0:
        from .baostock_throttle import ThrottlePolicy

        BaostockApi.get(throttle_policy=ThrottlePolicy.fixed(throttle))
    results: list[dict] = []
    fatal_error = None
    stopped = None
    breaker = ConnectionFailureBreaker()
    for i, code in enumerate(codes):
        raw = fetch_daily(
            code, start=start, end=end, adj=adj, adapters=daily_adapters,
            force=force, breaker=breaker,
        )
        if raw.get("stopped") == "upstream_unreachable":
            stopped = "upstream_unreachable"
        entry: dict = {"stock_code": code, "status": raw.get("status")}
        if raw.get("status") == "ok":
            segments = raw.get("segments", [])
            entry["source"] = (
                ",".join(sorted({s["source"] for s in segments}))
                if segments
                else None
            )
            entry["rows_upserted"] = raw.get("rows_upserted", 0)
            entry["data_range"] = raw.get("data_range")
            if not segments:
                entry["note"] = "区间内无缺口，零抓取"
            elif raw.get("note"):
                entry["note"] = raw["note"]
        else:
            entry["error"] = raw.get("error")
            for key in BAOSTOCK_ERROR_FIELDS:
                if key in raw:
                    entry[key] = raw[key]
            if raw.get("attempted_sources"):
                entry["attempted_sources"] = raw["attempted_sources"]
        results.append(entry)
        if stopped or breaker.tripped:
            stopped = "upstream_unreachable"
            fatal_error = raw
            break
        if raw.get("error_kind") in BAOSTOCK_BATCH_STOP_ERRORS:
            fatal_error = raw
            break
    succeeded = sum(1 for r in results if r["status"] == "ok")
    failed = len(results) - succeeded
    status = aggregate_batch_status(len(results), failed)
    out = {
        "status": status,
        "job": tool,
        "mode": "fetch",
        "range": {"start": start, "end": end},
        "adj": adj,
        "trading_days": trading_days,
        "force": force,
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
        "stopped": stopped,
        "connection_failures": breaker.failures,
    }
    if stopped == "upstream_unreachable":
        out["status"] = "partial_error"
    if fatal_error is not None:
        for key in BAOSTOCK_ERROR_FIELDS:
            if key in fatal_error:
                out[key] = fatal_error[key]
    _emit(out)
    return 0 if status == "ok" else 1


def cmd_fundamentals(
    codes_arg: str | None = None,
    fundamentals_adapters: Sequence | None = None,
) -> int:
    """基本面透传固定入口（issue #115）：逐 code 走 get_fundamentals 链。

    proxy 面不落库——本命令产出逐 code 状态报告（section 覆盖/单 section
    errors/弃用清单/逐源明细），一次开发可重复运行，可挂定时任务做基本面
    链路健康巡检与代表股真实拉取冒烟（验收入口）。
    """
    tool = "fundamentals"
    codes = _parse_codes(codes_arg)
    if not codes:
        _emit({"status": "error", "job": tool,
               "error": "需要 --codes 指定标的（逗号分隔）"})
        return 1
    from .tools_fundamentals import get_fundamentals

    results: list[dict] = []
    fatal_error = None
    for code in codes:
        raw = get_fundamentals(code, adapters=fundamentals_adapters)
        entry: dict = {"stock_code": code, "status": raw.get("status")}
        if raw.get("status") == "ok":
            data = raw.get("data") or {}
            entry["source"] = raw.get("source")
            entry["sections"] = sorted(
                k for k in data if k != "errors" and isinstance(data[k], (dict, list))
            )
            entry["planned_absent"] = raw.get("planned_absent") or {}
            if data.get("errors"):
                entry["section_errors"] = data["errors"]
        else:
            entry["error"] = raw.get("error")
            entry["planned_absent"] = raw.get("planned_absent") or {}
            for key in BAOSTOCK_ERROR_FIELDS:
                if key in raw:
                    entry[key] = raw[key]
            if raw.get("attempted_sources"):
                entry["attempted_sources"] = raw["attempted_sources"]
        results.append(entry)
        if raw.get("error_kind") in BAOSTOCK_BATCH_STOP_ERRORS:
            fatal_error = raw
            break
    succeeded = sum(1 for r in results if r["status"] == "ok")
    failed = len(results) - succeeded
    status = aggregate_batch_status(len(results), failed)
    out = {
        "status": status,
        "job": tool,
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }
    if fatal_error is not None:
        for key in BAOSTOCK_ERROR_FIELDS:
            if key in fatal_error:
                out[key] = fatal_error[key]
    _emit(out)
    return 0 if status == "ok" else 1


def cmd_index(
    codes_arg: str | None = None,
    date_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    verify: bool = False,
    trading_days: int | None = None,
    index_adapters: Sequence | None = None,
) -> int:
    """指数日线固定入口（issue #117）：抓取落库 / 覆盖核验。"""
    tool = "index"
    rng, err = _daily_range(date_arg, start_arg, end_arg, trading_days)
    if err:
        _emit({"status": "error", "job": tool, "error": err})
        return 1
    assert rng is not None
    start, end = rng
    if verify:
        from .tools_index import verify_index_coverage

        result = verify_index_coverage(codes=codes_arg, start=start, end=end)
        _emit({"job": tool, "mode": "verify", "trading_days": trading_days, **result})
        return 0 if result.get("status") == "ok" else 1
    from .tools_index import fetch_index_backfill

    result = fetch_index_backfill(
        codes=codes_arg, start=start, end=end, adapters=index_adapters
    )
    _emit({"job": tool, "mode": "fetch", "trading_days": trading_days, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_coverage(
    start_arg: str | None = None,
    end_arg: str | None = None,
    trading_days: int | None = None,
    adj: str = "qfq",
) -> int:
    """历史分析窗口只读覆盖核验。"""
    tool = "coverage"
    if trading_days is not None and start_arg:
        _emit({"status": "error", "job": tool,
               "error": "--trading-days 与 --start 互斥；可用 --end 指定截止日"})
        return 1
    try:
        if trading_days is not None:
            start_arg, end_arg = trading_day_window(trading_days, end_arg)
        elif not (start_arg and end_arg):
            raise ValueError("需要 --trading-days 或成对的 --start/--end")
        start, end = normalize_date(start_arg), normalize_date(end_arg)
    except ValueError as e:
        _emit({"status": "error", "job": tool, "error": str(e)})
        return 1
    result = verify_history_coverage(start, end, adj=adj)
    _emit({"job": tool, "mode": "verify", "trading_days": trading_days, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_snapshot(
    date_arg: str | None = None,
    check: bool = False,
    limit: int | None = None,
    snapshot_adapters: Sequence[SnapshotAdapter] | None = None,
) -> int:
    """全市场快照固定入口（issue #116）：三层链抓取落库 / 三源对拍。

    默认（fetch）经 腾讯批量报价→腾讯 rank→新浪 链抓取落库（台账由
    tools_snapshot 内联记录）；--check 逐源直取字段级对拍，不落库。
    """
    tool = "snapshot"
    if check:
        result = compare_snapshot_sources(
            adapters=snapshot_adapters, codes_limit=limit
        )
        _emit({"job": tool, "mode": "check", **result})
        return 0 if result.get("status") == "ok" else 1
    result = fetch_market_snapshot(trade_date=date_arg, adapters=snapshot_adapters)
    out = {"job": tool, "mode": "fetch", **result}
    _emit(out)
    return 0 if result.get("status") == "ok" else 1


def cmd_limitpool(date_arg: str | None, probe: bool = False) -> int:
    """涨停池固定入口（issue #120）：zt_pool 三池 THS 抓取 + strong_stocks
    库内自算；--probe 只做封禁探测（不落库、不触库）。

    生产路径（不传适配器）走 tools_board 的 THS 低频纪律与自算段；抓取前
    的"每日一次"守卫在 tools_board 内（读采集台账）。
    """
    tool = "limitpool"
    if probe:
        from .adapters.ths_adapter import probe as ths_probe

        result = ths_probe()
        _emit({"job": tool, "mode": "probe", **result})
        return 0 if result["reachable"] and not result["banned"] else 1
    result = fetch_board_snapshot(
        trade_date=date_arg, sections=["zt_pool", "strong_stocks"])
    failed = result.get("failed_sections")
    if failed is None:
        _emit({"status": "error", "job": tool,
               "error": result.get("error", "未知错误")})
        return 1
    out = {
        "status": "ok" if not failed else "error",
        "job": tool,
        "trade_date": result["trade_date"],
        "sections": result["sections"],
        "failed_sections": failed,
    }
    if failed and result.get("error"):
        out["error"] = result["error"]
        if result.get("error_kind"):
            out["error_kind"] = result["error_kind"]
    _emit(out)
    return 0 if not failed else 1


def cmd_parity(
    date_arg: str | None = None,
    faces_arg: str | None = None,
    window_days: int = 120,
    limit: int | None = None,
    no_probe: bool = False,
    sw_adapters: Sequence | None = None,
    snapshot_adapters: Sequence[SnapshotAdapter] | None = None,
    index_adapters: Sequence | None = None,
    lhb_exchange=None,
    lhb_sina=None,
) -> int:
    """迁移总验收对拍（issue #122，spec #111）：五核心面逐面对拍 + 库内
    历史连续性，全程不落库（纯读 + 逐源直取 + THS 页面级探测）。

    逐面复用各面 parity 工具（boards=sw_boards / snapshot / indices /
    lhb），zt_pool 跨源对拍不可行（ADR 0012）以探测 + 连续性为证据；
    --no-probe 跳过 THS 封禁探测（离线/网络受限环境）。任一面对拍源失败
    exit 1（差异与 infeasible 为对拍产出，非失败）。
    """
    tool = "parity"
    probe = None
    if not no_probe:
        from .adapters.ths_adapter import probe as ths_probe

        probe = ths_probe
    result = run_parity_acceptance(
        trade_date=date_arg,
        faces=faces_arg,
        window_days=window_days,
        limit=limit,
        probe=probe,
        sw_adapters=sw_adapters,
        snapshot_adapters=snapshot_adapters,
        index_adapters=index_adapters,
        lhb_exchange=lhb_exchange,
        lhb_sina=lhb_sina,
    )
    _emit({"job": tool, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_stock_list(
    check: bool = False,
    list_adapters: Sequence | None = None,
) -> int:
    """股票清单固定入口（issue #122 长尾验收）：抓取落库 / 多源互证。

    默认（fetch）经清单 fallback 链（akshare 交易所官网 →
    baostock，efinance 已随 issue #121 退役）抓取并按 stock_code 幂等
    upsert stock_list，落采集台账
    （section=stock_list，与 init 清单 part 同语义）——清单链健康巡检与
    长尾冒烟的固定入口；--check 逐源独立抓取互证（行数 + 代码集合差集 +
    北交所覆盖），不落库不写台账。
    """
    tool = "stock-list"
    if check:
        result = compare_stock_list_sources(adapters=list_adapters)
        _emit({"job": tool, "mode": "check", **result})
        return 0 if result.get("status") in ("ok", "mismatch") else 1
    if list_adapters is None:
        from .adapters import default_adapters

        list_adapters = default_adapters()
    today = today_str()
    started = datetime.now(timezone.utc)
    conn, db_err = connect()
    if db_err:
        _emit({"status": "error", "job": tool, "error": db_err})
        return 1
    try:
        try:
            r = fetch_stock_list_with_fallback(list_adapters)
        except AllSourcesFailed as e:
            kind = aggregate_error_kind(e.attempted)
            record_collection(
                conn, trade_date=today, section="stock_list", status="error",
                error_kind=kind, detail=summarize_attempted(e.attempted),
                started_at=started,
            )
            _emit({"status": "error", "job": tool, "mode": "fetch",
                   "error": str(e), "error_kind": kind,
                   "attempted_sources": e.attempted})
            return 1
        n = upsert_stock_list(conn, r["rows"], r["source"])
        record_collection(
            conn, trade_date=today, section="stock_list",
            status="ok" if n > 0 else "empty", source=r["source"], rows=n,
            error_kind=None if n > 0 else "no_data_for_date",
            detail=summarize_attempted(r["attempted_sources"]), started_at=started,
        )
        bse = sum(
            1 for row in r["rows"]
            if str(row.get("stock_code") or "")[:1] in ("4", "8", "9")
        )
        _emit({
            "status": "ok" if n > 0 else "empty",
            "job": tool,
            "mode": "fetch",
            "source": r["source"],
            "rows_upserted": n,
            "bse_rows": bse,
            "attempted_sources": r["attempted_sources"],
        })
        # empty 为上游确认无数据的正常语义（非故障），退出码 0
        return 0
    finally:
        conn.close()


def _cleanup_cli_lease(context: LeaseContext) -> dict | None:
    if not context.auto_acquired:
        return None
    errors = []
    try:
        BaostockApi.reset_instance()
    except Exception as exc:
        errors.append(f"关闭 baostock 会话失败: {type(exc).__name__}: {exc}")
    try:
        BaostockLease(identity=context.identity).release()
    except Exception as exc:
        errors.append(f"释放 baostock 实例租约失败: {type(exc).__name__}: {exc}")
    if not errors:
        return None
    return {
        "error_kind": "baostock_cleanup_error",
        "error": "；".join(errors),
        "note": "数据结果保留；请 status 核对锁状态，确认持有进程终止后才可 force",
    }


def main(argv: list[str] | None = None,
         adapters: Sequence[BoardAdapter] | None = None,
         daily_adapters: Sequence | None = None,
         fundamentals_adapters: Sequence | None = None,
         snapshot_adapters: Sequence[SnapshotAdapter] | None = None,
         index_adapters: Sequence | None = None,
         lhb_adapters: Sequence[BoardAdapter] | None = None,
         list_adapters: Sequence | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    context = LeaseContext.create(
        "cli", "qstock-scheduler " + " ".join(raw_argv)
    )
    emitted: list[dict] = []
    qfq_budget = None
    capture_token = _EMIT_CAPTURE.set(emitted)
    try:
        with use_lease_context(context):
            try:
                rc = _main(
                    argv,
                    adapters=adapters,
                    daily_adapters=daily_adapters,
                    fundamentals_adapters=fundamentals_adapters,
                    snapshot_adapters=snapshot_adapters,
                    index_adapters=index_adapters,
                    lhb_adapters=lhb_adapters,
                    list_adapters=list_adapters,
                )
            finally:
                if raw_argv[:1] in (["qfq-backfill"], ["qfq-refresh"]) and any(
                    isinstance(payload.get("summary"), dict) for payload in emitted
                ):
                    qfq_budget = BaostockApi.get().budget
                cleanup = _cleanup_cli_lease(context)
    finally:
        _EMIT_CAPTURE.reset(capture_token)
    if qfq_budget is not None:
        budget_after = qfq_budget.snapshot().get("total")
        for payload in emitted:
            if payload.get("job") in ("qfq-backfill", "qfq-refresh"):
                finalize_qfq_backfill_cleanup(payload, budget_after=budget_after)
    if cleanup:
        if not emitted:
            emitted.append({"job": raw_argv[0] if raw_argv else "unknown"})
        for payload in emitted:
            if rc == 0:
                payload.update(cleanup)
                payload["status"] = "error"
            else:
                payload["cleanup_warning"] = cleanup
        rc = 1
    for payload in emitted:
        cli_output.emit(payload)
    return rc


def _main(argv: list[str] | None = None,
          adapters: Sequence[BoardAdapter] | None = None,
          daily_adapters: Sequence | None = None,
          fundamentals_adapters: Sequence | None = None,
          snapshot_adapters: Sequence[SnapshotAdapter] | None = None,
          index_adapters: Sequence | None = None,
          lhb_adapters: Sequence[BoardAdapter] | None = None,
          list_adapters: Sequence | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="qstock-scheduler",
        description="调度 CLI：定时批采集（直调 tools_* 核心层，不经 MCP）")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "init", help="首次安装与轻量初始化：schema、股票清单、快照和主要指数日线")
    p_close = sub.add_parser(
        "close", help="收盘后批：盘面五 section 快照采集并落台账")
    p_close.add_argument("--date", default=None,
                         help="交易日 yyyymmdd，缺省当日")
    p_morning = sub.add_parser(
        "morning", help="次晨批：baostock 一把抓前日全市场日线 + 指数尾行补漏")
    p_morning.add_argument("--date", default=None,
                           help="目标交易日 yyyymmdd，缺省前一交易日")
    p_backfill = sub.add_parser(
        "backfill", help="板块历史回补：申万官网 trend（issue #118/#121 定稿单源）")
    p_backfill.add_argument("--start", default=None,
                            help="回补起点 yyyymmdd；缺省 19990101")
    p_backfill.add_argument("--end", default=None,
                            help="回补终点 yyyymmdd，缺省前一交易日")
    p_backfill.add_argument("--source", default="sw", choices=("sw",),
                            help="回补源：sw=申万官网 trend")
    p_backfill.add_argument("--trading-days", type=int, default=None,
                            help="最近 N 个交易日；可用 --end 指定截止日")
    p_backfill.add_argument("--force", action="store_true",
                            help="忽略同窗口成功台账，整窗重抓并覆盖同键记录")
    p_adj = sub.add_parser(
        "adj-backfill",
        help="复权回填（issue #163）：逐日事件集 + 全市场 raw + 本地重建")
    p_adj.add_argument("--start", default=None,
                       help="回填起点 yyyymmdd；缺省 QSTOCK_ADJ_WINDOW_START 或 20230101")
    p_adj.add_argument("--end", default=None,
                       help="回填终点 yyyymmdd，缺省最近已收盘交易日")
    p_adj.add_argument("--trading-days", type=int, default=None,
                       help="最近 N 个交易日；与 --start 互斥，可用 --end 指定截止日")
    p_adj.add_argument("--limit", type=int, default=None,
                       help="只重建前 N 只事件票（不减少按日 raw 请求；结果标记 limited）")
    p_adj.add_argument("--force", action="store_true",
                       help="忽略台账断点，整窗重抓事件与 raw")
    p_adj.add_argument("--report-dir", default=None,
                       help="审计产物目录，缺省 files/adj-backfill_<start>_<end>")
    p_adj.add_argument("--throttle", type=float, default=None,
                       help="显式固定协议间隔秒；缺省使用 #225 随机 50–888ms")
    p_qfq = sub.add_parser(
        "qfq-backfill",
        help="qfq 全市场初始化/断点续跑（issue #211，ADR 0021）")
    p_qfq.add_argument("--all", action="store_true", dest="all_market",
                       help="沪深 A 股 Universe（排除北交所 4/8/9）；与 --codes 互斥")
    p_qfq.add_argument("--codes", default=None,
                       help="显式代码子集，仅 qstock_test*；与 --all 互斥")
    p_qfq.add_argument("--start", default="20120101",
                       help="起始日，缺省 20120101；生产另允许 20050101 全历史扩展")
    p_qfq.add_argument("--end", default=None,
                       help="固定截止日；当日仅收盘后（15:00 起）允许")
    p_qfq.add_argument("--report-dir", default=None,
                       help="运行工件目录；resume 必填")
    p_qfq.add_argument("--throttle", type=float, default=None,
                       help="显式固定协议间隔秒；缺省随机 50–888ms")
    p_qfq.add_argument("--max-runtime-seconds", type=int, default=None,
                       help="到期后不再开始新股票，当前事务完成后退出")
    p_qfq.add_argument("--limit", type=int, default=None,
                       help="仅 qstock_test*；结果恒为 limited/partial")
    p_qfq.add_argument("--resume", action="store_true",
                       help="从同一 manifest 续跑")
    p_qfq.add_argument("--migrate-throttle", action="store_true",
                       help="显式将旧固定节流策略迁移为 #225 默认随机策略")
    p_qfq.add_argument("--backup-dir", default=None,
                       help="写前逻辑备份目录；生产必填")
    p_qfq_acceptance = sub.add_parser(
        "qfq-acceptance", help="qfq 核心硬验收与有界增量追赶（issue #217）")
    p_qfq_acceptance.add_argument("--source-report", required=True)
    p_qfq_acceptance.add_argument("--retry-report", required=True)
    p_qfq_acceptance.add_argument("--mixed-report", required=True)
    p_qfq_acceptance.add_argument("--report-dir", required=True)
    p_qfq_acceptance.add_argument("--backup", required=True, dest="backup_path")
    p_qfq_acceptance.add_argument("--incremental-start", required=True)
    p_qfq_acceptance.add_argument("--incremental-end", required=True)
    p_qfq_catchup = sub.add_parser(
        "qfq-catchup", help="生产冻结后 raw/qfq/事件有界追赶（issue #218）")
    p_qfq_catchup.add_argument("--start", required=True)
    p_qfq_catchup.add_argument("--end", required=True)
    p_qfq_catchup.add_argument("--report-dir", required=True)
    p_qfq_catchup.add_argument("--backup", required=True, dest="backup_path")
    p_qfq_catchup.add_argument("--acceptance-report", required=True,
                               help="#217 final-summary.json 与 postflight.json 所在目录")
    p_qfq_catchup.add_argument("--source-manifest", required=True,
                               help="#223 根 manifest.json；须为完整生产交付")
    p_qfq_catchup.add_argument(
        "--max-runtime-seconds", type=int,
        default=DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
    )
    p_qfq_catchup.add_argument("--resume", action="store_true",
                               help="同报告目录续跑；成功日跳过，失败日重试")
    p_qfq_cutover = sub.add_parser(
        "qfq-cutover-acceptance", help="生产切读数据库侧只读验收（issue #219）")
    p_qfq_cutover.add_argument("--source-manifest", required=True,
                               help="#223 根 manifest.json")
    p_qfq_cutover.add_argument("--production-report", required=True,
                               help="#218 qfq-postflight.json")
    p_qfq_cutover.add_argument("--derived-manifest", required=True,
                               help="#218 生产派生重放 manifest.json")
    p_qfq_cutover.add_argument("--report-dir", required=True)
    p_qfq_mixed = sub.add_parser(
        "qfq-mixed-import",
        help="既有混合 adjustflag 响应的零上游暂存导入（issue #226）")
    p_qfq_mixed.add_argument("--source-report", required=True,
                             help="来源 qfq-backfill 报告目录")
    p_qfq_mixed.add_argument("--report-dir", required=True,
                             help="新导入工件目录，必须不存在或为空")
    p_qfq_mixed.add_argument("--backup-dir", default=None,
                             help="58 只目标股票的写前逻辑备份目录")
    p_qfq_refresh = sub.add_parser(
        "qfq-refresh", help="人工单票 qfq 恢复（issue #214，ADR 0021）")
    p_qfq_refresh.add_argument("--code", default=None, help="单票代码；resume 从 manifest 读取")
    p_qfq_refresh.add_argument("--end", default=None, help="固定截止日")
    p_qfq_refresh.add_argument("--reason", default=None, help="人工恢复原因，写 manifest/summary")
    p_qfq_refresh.add_argument(
        "--start", default="20120101",
        help="生产固定 20120101；仅 qstock_test* 可指定不超过 183 天的真实短窗")
    p_qfq_refresh.add_argument("--report-dir", default=None, help="运行工件目录；resume 必填")
    p_qfq_refresh.add_argument("--throttle", type=float, default=None, help="显式固定协议间隔秒；缺省随机 50–888ms")
    p_qfq_refresh.add_argument("--max-runtime-seconds", type=int, default=None)
    p_qfq_refresh.add_argument("--resume", action="store_true", help="从同一 manifest 续跑")
    p_qfq_refresh.add_argument("--backup-dir", default=None, help="生产写前备份目录")
    p_qfq_restore = sub.add_parser(
        "qfq-restore", help="从 qfq-backfill 逻辑备份恢复 stock_daily_qfq（issue #211）")
    p_qfq_restore.add_argument("--backup", required=True,
                               help="备份目录或 qfq_backup_*.json.gz 文件")
    p_qfq_restore.add_argument("--dry-run", action="store_true",
                               help="只校验，不写库")
    p_direct_export = sub.add_parser(
        "direct-export", help="冻结导出 qfq/申万/zt_pool/参考直接数据（issue #223）")
    p_direct_export.add_argument(
        "--family", required=True, choices=("qfq", "sw", "zt_pool", "reference"))
    p_direct_export.add_argument("--report-dir", required=True)
    p_direct_export.add_argument(
        "--lineage-report", action="append", default=[], dest="lineage_reports",
        help="qfq 来源运行目录；每次提交/刷新运行各传一次")
    p_direct_export.add_argument("--acceptance-report", default=None,
                                 help="#217 final-summary.json 与 postflight.json 所在目录")
    p_direct_export.add_argument("--start", default=None, help="非 qfq 数据族冻结起点")
    p_direct_export.add_argument("--end", default=None, help="非 qfq 数据族冻结截止日")
    p_direct_export.add_argument(
        "--allow-partial", action="store_true",
        help="仅记录非完整中间产物；不得标为完整交付或用于生产")
    p_derived = sub.add_parser(
        "derived-replay",
        help="固定口径派生重放 + 全量机检/抽样 + 工件导出（issue #224/#218）")
    p_derived.add_argument("--start", required=True, help="目标窗口首个交易日")
    p_derived.add_argument("--end", required=True, help="目标窗口最后交易日")
    p_derived.add_argument("--force", action="store_true",
                           help="忽略派生断点，整窗重算并原子替换")
    p_derived.add_argument("--report-dir", default=None,
                           help="派生工件目录（缺省 files/derived-delivery-224_<start>_<end>）")
    p_derived.add_argument("--input-manifest", default=None,
                           help="#223 冻结根 manifest.json 路径（--export 必填）")
    p_derived.add_argument("--export", action="store_true",
                           help="机检 + 独立抽样全过后导出派生工件并绑定输入哈希")
    p_derived.add_argument("--backup", default=None, dest="backup_path",
                           help="生产派生重放必填；须通过 pg_restore --list 验证")
    p_direct_restore = sub.add_parser(
        "direct-restore", help="独立核验并跨库恢复 #223 冻结产物")
    p_direct_restore.add_argument(
        "--family", required=True, choices=("qfq", "sw", "zt_pool", "reference"))
    p_direct_restore.add_argument("--report-dir", required=True)
    p_direct_restore.add_argument("--dry-run", action="store_true",
                                  help="执行同一套工件与目标门禁，但不写库")
    p_direct_restore.add_argument(
        "--allow-partial", action="store_true",
        help="仅 qstock_test* 的申万/zt_pool 中间合并；禁止 qfq 与生产目标")
    p_adj_acceptance = sub.add_parser(
        "adj-acceptance", help="复权迁移八项硬验收（issue #165）：本地全检 + 可选上游 smoke")
    p_adj_acceptance.add_argument("--migration-dir", required=True,
                                  help="adj-backfill 审计产物目录（读取 summary/事件/哈希/样本）")
    p_adj_acceptance.add_argument("--smoke-days", type=int, choices=(3, 4, 5), default=None,
                                  help="启用 3–5 个连续交易日真实上游只读 smoke；缺省不触网")
    p_adj_acceptance.add_argument("--smoke-end", default=None,
                                  help="smoke 截止交易日 yyyymmdd；缺省最近已收盘交易日")
    p_adj_acceptance.add_argument("--report-dir", default=None,
                                  help="验收报告目录；缺省 <migration-dir>/acceptance")
    p_adj_acceptance.add_argument("--throttle", type=float, default=None,
                                  help="显式固定协议间隔秒；缺省随机 50–888ms")
    p_adj_switch = sub.add_parser(
        "adj-switch", help="复权全局切读、修复回滚与 roll-forward（issue #166）")
    p_adj_switch.add_argument(
        "action", choices=("status", "cutover", "rollback", "roll-forward"))
    p_adj_switch.add_argument("--report-dir", default=None,
                              help="执行工件目录；status 不生成工件")
    p_sw_boards = sub.add_parser(
        "sw-boards", help="申万板块：双级实时快照落库 / 三方位对拍（--check）")
    p_sw_boards.add_argument("--date", default=None,
                             help="交易日 yyyymmdd，缺省当日（收盘后调用即当日收盘截面）")
    p_sw_boards.add_argument("--check", action="store_true",
                             help="对拍模式：申万官网 vs 库内落库行 vs 库内自算，不落库")
    p_sw_boards.add_argument("--level", default="1", choices=("1", "2", "all"),
                             help="对拍层级（--check 时生效）：1=一级 / 2=二级 / all")
    p_sw_boards.add_argument("--limit", type=int, default=None,
                             help="只对拍前 N 个板块（按官网清单序，冒烟用；抓取模式忽略）")
    p_sw_dict = sub.add_parser(
        "sw-dict", help="申万成分字典在线刷新：官网分类 xls 清空重载 'sw' 体系")
    p_sw_dict.add_argument("--url", default=None,
                           help="分类 xls 直链，缺省申万官网 SwClass2021 文件")
    p_daily = sub.add_parser(
        "daily", help="个股日线：raw+B 持续采集 / 全市场逐日重刷 / 三源对拍")
    p_daily.add_argument("--codes", default=None,
                         help="逗号分隔股票代码（支持北交所旧码 43x/83x/87x）")
    p_daily.add_argument("--all", action="store_true",
                         help="显式全市场整窗重刷；baostock 失败不切替代源")
    p_daily.add_argument("--limit", type=int, default=None,
                         help="--all 时只限制事件票本地重建，不减少按日请求")
    p_daily.add_argument("--date", default=None,
                         help="单日 yyyymmdd，缺省当日")
    p_daily.add_argument("--start", default=None,
                         help="区间起点 yyyymmdd（与 --end 配对）")
    p_daily.add_argument("--end", default=None,
                         help="区间终点 yyyymmdd（与 --start 配对）")
    p_daily.add_argument("--trading-days", type=int, default=None,
                         help="最近 N 个交易日；可用 --end 指定截止日")
    p_daily.add_argument("--force", action="store_true",
                         help="单票整窗重抓；--all 本就强制重刷")
    p_daily.add_argument("--adj", default="qfq", choices=("qfq", "hfq", "none"),
                         help="写库时仅兼容回显；--check 时选择对拍口径")
    p_daily.add_argument("--check", action="store_true",
                         help="对拍模式：逐源直取结束日 bar 比对，不落库")
    p_daily.add_argument("--throttle", type=float, default=None,
                         help="显式固定协议间隔秒；缺省随机 50–888ms")
    p_fund = sub.add_parser(
        "fundamentals",
        help="基本面透传：逐 code 走 get_fundamentals 链出状态报告（不落库）")
    p_fund.add_argument("--codes", default=None,
                        help="逗号分隔股票代码（必填），如 600519,000001")
    p_snapshot = sub.add_parser(
        "snapshot", help="全市场快照：腾讯批量报价→腾讯 rank→新浪抓取落库 / 三源对拍")
    p_snapshot.add_argument("--date", default=None,
                            help="交易日 yyyymmdd，缺省由 API 报告/当日回退"
                                 "（仅主源含日期时间戳可带参校验）")
    p_snapshot.add_argument("--check", action="store_true",
                            help="对拍模式：逐源直取字段级比较，不落库")
    p_snapshot.add_argument("--limit", type=int, default=None,
                            help="只对拍前 N 只（按代码序，冒烟用；抓取模式忽略）")
    p_index = sub.add_parser(
        "index",
        help="指数日线：腾讯→baostock 抓取落库（回填/T+0）/ --verify 覆盖核验")
    p_index.add_argument("--codes", default=None,
                         help="逗号分隔指数代码，缺省 7 大指数白名单")
    p_index.add_argument("--date", default=None,
                         help="单日 yyyymmdd，缺省当日")
    p_index.add_argument("--start", default=None,
                         help="区间起点 yyyymmdd（与 --end 配对）")
    p_index.add_argument("--end", default=None,
                         help="区间终点 yyyymmdd（与 --start 配对）")
    p_index.add_argument("--trading-days", type=int, default=None,
                         help="最近 N 个交易日；可用 --end 指定截止日")
    p_index.add_argument("--verify", action="store_true",
                         help="覆盖核验：对照交易日历列缺口，不写库")
    p_coverage = sub.add_parser(
        "coverage", help="历史分析窗口覆盖核验（纯读，不触发抓取）")
    p_coverage.add_argument("--start", default=None,
                            help="核验起点 yyyymmdd（与 --end 配对）")
    p_coverage.add_argument("--end", default=None,
                            help="核验终点 yyyymmdd")
    p_coverage.add_argument("--trading-days", type=int, default=None,
                            help="最近 N 个交易日；可用 --end 指定截止日")
    p_coverage.add_argument(
        "--adj", choices=("qfq", "none"), default="qfq",
        help="个股覆盖口径：qfq=固定前复权（缺省），none=raw 不复权",
    )
    p_lhb = sub.add_parser(
        "lhb", help="龙虎榜：沪深北交易所官方源抓取落库 / 历史回溯 / 新浪对拍")
    p_lhb.add_argument("--date", default=None,
                       help="单日 yyyymmdd，缺省当日（对拍模式同样适用）")
    p_lhb.add_argument("--start", default=None,
                       help="回溯起点 yyyymmdd（与 --end 配对，历史回溯模式）")
    p_lhb.add_argument("--end", default=None,
                       help="回溯终点 yyyymmdd（与 --start 配对）")
    p_lhb.add_argument("--trading-days", type=int, default=None,
                       help="最近 N 个交易日；可用 --end 指定截止日")
    p_lhb.add_argument("--check", action="store_true",
                       help="对拍模式：交易所官方 vs 新浪互补校验，不落库")
    p_lhb.add_argument("--fallback", choices=("ths",), default=None,
                       help="沪市/北交所历史失败时显式使用同花顺补缺；深圳默认同花顺主采")
    p_lhb.add_argument("--force", action="store_true",
                       help="历史整窗重抓；包括替换默认保留的完整官方日")
    p_pool = sub.add_parser(
        "limitpool",
        help="涨停池：zt_pool 三池 THS 低频抓取 + strong_stocks 库内自算")
    p_pool.add_argument("--date", default=None,
                        help="交易日 yyyymmdd，缺省当日")
    p_pool.add_argument("--probe", action="store_true",
                        help="只做封禁探测（单次页面请求，不打 dataapi），不落库")
    p_parity = sub.add_parser(
        "parity",
        help="迁移总验收对拍（issue #122）：五核心面逐面对拍 + 库内历史连续性，不落库")
    p_parity.add_argument("--date", default=None,
                          help="对拍交易日 yyyymmdd，缺省当日"
                               "（非交易日上游数据停留最近交易日）")
    p_parity.add_argument("--faces", default=None,
                          help="逗号分隔面集，缺省 all = "
                               "boards,snapshot,indices,lhb,zt_pool")
    p_parity.add_argument("--window", type=int, default=120,
                          help="连续性检查窗口自然日（缺省 120）")
    p_parity.add_argument("--limit", type=int, default=None,
                          help="快照/板块对拍抽样只数（冒烟用）")
    p_parity.add_argument("--no-probe", action="store_true",
                          help="跳过 THS 封禁探测（离线/网络受限环境）")
    p_slist = sub.add_parser(
        "stock-list",
        help="股票清单：fallback 链抓取落库（巡检/冒烟）/ --check 多源互证")
    p_slist.add_argument("--check", action="store_true",
                         help="互证模式：逐源独立抓取比对（行数/代码集/北交所覆盖），不落库")
    p_bslock = sub.add_parser(
        "baostock-lock",
        help="baostock 实例租约：status / release --force（不触 baostock）")
    p_bslock.add_argument("action", choices=("status", "release"),
                          help="只读查看 / 人工确认 stale 后强制清理")
    p_bslock.add_argument("--force", action="store_true",
                          help="release 必需：确认持有进程已终止后清理指定代际")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = ap.parse_args(argv)  # 参数错误由 argparse 以退出码 2 终止
    # stdout 留给最终结构化 JSON；进度/日志走 stderr（与 MCP 侧"日志只走
    # stderr"同契约）
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        if args.command == "baostock-lock":
            return cmd_baostock_lock(
                args.action,
                force=args.force,
                command="qstock-scheduler " + " ".join(raw_argv),
            )
        if args.command == "init":
            return cmd_init(
                adapters=adapters,
                snapshot_adapters=snapshot_adapters,
                index_adapters=index_adapters,
            )
        if args.command == "close":
            return cmd_close(args.date, adapters=adapters,
                             lhb_adapters=lhb_adapters)
        if args.command == "morning":
            return cmd_morning(args.date)
        if args.command == "daily":
            return cmd_daily(
                codes_arg=args.codes,
                all_codes=args.all,
                limit=args.limit,
                date_arg=args.date,
                start_arg=args.start,
                end_arg=args.end,
                adj=args.adj,
                check=args.check,
                throttle=args.throttle,
                trading_days=args.trading_days,
                force=args.force,
                daily_adapters=daily_adapters,
            )
        if args.command == "snapshot":
            return cmd_snapshot(
                date_arg=args.date,
                check=args.check,
                limit=args.limit,
                snapshot_adapters=snapshot_adapters,
            )
        if args.command == "lhb":
            return cmd_lhb(
                date_arg=args.date,
                start_arg=args.start,
                end_arg=args.end,
                check=args.check,
                trading_days=args.trading_days,
                fallback=args.fallback,
                force=args.force,
                lhb_adapters=lhb_adapters,
            )
        if args.command == "backfill":
            return cmd_backfill(
                args.start, args.end, source=args.source,
                trading_days=args.trading_days, force=args.force,
            )
        if args.command == "adj-backfill":
            return cmd_adj_backfill(
                start=args.start, end=args.end,
                trading_days=args.trading_days, limit=args.limit,
                force=args.force, report_dir=args.report_dir,
                throttle=args.throttle,
            )
        if args.command == "qfq-backfill":
            return cmd_qfq_backfill(
                all_market=args.all_market, codes=args.codes,
                start=args.start, end=args.end, report_dir=args.report_dir,
                throttle=args.throttle,
                max_runtime_seconds=args.max_runtime_seconds,
                limit=args.limit, resume=args.resume,
                backup_dir=args.backup_dir,
                migrate_throttle=args.migrate_throttle,
            )
        if args.command == "qfq-acceptance":
            return cmd_qfq_acceptance(
                source_report=args.source_report,
                retry_report=args.retry_report,
                mixed_report=args.mixed_report,
                report_dir=args.report_dir,
                backup_path=args.backup_path,
                incremental_start=args.incremental_start,
                incremental_end=args.incremental_end,
            )
        if args.command == "qfq-catchup":
            return cmd_qfq_catchup(
                start=args.start,
                end=args.end,
                report_dir=args.report_dir,
                backup_path=args.backup_path,
                acceptance_report=args.acceptance_report,
                source_manifest=args.source_manifest,
                max_runtime_seconds=args.max_runtime_seconds,
                resume=args.resume,
            )
        if args.command == "qfq-cutover-acceptance":
            return cmd_qfq_cutover_acceptance(
                source_manifest=args.source_manifest,
                production_report=args.production_report,
                derived_manifest=args.derived_manifest,
                report_dir=args.report_dir,
            )
        if args.command == "qfq-mixed-import":
            return cmd_qfq_mixed_import(
                source_report=args.source_report,
                report_dir=args.report_dir,
                backup_dir=args.backup_dir,
            )
        if args.command == "qfq-refresh":
            return cmd_qfq_refresh(
                code=args.code, end=args.end, reason=args.reason, start=args.start,
                report_dir=args.report_dir, throttle=args.throttle,
                max_runtime_seconds=args.max_runtime_seconds,
                resume=args.resume, backup_dir=args.backup_dir,
            )
        if args.command == "qfq-restore":
            return cmd_qfq_restore(backup=args.backup, dry_run=args.dry_run)
        if args.command == "direct-export":
            return cmd_direct_export(
                family=args.family, report_dir=args.report_dir,
                lineage_reports=args.lineage_reports,
                acceptance_report=args.acceptance_report,
                start=args.start, end=args.end, allow_partial=args.allow_partial,
            )
        if args.command == "direct-restore":
            return cmd_direct_restore(
                family=args.family, report_dir=args.report_dir, dry_run=args.dry_run,
                allow_partial=args.allow_partial,
            )
        if args.command == "derived-replay":
            return cmd_derived_replay(
                start=args.start, end=args.end, force=args.force,
                report_dir=args.report_dir, input_manifest=args.input_manifest,
                export=args.export, backup_path=args.backup_path,
            )
        if args.command == "adj-acceptance":
            return cmd_adj_acceptance(
                migration_dir=args.migration_dir, smoke_days=args.smoke_days,
                smoke_end=args.smoke_end, report_dir=args.report_dir,
                throttle=args.throttle,
            )
        if args.command == "adj-switch":
            return cmd_adj_switch(args.action, report_dir=args.report_dir)
        if args.command == "sw-boards":
            return cmd_sw_boards(
                date_arg=args.date,
                check=args.check,
                level=args.level,
                limit=args.limit,
                adapters=adapters,
            )
        if args.command == "sw-dict":
            return cmd_sw_dict(url=args.url)
        if args.command == "fundamentals":
            return cmd_fundamentals(
                codes_arg=args.codes,
                fundamentals_adapters=fundamentals_adapters,
            )
        if args.command == "index":
            return cmd_index(
                codes_arg=args.codes,
                date_arg=args.date,
                start_arg=args.start,
                end_arg=args.end,
                verify=args.verify,
                trading_days=args.trading_days,
                index_adapters=index_adapters,
            )
        if args.command == "coverage":
            return cmd_coverage(
                start_arg=args.start, end_arg=args.end,
                trading_days=args.trading_days, adj=args.adj,
            )
        if args.command == "limitpool":
            return cmd_limitpool(args.date, probe=args.probe)
        if args.command == "parity":
            return cmd_parity(
                date_arg=args.date,
                faces_arg=args.faces,
                window_days=args.window,
                limit=args.limit,
                no_probe=args.no_probe,
                sw_adapters=adapters,
                snapshot_adapters=snapshot_adapters,
                index_adapters=index_adapters,
                lhb_exchange=None,
                lhb_sina=None,
            )
        if args.command == "stock-list":
            return cmd_stock_list(check=args.check, list_adapters=list_adapters)
    except BaostockError as exc:
        _emit({"job": args.command, **baostock_error(args.command, {}, exc)})
        return 1
    except Exception as e:  # 零例外：异常收敛为结构化错误输出
        _emit({"status": "error", "job": args.command,
               "error": f"{type(e).__name__}: {e}"})
        return 1
    _emit({"status": "error", "error": f"未知子命令: {args.command!r}"})
    return 2


if __name__ == "__main__":
    sys.exit(main())
