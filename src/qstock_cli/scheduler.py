"""qstock-scheduler：调度 CLI（直调 tools_* 核心层，不经 MCP 协议层）。

子命令：
  close [--date YYYYMMDD] [--sections A,B] [--fallback fuyao]
                             收盘后批（ADR 0029）：盘面七 section（indices/boards/zt_pool/
                             auction_snapshot/auction_opportunity/strong_stocks/lhb）
                             + 非核心三段 snapshot（market_snapshot）/ index_daily /
                             stock_daily（当日 raw + qfq 增量，复用 morning 核心与共享
                             当日守卫）；内部顺序 stock_daily → strong_stocks 自算 →
                             其余。各 section 独立成败报告、逐 section 落采集台账（台账
                             由 tools_board 内联记录，本层不重复落账）。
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
                             --sections 只抓指定段（缺省 CLOSE_SECTIONS 全部）；
                             --fallback fuyao 是**显式灾备开关**（ADR 0026 §5，
                             issue #314，默认关闭）：只对 indices 段生效，主源链
                             腾讯→新浪全败后降级取 fuyao 当日 9 大指数截面，
                             降级行 volume_ratio=NULL 并披露、trade_date 取本地
                             交易日历、每次降级写一行台账归因。紧急用法：
                             `close --sections indices --fallback fuyao`。
  morning [--date YYYYMMDD]  次晨批：baostock 一把抓前一交易日全市场 raw
                             + 已初始化股票追加 qfq 与前向事件处理（#161/#233）
                             + 9 大指数尾行补漏 + 申万板块分析报表估值维度。
                             默认目标日为前一交易日；仅全部校验通过才 verified。
  backfill [--start D] [--end D] [--source sw]
                             板块历史回补（issue #121 定稿申万单源）：申万官网
                             trend 指数全历史回补申万双级口径行（issue #118，
                             默认窗口 19990101~前一交易日，历史深至 1999），
                             回补行 source='swsresearch'。东财 push2his 回补
                             已随 issue #121 摘除。CLI 专用路径，不经历史
                             日期防线。
  sw-boards [--date D] [--check] [--level 1|2|all] [--limit N]
                             申万板块固定入口（issue #118）：默认抓申万
                             双级实时快照落 market_boards（收盘后调用即当日
                             收盘截面；与 close 的 boards 段同链，供 boards
                             单段重跑/冒烟）；--check 三方位对拍（申万官网
                             vs 库内落库行 vs 库内自算，不落库），--limit
                             只对拍前 N 个板块（冒烟用）。
  sw-dict [--url U | --file PATH]
                             申万成分字典导入（#118/#238）：缺省或 --url 走
                             官网分类 xls 直链下载刷新；--file 直接导入本地
                             xls 文件（固定 source_system='sw'）；两者互斥，
                             均调用 import_board_classification 事务语义，
                             幂等可重复。
  sw-meta                    申万行业名称表（sw_industry_meta）种子导入
                             （#74/#238）：内置 CSV 种子按 industry_code
                             幂等 upsert，不碰成分变更史。
  daily --check --codes A,B [--date D]
                             个股 raw 日线单日对拍（issue #234）：逐源直取
                             腾讯→新浪→baostock 不复权行情做字段级比较，固定
                             adj=none，不读写数据库业务表；--check 与 --codes
                             必填，--date 缺省当日。
  fundamentals --codes A,B   基本面透传固定入口（issue #115，spec #111）：
                             逐 code 走 get_fundamentals 链（akshare→baostock，
                             估值走百度股市通、base_info planned_absent）出
                             状态报告；proxy 面不落库，可挂定时任务做链路巡检。
  snapshot [--date D] [--check] [--limit N]
                             全市场快照固定入口（issue #116，spec #111）：
                             默认走 腾讯批量报价→腾讯 rank→新浪 三层链抓取
                             落库；--check 三源直取对拍（不落库）。
  index [--codes A,B] [--date D | --start D --end D] [--verify]
        [--fallback fuyao]
                             指数日线固定入口（issue #117，spec #111）：
                             默认走 腾讯→baostock 链抓取落库（断档回填/T+0
                             当日行补采）；--verify 纯读覆盖核验（对照交易日历
                             列缺口），不写库。缺省代码 = 9 大指数白名单。
                             --fallback fuyao 是**显式灾备开关**（ADR 0026 §5，
                             issue #314，默认关闭、不进自动链）：主源链全败且
                             目标区间在「查询基准日向前滚动 5 个自然年」下界内时
                             降级取 fuyao 指数历史并写 source='fuyao'；窗口外
                             不降级只报错（不发请求、不返回部分行）。
  qfq-event-witness --codes A,B [--start D --end D] --fallback fuyao
                             stock_qfq_event 事后旁证（#314，ADR 0026 §5.2）：
                             只读比对「同期该股有无分红/送转事件」以抓漏登记，
                             输出 missing_in_db（疑似漏登记）/only_in_db/matched；
                             **不写 stock_qfq_event 行、不参与重锚、不写任何表**。
                             必须显式带 --fallback fuyao（默认关闭）。
  lhb [--date D] [--start D --end D | --trading-days N] [--check]
       [--fallback ths] [--force]
                             龙虎榜固定入口：单日实时抓取；历史仅 basic/statistic，
                             深圳同花顺主采、完整官方日保留，--force 整窗重抓；
                             staging 优先复用库内数据（ADR 0016）。
  coverage [--start D --end D | --trading-days N] [--adj qfq|none]
                             历史分析窗口覆盖核验，纯读不触发抓取；缺省 qfq，none=raw。
  limitpool [--date D | --start D1 --end D2] [--probe]
                             涨停池固定入口（issue #120/#269）：zt_pool 涨停池
                             经同花顺官方 fuyao REST 抓取落库（串行节流、rate_limited
                             有界退避、整日整池替换；当日某池已有行即跳过、只补缺的），
                             strong_stocks 库内自算（60日新高 ∪ 近10日多次
                             涨停）。--probe 探测 fuyao 接口与 Key（单次最小请求
                             page=1&size=1），不落库不触库。--start/--end 三池
                             区间历史回补（issue #290）：逐交易日串行、只补缺的、
                             连续 3 个交易日连接级失败即熔断停轮、可断点续跑
                             （重跑同命令即从缺口继续）；手册见
                             docs/limitpool-cli.md。
 hotpool [--list hot,skyrocket]
                            热榜快照固定入口（issue #292，ADR 0025）：同花顺官方
                            fuyao 当前榜（hot-stock-list 热股榜 /
                            skyrocket-list 飙升榜，period=day、limit=100）
                            按**执行时刻**落 hot_pool 当日快照；snap_date =
                            执行时刻的上海自然日，同日重跑覆盖当日快照，
                            两榜各自独立成败（失败榜入 partial_error，全败 error）；
                            不接 history 日榜、不采 hour 榜、不接 rank-trend；
                            手册见 docs/hot-pool-cli.md。
 ipo-calendar
                            A 股打新日历固定入口（issue #332，Spec #309 D7）：同花顺
                            官方 fuyao `IPO/calendar-list`，每日一次、串行采
                            2 market（sh_sz/bj）× 3 status（upcoming/subscribable/
                            awaiting_listing）= 6 组落 `ipo_calendar`，按业务键
                            (market, thscode, subscription_date) 幂等 upsert（同一票
                            在 3 个阶段都会返回，重复跑不产生重复行）；按天采即
                            积累、过去不可回补；issue_price 单位元（不套万元）；
                            listing_date 未确定 → NULL 不补造；本轮只 CLI 可查
                            （不加 MCP 工具）；手册见 docs/ipo-calendar-cli.md。
  abnormal-monitor [--state current|history]
                            异动监控固定入口（issue #330，Spec #309 D4）：同花顺官方
                            fuyao `special-data/abnormal-monitor-list` 在监记录落
                            abnormal_monitor；缺省 --state current（日频跑一次当前在监
                            记录），--state history 为历史回补（串行分页翻到
                            pagination.has_next=false）；业务键 (thscode,
                            monitor_start_date, monitor_type) 按 upsert 写入、不删行；
                            monitor_type/monitor_label 逐字保留不二次分类（交易所认定 +
                            平台归类 = O1/O3 混合）；pagination.total 可为 null，不当完整
                            集合——是「当时能取到的记录」；台账 section abnormal_monitor
                            的 trade_date 记抓取日；手册见 docs/abnormal-monitor-cli.md。
 financials-store --codes A,B [--period annual|quarterly|both] [--limit N]
                [--statements income,balance,cash_flow]
                            三大报表落库固定入口（issue #331，Spec #309 D8）：
                            同花顺官方 fuyao 三张报表（income-statements /
                            balance-sheets / cash-flow-statements 的 `-batch`
                            端点，`thscodes` ≤10 自动分批、`limit` 1..20）落
                            三张自有事实表 income_statement / balance_sheet /
                            cash_flow_statement，业务键
                            (thscode, report_period, report_type)；科目名逐字照
                            上游落列、金额原币元 ÷10000 落万元（ADR 0006，
                            `basic_eps` 元/股不换算）；financials/indicators
                            **不落库**（O3，继续走 #312 透传 section）；逐报表
                            独立成败、全败 error、空结果 empty、缺 Key/`2003` 与
                            `daily_limited` 立即停轮；写路径显式 ensure_schema；
                            手册见 docs/financial-statements-cli.md。
 stock-notice [--date D] [--limit N]
                            个股公告列表固定入口（issue #329，Spec #309 D3）：同花顺
                            官方 fuyao GET /api/news/notice/list 按**重点池**逐票
                            增量落 stock_notice（只落列表元数据 + 原文链接；解读
                            不请求不落库）；重点池 = 当日 zt_pool 三池 ∪ 当日
                            hot_pool 快照 ∪ 当日 lhb_basic ∪ 当日成交额前 75，
                            **池外公司的公告本表没有**；每票游标持久化（无游标不
                            深翻历史），--limit 只截断本轮实发票数并披露
                            partial_run；手册见 docs/stock-notice-cli.md。
 auction-snapshot --codes A,B | --all-market | --pool
                            集合竞价快照固定入口（issue #328，Spec #309 簇 B 行 B1）：
                            同花顺官方 fuyao `a-share/auction/snapshot`（**只落
                            `stage=final`**，live 不落库）→ `auction_snapshot`，
                            业务键 (trade_date, thscode)。trade_date 取**本地交易日历
                            判定**；非交易日或未到 09:25 定盘点本轮 `planned_absent`
                            （不发请求、只落占位台账）。范围三选一（互斥）：--codes 显式
                            代码列表用于小范围采集/冒烟；--all-market 读库内 stock_list
                            → 按 thscodes ≤100 分批（全市场 5,500+ = ≥55 请求/轮、串行
                            0.5s 间隔、单轮 10 分钟量级）；--pool 用当日采集池（issue
                            #340：当日 zt_pool 三池 ∪ 当日成交额前 75，不含指数；与
                            `close` 的 auction_snapshot 段同一份定义，缺源按已有源照落
                            并披露、全源无池才落 error）。任何批次失败即停整轮；不做
                            历史回填；手册见 docs/auction-snapshot-cli.md。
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
  restore-backup --report-dir D [--seed N] [--sample-size N]
  restore-verify --report-dir D [--mcp-server CMD]
                             #221 数据库备份、空库恢复与三级恢复保真检查；
                             详见 docs/restore-acceptance-cli.md。

退出码：0 = 全部 section/part 成功（含 empty 无数据，非故障）；1 = 任一
section/part 失败或输入非法（失败明细在 stdout JSON）；2 = 参数错误
（argparse）。异常收敛为结构化 JSON 错误输出，不向调用方抛栈。
"""

