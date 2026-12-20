#!/usr/bin/env python3
"""daily-review 批量 runner（issue #255）：单个 MCP stdio 会话内完成复盘取数。

背景：复盘原流程约 30 个 agent 回合，且每个脚本调用都新起一个 `qstock-mcp`
子进程（20261217 实测：命令时间合计 70–80 秒、阶段墙钟约 1h30m，含一次后台任务
挂起 20 分钟）。本 runner 一次启动、**一个** MCP 会话内串行完成全部查询，
进程内复用 indicator-tools 管道（与 CLI 同一参数/退出码语义），只把汇总与
已渲染表格写盘，避免大 JSON 进入 agent 上下文。

用法：
    python review_runner.py --trade-date 20261217 --mode close \\
        --out /tmp/qstock_review_20261217 \\
        [--server ".venv/bin/qstock-mcp"] [--step-timeout 60] \\
        [--total-timeout 900] [--top 75] [--board-days 11]

产物（--out 目录）：
    summary.json — 机器可读汇总 + 分步耗时（每步 elapsed/requests/failures）
                   + 数据就绪台账 + data_gaps
    render.md    — 已渲染表格（指数/板块/前 75/相关性/量价/龙虎榜/就绪台账）

步骤（顺序执行，单点失败降级记 failures 与 data_gaps，不静默吞错）：
    readiness → index_history → market_indices → snapshot → boards_history →
    lhb → top_daily → top_industry → indicators

口径与非目标：不改变任何数据口径、三态语义、历史模式禁写规则或指标公式；
runner 只调用 MCP 只读查询工具（不调 CLI、不写库、不新增 MCP 工具）；历史日
与当日走同一批只读调用，缺失由 data_gaps 与就绪台账归因。

退出码：0 = 全部步骤完成（单股/单表失败降级）；1 = 传输错误或超时/挂起
（不允许静默挂起）；2 = 参数错误。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import shlex
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import mcp_dump  # noqa: E402  （同目录复用 stdio JSON-RPC 客户端）

REPO_ROOT = _HERE.parents[2]
INDICATORS_PATH = (
    REPO_ROOT / "skills" / "indicator-tools" / "scripts" / "indicators.py"
)

# 主要指数白名单与 daily-review SKILL.md 步骤 3 一致（9 大指数）。
MAJOR_INDICES = (
    "000001", "399001", "399006", "000300", "000016", "000905", "000688",
    "000852", "000680",
)
INDEX_HISTORY_LIMIT = 60
TOP_N = 75
BOARD_HISTORY_TRADING_DAYS = 11
BOARD_LOOKBACK_CALENDAR_DAYS = 20
DAILY_LOOKBACK_CALENDAR_DAYS = 90
PREV_DAY_MAX_LOOKBACK = 5
CORR_SHORT = 20
CORR_LONG = 60
ABNORMAL_AMOUNT_CHG_PCT = 100.0
# 指数表现三表（#288 票 2，close 模式）：窗口类列统一含当日（D3）——MA5/MA20 与
# 20 日均额都取 ma 管道末点；近 5 日涨跌序列取最近 5 个交易日（含当日，D7）。
MA_WINDOWS = (5, 20)
AMOUNT_MA_WINDOW = 20
LAST5_TRADING_DAYS = 5
# 三表里「以当日为主」的 history 列：index_daily 当日行缺失时不以前一日序列结果冒充当日
_TODAY_AS_OF_HISTORY_KEYS = (
    "chg20", "rolling_min20", "rolling_max20", "range_position_pct",
)
# 超时缺省为保守初值（待验证）：唯一观测证据是 issue #255 引用的 20261217 单次
# 复盘命令段合计 70–80 秒（不含 agent 回合与挂起事故），据此给单步 60s（与 server
# 侧 socket 60s 超时同量级）与整轮 900s；未做过跨日/跨市场长期样本验证，调整需
# 重新实测并记录日期、样本与成败。
DEFAULT_STEP_TIMEOUT_S = 60.0
DEFAULT_TOTAL_TIMEOUT_S = 900.0

# 就绪检查探针（唯一登记处）：表 → 台账 section 名、是否核心、查询工具与参数工厂。
# 就绪台账、"永久缺失"判定与探针调用都从本表派生，新增就绪表只改这一处。
READINESS_PROBES: tuple[
    tuple[str, str, bool, str, Callable[[str], dict]], ...
] = (
    ("market_snapshot", "market_snapshot", True, "query_snapshot",
     lambda day: {"trade_date": day, "aggregate": "breadth,amount"}),
    ("market_boards", "boards", True, "query_board_data",
     lambda day: {"table": "market_boards", "trade_date": day}),
    ("zt_pool", "zt_pool", True, "query_board_data",
     lambda day: {"table": "zt_pool", "trade_date": day}),
    ("strong_stocks", "strong_stocks", True, "query_board_data",
     lambda day: {"table": "strong_stocks", "trade_date": day}),
    ("market_indices", "indices", True, "query_board_data",
     lambda day: {"table": "market_indices", "trade_date": day,
                  "code": MAJOR_INDICES[0]}),
    ("lhb_basic", "lhb", False, "query_board_data",
     lambda day: {"table": "lhb_basic", "trade_date": day}),
)
LHB_TABLES = ("lhb_basic", "lhb_stock_statistic", "lhb_yyb_capital", "lhb_yyb_most")


class RunnerError(Exception):
    """runner 级错误（传输或步骤内部异常，exit 1）。"""


class HangError(RunnerError):
    """单步超时或总超时（挂起检测，exit 1，不允许静默挂起）。"""


class TransportError(RunnerError):
    """stdio 传输/工具协议错误（exit 1）。"""


# ---------------------------------------------------------------- 日期与归属


def parse_date(day: str) -> date:
    return datetime.strptime(day, "%Y%m%d").date()


def format_date(day: date) -> str:
    return day.strftime("%Y%m%d")


def shift_date(day: str, delta_days: int) -> str:
    return format_date(parse_date(day) + timedelta(days=delta_days))


def benchmark_index_for(stock_code: str) -> str | None:
    """所属指数（按上市板）：沪主板 60→000001、科创 688→000688、
    深主板 00→399001、创业板 30→399006；北交所 4/8/9 无对应主要指数。"""
    if stock_code.startswith("688"):
        return "000688"
    if stock_code.startswith("60"):
        return "000001"
    if stock_code.startswith("30"):
        return "399006"
    if stock_code.startswith("00"):
        return "399001"
    return None


# ---------------------------------------------------------------- 指标管道


class IndicatorPipeline:
    """进程内调用 indicator-tools 管道：复用 main()（同一 argparse 校验与
    0/1/2 退出码语义），只是把 stdin/stdout 换成内存流，免去每次起进程。"""

    def __init__(self, path: Path = INDICATORS_PATH):
        spec = importlib.util.spec_from_file_location("qstock_indicators", path)
        if spec is None or spec.loader is None:
            raise RunnerError(f"无法加载指标管道: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self._module = module

    def run(self, argv: list[str], payload: dict) -> tuple[int, dict]:
        """argv 形如 [指标名, *参数]（等同 CLI 的 `--indicator <指标名> ...`）。"""
        out = io.StringIO()
        saved_argv, saved_stdin = sys.argv, sys.stdin
        try:
            sys.argv = ["indicators.py", "--indicator", *argv]
            sys.stdin = io.StringIO(json.dumps(payload, ensure_ascii=False))
            with contextlib.redirect_stdout(out):
                try:
                    rc = int(self._module.main())
                except SystemExit as exc:  # argparse 参数错误 → exit 2
                    rc = int(exc.code or 0)
        finally:
            sys.argv, sys.stdin = saved_argv, saved_stdin
        text = out.getvalue().strip()
        parsed: dict = {}
        if text:
            try:
                parsed = json.loads(text.splitlines()[-1])
            except json.JSONDecodeError:
                parsed = {"status": "error", "error": f"管道输出非 JSON: {text[:200]}"}
        return rc, parsed


# ---------------------------------------------------------------- 步骤记账


class Step:
    def __init__(self, name: str):
        self.name = name
        self.elapsed_s = 0.0
        self.requests = 0
        self.pipeline_calls = 0
        self.failures: list[dict] = []
        self.notes: list[str] = []
    def as_dict(self) -> dict:
        out = {
            "step": self.name,
            "elapsed_s": round(self.elapsed_s, 3),
            "requests": self.requests,
            "pipeline_calls": self.pipeline_calls,
            "failures": self.failures,
            "ok": not self.failures,
        }
        if self.notes:
            out["notes"] = self.notes
        return out


# ---------------------------------------------------------------- runner


class ReviewRunner:
    def __init__(
        self,
        client,
        *,
        trade_date: str,
        mode: str,
        top_n: int = TOP_N,
        board_days: int = BOARD_HISTORY_TRADING_DAYS,
        step_timeout: float = DEFAULT_STEP_TIMEOUT_S,
        total_timeout: float = DEFAULT_TOTAL_TIMEOUT_S,
        pipeline: IndicatorPipeline | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client = client
        self.trade_date = trade_date
        self.mode = mode
        self.top_n = top_n
        self.board_days = board_days
        self.step_timeout = step_timeout
        self.total_timeout = total_timeout
        self._pipeline = pipeline
        self._clock = clock
        self._started_at = clock()
        self._step: Step | None = None
        self.steps: list[dict] = []
        self.failures: list[dict] = []
        self.data_gaps: list[str] = []
        self.totals = {
            "requests": 0,
            "pipeline_calls": 0,
            "slowest_call_s": 0.0,
        }
        # 数据产物
        self.ledger_latest: dict[str, dict] = {}
        self.readiness: dict[str, dict] = {}
        self.snapshot_aggregates: dict | None = None
        self.index_rows: dict[str, list[dict]] = {}
        self.index_names: dict[str, str] = {}
        self.market_indices: dict[str, dict] = {}
        self.top_rows: list[dict] = []
        self.prev_trade_date: str | None = None
        self.prev_aggregates: dict | None = None
        self.board_window: dict[str, list[dict]] = {}
        self.board_ledger: list[dict] = []
        self.lhb: dict[str, list[dict]] = {}
        self.daily: dict[str, list[dict]] = {}
        self.daily_meta: dict[str, dict] = {}
        self.industry: dict[str, dict | None] = {}
        self.industry_failed: set[str] = set()  # 归属查询失败（区别于字典无该股）
        self._failed_step: str | None = None
        self._pipeline_failed = False
        self.index_metrics: dict[str, dict] = {}
        self.index_tables: dict[str, dict] = {}
        self.index_corr: dict[str, dict] = {}
        self.market_vol_price: dict | None = None
        self.top_metrics: dict[str, dict] = {}
        self.board_metrics: list[dict] = []

    # ------------------------------------------------------------ 基础设施

    @property
    def pipeline(self) -> IndicatorPipeline:
        if self._pipeline is None:
            self._pipeline = IndicatorPipeline()
        return self._pipeline

    def _elapsed_total(self) -> float:
        return self._clock() - self._started_at

    def gap(self, message: str) -> None:
        """记录数据缺口（去重、保序）；同时进入当前步骤 notes。"""
        if message not in self.data_gaps:
            self.data_gaps.append(message)
        if self._step is not None and message not in self._step.notes:
            self._step.notes.append(message)

    def _record_failure(self, tool: str, params: dict, error: Any) -> None:
        entry = {"tool": tool, "params": params, "error": str(error)[:300]}
        if self._step is not None:
            self._step.failures.append(entry)
        self.failures.append({"step": self._step.name if self._step else None, **entry})

    def call(self, tool: str, params: dict) -> dict:
        """单次 MCP 查询：总超时预检 + 单步超时；超时/挂起一律抛 HangError。"""
        if self._elapsed_total() > self.total_timeout:
            raise HangError(
                f"总耗时超过 {self.total_timeout:.0f}s，已中止（不允许静默挂起）"
            )
        t0 = self._clock()
        try:
            payload = self._client.call_tool(tool, params, timeout=self.step_timeout)
        except mcp_dump.DumpTimeoutError as exc:
            raise HangError(f"{tool} 等待响应超时: {exc}") from exc
        except mcp_dump.DumpError as exc:
            # 工具层 isError / 非 JSON / JSON-RPC 错误等其他传输类错误
            raise TransportError(f"{tool} 调用失败: {exc}") from exc
        elapsed = self._clock() - t0
        self.totals["requests"] += 1
        self.totals["slowest_call_s"] = round(
            max(self.totals["slowest_call_s"], elapsed), 3
        )
        if self._step is not None:
            self._step.requests += 1
        if not isinstance(payload, dict):
            raise TransportError(f"{tool} 返回非对象: {type(payload).__name__}")
        return payload

    def call_ok(self, tool: str, params: dict) -> dict | None:
        """单次查询：status!=ok 记失败并返回 None（步骤内降级，不抛）。"""
        payload = self.call(tool, params)
        if payload.get("status") != "ok":
            self._record_failure(
                tool, params, payload.get("error") or payload.get("status")
            )
            return None
        return payload

    def _indicator(self, argv: list[str], payload: dict, label: str) -> dict | None:
        if self._elapsed_total() > self.total_timeout:
            raise HangError(
                f"总耗时超过 {self.total_timeout:.0f}s，已中止（不允许静默挂起）"
            )
        self.totals["pipeline_calls"] += 1
        if self._step is not None:
            self._step.pipeline_calls += 1
        try:
            pipeline = self.pipeline
        except Exception as exc:  # noqa: BLE001 - 管道不可用只记一次，不逐调用刷屏
            if not self._pipeline_failed:
                self._pipeline_failed = True
                self._record_failure(
                    "pipeline", {"label": label}, f"指标管道不可用: {exc}"
                )
                self.gap(f"指标管道不可用，指标计算全部缺失：{exc}")
            return None
        try:
            rc, out = pipeline.run(argv, payload)
        except Exception as exc:  # noqa: BLE001 - 管道异常降级，不拖垮整轮
            self._record_failure(f"pipeline:{' '.join(argv)}", {"label": label}, exc)
            return None
        if rc != 0:
            self._record_failure(
                f"pipeline:{' '.join(argv)}",
                {"label": label},
                out.get("error") or f"exit {rc}",
            )
            return None
        return out

    def _indicator_last_point(
        self, argv: list[str], payload: dict, label: str, gap_prefix: str
    ) -> dict | None:
        """跑一个 `--tail 1` 指标取末点；insufficient_data 记缺口并返回 None。"""
        out = self._indicator(argv, payload, label)
        if out is None:
            return None
        if out.get("status") == "insufficient_data":
            self.gap(f"{gap_prefix} 数据不足（{out.get('message')}）")
            return None
        series = out.get("series") or []
        return series[-1] if series else {}

    def run_step(self, name: str, fn: Callable[[], None]) -> None:
        step = Step(name)
        self._step = step
        t0 = self._clock()
        try:
            fn()
        except Exception:
            self._failed_step = name
            raise
        finally:
            step.elapsed_s = self._clock() - t0
            self.steps.append(step.as_dict())
            self._step = None

    # ------------------------------------------------------------ 步骤

    def step_readiness(self) -> None:
        day = self.trade_date
        ledger = self.call_ok(
            "query_collection_log", {"trade_date": day, "limit": 200}
        )
        rows = (ledger or {}).get("rows") or []
        for row in rows:  # 完成时间倒序 → 首次出现即该 section 最新台账行
            section = row.get("section")
            if section and section not in self.ledger_latest:
                self.ledger_latest[section] = row

        for table, section, _core, tool, params_for in READINESS_PROBES:
            payload = self.call_ok(tool, params_for(day))
            count = 0
            if payload is not None:
                if table == "market_snapshot":
                    aggregates = payload.get("aggregates") or {}
                    self.snapshot_aggregates = aggregates or None
                    total = (aggregates.get("breadth") or {}).get("total") or {}
                    count = sum(
                        int(total.get(key, 0) or 0) for key in ("up", "down", "flat")
                    )
                else:
                    count = int(payload.get("count") or 0)
            ledger_row = self.ledger_latest.get(section)
            self.readiness[table] = {
                "rows": count,
                "verdict": self._verdict(count, ledger_row),
                "ledger": _ledger_summary(ledger_row),
            }

    @staticmethod
    def _verdict(count: int, ledger_row: dict | None) -> str:
        """就绪判定（词汇与 SKILL.md 数据就绪台账一致）。"""
        if count > 0:
            return "就绪"
        if ledger_row is None:
            return "未采集"
        status = ledger_row.get("status")
        if status == "error":
            return "采集失败"
        if status == "empty":
            return "上游确认无数据"
        if status == "planned_absent":
            return "计划缺席"
        if status == "ok":
            return "台账 ok 但查询为空"
        return f"未知台账状态:{status}"

    def step_index_history(self) -> None:
        day = self.trade_date
        for code in MAJOR_INDICES:
            payload = self.call_ok(
                "query_index_daily",
                {"index_code": code, "end": day, "limit": INDEX_HISTORY_LIMIT},
            )
            if payload is None:
                continue
            rows = [r for r in payload.get("rows") or [] if (r.get("trade_date") or "") <= day]
            self.index_rows[code] = rows
            name = payload.get("index_name")
            if name:
                self.index_names[code] = name
            if len(rows) < INDEX_HISTORY_LIMIT:
                self.gap(
                    f"指数 {code} 历史仅 {len(rows)} 根（不足 {INDEX_HISTORY_LIMIT} 根），"
                    "相关性/区间位置窗口不足"
                )

    def step_market_indices(self) -> None:
        day = self.trade_date
        for code in MAJOR_INDICES:
            payload = self.call_ok(
                "query_board_data",
                {"table": "market_indices", "trade_date": day, "code": code},
            )
            rows = (payload or {}).get("rows") or []
            if not rows:
                self.gap(f"market_indices 缺 {code}（今日快照无该指数行）")
                continue
            self.market_indices[code] = rows[0]

    def step_snapshot(self) -> None:
        day = self.trade_date
        if self.snapshot_aggregates is None:
            payload = self.call_ok(
                "query_snapshot",
                {"trade_date": day, "aggregate": "breadth,amount"},
            )
            self.snapshot_aggregates = (payload or {}).get("aggregates") or None
        payload = self.call_ok(
            "query_snapshot",
            {
                "trade_date": day,
                "order_by": "amount",
                "order": "desc",
                "limit": self.top_n,
            },
        )
        rows = list((payload or {}).get("rows") or [])
        if not rows:
            # 旧版 server 无 order_by/limit，或结果为空：整表查询后本地按成交额取前 N
            full = self.call_ok("query_snapshot", {"trade_date": day})
            rows = sorted(
                (full or {}).get("rows") or [],
                key=lambda r: (
                    r.get("amount") is None,
                    -(float(r.get("amount") or 0.0)),
                    str(r.get("stock_code") or ""),
                ),
            )[: self.top_n]
            if rows:
                self.gap(
                    "query_snapshot order_by/limit 取前 75 为空，已回退整表查询本地取前 N"
                )
        self.top_rows = rows
        if not rows:
            self.gap("成交额前 75 名单为空（market_snapshot 当日无行）")

        for back in range(1, PREV_DAY_MAX_LOOKBACK + 1):
            candidate = shift_date(day, -back)
            prev = self.call_ok(
                "query_snapshot",
                {"trade_date": candidate, "aggregate": "breadth,amount"},
            )
            if prev is None:
                continue
            aggregates = prev.get("aggregates") or {}
            total = (aggregates.get("breadth") or {}).get("total") or {}
            if sum(int(total.get(k, 0) or 0) for k in ("up", "down", "flat")) > 0:
                self.prev_trade_date = candidate
                self.prev_aggregates = aggregates
                break
        if self.prev_trade_date is None:
            self.gap(
                f"未找到前一交易日快照聚合（回溯 {PREV_DAY_MAX_LOOKBACK} 个自然日），"
                "两市成交额环比不可算"
            )

    def step_boards_history(self) -> None:
        day = self.trade_date
        days: dict[str, list[dict]] = {}
        cursor = day
        lookback = 0
        while len(days) < self.board_days and lookback < BOARD_LOOKBACK_CALENDAR_DAYS:
            payload = self.call_ok(
                "query_board_data", {"table": "market_boards", "trade_date": cursor}
            )
            rows = (payload or {}).get("rows") or []
            sw_rows = [
                r for r in rows if r.get("board_type") in ("industry_l1", "industry_l2")
            ]
            if sw_rows:
                days[cursor] = sw_rows
            cursor = shift_date(cursor, -1)
            lookback += 1
        self.board_window = days
        if len(days) < self.board_days:
            self.gap(
                f"板块窗口仅取到 {len(days)} 个有数据交易日（目标 {self.board_days}，"
                f"回溯上限 {BOARD_LOOKBACK_CALENDAR_DAYS} 个自然日）；"
                "5/10 日窗口可能不足，缺日归因需按台账逐日复核"
            )
        # 窗口内 boards 台账行（用于逐日缺口归因，非故障不中止）
        ledger = self.call_ok("query_collection_log", {"section": "boards", "limit": 500})
        window_start = cursor
        self.board_ledger = [
            _ledger_summary(row) | {"trade_date": row.get("trade_date")}
            for row in ((ledger or {}).get("rows") or [])
            if str(row.get("trade_date") or "") >= window_start
        ]
        bad_days = [
            row["trade_date"]
            for row in self.board_ledger
            if row.get("status") == "error"
        ]
        if bad_days:
            self.gap(f"boards 台账在窗口内采集失败：{', '.join(sorted(bad_days))}")

    def step_lhb(self) -> None:
        day = self.trade_date
        for table in LHB_TABLES:
            payload = self.call_ok(
                "query_board_data", {"table": table, "trade_date": day}
            )
            rows = list((payload or {}).get("rows") or [])
            self.lhb[table] = rows
            if not rows:
                self.gap(f"{table} 当日无行（龙虎榜盘后发布，缺失不阻断）")

    def step_top_daily(self) -> None:
        day = self.trade_date
        start = shift_date(day, -DAILY_LOOKBACK_CALENDAR_DAYS)
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            payload = self.call_ok(
                "query_daily_qfq", {"stock_code": code, "start": start, "end": day}
            )
            if payload is None:
                self.gap(f"{code} query_daily_qfq 失败或整窗不可用，已从个股分析剔除")
                continue
            self.daily_meta[code] = {
                key: payload[key]
                for key in (
                    "price_basis",
                    "adjustment_pending",
                    "pending_event_dates",
                    "note",
                    "empty_kind",
                    "universe",
                )
                if key in payload
            }
            rows = list(payload.get("rows") or [])
            if payload.get("empty_kind") == "outside_qfq_universe":
                self.gap(
                    f"{code} 在默认 qfq Universe 之外（{payload.get('note') or '北交所等'}），"
                    "不做相关性/偏离计算"
                )
                continue
            if not rows:
                self.gap(f"{code} query_daily_qfq 返回 0 行，已从个股分析剔除")
                continue
            self.daily[code] = rows

    def step_top_industry(self) -> None:
        day = self.trade_date
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            payload = self.call_ok(
                "query_board_data",
                {"table": "sw_industry_class", "trade_date": day, "code": code},
            )
            if payload is None:
                # 查询失败与"字典无该股"必须可区分：前者标注查询失败并入 data_gaps
                self.industry_failed.add(code)
                self.gap(f"{code} sw_industry_class 归属查询失败，按归属未确认处理")
                continue
            rows = payload.get("rows") or []
            self.industry[code] = rows[0] if rows else None

    def step_indicators(self) -> None:
        self._index_metrics()
        self._index_corr()
        self._market_vol_price()
        self._top_metrics()
        self._board_chg()

    # ------------------------------------------------------------ 指标细节

    def _index_metrics(self) -> None:
        for code, rows in self.index_rows.items():
            if not rows:
                continue
            payload = {"status": "ok", "params": {"index_code": code}, "rows": rows}
            metrics: dict[str, Any] = {
                "history_rows": len(rows),
                "history_end": rows[-1].get("trade_date"),
            }
            for key, argv in (
                ("chg20", ["chg", "--window", "20", "--tail", "1"]),
                ("rolling_max20", ["rolling_max", "--window", "20", "--tail", "1"]),
                ("rolling_min20", ["rolling_min", "--window", "20", "--tail", "1"]),
            ):
                out = self._indicator(argv, payload, f"index:{code}:{key}")
                if out is None:
                    continue
                if out.get("status") == "insufficient_data":
                    self.gap(f"指数 {code} {key} 数据不足（{out.get('message')}）")
                    continue
                series = out.get("series") or []
                if series:
                    value = next(
                        (v for k, v in series[-1].items() if k != "trade_date"), None
                    )
                    metrics[key] = value
            low, high = metrics.get("rolling_min20"), metrics.get("rolling_max20")
            # 区间位置用同一条指数日线序列的末日收盘（与滚动窗口同源）；
            # 序列缺行时退回 market_indices 当日快照的收盘点位
            close = rows[-1].get("close") if rows else None
            if close is None:
                close = (self.market_indices.get(code) or {}).get("latest_price")
            if (
                isinstance(low, (int, float))
                and isinstance(high, (int, float))
                and isinstance(close, (int, float))
                and high > low
            ):
                metrics["range_position_pct"] = round(
                    (float(close) - float(low)) / (float(high) - float(low)) * 100, 4
                )
            self.index_metrics[code] = metrics
            if self.mode == "close":
                table = self._index_table_metrics(code, rows, payload, self._index_last_dates())
                if table["daily"] is None:
                    # 当日行缺失（末日早于复盘日）：20 日涨跌/区间位置/区间同为「以当日
                    # 为主」的列，一并置 null，不以前一日序列的结果冒充当日（D9）
                    for key in _TODAY_AS_OF_HISTORY_KEYS:
                        metrics[key] = None
                self.index_tables[code] = table

    def _index_last_dates(self) -> list[str]:
        """九条 index_daily 序列日期的并集 = 最近 5 个交易日（指数共用交易日历，D7）。"""
        dates = _index_trading_dates(self.index_rows)
        if dates and len(dates) < LAST5_TRADING_DAYS:
            self.gap(
                f"指数近 5 日交易日不足 {LAST5_TRADING_DAYS} 个（仅 {len(dates)} 个），"
                "last5_change_pct 按可得交易日给出"
            )
        return dates

    def _index_table_metrics(
        self, code: str, rows: list[dict], payload: dict, last_dates: list[str]
    ) -> dict:
        """指数表现三表字段（#288 D3–D9/D11）：复用已取的 `index_daily` 60 根序列，零新增查询。

        close 模式专用（D12：午市不承诺三张新表）；历史末日早于复盘日 / 行数不足
        → 对应字段留 null 并记 `data_gaps`，不以前一日行冒充当日。
        """
        table = _empty_index_table()
        table["daily"] = _index_daily_row(rows, self.trade_date)
        if table["daily"] is None:
            self.gap(
                f"指数 {code} index_daily 末日 {rows[-1].get('trade_date')} 早于复盘日 "
                f"{self.trade_date}：当日行缺失，收盘/涨跌幅/振幅/成交额、20 日涨跌/区间"
                "位置/区间与 MA5/MA20/20日均额/序关系/距MA20%/近5日序列均不计算"
            )
            return table
        point = self._indicator_last_point(
            ["ma", "--periods", ",".join(str(w) for w in MA_WINDOWS), "--tail", "1"],
            payload,
            f"index:{code}:ma",
            f"指数 {code} MA5/MA20",
        )
        if point is not None:
            table["ma5"] = _as_float(point.get("ma5"))
            table["ma20"] = _as_float(point.get("ma20"))
        amount_point = self._indicator_last_point(
            ["ma", "--periods", str(AMOUNT_MA_WINDOW), "--on", "amount", "--tail", "1"],
            payload,
            f"index:{code}:ma_amount",
            f"指数 {code} 20 日均额",
        )
        if amount_point is not None:
            table["ma20_amount"] = _as_float(
                amount_point.get(f"ma{AMOUNT_MA_WINDOW}_amount")
            )
        close = _as_float(table["daily"].get("close"))
        ma20 = table["ma20"]
        # 序关系由 runner 排（D4/D11），agent 照抄不自排；距 MA20% 按公式算（D5）
        table["ma_order"] = _ma_order_symbol(close, table["ma5"], ma20)
        if close is not None and ma20 is not None and ma20 != 0:
            table["ma20_spread_pct"] = round((close - ma20) / ma20 * 100, 4)
        table["last5_change_pct"], missing = _last5_sequence(rows, last_dates)
        if missing:
            self.gap(
                f"指数 {code} 近 5 日涨跌序列缺交易日：{', '.join(missing)}，对应列标「—」"
            )
        return table

    def _index_corr(self) -> None:
        for window, name in ((CORR_SHORT, "window_20"), (CORR_LONG, "window_60")):
            series: dict[str, dict] = {}
            excluded: list[str] = []
            for code, rows in self.index_rows.items():
                if not rows:
                    continue
                if rows[-1].get("trade_date") != self.trade_date:
                    excluded.append(code)
                    continue
                series[code] = {"status": "ok", "rows": rows[-window:]}
            if len(series) < 2:
                self.gap(f"指数 {window} 日相关性可对齐序列不足 2 个，矩阵不可算")
                continue
            out = self._indicator(
                ["corr", "--on", "change_percent", "--tail", "0"],
                {"status": "ok", "series": series},
                f"index_corr:{name}",
            )
            if out is None:
                continue
            if out.get("status") == "insufficient_data":
                self.gap(f"指数 {window} 日相关性 insufficient_data（{out.get('message')}）")
                continue
            self.index_corr[name] = {
                "window": window,
                "symbols": out.get("symbols"),
                "aligned_length": out.get("aligned_length"),
                "data_range": out.get("data_range"),
                "matrix": out.get("matrix"),
                "coverage": f"{len(series)}/{len(self.index_rows)}",
                "excluded_series": excluded,
            }
            if excluded:
                self.gap(
                    f"corr {window} 日剔除末日早于 {self.trade_date} 的指数序列："
                    f"{', '.join(sorted(excluded))}（覆盖率 {len(series)}/{len(self.index_rows)}）"
                )

    def _market_vol_price(self) -> None:
        rows = self.index_rows.get("000001")
        if not rows:
            self.gap("大盘量价判定缺上证指数（000001）历史序列")
            return
        out = self._indicator(
            ["vol_price", "--tail", "1"],
            {"status": "ok", "params": {"index_code": "000001"}, "rows": rows},
            "market_vol_price",
        )
        if out is None:
            return
        if out.get("status") == "insufficient_data":
            self.gap(f"大盘量价判定 insufficient_data（{out.get('message')}）")
            return
        series = out.get("series") or []
        if series:
            self.market_vol_price = series[-1]

    def _top_metrics(self) -> None:
        for code, rows in self.daily.items():
            payload = {"status": "ok", "params": {"stock_code": code}, "rows": rows}
            metrics: dict[str, Any] = {"rows": len(rows), "last_date": rows[-1].get("trade_date")}
            out = self._indicator(
                ["vol_price", "--tail", "1"], payload, f"vol_price:{code}"
            )
            if out is not None and out.get("status") == "ok":
                series = out.get("series") or []
                if series:
                    last = series[-1]
                    metrics["amount_chg"] = last.get("amount_chg")
                    metrics["vol_price"] = last.get("vol_price")
                    metrics["divergence"] = last.get("divergence")
                    amount_chg = last.get("amount_chg")
                    if isinstance(amount_chg, (int, float)) and amount_chg >= ABNORMAL_AMOUNT_CHG_PCT:
                        metrics["abnormal_amount"] = True
            elif out is not None:
                self.gap(f"{code} vol_price 数据不足（{out.get('message')}）")

            benchmark = benchmark_index_for(code)
            if benchmark is None:
                metrics["benchmark"] = None
                metrics["corr_20"] = None
                self.gap(f"{code} 无对应主要指数（北交所等），跳过个股-指数相关性")
            else:
                metrics["benchmark"] = benchmark
                bench_rows = self.index_rows.get(benchmark) or []
                if not bench_rows:
                    metrics["corr_20"] = None
                    self.gap(f"{code} 所属指数 {benchmark} 历史缺失，个股相关性不可算")
                else:
                    out = self._indicator(
                        ["corr", "--on", "change_percent", "--tail", "0"],
                        {
                            "status": "ok",
                            "series": {
                                code: {"status": "ok", "rows": rows[-CORR_SHORT:]},
                                benchmark: {"status": "ok", "rows": bench_rows[-CORR_SHORT:]},
                            },
                        },
                        f"corr:{code}",
                    )
                    if out is None:
                        metrics["corr_20"] = None
                    elif out.get("status") == "insufficient_data":
                        metrics["corr_20"] = None
                        self.gap(f"{code} 与 {benchmark} 的 20 日相关性数据不足")
                    else:
                        matrix = out.get("matrix") or {}
                        metrics["corr_20"] = (matrix.get(code) or {}).get(benchmark)
                        metrics["corr_aligned_length"] = out.get("aligned_length")
            self.top_metrics[code] = metrics

    def _board_chg(self) -> None:
        day = self.trade_date
        today_rows = [
            r
            for r in self.board_window.get(day, [])
            if r.get("board_type") in ("industry_l1", "industry_l2")
        ]
        if not today_rows:
            self.gap("板块轮动节缺当日申万官网 current 行，5/10 日涨跌不可算")
            return
        ordered_days = sorted(self.board_window)
        # 板块 → 逐日行
        series_by_board: dict[tuple[str, str], list[dict]] = {}
        for d in ordered_days:
            for row in self.board_window[d]:
                key = (str(row.get("board_type")), str(row.get("board_name")))
                series_by_board.setdefault(key, []).append(
                    {
                        "trade_date": row.get("trade_date") or d,
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("latest_price"),
                        "volume": row.get("volume"),
                        "amount": row.get("amount"),
                        "change_percent": row.get("change_percent"),
                    }
                )
        for row in today_rows:
            key = (str(row.get("board_type")), str(row.get("board_name")))
            metrics: dict[str, Any] = {
                "board_type": key[0],
                "board_name": key[1],
                "board_code": row.get("board_code"),
                "change_percent": row.get("change_percent"),
                "amount": row.get("amount"),
                "latest_price": row.get("latest_price"),
                "source": row.get("source"),
            }
            series = sorted(
                series_by_board.get(key, []), key=lambda r: str(r.get("trade_date"))
            )
            for key_name, window in (("chg5", 5), ("chg10", 10)):
                if len(series) < window + 1:
                    metrics[key_name] = None
                    continue
                payload = {
                    "status": "ok",
                    "params": {"board_code": row.get("board_code")},
                    "rows": series,
                }
                out = self._indicator(
                    ["chg", "--window", str(window), "--tail", "1"],
                    payload,
                    f"board_chg{window}:{key[1]}",
                )
                if out is None:
                    metrics[key_name] = None
                    continue
                if out.get("status") == "insufficient_data":
                    metrics[key_name] = None
                    continue
                points = out.get("series") or []
                if points:
                    value = next(
                        (v for k, v in points[-1].items() if k != "trade_date"), None
                    )
                    metrics[key_name] = value
                else:
                    metrics[key_name] = None
            self.board_metrics.append(metrics)

    # ------------------------------------------------------------ 汇总与渲染

    def run(self) -> dict:
        steps = (
            ("readiness", self.step_readiness),
            ("index_history", self.step_index_history),
            ("market_indices", self.step_market_indices),
            ("snapshot", self.step_snapshot),
            ("boards_history", self.step_boards_history),
            ("lhb", self.step_lhb),
            ("top_daily", self.step_top_daily),
            ("top_industry", self.step_top_industry),
            ("indicators", self.step_indicators),
        )
        status = "ok"
        try:
            for name, fn in steps:
                self.run_step(name, fn)
        except HangError as exc:
            status = "timeout"
            self.data_gaps.append(str(exc))
        except TransportError as exc:
            status = "transport_error"
            self.data_gaps.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - 任何步骤异常都要落摘要，不丢已完成取数
            status = "runner_error"
            self.failures.append({
                "step": self._failed_step,
                "tool": "runner",
                "params": {},
                "error": f"{type(exc).__name__}: {exc}"[:300],
            })
            self.data_gaps.append(
                f"runner 步骤 {self._failed_step or '未知'} 异常中止：{exc}"
            )
        return self.summary(status)

    def summary(self, status: str) -> dict:
        return {
            "status": status,
            "tool": "review_runner",
            "trade_date": self.trade_date,
            "mode": self.mode,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "limits": {
                "top_n": self.top_n,
                "board_days": self.board_days,
                "step_timeout_s": self.step_timeout,
                "total_timeout_s": self.total_timeout,
            },
            "totals": {
                "elapsed_s": round(self._elapsed_total(), 3),
                **self.totals,
            },
            "steps": self.steps,
            "readiness": self.readiness,
            "core_missing_permanent": [
                table
                for table, _section, core, _tool, _params in READINESS_PROBES
                if core
                and (self.readiness.get(table) or {}).get("verdict")
                in ("未采集", "采集失败")
            ],
            "snapshot": {
                "aggregates": self.snapshot_aggregates,
                "prev_trade_date": self.prev_trade_date,
                "prev_aggregates": self.prev_aggregates,
                "amount_chg_pct": _amount_chg_pct(
                    self.snapshot_aggregates, self.prev_aggregates
                ),
                "top_count": len(self.top_rows),
            },
            "indices": [
                {
                    "index_code": code,
                    "index_name": self.index_names.get(code)
                    or (self.market_indices.get(code) or {}).get("index_name"),
                    "market": _market_row(self.market_indices.get(code)),
                    # 三表字段（D11）：daily / ma5 / ma20 / ma20_amount / ma_order /
                    # ma20_spread_pct / last5_change_pct，close 模式外键恒在、值 null
                    **(self.index_tables.get(code) or _empty_index_table()),
                    "history": self.index_metrics.get(code, {}),
                }
                for code in MAJOR_INDICES
            ],
            "index_corr": self.index_corr,
            "market_vol_price": self.market_vol_price,
            "boards": {
                "window_days": sorted(self.board_window),
                "ledger": self.board_ledger,
                "count": len(self.board_metrics),
                "rows": self.board_metrics,
            },
            "lhb": {
                table: {
                    "count": len(rows),
                    "rows": _lhb_preview(table, rows),
                }
                for table, rows in self.lhb.items()
            },
            "top75": [self._top_entry(row) for row in self.top_rows],
            "data_gaps": self.data_gaps,
            "failures": self.failures,
        }

    def _top_entry(self, row: dict) -> dict:
        code = str(row.get("stock_code") or "")
        industry = self.industry.get(code)
        metrics = self.top_metrics.get(code, {})
        entry = {
            "stock_code": code,
            "stock_name": row.get("stock_name"),
            "amount": row.get("amount"),
            "change_percent": row.get("change_percent"),
            "latest_price": row.get("latest_price"),
            "industry": None,
            "industry_query_failed": code in self.industry_failed,
            "industry_effective_date": None,
            "benchmark": metrics.get("benchmark"),
            "corr_20": metrics.get("corr_20"),
            "amount_chg": metrics.get("amount_chg"),
            "vol_price": metrics.get("vol_price"),
            "abnormal_amount": bool(metrics.get("abnormal_amount")),
            "daily_rows": metrics.get("rows"),
            "daily_last_date": metrics.get("last_date"),
        }
        if industry:
            entry["industry"] = {
                "board_code": industry.get("board_code"),
                "level1_code": industry.get("level1_code"),
                "level1_name": industry.get("level1_name"),
                "level2_code": industry.get("level2_code"),
                "level2_name": industry.get("level2_name"),
            }
            entry["industry_effective_date"] = industry.get("effective_date")
        meta = self.daily_meta.get(code) or {}
        if meta.get("adjustment_pending"):
            entry["pending_event_dates"] = meta.get("pending_event_dates")
            entry["note"] = meta.get("note")
        if meta.get("empty_kind"):
            entry["empty_kind"] = meta.get("empty_kind")
        return entry


# ---------------------------------------------------------------- 小工具


def _ledger_summary(row: dict | None) -> dict | None:
    if not row:
        return None
    out = {
        key: row.get(key)
        for key in ("status", "source", "rows", "error_kind")
        if row.get(key) is not None
    }
    detail = row.get("detail")
    if detail:
        out["detail"] = str(detail)[:200]
    return out


_INDEX_DAILY_ROW_KEYS = ("trade_date", "close", "change_percent", "amplitude", "amount")


def _empty_index_table() -> dict:
    """指数表现三表默认字段（#288 D11）：未计算/缺失一律 null，键恒在，agent 照抄。"""
    return {
        "daily": None,
        "ma5": None,
        "ma20": None,
        "ma20_amount": None,
        "ma_order": None,
        "ma20_spread_pct": None,
        "last5_change_pct": None,
    }