import argparse
import logging
import math
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Sequence

from .adapters import BoardAdapter, SnapshotAdapter
from .adapters.sw_adapter import (
    MIN_RANGE_REQUEST_INTERVAL_S,
    RANGE_MAX_PAGES,
    RANGE_PAGE_SIZE,
    RANGE_REQUEST_INTERVAL_S,
)
from qstock_core.runtime.baostock_api import BaostockApi
from qstock_core.runtime.baostock_errors import BaostockError
from qstock_core.runtime.baostock_lease import BaostockLease, LeaseContext, use_lease_context
from .cli_output import CliOutput
from .daily_parity import compare_daily_sources
from qstock_core.utils.dates import normalize_date, today_str, trading_day_window
from qstock_core.runtime.db import connect
from .ddl import ensure_schema
from .stock_list_refresh import run_stock_list_refresh
from qstock_core.domain.output import aggregate_batch_status
from .direct_delivery import run_direct_export, run_direct_restore
from .derived_replay import run_derived_replay
from .qfq_backfill import finalize_qfq_backfill_cleanup, run_qfq_backfill
from .qfq_catchup_gate import run_frequency_catchup, run_incremental_acceptance
from .qfq_refresh import run_qfq_refresh
from .qfq_restore_baseline import generate_restore_baseline
from .restore_acceptance import run_restore_backup, run_restore_verify
from .parity_acceptance import run_parity_acceptance
from qstock_core.read_model.repository import select_all_qfq_pending
from qstock_core.runtime.runtime_policy import DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS
from .snapshot_parity import compare_snapshot_sources
from .stock_list_parity import compare_stock_list_sources
from .sw_board_parity import compare_sw_board_sources
from .tools_backfill import fetch_sw_boards_backfill
from qstock_core.runtime.baostock_lock import (
    BAOSTOCK_BATCH_STOP_ERRORS,
    BAOSTOCK_ERROR_FIELDS,
    baostock_error,
    baostock_lock,
)
from .tools_board import fetch_board_snapshot
from .tools_coverage import verify_history_coverage
from .tools_init import init_database
from .tools_lhb import compare_lhb_sources, fetch_lhb_backfill, fetch_lhb_day
from .tools_morning import fetch_morning_batch
from .tools_snapshot import fetch_market_snapshot

CLOSE_SECTIONS = (
    "indices", "boards", "zt_pool", "auction_snapshot", "auction_opportunity",
    "strong_stocks", "lhb", "snapshot", "index_daily", "stock_daily",
    "index_minute60", "mx_consensus", "mx_flow",
)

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
              lhb_adapters: Sequence[BoardAdapter] | None = None,
              sections_arg: str | None = None,
              fallback: str | None = None,
              snapshot_adapters: Sequence | None = None,
              index_adapters: Sequence | None = None,
              index_minute60_adapters: Sequence | None = None,
              stock_daily_adapter=None) -> int:
    """收盘后批：ADR 0029 当日全量数据（盘面七段 + snapshot / index_daily / stock_daily）。任一 section 失败 exit 1。

    新增三段为非核心部分（不进核心 fail-fast）：`snapshot`（`market_snapshot`）/
    `index_daily`（9 大指数当日行）/ `stock_daily`（当日 raw + qfq 增量，复用
    morning 核心与共享当日守卫）；内部顺序 stock_daily → strong_stocks → 其余。
    `--sections` 只抓指定段（缺省 CLOSE_SECTIONS 全部）；开启 ADR 0031 统一收盘
    门禁与已收盘历史单日 boards/indices 补采（`close_eod=True`）。
    `--fallback fuyao`＝显式灾备开关（ADR 0026 §5，默认关闭）：只对当日 indices
    段生效（`market_indices`），显式历史目标不降级。
    """
    result = fetch_board_snapshot(
        trade_date=date_arg,
        sections=sections_arg if sections_arg else list(CLOSE_SECTIONS),
        adapters=adapters, lhb_adapters=lhb_adapters, fallback=fallback,
        close_eod=True, snapshot_adapters=snapshot_adapters,
        index_adapters=index_adapters,
        index_minute60_adapters=index_minute60_adapters,
        stock_daily_adapter=stock_daily_adapter)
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
    if result.get("detail"):
        out["detail"] = result["detail"]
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


def cmd_qfq_backfill(
    *,
    all_market: bool = False,
    codes: str | None = None,
    start: str | None = None,
    end: str | None = None,
    report_dir: str | None = None,
    throttle: float | None = None,
    max_runtime_seconds: int | None = None,
    limit: int | None = None,
    resume: bool = False,
    backup_dir: str | None = None,
    migrate_throttle: bool = False,
    frequency: str | None = None,
) -> int:
    """qfq 全市场初始化/续跑（issue #211，ADR 0021）。"""
    tool = "qfq-backfill"
    requested_frequency = frequency or (None if resume else "d")
    default_start = "20260101" if requested_frequency == "60" else "20120101"
    code_list = [part.strip() for part in (codes or "").split(",") if part.strip()]
    if resume:
        if (
            all_market or code_list or limit is not None
            or end is not None
            or (start is not None and start != "20120101")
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
    if start is None and not resume:
        start = default_start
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
        frequency=requested_frequency,
    )
    _emit(result)
    if result.get("status") == "ok":
        return 0
    if result.get("error_kind") == "invalid_args":
        return 2
    return 1


def cmd_restore_backup(*, report_dir: str, seed: int, sample_size: int) -> int:
    result = run_restore_backup(
        report_dir=report_dir, seed=seed, sample_size=sample_size,
    )
    _emit({"job": "restore-backup", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_restore_verify(*, report_dir: str, mcp_server: str) -> int:
    result = run_restore_verify(report_dir=report_dir, mcp_server=mcp_server)
    _emit({"job": "restore-verify", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_restore_baseline(
    *,
    output: str,
    restore_report: str | None,
    acceptance_report: str | None,
    source_manifest: str | None,
) -> int:
    result = generate_restore_baseline(
        output=output,
        restore_report=restore_report,
        acceptance_report=acceptance_report,
        source_manifest=source_manifest,
    )
    _emit({"job": "qfq-restore-baseline", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_catchup(
    *,
    start: str | None,
    end: str,
    report_dir: str,
    backup_path: str,
    restore_baseline: str | None,
    acceptance_report: str | None,
    source_manifest: str | None,
    max_runtime_seconds: int | None,
    resume: bool = False,
    frequency: str | None = None,
) -> int:
    """#250 从已复验恢复基线执行有界追赶。"""
    requested_frequency = frequency or "d"
    if start is not None or acceptance_report is not None or source_manifest is not None:
        _emit({
            "status": "error", "job": "qfq-catchup",
            "error": "固定冻结基线参数已停用；请用 qfq-restore-baseline 显式迁移后改传 --restore-baseline，起点由基线推导",
            "error_kind": "legacy_baseline_migration_required",
        })
        return 1
    if restore_baseline is None:
        _emit({
            "status": "error", "job": "qfq-catchup",
            "error": "必须提供 --restore-baseline",
            "error_kind": "restore_baseline_required",
        })
        return 1
    if requested_frequency == "d":
        result = run_incremental_acceptance(
            end=end,
            report_dir=report_dir,
            backup_path=backup_path,
            restore_baseline=restore_baseline,
            prerequisites_ok=True,
            max_runtime_seconds=max_runtime_seconds,
            allow_production=True,
            resume=resume,
        )
    else:
        result = run_frequency_catchup(
            frequency=requested_frequency,
            end=end,
            report_dir=report_dir,
            backup_path=backup_path,
            restore_baseline=restore_baseline,
            max_runtime_seconds=max_runtime_seconds,
            resume=resume,
        )
    _emit({"job": "qfq-catchup", **result})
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
    frequency: str | None = None,
    all_market: bool = False,
    include_upstream_weekly: bool = False,
    adapters: Sequence | None = None,
) -> int:
    """人工单票 qfq 恢复（issue #214，ADR 0021）；#367 增周线全市场批量入口。

    `--frequency w --all-market` 走 `weekly_qfq.run_weekly_batch`（纯本地 SQL，
    混合/pending 跳过并披露，`--code` 互斥；`--include-upstream-weekly` 显式拒绝）。
    日线单票路径与参数校验保持不变。
    """
    tool = "qfq-refresh"
    if include_upstream_weekly:
        _emit({
            "status": "error", "job": tool,
            "error_kind": "upstream_weekly_disabled",
            "error": "上游周线来源 B 已取消（#380），周线仅本地自算，--include-upstream-weekly 不再支持",
        })
        return 2
    if all_market:
        if frequency != "w":
            _emit({"status": "error", "job": tool, "error_kind": "invalid_args",
                   "error": "--all-market 仅支持 --frequency w"})
            return 2
        if code:
            _emit({"status": "error", "job": tool, "error_kind": "invalid_args",
                   "error": "--all-market 与 --code 互斥"})
            return 2
        if resume:
            _emit({"status": "error", "job": tool, "error_kind": "invalid_args",
                   "error": "--all-market 不支持 --resume（周线批量可幂等重算，"
                            "请新建运行）"})
            return 2
        if not reason or not reason.strip():
            _emit({"status": "error", "job": tool, "error_kind": "invalid_args",
                   "error": "新建 --all-market 周线批量必须提供 --reason"})
            return 2
        from .weekly_qfq import run_weekly_batch

        result = run_weekly_batch(
            start=start, end=end, reason=reason, report_dir=report_dir,
            throttle=throttle, backup_dir=backup_dir,
            include_upstream=include_upstream_weekly,
            adapters=adapters, max_runtime_seconds=max_runtime_seconds,
        )
        _emit(result)
        if result.get("status") in ("ok", "partial"):
            return 0
        if result.get("error_kind") == "invalid_args":
            return 2
        return 1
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
        code=code or "", end=end, reason=reason,
        start=None if (frequency == "w" and resume) else start,
        report_dir=report_dir, throttle=throttle,
        max_runtime_seconds=max_runtime_seconds, resume=resume,
        backup_dir=backup_dir,
        budget_provider=lambda: BaostockApi.get().budget.snapshot(),
        frequency=frequency or (None if resume else "d"),
        adapters=adapters,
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

    from qstock_core.runtime.db import connect
    from .qfq_backfill import _is_test_database, database_name
    from .qfq_backup import restore_qfq
    from qstock_core.runtime.runtime_policy import is_production_enabled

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
    valuation: bool = False,
    start_arg: str | None = None,
    end_arg: str | None = None,
    page_size: int = RANGE_PAGE_SIZE,
    max_pages: int = RANGE_MAX_PAGES,
    interval: float = RANGE_REQUEST_INTERVAL_S,
) -> int:
    """申万板块固定入口（issue #118）：快照落库 / 三方位对拍 / 报表估值维度。

    默认（fetch）：抓申万双级实时快照落 market_boards（收盘后调用即当日
    收盘截面，收盘后批 boards 段同链——申万官网单源，东财已退出 boards 链）；
    --check：申万官网 vs 库内落库行 vs 库内自算逐板块字段级对拍，不落库
    （差异列于报告非失败；official 抓取失败才 exit 1）；
    --valuation：申万每日分析报表（T+1，估值维度）**单日**落 sw_board_valuation
    与台账（逐日切片规避跨日 1000 行防呆截断，issue #274）；
    --valuation --start/--end：有界日期区间回补（季度窗口、page_size=2000、
    默认 2s 节流、超时/5xx 指数退避，issue #501）。
    """
    tool = "sw-boards"
    lv: int | str = int(level) if str(level).isdigit() else level
    if (start_arg or end_arg) and not valuation:
        _emit({"status": "error", "job": tool,
               "error": "--start/--end 仅与 --valuation 同用"})
        return 2
    if valuation:
        if check:
            _emit({"status": "error", "job": tool,
                   "error": "--valuation 与 --check 不可同时使用"})
            return 2
        if start_arg or end_arg:
            if date_arg:
                _emit({"status": "error", "job": tool,
                       "error": "--valuation 区间模式与 --date 互斥"})
                return 2
            if not (start_arg and end_arg):
                _emit({"status": "error", "job": tool,
                       "error": "--start 与 --end 需成对提供"})
                return 2
            if (
                not math.isfinite(interval)
                or interval < MIN_RANGE_REQUEST_INTERVAL_S
            ):
                _emit({"status": "error", "job": tool,
                       "error": f"--interval 须为不小于 {MIN_RANGE_REQUEST_INTERVAL_S} 秒的有限数"})
                return 2
            if page_size < 1 or max_pages < 1:
                _emit({"status": "error", "job": tool,
                       "error": "--page-size 与 --max-pages 必须 ≥1"})
                return 2
            from .tools_morning import fetch_sw_board_valuation_range

            result = fetch_sw_board_valuation_range(
                start_arg, end_arg,
                page_size=page_size, max_pages=max_pages,
                request_interval_s=interval,
            )
            _emit({"job": tool, "mode": "valuation_range", **result})
            return 0 if result.get("status") == "ok" else 1
        from .tools_morning import fetch_sw_board_valuation_day

        result = fetch_sw_board_valuation_day(date_arg)
        _emit({"job": tool, "mode": "valuation", **result})
        return 0 if result.get("status") in ("ok", "empty") else 1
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


def _ensure_schema_for_write(job: str) -> bool:
    """CLI 写路径显式幂等建表保障（ADR 0022）；失败 emit error 并返回 False。"""
    conn, err = connect()
    if err:
        _emit({"status": "error", "job": job, "error": err})
        return False
    try:
        ensure_schema(conn)
    except Exception as e:  # noqa: BLE001 - CLI 层收敛为自描述错误
        _emit({
            "status": "error",
            "job": job,
            "error": f"数据库建表失败: {e}",
        })
        return False
    finally:
        conn.close()
    return True


def cmd_sw_dict(url: str | None = None, file_path: str | None = None) -> int:
    """申万成分字典导入（#118/#238）：本地文件或官网分类 xls 清空重载 'sw'。"""
    if not _ensure_schema_for_write("sw-dict"):
        return 1
    if file_path is not None:
        from .tools_init import import_board_classification

        result = import_board_classification("sw", file_path)
    else:
        from .tools_init import refresh_sw_dict

        result = refresh_sw_dict(url=url)
    _emit({"job": "sw-dict", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_sw_meta() -> int:
    """申万行业名称表种子导入（#74/#238）幂等 upsert。"""
    from .tools_init import import_sw_industry_meta

    if not _ensure_schema_for_write("sw-meta"):
        return 1
    result = import_sw_industry_meta()
    _emit({"job": "sw-meta", **result})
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
    date_arg: str | None = None,
    check: bool = False,
    daily_adapters: Sequence | None = None,
) -> int:
    """个股 raw 日线单日对拍：固定 adj=none，不读写数据库业务表。"""
    tool = "daily"
    if not check:
        _emit({"status": "error", "job": tool,
               "error": "--check 为必填参数"})
        return 1
    codes = _parse_codes(codes_arg)
    if not codes:
        _emit({"status": "error", "job": tool,
               "error": "需要 --codes 指定标的（逗号分隔）"})
        return 1
    trade_date = date_arg or today_str()
    result = compare_daily_sources(
        codes, trade_date, adapters=daily_adapters
    )
    _emit({"job": tool, "mode": "check", **result})
    return 0 if result.get("status") == "ok" else 1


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
    from qstock_core.runtime.fundamentals import get_fundamentals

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
            entry["section_notes"] = raw.get("section_notes") or {}
            if data.get("errors"):
                entry["section_errors"] = data["errors"]
        else:
            entry["error"] = raw.get("error")
            entry["planned_absent"] = raw.get("planned_absent") or {}
            entry["section_notes"] = raw.get("section_notes") or {}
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
    fallback: str | None = None,
    frequency: str = "d",
    index_minute60_adapters: Sequence | None = None,
) -> int:
    """指数固定入口（issue #117 / Spec #431 T11）：日线抓取、核验与 60m 抓取。

    `frequency=d`（缺省）：腾讯→baostock 日线链 + `--fallback fuyao`（ADR 0026 §5）；
    `frequency=60`：Sina→Tencent 60m 链（ADR 0039），不新增顶层命令、不复权；
    `--verify` 为日线纯读核验（60m 用 `coverage --sections index_minute60`）。
    """
    tool = "index"
    rng, err = _daily_range(date_arg, start_arg, end_arg, trading_days)
    if err:
        _emit({"status": "error", "job": tool, "error": err})
        return 1
    assert rng is not None
    start, end = rng
    if frequency not in ("d", "60"):
        _emit({"status": "error", "job": tool, "error": f"未知 frequency: {frequency}（可选 d/60）"})
        return 1
    if frequency == "60":
        if verify:
            _emit({
                "status": "error", "job": tool,
                "error": "index --frequency 60 不支持 --verify；请用 coverage --sections index_minute60",
            })
            return 1
        if fallback:
            _emit({
                "status": "error", "job": tool,
                "error": "--fallback fuyao 仅适用于 frequency d；60m 源链为 Sina→Tencent（ADR 0039）",
            })
            return 1
        from .tools_index import fetch_index_minute60

        result = fetch_index_minute60(
            codes=codes_arg, start=start, end=end,
            adapters=index_minute60_adapters,
        )
        _emit({
            "job": tool, "mode": "fetch", "frequency": "60",
            "trading_days": trading_days, **result,
        })
        return 0 if result.get("status") == "ok" else 1
    if verify:
        from .tools_index import verify_index_coverage

        result = verify_index_coverage(codes=codes_arg, start=start, end=end)
        _emit({"job": tool, "mode": "verify", "trading_days": trading_days, **result})
        return 0 if result.get("status") == "ok" else 1
    from .tools_index import fetch_index_backfill

    result = fetch_index_backfill(
        codes=codes_arg, start=start, end=end, adapters=index_adapters,
        fallback=fallback,
    )
    _emit({"job": tool, "mode": "fetch", "trading_days": trading_days, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_qfq_event_witness(
    codes_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    fallback: str | None = None,
) -> int:
    """`stock_qfq_event` 事后旁证（issue #314，ADR 0026 §5.2）——**只读**。

    必须显式带 `--fallback fuyao`（开关默认关闭）；输出比对结果
    （`missing_in_db` 疑似漏登记 / `only_in_db` / `matched_dates`），
    **不写 `stock_qfq_event` 行、不参与重锚、不写任何表**。
    """
    tool = "qfq-event-witness"
    if fallback != "fuyao":
        _emit({
            "status": "error",
            "job": tool,
            "error": "需要显式 --fallback fuyao（ADR 0026 §5.1：开关默认关闭）",
        })
        return 1
    from .qfq_event_witness import witness_qfq_events

    result = witness_qfq_events(codes=codes_arg, start=start_arg, end=end_arg)
    _emit({"job": tool, "mode": "witness", "fallback": fallback, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_coverage(
    start_arg: str | None = None,
    end_arg: str | None = None,
    trading_days: int | None = None,
    adj: str = "qfq",
    sections: str | None = None,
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
    result = verify_history_coverage(
        start, end, adj=adj,
        sections=[s.strip() for s in sections.split(",")] if sections else None,
    )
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


def cmd_limitpool(
    date_arg: str | None,
    probe: bool = False,
    start_arg: str | None = None,
    end_arg: str | None = None,
) -> int:
    """涨停池固定入口（issue #120/#269）：zt_pool 涨停池经同花顺官方 fuyao REST
    抓取 + strong_stocks 库内自算；--probe 探测 fuyao 接口与 Key（不落库、不触库）。

    生产路径（不传适配器）走 tools_board 的 fuyao 抓取与自算段（ADR 0024；旧 dataapi
    ThsAdapter 保留代码但不再被自动采集调用）；抓取前的「只补缺的」守卫在
    tools_board 内（判据 = 当日该池在 zt_pool 是否已有行，issue #290）。
    --probe 只打一次最小请求（page=1&size=1），输出形状与退出码
    语义沿用 `{"reachable","banned","detail"}`（fuyao 无封禁语义，banned 恒 False）。

    `--start/--end`（issue #290）：区间历史回补三池（只补缺的、逐交易日串行、
    连续 3 个交易日连接级失败即熔断停轮、可断点续跑），实现见
    `tools_ztpool_backfill.backfill_zt_pool`；与 `--date`/`--probe` 互斥。
    """
    tool = "limitpool"
    if probe and (start_arg or end_arg):
        _emit({"status": "error", "job": tool,
               "error": "--probe 与 --start/--end 互斥"})
        return 1
    if start_arg or end_arg:
        if date_arg:
            _emit({"status": "error", "job": tool,
                   "error": "--date 与 --start/--end 互斥（单日与区间二选一）"})
            return 1
        if not (start_arg and end_arg):
            _emit({"status": "error", "job": tool,
                   "error": "区间回补需要成对的 --start 与 --end（yyyymmdd）"})
            return 1
        if not _ensure_schema_for_write(tool):
            return 1
        from .tools_ztpool_backfill import backfill_zt_pool

        result = backfill_zt_pool(start_arg, end_arg)
        _emit({"job": tool, **result})
        return 0 if result.get("status") == "ok" else 1
    if probe:
        from .adapters.fuyao_adapter import probe as fuyao_probe

        result = fuyao_probe()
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


def cmd_hotpool(list_arg: str | None = None) -> int:
    """热榜快照固定入口（issue #292，ADR 0025）：同花顺官方 fuyao 当前榜落 `hot_pool`。

    每日由本命令在**执行时刻**保存一份当前热榜（`hot-stock-list` 热股榜 /
    `skyrocket-list` 飙升榜，`period=day`、`limit=100`，均无分页）；快照日期
    `snap_date` = 执行时刻的上海自然日（非交易日照常落），**同日重跑用最新榜单
    覆盖当日快照**（无每日一次守卫，快照语义就是"执行时刻的榜"）。不接
    `hot-stock-list-history` 日榜、不采 `period=hour`、不接 `hot-stock-rank-trend`。
    两榜各自独立成败（失败榜入 `partial_error`，全败 error）；缺 Key / 上游 `2003`
    为配置错误不写任何行。写路径显式 `ensure_schema`（ADR 0022）。手册见
    `docs/hot-pool-cli.md`。
    """
    tool = "hotpool"
    selected: list[str] | None = None
    if list_arg is not None:
        selected = [part.strip() for part in list_arg.split(",") if part.strip()]
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_hot import fetch_hot_pool

    result = fetch_hot_pool(list_types=selected)
    _emit({"job": tool, "mode": "snapshot", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_ipo_calendar() -> int:
    """A 股打新日历固定入口（issue #332，Spec #309 D7）：6 组落 `ipo_calendar`。

    每日一次、串行采同花顺官方 fuyao `ipo/calendar-list` 的 2 market（`sh_sz`/`bj`）
    × 3 status（`upcoming`/`subscribable`/`awaiting_listing`）= **6 请求**，按业务键
    `(market, thscode, subscription_date)` **幂等 upsert**（同一只票在 3 个阶段都会
    被返回 → 重复跑一轮不产生重复行）。**按天采即积累；过去的新股日历不可回补**
    （无日期参数）。6 组各自独立成败（失败组入 `partial_error`，全败 error）；缺 Key /
    上游 `2003`（配置错误）与 `daily_limited` **立即停轮**、不再发后续组请求、配置
    错误不写任何行。写路径显式 `ensure_schema`（ADR 0022）。本轮只 CLI 可查（不加 MCP
    工具）。手册见 `docs/ipo-calendar-cli.md`。
    """
    tool = "ipo-calendar"
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_ipo import fetch_ipo_calendar

    result = fetch_ipo_calendar()
    _emit({"job": tool, "mode": "daily", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_abnormal_monitor(state: str = "current") -> int:
    """异动监控固定入口（issue #330，Spec #309 D4）：同花顺官方 fuyao 在监记录落
    `abnormal_monitor`。

    默认 `--state current`（日频跑一次：当前在监记录）；`--state history` 是**历史
    回补**（串行翻到 `pagination.has_next=false`）。两端点共用同一张表与业务键
    `(thscode, monitor_start_date, monitor_type)`，按业务键 upsert、**不删行**；上游
    `pagination.total` 可为 null，不当完整集合。语义 = 交易所认定 + 平台归类
    （O1/O3 混合）：`monitor_type`/`monitor_label` 逐字原样落库、不二次分类。台账
    section `abnormal_monitor`，`trade_date` 记**抓取日**（本表无交易日轴列）；三态
    错误契约 ADR 0007；缺 Key / 上游 `2003` 为配置错误不写任何行。写路径显式
    `ensure_schema`（ADR 0022）。无每日一次守卫（重跑幂等）。手册见
    `docs/abnormal-monitor-cli.md`。
    """
    tool = "abnormal-monitor"
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_abnormal import fetch_abnormal_monitor

    result = fetch_abnormal_monitor(state=state)
    _emit({"job": tool, "mode": state, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_financials_store(
    codes_arg: str | None = None,
    period_arg: str = "both",
    limit: int | None = None,
    statements_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
) -> int:
    """三大报表落库固定入口（issue #331，Spec #309 D8）：fuyao 三报表 → 三张事实表。

    `--codes` 必填（逗号分隔 6 位 A 股代码，≤10 个一批自动分批、去重后请求）；`--period`
    取 `annual`/`quarterly`/`both`（缺省两批都取）；`--limit` 官方 1..20；`--statements`
    可只取部分报表（默认三张都取）。`financials/indicators` **不落库**（O3，继续走 #312
    透传 section）；单次请求数 = 报表数 × 报告类型数 × ceil(代码数/10)。写路径显式
    `ensure_schema`（ADR 0022）；逐报表独立成败、全败 error、空结果 empty、缺 Key/`2003`
    与 `daily_limited` 立即停轮（语义见 `tools_financials` 模块头注）。手册见
    `docs/financial-statements-cli.md`。
    """
    tool = "financials-store"
    codes = _parse_codes(codes_arg)
    if not codes:
        _emit({"status": "error", "job": tool,
               "error": "需要 --codes 指定标的（逗号分隔 6 位 A 股代码）"})
        return 1
    report_types = (
        ["annual", "quarterly"] if period_arg == "both" else [period_arg]
    )
    statements: list[str] | None = None
    if statements_arg:
        statements = [part.strip() for part in statements_arg.split(",") if part.strip()]
    window: tuple[int, int] | None = None
    if start_arg or end_arg:
        if not (start_arg and end_arg):
            _emit({"status": "error", "job": tool,
                   "error": "--start 与 --end 必须成对给出（区间是闭区间）"})
            return 1
        if limit is not None:
            _emit({"status": "error", "job": tool,
                   "error": "--limit 与 --start/--end 互斥：一次执行只能选一种窗口"})
            return 1
        try:
            start_date = normalize_date(start_arg)
            end_date = normalize_date(end_arg)
        except ValueError as exc:
            _emit({"status": "error", "job": tool, "error": str(exc)})
            return 1
        if end_date < start_date:
            _emit({"status": "error", "job": tool,
                   "error": f"--end {end_date} 早于 --start {start_date}"})
            return 1
        from .adapters.fuyao_financials_adapter import (
            window_bounds_ms, validate_window_ms,
        )
        try:
            window = validate_window_ms(*window_bounds_ms(start_date, end_date))
        except Exception as exc:  # noqa: BLE001 - 区间参数非法：结构化错误不试探上游
            _emit({"status": "error", "job": tool, "error": str(exc)})
            return 1
    elif limit is None:
        limit = 4
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_financials import fetch_financial_statements

    result = fetch_financial_statements(
        codes,
        report_types=report_types,
        limit=limit,
        statements=statements,
        start_ms=window[0] if window else None,
        end_ms=window[1] if window else None,
    )
    _emit({"job": tool, "mode": "store", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_stock_notice(
    date_arg: str | None = None, limit: int | None = None
) -> int:
    """个股公告列表固定入口（issue #329，Spec #309 D3 / §5.3）：同花顺官方 fuyao
    `GET /api/news/notice/list` 按**重点池**逐票增量落 `stock_notice`。

    只落公告**列表元数据 + 原文链接**（`notice/detail` 的上游生成解读 O4 不请求、
    不落库）；重点池写死并披露 = 当日 `zt_pool`（三池）∪ 当日 `hot_pool` 快照 ∪
    当日 `lhb_basic` ∪ 当日成交额前 75（`stock_daily_qfq` `amount` 降序，沿用
    daily-review #294）。`thscode` 必填 → **池外公司的公告本表没有**，不做全市场
    公告。串行按池遍历、每票游标持久化（无游标不深翻历史）；`--limit N` 只截断
    本轮**实际请求**的票数（池快照仍落完整定义，输出/台账披露 `partial_run`）。
    写路径显式 `ensure_schema`（ADR 0022）；手册见 `docs/stock-notice-cli.md`。
    """
    tool = "stock-notice"
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_notice import fetch_stock_notice

    result = fetch_stock_notice(pool_date=date_arg, limit=limit)
    _emit({"job": tool, "mode": "incremental", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_auction_snapshot(
    codes_arg: str | None = None,
    all_market: bool = False,
    pool: bool = False,
) -> int:
    """集合竞价快照固定入口（issue #328，Spec #309 簇 B 行 B1，D2 拍板）。

    同花顺官方 fuyao `GET /api/a-share/auction/snapshot`（**只落 `stage=final`**）→
    `auction_snapshot`（业务键 `(trade_date, thscode)`）。日期轴 `trade_date` 取
    **本地交易日历判定**：非交易日或未到 09:25 定盘点本轮按 `planned_absent` 占位
    （不发请求、不落行）。范围三选一（互斥）：`--codes A,B`（显式代码列表，小范围
    采集/冒烟）、`--all-market`（读库内 `stock_list` → 按 `thscodes ≤100` 分批，
    全市场 5,500+ = ≥55 请求/轮、串行、单轮 10 分钟量级）或 `--pool`（当日采集池：
    `zt_pool` 三池 ∪ 当日成交额前 75，**不含指数**，定义只写一份在
    `auction_pool.compute_auction_pool`，与 `close` 的 `auction_snapshot` 段共用，
    issue #340）。任何批次失败即停整轮；缺 Key / `2003` 配置错误不写行。写路径显式
    `ensure_schema`（ADR 0022）；手册见 `docs/auction-snapshot-cli.md`。
    """
    tool = "auction-snapshot"
    codes: list[str] | None = None
    if codes_arg is not None:
        codes = [part.strip() for part in codes_arg.split(",")]
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_auction import fetch_auction_snapshot

    result = fetch_auction_snapshot(codes=codes, all_market=all_market, pool=pool)
    _emit({"job": tool, "mode": "snapshot", **result})
    return 0 if result.get("status") in ("ok", "planned_absent") else 1


def cmd_auction_opportunity(
    date_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    force: bool = False,
) -> int:
    """集合竞价个股机会固定入口（issue #341，Spec #309 簇 B 续；历史回补 issue #360）。

    同花顺官方 fuyao `GET /api/a-share/special-data/auction-stock-opportunities`
    按**当日**串行翻页（`size` 上限 20 → 单日 840 条约 **42 请求/轮**，用户
    2026-12-21 决策接受；日额度/秒限额未公布 → **不是已验证结论**）→
    `auction_opportunity`（业务键 `(trade_date, thscode, warn_type, warn_timestamp)`，
    按业务键 upsert 覆盖上游最新值、不删旧行）。术语是**集合竞价个股机会**（上游
    O3 归类，逐字落库不二次分类；与 `abnormal_monitor` 禁止互称）。非交易日或
    09:25 前 → `planned_absent`（零请求、占位台账）；写路径显式 `ensure_schema`。

    `--date`（单日历史）与 `--start/--end`（区间回补，issue #360）走
    `tools_opportunity.backfill_auction_opportunity` 同一条逐日串行链：日期轴 =
    本地交易日历、已成功日跳过（`--force` 重跑）、致命错误/连续 3 日失败熔断停轮。
    手册见 `docs/auction-opportunity-cli.md`。
    """
    tool = "auction-opportunity"
    if date_arg and (start_arg or end_arg):
        _emit({"status": "error", "job": tool,
               "error": "--date 与 --start/--end 互斥（单日与区间二选一）"})
        return 1
    if (start_arg is None) != (end_arg is None):
        _emit({"status": "error", "job": tool,
               "error": "--start 与 --end 必须成对给出（区间是闭区间）"})
        return 1
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_opportunity import (
        backfill_auction_opportunity,
        fetch_auction_opportunity,
    )

    if start_arg is not None:
        assert end_arg is not None  # 成对校验已在上面完成
        try:
            result = backfill_auction_opportunity(
                start_arg, end_arg, force=force,
            )
        except ValueError as exc:
            _emit({"status": "error", "job": tool, "error": str(exc)})
            return 1
        _emit({"job": tool, "mode": "backfill", **result})
        return 0 if result.get("status") == "ok" else 1

    if date_arg is not None:
        from qstock_core.utils.dates import normalize_date

        try:
            day = normalize_date(date_arg)
        except ValueError as exc:
            _emit({"status": "error", "job": tool, "error": str(exc)})
            return 1
        # 单日历史走同一条区间链（交易日历/未来日期/熔断口径一致）
        try:
            result = backfill_auction_opportunity(day, day, force=force)
        except ValueError as exc:
            _emit({"status": "error", "job": tool, "error": str(exc)})
            return 1
        _emit({"job": tool, "mode": "history", **result})
        return 0 if result.get("status") == "ok" else 1

    result = fetch_auction_opportunity()
    _emit({"job": tool, "mode": "daily", **result})
    return 0 if result.get("status") in ("ok", "planned_absent") else 1


def cmd_zt_pool_repair(
    start_arg: str,
    end_arg: str,
    backup_dir: str,
    *,
    dry_run: bool = False,
    restore: bool = False,
) -> int:
    """旧源 zt_pool 修复固定入口（issue #435，ADR 0035 §6）。

    修复范围为台账显示非 fuyao / 混源的日期（限定 `--start ~ --end`）；显式
    repair 入口绕开「每日一次」守卫，逐交易日串行以 fuyao 官方重取三池并
    逐日事务内整日整池原子替换（补齐 `is_st`/`continue_day_text`），写前逐日
    逻辑备份（可还原），台账 section `zt_pool` detail 标 `repair`；`--dry-run`
    只读报受影响日/行数（零请求零写库）；`--restore` 从备份目录还原区间内
    已备份日期（零上游请求）。重取后仍与日线事实不符的行只披露不改写；
    不重写历史 `conclusions`。手册见 `docs/zt-pool-repair-cli.md`。
    """
    tool = "zt-pool-repair"
    if not dry_run:
        if not _ensure_schema_for_write(tool):
            return 1
    from qstock_core.runtime.db import connect

    from .tools_ztpool_repair import repair_zt_pool, restore_zt_pool_range

    conn, err = connect()
    if err:
        _emit({"status": "error", "job": tool, "error": err})
        return 1
    try:
        if restore:
            result = restore_zt_pool_range(
                conn, start_arg, end_arg, backup_dir, dry_run=dry_run
            )
            mode = "restore"
        else:
            result = repair_zt_pool(
                conn, start_arg, end_arg, backup_dir, dry_run=dry_run
            )
            mode = result.get("mode", "repair")
    finally:
        conn.close()
    _emit({"job": tool, "mode": mode, **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_mx_consensus(codes_arg: str | None = None) -> int:
    """妙想一致预期窄池固定入口（issue #442 / T8，ADR 0037）。

    仅当日（不开放 `--date` 历史），`--codes` 为窄池子集补采（强制刷新，受每日
    25 只预算约束；池外代码忽略并披露）。经 `MxClient` + `MxQuota`（`mx-data`
    计数）落 `consensus_forecast` 与台账 section `consensus_forecast`；
    模板 `mx-consensus-v1`、每批 ≤5 只、串行批间 >=8 秒、连续 3 连接失败熔断；
    非预测/非核心槽位。手册见 `docs/mx-forecast-flow-cli.md`。
    """
    tool = "mx-consensus"
    codes = (
        [part.strip() for part in codes_arg.split(",") if part.strip()]
        if codes_arg is not None else None
    )
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_mx_consensus import fetch_consensus_forecast

    result = fetch_consensus_forecast(codes=codes)
    _emit({"job": tool, "mode": "daily", **result})
    return 0 if result.get("status") == "ok" else 1


def cmd_mx_flow(codes_arg: str | None = None) -> int:
    """妙想个股主力资金流窄池固定入口（issue #442 / T8，ADR 0037）。

    仅当日（不开放 `--date` 历史），触发子集由当日窄池前 75 按三规则并集去重、
    `stock_code` 升序、每批 ≤5 只不截断；`--codes` 为触发子集内补采子集。
    经 `MxClient` + `MxQuota`（`mx-data` 计数）落 `stock_fund_flow` 与台账
    section `stock_fund_flow`；三重时间校验（分钟戳 >=15:00、startDate=当日、
    trade_date=采集日）、实体白名单只留 .SH/.SZ；非预测/非核心槽位。手册见
    `docs/mx-forecast-flow-cli.md`。
    """
    tool = "mx-flow"
    codes = (
        [part.strip() for part in codes_arg.split(",") if part.strip()]
        if codes_arg is not None else None
    )
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_mx_flow import fetch_stock_fund_flow

    result = fetch_stock_fund_flow(codes=codes)
    _emit({"job": tool, "mode": "daily", **result})
    return 0 if result.get("status") == "ok" else 1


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

    默认（fetch）经清单 fallback 链（**fuyao `meta/tickers/list` 主源** → akshare
    交易所官网 → baostock 显式 fallback，issue #311/ADR 0026 D2）抓取并按
    `stock_code` 幂等 upsert `stock_list`，落采集台账（section=stock_list，与 init
    清单 part 同语义，实现共用 `stock_list_refresh.run_stock_list_refresh`）——
    清单链健康巡检与长尾冒烟的固定入口。落到旧源**不静默**：响应 `note`/
    `disclosure` 与台账 detail 披露「本次清单来自旧源、北交所覆盖口径不同」；缺席
    行不删、名称不覆盖也如实披露。`--check` 逐源独立抓取互证（行数 + 代码集合
    差集 + 北交所覆盖），不落库不写台账。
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
        r = run_stock_list_refresh(
            conn, list_adapters, today=today, started=started
        )
        if r["status"] == "error":
            _emit({
                "status": "error", "job": tool, "mode": "fetch",
                "error": r["error"], "error_kind": r["error_kind"],
                "attempted_sources": r["attempted_sources"],
            })
            return 1
        _emit({"job": tool, "mode": "fetch", **r})
        # empty 为上游确认无数据的正常语义（非故障），退出码 0
        return 0
    finally:
        conn.close()


def cmd_global_close(
    date_arg: str | None = None,
    start_arg: str | None = None,
    end_arg: str | None = None,
    codes_arg: str | None = None,
    adapter=None,
    now=None,
) -> int:
    """海外收盘锚点固定入口（issue #436，Spec #431 T5，ADR 0038）。

    独立顶层命令（不塞进 `morning`/`close` 的 section）：唯一源新浪；
    缺省采当前最近已收盘美股交易日（1 次批量报价 + 逐标的日 K 交叉核对），
    `--date`/`--start --end` 走日 K 历史回补（只按美股交易日区间过滤，回补行
    `pre_close`/`change_percent`/`quote_time` 恒 NULL）；`--codes` 只接受固定 23 只
    白名单子集（非白名单参数校验直接拒，零请求零写）。写路径显式 `ensure_schema`。
    手册见 `docs/global-close-cli.md`。
    """
    tool = "global-close"
    codes: list[str] | None = None
    if codes_arg is not None:
        codes = _parse_codes(codes_arg)
    try:
        from .tools_overseas import _resolve_mode, normalize_overseas_codes

        selected = normalize_overseas_codes(codes)
        _resolve_mode(date_arg, start_arg, end_arg)
    except ValueError as exc:
        _emit({
            "status": "error", "job": tool, "error": str(exc),
            "error_kind": "invalid_args", "rows": 0,
        })
        return 1
    if not _ensure_schema_for_write(tool):
        return 1
    from .tools_overseas import fetch_overseas_daily

    result = fetch_overseas_daily(
        codes=selected,
        trade_date=date_arg,
        start=start_arg,
        end=end_arg,
        adapter=adapter,
        now=now,
    )
    _emit({"job": tool, **result})
    return 0 if result.get("status") == "ok" else 1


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
         list_adapters: Sequence | None = None,
         qfq_adapters: Sequence | None = None,
         stock_daily_adapter=None,
         index_minute60_adapters: Sequence | None = None,
         overseas_adapter=None) -> int:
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
                    qfq_adapters=qfq_adapters,
                    stock_daily_adapter=stock_daily_adapter,
                    index_minute60_adapters=index_minute60_adapters,
                    overseas_adapter=overseas_adapter,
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
          list_adapters: Sequence | None = None,
          qfq_adapters: Sequence | None = None,
          stock_daily_adapter=None,
          index_minute60_adapters: Sequence | None = None,
          overseas_adapter=None) -> int:
    ap = argparse.ArgumentParser(
        prog="qstock-scheduler",
        description="调度 CLI：定时批采集（直调 tools_* 核心层，不经 MCP）")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "init", help="首次安装与轻量初始化：schema、股票清单、快照和主要指数日线")
    p_close = sub.add_parser(
        "close",
        help="收盘后批：盘面七 section + snapshot / index_daily / stock_daily / index_minute60"
             "（ADR 0029 / ADR 0039）全量当日数据采集并落台账",
    )
    p_close.add_argument("--date", default=None,
                         help="交易日 yyyymmdd，缺省当日")
    p_close.add_argument(
        "--sections", default=None,
        help="只抓指定段（逗号分隔）：indices,boards,zt_pool,strong_stocks,lhb,"
             "auction_snapshot,auction_opportunity,snapshot,index_daily,stock_daily,"
             "index_minute60,mx_consensus,mx_flow；"
             "缺省 CLOSE_SECTIONS 全部")
    p_close.add_argument(
        "--fallback", choices=("fuyao",), default=None,
        help="显式灾备开关（ADR 0026 §5，默认关闭、不进自动链）：只对 indices 段生效，"
             "主源链腾讯→新浪全败后降级取 fuyao 当日 9 大指数截面"
             "（volume_ratio=NULL 并披露、trade_date 取本地交易日历、逐次落台账）；"
             "紧急用法 `--sections indices --fallback fuyao`")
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
    p_qfq = sub.add_parser(
        "qfq-backfill",
        help="qfq 全市场初始化/断点续跑（issue #211，ADR 0021）")
    p_qfq.add_argument("--all", action="store_true", dest="all_market",
                       help="沪深 A 股 Universe（排除北交所 4/8/9）；与 --codes 互斥")
    p_qfq.add_argument("--codes", default=None,
                       help="显式代码子集，仅 qstock_test*；与 --all 互斥")
    p_qfq.add_argument("--start", default=None,
                       help="起始日；缺省 20120101（60 分钟线缺省 20260101）；"
                            "生产另允许 20050101 全历史扩展")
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
    p_qfq.add_argument(
        "--frequency", choices=("d", "w", "60"), default=None,
        help="行情频率：d=日线（默认）/60=60 分钟线（写 raw 事实）/w=周线"
             "（不支持回填，刷新走 qfq-refresh --frequency w）",
    )
    p_restore_backup = sub.add_parser(
        "restore-backup", help="备份数据库并固化表定义与固定种子抽样（issue #221）")
    p_restore_backup.add_argument("--report-dir", required=True)
    p_restore_backup.add_argument("--seed", type=int, default=221)
    p_restore_backup.add_argument("--sample-size", type=int, default=20)
    p_restore_verify = sub.add_parser(
        "restore-verify", help="恢复到空隔离库并执行恢复保真检查（issue #221）")
    p_restore_verify.add_argument("--report-dir", required=True)
    p_restore_verify.add_argument("--mcp-server", default="qstock-mcp")
    p_qfq_restore_baseline = sub.add_parser(
        "qfq-restore-baseline", help="只读生成恢复后 qfq 追赶基线（issue #250）")
    p_qfq_restore_baseline.add_argument("--output", required=True)
    p_qfq_restore_baseline.add_argument("--restore-report", default=None)
    p_qfq_restore_baseline.add_argument("--acceptance-report", default=None)
    p_qfq_restore_baseline.add_argument("--source-manifest", default=None)
    p_qfq_catchup = sub.add_parser(
        "qfq-catchup", help="恢复基线后的 raw/qfq/事件有界追赶（issue #250）")
    p_qfq_catchup.add_argument("--start", default=None, help=argparse.SUPPRESS)
    p_qfq_catchup.add_argument("--end", required=True)
    p_qfq_catchup.add_argument("--report-dir", required=True)
    p_qfq_catchup.add_argument("--backup", required=True, dest="backup_path")
    p_qfq_catchup.add_argument("--restore-baseline", default=None,
                               help="qfq-restore-baseline 生成的 restore-baseline.json")
    p_qfq_catchup.add_argument("--acceptance-report", default=None,
                               help=argparse.SUPPRESS)
    p_qfq_catchup.add_argument("--source-manifest", default=None,
                               help=argparse.SUPPRESS)
    p_qfq_catchup.add_argument(
        "--max-runtime-seconds", type=int,
        default=DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS,
    )
    p_qfq_catchup.add_argument("--resume", action="store_true",
                               help="同报告目录续跑；成功日跳过，失败日重试")
    p_qfq_catchup.add_argument(
        "--frequency", choices=("d", "w", "60"), default=None,
        help="行情频率：d=日线（默认）/60=60 分钟线（raw+qfq 追赶）/w=周线（本地有界重算）",
    )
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
    p_qfq_refresh.add_argument(
        "--frequency", choices=("d", "w", "60"), default=None,
        help="行情频率：d=日线（默认）/60=60 分钟线/w=周线（非 d 经 seam 分派）",
    )
    p_qfq_refresh.add_argument(
        "--all-market", action="store_true", dest="all_market",
        help="周线全市场本地批量构建（仅 --frequency w；与 --code 互斥；"
             "干净票本地 SQL 0 上游，混合/pending 跳过并披露）",
    )
    p_qfq_refresh.add_argument(
        "--include-upstream-weekly", action="store_true",
        dest="include_upstream_weekly",
        help="已废弃（#380 来源 B 取消）：显式传入返回 upstream_weekly_disabled、退出码 2",
    )
    p_qfq_restore = sub.add_parser(
        "qfq-restore", help="从 qfq-backfill 逻辑备份恢复 stock_daily_qfq（issue #211）")
    p_qfq_restore.add_argument("--backup", required=True,
                               help="备份目录或 qfq_backup_*.json.gz 文件")
    p_qfq_restore.add_argument("--dry-run", action="store_true",
                               help="只校验，不写库")
    p_direct_export = sub.add_parser(
        "direct-export", help="直接数据冻结导出；qfq 仅兼容历史冻结链（issue #223/#235）")
    p_direct_export.add_argument(
        "--family", required=True, choices=("qfq", "sw", "zt_pool", "reference"))
    p_direct_export.add_argument("--report-dir", required=True)
    p_direct_export.add_argument(
        "--lineage-report", action="append", default=[], dest="lineage_reports",
        help="qfq 来源运行目录；每次提交/刷新运行各传一次")
    p_direct_export.add_argument("--acceptance-report", default=None,
                                 help="历史 #217 final-summary.json 与 postflight.json 所在目录")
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
    p_sw_boards.add_argument(
        "--valuation", action="store_true",
        help="申万每日分析报表（估值维度）单日落库 sw_board_valuation；"
             "--date 为目标日，缺省最近已收盘交易日（issue #274）；"
             "配 --start/--end 走有界区间回补（issue #501）",
    )
    p_sw_boards.add_argument(
        "--start", default=None, dest="start",
        help="估值区间回补起点 yyyymmdd（须与 --end 成对，配 --valuation）",
    )
    p_sw_boards.add_argument(
        "--end", default=None, dest="end",
        help="估值区间回补终点 yyyymmdd（须与 --start 成对，配 --valuation）",
    )
    p_sw_boards.add_argument(
        "--page-size", type=int, default=RANGE_PAGE_SIZE,
        help=f"区间回补分页大小（默认 {RANGE_PAGE_SIZE}，issue #501）",
    )
    p_sw_boards.add_argument(
        "--max-pages", type=int, default=RANGE_MAX_PAGES,
        help=f"区间回补最大页数护栏（默认 {RANGE_MAX_PAGES}，issue #501）",
    )
    p_sw_boards.add_argument(
        "--interval", type=float, default=RANGE_REQUEST_INTERVAL_S,
        help=f"区间回补请求间隔秒（默认 {RANGE_REQUEST_INTERVAL_S}，"
             f"不得低于 {MIN_RANGE_REQUEST_INTERVAL_S}）",
    )
    p_sw_dict = sub.add_parser(
        "sw-dict", help="申万成分字典导入：本地文件或官网分类 xls 清空重载 'sw' 体系")
    sw_dict_source = p_sw_dict.add_mutually_exclusive_group()
    sw_dict_source.add_argument("--url", default=None,
                                help="分类 xls 直链，缺省申万官网 SwClass2021 文件")
    sw_dict_source.add_argument("--file", dest="file_path", default=None,
                                help="本地分类 xls 文件路径（固定 source_system='sw'）")
    sub.add_parser(
        "sw-meta", help="申万行业名称表种子导入：内置 CSV 按 industry_code 幂等 upsert")
    p_daily = sub.add_parser(
        "daily", help="个股 raw 日线：单日三源对拍（--check，固定 adj=none）")
    p_daily.add_argument("--check", action="store_true", required=True,
                         help="必填：只读对拍模式，不读写数据库业务表")
    p_daily.add_argument("--codes", required=True,
                         help="逗号分隔股票代码（必填）")
    p_daily.add_argument("--date", default=None,
                         help="交易日 yyyymmdd 或 YYYY-MM-DD，缺省当日")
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
        help="指数：日线抓取/核验（腾讯→baostock）或 --frequency 60（Sina→Tencent，ADR 0039）")
    p_index.add_argument("--codes", default=None,
                         help="逗号分隔指数代码，缺省 9 大指数白名单")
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
    p_index.add_argument(
        "--frequency", choices=("d", "60"), default="d",
        help="频率：d=指数日线（缺省），60=指数 60 分钟线（ADR 0039；不复权）")
    p_index.add_argument(
        "--fallback", choices=("fuyao",), default=None,
        help="显式灾备开关（ADR 0026 §5，默认关闭、不进自动链）：主源链腾讯→baostock "
             "全败且目标区间在近 5 个自然年滚动窗口内时降级取 fuyao 指数历史并写 "
             "source='fuyao'；窗口外不降级只报错（不发请求、不返回部分行）")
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
    p_coverage.add_argument(
        "--sections", default=None,
        help="只核指定段（逗号分隔）：stock_daily,index_daily,market_boards,lhb,"
             "zt_pool,strong_stocks,sw_board_valuation；多频率可选子段（#367，"
             "需显式指定）：stock_minute60,stock_weekly,index_minute60；缺省既有七段（issue #274）",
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
        help="涨停池：zt_pool 涨停池经同花顺官方 fuyao REST 抓取 + strong_stocks 库内自算")
    p_pool.add_argument("--date", default=None,
                        help="交易日 yyyymmdd，缺省当日")
    p_pool.add_argument("--probe", action="store_true",
                        help="探测 fuyao 接口与 Key（单次最小请求 page=1&size=1），不落库")
    p_pool.add_argument("--start", default=None,
                        help="三池区间历史回补起始交易日 yyyymmdd（issue #290，"
                             "与 --end 成对；与 --date/--probe 互斥）")
    p_pool.add_argument("--end", default=None,
                        help="三池区间历史回补截止交易日 yyyymmdd（含当日）")
    p_hot = sub.add_parser(
        "hotpool",
        help="热榜快照：按执行时刻保存当日同花顺热榜（热股榜/飙升榜，period=day、limit=100）")
    p_hot.add_argument(
        "--list", default=None,
        help="逗号分隔榜单：hot（A股热股榜单）/ skyrocket（飙升榜），缺省两者都取")
    sub.add_parser(
        "ipo-calendar",
        help="A 股打新日历：每日一次串行采 2 market × 3 status = 6 组，"
             "按业务键幂等 upsert 落 ipo_calendar（按天采即积累，过去不可回补）")
    p_abn = sub.add_parser(
        "abnormal-monitor",
        help="异动监控：同花顺官方 fuyao 在监记录落 abnormal_monitor（--state current 日频 / history 历史回补）")
    p_abn.add_argument(
        "--state", choices=("current", "history"), default="current",
        help="current（缺省）当前在监记录，日频跑一次；history 历史在监记录（串行翻到 "
             "has_next=false 的历史回补）")
    p_fin = sub.add_parser(
        "financials-store",
        help="三大报表落库：同花顺官方 fuyao 三张报表（利润表/资产负债表/现金流量表）"
             "按 thscodes ≤10 分批落自有事实表（indicators 不落库）")
    p_fin.add_argument(
        "--codes", required=True,
        help="逗号分隔 6 位 A 股代码（必填），如 600519,000001；≤10 个一批分批请求")
    p_fin.add_argument(
        "--period", default="both", choices=("annual", "quarterly", "both"),
        help="报告类型：annual（年度累计，仅 FY）/ quarterly（年累计到该季）/ "
             "both（缺省，两批都取）；同一报告期末两类型口径不同，是两行")
    p_fin.add_argument(
        "--limit", type=int, default=None,
        help="每个（报表×报告类型×批次）取最近 N 期，官方 1..20、缺省 4；"
             "与 --start/--end 互斥")
    p_fin.add_argument(
        "--start", default=None,
        help="区间模式起点交易日 yyyymmdd（issue #342；与 --end 成对、与 --limit 互斥；"
             "转东八区 00:00:00 毫秒戳；10 年季报 40 期 + 年报 10 期实测可，跨度 ≤10 自然年）")
    p_fin.add_argument(
        "--end", default=None,
        help="区间模式终点交易日 yyyymmdd（含当日，转东八区 23:59:59 毫秒戳）")
    p_fin.add_argument(
        "--statements", default=None,
        help="只取指定报表（逗号分隔）：income,balance,cash_flow；缺省三张都取")
    p_repair = sub.add_parser(
        "zt-pool-repair",
        help="旧源 zt_pool 修复：fuyao 官方重取逐日整日整池原子替换，"
             "写前逐日逻辑备份、可还原（ADR 0035 §6）",
    )
    p_repair.add_argument("--start", required=True,
                          help="修复区间起点 yyyymmdd（闭区间）")
    p_repair.add_argument("--end", required=True,
                          help="修复区间终点 yyyymmdd（闭区间）")
    p_repair.add_argument("--backup-dir", required=True,
                          help="逐日逻辑备份目录（写前备份；还原也从这里读取）")
    p_repair.add_argument("--dry-run", action="store_true",
                          help="只读干跑：逐日报受影响日/行数与范围原因，"
                               "不发上游请求、不备份、不写库")
    p_repair.add_argument("--restore", action="store_true",
                          help="从 --backup-dir 中区间内的逐日备份还原 zt_pool"
                               "（零上游请求；与 --dry-run 合用只校验不写）")
    p_notice = sub.add_parser(
        "stock-notice",
        help="个股公告列表：当日重点池逐票增量落 stock_notice（只存元数据 + 原文链接）")
    p_notice.add_argument(
        "--date", default=None,
        help="重点池计算目标交易日 yyyymmdd，缺省当日（四源池的日期轴；"
             "不改公告本身的「最新」语义）")
    p_notice.add_argument(
        "--limit", type=int, default=None,
        help="只请求池内按 code 升序前 N 只（显式截断、披露 partial_run；"
             "池快照仍按完整定义落）")
    p_auction = sub.add_parser(
        "auction-snapshot",
        help="集合竞价快照：fuyao a-share/auction/snapshot 只落 stage=final，按 ≤100 代码分批")
    p_auction.add_argument(
        "--codes", default=None,
        help="显式代码列表（逗号分隔 6 位代码或 thscode，如 600519,000001）：小范围采集/冒烟；"
             "与 --all-market / --pool 互斥且必须三选一")
    p_auction.add_argument(
        "--all-market", action="store_true",
        help="全市场：读库内 stock_list 全量代码 → 按 thscodes ≤100 分批（全市场 5,500+ "
             "= ≥55 请求/轮、串行、单轮 10 分钟量级）")
    p_auction.add_argument(
        "--pool", action="store_true",
        help="当日采集池（issue #340）：当日 zt_pool 三池 ∪ 当日成交额前 75"
             "（stock_daily_qfq，不含指数）；与 close 的 auction_snapshot 段同一份定义，"
             "缺源按已有源照落并披露，全源无池才落 error")
    p_opportunity = sub.add_parser(
        "auction-opportunity",
        help="集合竞价个股机会（issue #341 / 历史回补 issue #360）：fuyao "
             "special-data/auction-stock-opportunities 串行翻页落 auction_opportunity"
             "（size 上限 20 → 当日 ≈42 请求/轮、历史日体量更大，用户接受、**非已验证"
             "结论**）；缺省采当日（非交易日/09:25 前 planned_absent）；--date 单日历史、"
             "--start/--end 区间回补（本地交易日历、已成功日跳过、致命错误/连续 3 日"
             "失败熔断停轮）；手册见 docs/auction-opportunity-cli.md")
    p_opportunity.add_argument("--date", default=None,
                               help="单日历史回补 yyyymmdd（与 --start/--end 互斥；"
                                    "只走本地交易日历，不受 09:25 门约束）")
    p_opportunity.add_argument("--start", default=None,
                               help="区间回补起点 yyyymmdd（与 --end 成对；闭区间）")
    p_opportunity.add_argument("--end", default=None,
                               help="区间回补终点 yyyymmdd（不得晚于今天）")
    p_opportunity.add_argument("--force", action="store_true",
                               help="重跑已成功日（台账 ok/empty 的日期默认跳过；"
                                    "业务键 upsert 幂等）")
    p_witness = sub.add_parser(
        "qfq-event-witness",
        help="stock_qfq_event 事后旁证（只读）：比对同期有无分红/送转事件以抓漏登记，"
             "不写事件行、不参与重锚")
    p_witness.add_argument("--codes", default=None,
                           help="逗号分隔股票代码（必填）：旁证按显式清单逐只比对")
    p_witness.add_argument("--start", default=None,
                           help="比对起点 yyyymmdd（缺省 end 前 30 自然日）")
    p_witness.add_argument("--end", default=None,
                           help="比对终点 yyyymmdd，缺省当日")
    p_witness.add_argument(
        "--fallback", choices=("fuyao",), default=None,
        help="必需：显式 --fallback fuyao 才执行旁证（ADR 0026 §5.1 默认关闭）")
    p_mx_consensus = sub.add_parser(
        "mx-consensus",
        help="妙想窄池机构一致预期：固定模板 mx-consensus-v1 落 consensus_forecast"
             "（仅当日；--codes 窄池子集补采；不开放 --date 历史）",
    )
    p_mx_consensus.add_argument(
        "--codes", default=None,
        help="窄池子集补采（逗号分隔 6 位代码；强制刷新且仍在每日 25 只预算内）",
    )
    p_mx_flow = sub.add_parser(
        "mx-flow",
        help="妙想窄池个股主力资金流：当日触发子集落 stock_fund_flow"
             "（仅当日；--codes 触发子集内补采；不开放 --date 历史）",
    )
    p_mx_flow.add_argument(
        "--codes", default=None,
        help="触发子集内补采子集（逗号分隔 6 位代码）",
    )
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
    p_global = sub.add_parser(
        "global-close",
        help="海外收盘锚点（issue #436 / ADR 0038）：唯一源新浪，固定 23 只白名单；"
             "缺省最新已收盘美股交易日（1 次批量报价 + 逐标的日 K 交叉核对），"
             "--date/--start --end 走日 K 历史回补；落 overseas_daily（业务日期=美股交易日）")
    p_global.add_argument("--date", default=None,
                          help="单日历史回补美股交易日 yyyymmdd（走日 K 路径；"
                               "与 --start/--end 互斥）")
    p_global.add_argument("--start", default=None,
                          help="历史区间回补起点 yyyymmdd（与 --end 成对；闭区间）")
    p_global.add_argument("--end", default=None,
                          help="历史区间回补终点 yyyymmdd（与 --start 成对；闭区间）")
    p_global.add_argument("--codes", default=None,
                          help="白名单子集（逗号分隔，如 SOX,NVDA）；缺省全部 23 只；"
                               "非白名单代码参数校验直接拒")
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
            return cmd_close(
                args.date, adapters=adapters,
                lhb_adapters=lhb_adapters,
                sections_arg=args.sections, fallback=args.fallback,
                snapshot_adapters=snapshot_adapters,
                index_adapters=index_adapters,
                index_minute60_adapters=index_minute60_adapters,
                stock_daily_adapter=stock_daily_adapter,
            )
        if args.command == "morning":
            return cmd_morning(args.date)
        if args.command == "daily":
            return cmd_daily(
                codes_arg=args.codes,
                date_arg=args.date,
                check=args.check,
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
        if args.command == "qfq-backfill":
            return cmd_qfq_backfill(
                all_market=args.all_market, codes=args.codes,
                start=args.start, end=args.end, report_dir=args.report_dir,
                throttle=args.throttle,
                max_runtime_seconds=args.max_runtime_seconds,
                limit=args.limit, resume=args.resume,
                backup_dir=args.backup_dir,
                migrate_throttle=args.migrate_throttle,
                frequency=args.frequency,
            )
        if args.command == "restore-backup":
            return cmd_restore_backup(
                report_dir=args.report_dir, seed=args.seed, sample_size=args.sample_size,
            )
        if args.command == "restore-verify":
            return cmd_restore_verify(
                report_dir=args.report_dir, mcp_server=args.mcp_server,
            )
        if args.command == "qfq-restore-baseline":
            return cmd_qfq_restore_baseline(
                output=args.output,
                restore_report=args.restore_report,
                acceptance_report=args.acceptance_report,
                source_manifest=args.source_manifest,
            )
        if args.command == "qfq-catchup":
            return cmd_qfq_catchup(
                start=args.start,
                end=args.end,
                report_dir=args.report_dir,
                backup_path=args.backup_path,
                restore_baseline=args.restore_baseline,
                acceptance_report=args.acceptance_report,
                source_manifest=args.source_manifest,
                max_runtime_seconds=args.max_runtime_seconds,
                resume=args.resume,
                frequency=args.frequency,
            )
        if args.command == "qfq-refresh":
            return cmd_qfq_refresh(
                code=args.code, end=args.end, reason=args.reason, start=args.start,
                report_dir=args.report_dir, throttle=args.throttle,
                max_runtime_seconds=args.max_runtime_seconds,
                resume=args.resume, backup_dir=args.backup_dir,
                frequency=args.frequency,
                all_market=args.all_market,
                include_upstream_weekly=args.include_upstream_weekly,
                adapters=qfq_adapters,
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
        if args.command == "sw-boards":
            return cmd_sw_boards(
                date_arg=args.date,
                check=args.check,
                level=args.level,
                limit=args.limit,
                adapters=adapters,
                valuation=args.valuation,
                start_arg=args.start,
                end_arg=args.end,
                page_size=args.page_size,
                max_pages=args.max_pages,
                interval=args.interval,
            )
        if args.command == "sw-dict":
            return cmd_sw_dict(url=args.url, file_path=args.file_path)
        if args.command == "sw-meta":
            return cmd_sw_meta()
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
                fallback=args.fallback,
                frequency=args.frequency,
                index_minute60_adapters=index_minute60_adapters,
            )
        if args.command == "qfq-event-witness":
            return cmd_qfq_event_witness(
                codes_arg=args.codes,
                start_arg=args.start,
                end_arg=args.end,
                fallback=args.fallback,
            )
        if args.command == "coverage":
            return cmd_coverage(
                start_arg=args.start, end_arg=args.end,
                trading_days=args.trading_days, adj=args.adj,
                sections=args.sections,
            )
        if args.command == "limitpool":
            return cmd_limitpool(args.date, probe=args.probe,
                                 start_arg=args.start, end_arg=args.end)
        if args.command == "auction-snapshot":
            return cmd_auction_snapshot(
                args.codes, all_market=args.all_market, pool=args.pool
            )
        if args.command == "auction-opportunity":
            return cmd_auction_opportunity(
                args.date, args.start, args.end, force=args.force
            )
        if args.command == "hotpool":
            return cmd_hotpool(args.list)
        if args.command == "ipo-calendar":
            return cmd_ipo_calendar()
        if args.command == "abnormal-monitor":
            return cmd_abnormal_monitor(args.state)
        if args.command == "financials-store":
            return cmd_financials_store(
                codes_arg=args.codes,
                period_arg=args.period,
                limit=args.limit,
                statements_arg=args.statements,
                start_arg=args.start,
                end_arg=args.end,
            )
        if args.command == "stock-notice":
            return cmd_stock_notice(args.date, args.limit)
        if args.command == "zt-pool-repair":
            return cmd_zt_pool_repair(
                args.start, args.end, args.backup_dir,
                dry_run=args.dry_run, restore=args.restore,
            )
        if args.command == "mx-consensus":
            return cmd_mx_consensus(args.codes)
        if args.command == "mx-flow":
            return cmd_mx_flow(args.codes)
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
        if args.command == "global-close":
            return cmd_global_close(
                date_arg=args.date,
                start_arg=args.start,
                end_arg=args.end,
                codes_arg=args.codes,
                adapter=overseas_adapter,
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