def _index_daily_row(rows: list[dict] | None, trade_date: str) -> dict | None:
    """`index_daily` 复盘日当日行（D9 close 模式表 1 取数源）；末日早于复盘日 → None。"""
    if not rows:
        return None
    last = rows[-1]
    if str(last.get("trade_date")) != trade_date:
        return None
    return {key: last.get(key) for key in _INDEX_DAILY_ROW_KEYS}


def _index_trading_dates(
    index_rows: dict[str, list[dict]], n: int = LAST5_TRADING_DAYS
) -> list[str]:
    """最近 n 个交易日：九条 `index_daily` 序列日期的并集（指数共用交易日历），升序。

    近 5 日涨跌序列表头按此对齐（#288 D7）——某指数缺日时该日值记 null、不把更早
    的交易日挤进 5 列（否则 5 列实际跨 6 个交易日）。
    """
    dates = sorted(
        {
            str(row.get("trade_date"))
            for rows in index_rows.values()
            for row in rows
            if row.get("trade_date")
        }
    )
    return dates[-n:]


def _last5_sequence(
    rows: list[dict], dates: list[str]
) -> tuple[list[dict], list[str]]:
    """按交易日历日期对齐近 5 日 `{trade_date, change_percent}`（舍入 2 位，D7）。

    返回 (序列, 缺日列表)；缺日对应 change_percent 为 null。
    """
    by_date = {
        str(row.get("trade_date")): _as_float(row.get("change_percent"))
        for row in rows
    }
    missing = [day for day in dates if day not in by_date]
    sequence = []
    for day in dates:
        value = by_date.get(day)
        sequence.append(
            {
                "trade_date": day,
                "change_percent": None if value is None else round(value, 2),
            }
        )
    return sequence, missing


def _market_row(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        key: row.get(key)
        for key in (
            "latest_price",
            "change_percent",
            "amplitude",
            "volume_ratio",
            "amount",
            "high",
            "low",
            "open",
            "pre_close",
        )
    }


def _ma_order_symbol(close: Any, ma5: Any, ma20: Any) -> str | None:
    """均线序关系符号串（#288 D4）：(收, MA5, MA20) 的六种严格序穷举。
    按管道输出的 4 位小数比较；任两项相等（平局）或任一值缺失 → None，
    不套符号串、不出中文档位词，由报告标「—」。
    """
    values: list[tuple[str, float]] = []
    for name, value in (("收", close), ("MA5", ma5), ("MA20", ma20)):
        number = _as_float(value)
        if number is None:
            return None
        values.append((name, round(number, 4)))
    ordered = sorted(values, key=lambda kv: kv[1], reverse=True)
    if len({value for _name, value in ordered}) != 3:
        return None
    return ">".join(name for name, _value in ordered)


def _amount_chg_pct(today: dict | None, prev: dict | None) -> float | None:
    if not today or not prev:
        return None
    try:
        a = float((today.get("amount") or {}).get("total_amount") or 0.0)
        b = float((prev.get("amount") or {}).get("total_amount") or 0.0)
    except (TypeError, ValueError):
        return None
    if a <= 0 or b <= 0:
        return None
    return round((a / b - 1) * 100, 4)


_LHB_SORT_KEYS = {
    "lhb_basic": "net_buy_amount",
    "lhb_stock_statistic": "appear_count_3m",
    "lhb_yyb_capital": "net_buy_amount",
    "lhb_yyb_most": "buy_amount",
}


def _lhb_preview(table: str, rows: list[dict], limit: int = 10) -> list[dict]:
    key = _LHB_SORT_KEYS.get(table)
    if not key:
        return rows[:limit]
    ordered = sorted(
        rows, key=lambda r: (r.get(key) is None, -(float(r.get(key) or 0.0)))
    )
    return ordered[:limit]


# ---------------------------------------------------------------- 渲染


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}"
    return str(value)


def _industry_label(row: dict) -> str:
    """渲染一级行业：有名称给名称，只有代码给代码，否则按失败/未确认区分。"""
    industry = row.get("industry") or {}
    if industry.get("level1_name"):
        return str(industry["level1_name"])
    if industry.get("level1_code"):
        return f"{industry['level1_code']}（名称缺失）"
    if row.get("industry_query_failed"):
        return "归属未确认（查询失败）"
    return "归属未确认"


def _fmt_wan_to_yi(value: Any) -> str:
    """万元 → 亿元展示（按万元起算 ÷1e4，SKILL 报告展示换算 / ADR 0006 后果条款）；缺值 → 「—」。"""
    number = _as_float(value)
    return "—" if number is None else f"{number / 10000.0:.2f}"


def _render_index_tables(summary: dict) -> list[str]:
    """指数表现三张表（#288 D8）：行情与量能 / 均线关系 / 近 5 日涨跌幅%。"""
    lines: list[str] = []
    items = summary.get("indices") or []
    lines.append("### 表 1 · 行情与量能")
    lines.append("")
    lines.append(
        "| 指数 | 收盘 | 涨跌幅% | 振幅% | 量比 | 成交额(亿元) | 20日均额(亿元) "
        "| 20日涨跌% | 20日区间位置% | 20日区间(低~高) |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for item in items:
        daily = item.get("daily") or {}
        market = item.get("market") or {}
        history = item.get("history") or {}
        low, high = history.get("rolling_min20"), history.get("rolling_max20")
        span = "—" if low is None or high is None else f"{_fmt(low)}~{_fmt(high)}"
        lines.append(
            f"| {item.get('index_name') or item['index_code']} "
            f"| {_fmt(_as_float(daily.get('close')))} "
            f"| {_fmt(_as_float(daily.get('change_percent')))} "
            f"| {_fmt(_as_float(daily.get('amplitude')))} "
            f"| {_fmt(_as_float(market.get('volume_ratio')))} "
            f"| {_fmt_wan_to_yi(daily.get('amount'))} "
            f"| {_fmt_wan_to_yi(item.get('ma20_amount'))} "
            f"| {_fmt(history.get('chg20'))} "
            f"| {_fmt(history.get('range_position_pct'))} "
            f"| {span} |"
        )
    lines.append("")
    lines.append("### 表 2 · 均线关系")
    lines.append("")
    lines.append("| 指数 | MA5 | MA20 | 序关系 | 距MA20% |")
    lines.append("|---|---|---|---|---|")
    for item in items:
        lines.append(
            f"| {item.get('index_name') or item['index_code']} "
            f"| {_fmt(item.get('ma5'))} | {_fmt(item.get('ma20'))} "
            f"| {_fmt(item.get('ma_order'))} | {_fmt(item.get('ma20_spread_pct'))} |"
        )
    lines.append("")
    lines.append("### 表 3 · 近 5 日涨跌幅%")
    lines.append("")
    dates: list[str] = []
    for item in items:
        for point in item.get("last5_change_pct") or []:
            day = str(point.get("trade_date") or "")
            if day and day not in dates:
                dates.append(day)
    dates.sort()
    header_dates = dates or ["—"]
    lines.append("| 指数 | " + " | ".join(header_dates) + " |")
    lines.append("|---|" + "---|" * len(header_dates))
    for item in items:
        by_date = {
            str(point.get("trade_date")): point.get("change_percent")
            for point in item.get("last5_change_pct") or []
        }
        cells = " | ".join(_fmt(by_date.get(day)) for day in dates) if dates else "—"
        lines.append(f"| {item.get('index_name') or item['index_code']} | {cells} |")
    lines.append("")
    return lines


def render_markdown(summary: dict) -> str:
    lines: list[str] = []
    day = summary["trade_date"]
    lines.append(f"# {day} 复盘 runner 输出（{summary['mode']}）")
    lines.append("")
    lines.append(
        f"- 总耗时 {summary['totals']['elapsed_s']}s，MCP 请求 {summary['totals']['requests']} 次，"
        f"指标管道 {summary['totals']['pipeline_calls']} 次，单次最慢 {summary['totals']['slowest_call_s']}s"
    )
    lines.append(f"- 步骤耗时：" + "；".join(
        f"{s['step']} {s['elapsed_s']}s/{s['requests']}req" for s in summary["steps"]
    ))
    lines.append("")

    lines.append("## 数据就绪台账")
    lines.append("")
    lines.append("| 表 | 行数 | 判定 | 台账 |")
    lines.append("|---|---|---|---|")
    for table, info in summary["readiness"].items():
        ledger = info.get("ledger") or {}
        ledger_text = (
            f"status={ledger.get('status')} source={ledger.get('source')} "
            f"error_kind={ledger.get('error_kind')}"
            if ledger
            else "台账启用前或未采集"
        )
        lines.append(f"| {table} | {info.get('rows')} | {info.get('verdict')} | {ledger_text} |")
    lines.append("")

    lines.append("## 一、指数表现")
    lines.append("")
    if summary.get("mode") == "close":
        lines.extend(_render_index_tables(summary))
    else:
        # 午市维持现行单表（#288 D12：午市不承诺三张新表）
        lines.append("| 指数 | 收盘 | 涨跌幅% | 振幅% | 量比 | 成交额(万元) | 20日涨跌% | 20日区间位置% | 历史根数 |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for item in summary["indices"]:
            market = item.get("market") or {}
            history = item.get("history") or {}
            lines.append(
                f"| {item.get('index_name') or item['index_code']} | {_fmt(market.get('latest_price'))} "
                f"| {_fmt(_as_float(market.get('change_percent')))} | {_fmt(_as_float(market.get('amplitude')))} "
                f"| {_fmt(_as_float(market.get('volume_ratio')))} | {_fmt(_as_float(market.get('amount')))} "
                f"| {_fmt(history.get('chg20'))} | {_fmt(history.get('range_position_pct'))} "
                f"| {history.get('history_rows', 0)} |"
            )
    snapshot = summary["snapshot"]
    breadth = ((snapshot.get("aggregates") or {}).get("breadth") or {}).get("total") or {}
    lines.append("")
    lines.append(
        f"- 涨跌家数（全市场）：上涨 {breadth.get('up', '—')} / 下跌 {breadth.get('down', '—')} "
        f"/ 平盘 {breadth.get('flat', '—')} / 无价 {breadth.get('no_price', '—')}"
    )
    lines.append(
        f"- 两市成交额（万元）：{_fmt((((snapshot.get('aggregates') or {}).get('amount') or {}).get('total_amount')))}"
        f"，前一日 {snapshot.get('prev_trade_date') or '—'}，环比 {_fmt(snapshot.get('amount_chg_pct'))}%"
    )
    lines.append("")

    lines.append("## 二、板块轮动（申万官网 industry_l1/l2）")
    lines.append("")
    boards = summary["boards"]
    lines.append(f"- 窗口交易日：{', '.join(boards['window_days']) or '—'}")
    lines.append("")
    lines.append("| 板块 | 类型 | 当日涨跌% | 5日% | 10日% | 成交额(万元) |")
    lines.append("|---|---|---|---|---|---|")
    for row in sorted(
        boards["rows"],
        key=lambda r: -(float(r.get("change_percent") or 0.0)),
    )[:20]:
        lines.append(
            f"| {row.get('board_name')} | {row.get('board_type')} "
            f"| {_fmt(row.get('change_percent'))} | {_fmt(row.get('chg5'))} "
            f"| {_fmt(row.get('chg10'))} | {_fmt(row.get('amount'))} |"
        )
    lines.append("")
    lines.append(f"（板块共 {boards['count']} 行，表内仅列当日涨幅前 20；完整数据见 summary.json）")
    lines.append("")

    lines.append("## 三、龙虎榜（预览前 10）")
    lines.append("")
    for table, info in summary["lhb"].items():
        lines.append(f"### {table}（count={info['count']}）")
        rows = info.get("rows") or []
        if not rows:
            lines.append("- 无行")
            continue
        keys = list(rows[0].keys())
        lines.append("| " + " | ".join(keys) + " |")
        lines.append("|" + "---|" * len(keys))
        for row in rows:
            lines.append("| " + " | ".join(_fmt(row.get(k)) for k in keys) + " |")
        lines.append("")

    lines.append("## 四、成交额前 75")
    lines.append("")
    lines.append(
        "| 代码 | 名称 | 成交额(万元) | 涨跌幅% | 一级行业 | 二级行业 | 生效日 | 所属指数 | 20日相关 | 额环比% | 量价 | 异常放量 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in summary["top75"]:
        industry = row.get("industry") or {}
        lines.append(
            f"| {row['stock_code']} | {row.get('stock_name') or '—'} "
            f"| {_fmt(_as_float(row.get('amount')))} | {_fmt(_as_float(row.get('change_percent')))} "
            f"| {_industry_label(row)} | {industry.get('level2_name') or '—'} "
            f"| {row.get('industry_effective_date') or '—'} | {row.get('benchmark') or '—'} "
            f"| {_fmt(row.get('corr_20'), 4)} | {_fmt(row.get('amount_chg'))} "
            f"| {row.get('vol_price') or '—'} | {'是' if row.get('abnormal_amount') else '否'} |"
        )
    lines.append("")

    lines.append("## 五、相关性与量价")
    lines.append("")
    for name, corr in summary["index_corr"].items():
        lines.append(f"### 指数相关性 {name}（aligned={corr.get('aligned_length')}，覆盖 {corr.get('coverage')}）")
        symbols = corr.get("symbols") or []
        if symbols:
            lines.append("| | " + " | ".join(symbols) + " |")
            lines.append("|---|" + "---|" * len(symbols))
            matrix = corr.get("matrix") or {}
            for a in symbols:
                row = matrix.get(a) or {}
                lines.append(f"| {a} | " + " | ".join(_fmt(row.get(b), 4) for b in symbols) + " |")
        lines.append("")
    vol_price = summary.get("market_vol_price")
    if vol_price:
        lines.append(
            f"- 大盘量价（上证）：trade_date={vol_price.get('trade_date')} "
            f"price_chg={_fmt(vol_price.get('price_chg'))}% "
            f"amount_chg={_fmt(vol_price.get('amount_chg'))}% "
            f"vol_price={vol_price.get('vol_price')} divergence={_fmt(vol_price.get('divergence'))}"
        )
        lines.append("")
    abnormal = [r["stock_code"] for r in summary["top75"] if r.get("abnormal_amount")]
    lines.append(f"- 异常放量（amount_chg ≥ +{ABNORMAL_AMOUNT_CHG_PCT:.0f}%）：{', '.join(abnormal) or '无'}")
    lines.append("")

    lines.append("## 数据缺口")
    lines.append("")
    if summary["data_gaps"]:
        for gap in summary["data_gaps"]:
            lines.append(f"- {gap}")
    else:
        lines.append("- 无")
    lines.append("")
    if summary["failures"]:
        lines.append("## 失败项")
        lines.append("")
        for failure in summary["failures"]:
            lines.append(
                f"- [{failure.get('step')}] {failure.get('tool')} {json.dumps(failure.get('params'), ensure_ascii=False)} → {failure.get('error')}"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except ValueError:
        return None


# ---------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="daily-review 批量 runner：单 MCP 会话内取数 + 指标 + 耗时摘要"
    )
    parser.add_argument("--trade-date", required=True, help="复盘日 yyyymmdd")
    parser.add_argument(
        "--mode", default="close", choices=("close", "midday"), help="复盘模式"
    )
    parser.add_argument("--out", required=True, help="产物目录（summary.json / render.md）")
    parser.add_argument(
        "--server", default=".venv/bin/qstock-mcp", help="MCP server 启动命令行"
    )
    parser.add_argument(
        "--step-timeout",
        type=float,
        default=DEFAULT_STEP_TIMEOUT_S,
        help="单次 MCP 调用等待上限秒数（挂起检测）",
    )
    parser.add_argument(
        "--total-timeout",
        type=float,
        default=DEFAULT_TOTAL_TIMEOUT_S,
        help="整轮总耗时上限秒数（超过即中止并 exit 1）",
    )
    parser.add_argument("--top", type=int, default=TOP_N, help="成交额前 N（默认 75）")
    parser.add_argument(
        "--board-days",
        type=int,
        default=BOARD_HISTORY_TRADING_DAYS,
        help="板块历史取多少个交易日（默认 11）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        trade_date = format_date(parse_date(args.trade_date))
    except ValueError:
        print(f"参数错误: --trade-date 须为 yyyymmdd: {args.trade_date!r}", file=sys.stderr)
        return 2
    if args.top <= 0 or args.board_days <= 0:
        print("参数错误: --top / --board-days 须为正整数", file=sys.stderr)
        return 2
    if args.step_timeout <= 0 or args.total_timeout <= 0:
        print("参数错误: --step-timeout / --total-timeout 须为正数", file=sys.stderr)
        return 2

    client = None
    try:
        try:
            client = mcp_dump.McpStdioClient(
                shlex.split(args.server), args.step_timeout
            )
            client.handshake()
        except mcp_dump.DumpError as exc:
            print(f"错误: MCP 会话建立失败: {exc}", file=sys.stderr)
            return 1
        runner = ReviewRunner(
            client,
            trade_date=trade_date,
            mode=args.mode,
            top_n=args.top,
            board_days=args.board_days,
            step_timeout=args.step_timeout,
            total_timeout=args.total_timeout,
        )
        summary = runner.run()
    except OSError as exc:
        print(f"错误: server 启动失败: {args.server!r}: {exc}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.json"
    render_path = out_dir / "render.md"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    render_path.write_text(render_markdown(summary), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": summary["status"],
                "trade_date": summary["trade_date"],
                "mode": summary["mode"],
                "summary_path": str(summary_path),
                "render_path": str(render_path),
                "elapsed_s": summary["totals"]["elapsed_s"],
                "requests": summary["totals"]["requests"],
                "steps": [
                    {"step": s["step"], "elapsed_s": s["elapsed_s"], "requests": s["requests"]}
                    for s in summary["steps"]
                ],
                "data_gaps": len(summary["data_gaps"]),
                "failures": len(summary["failures"]),
            },
            ensure_ascii=False,
        )
    )
    return 0 if summary["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
