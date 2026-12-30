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
        [--total-timeout 900] [--top 75] [--board-days 40]

产物（--out 目录）：
    summary.json — 机器可读汇总 + 分步耗时（每步 elapsed/requests/failures）
                   + 数据就绪台账 + data_gaps
    render.md    — 已渲染表格（指数/板块/前 75/相关性/量价/龙虎榜/就绪台账）

步骤（顺序执行，单点失败降级记 failures 与 data_gaps，不静默吞错）：
    readiness → index_history → market_indices → snapshot → boards_history →
    zt_pool → lhb → top_daily → top_industry → amount_rank → indicators
（#294 票 B：top_daily 拉 365 自然日，amount_rank 步逐日 query_amount_rank 30 次算
30 日上榜次数；#317：board-days 40 交易日供 20 日 RS 曲线）
收盘复盘核心输入 4 槽位（ADR 0034 / #385，`CORE_INPUT_SLOTS`）：`market_snapshot` /
`market_boards` / `zt_pool` / `index_daily`（由 index_history 已取回的 9 指数序列派生
就绪判定与台账归因，零额外 MCP 查询）；`market_indices` 仅作量比列可选原值来源
（缺则「—」+ 单条汇总缺口），`strong_stocks` 为非核心参考项，均不进核心探针/永久缺失。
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
import re
import statistics
import shlex
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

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
BOARD_HISTORY_TRADING_DAYS = 40
BOARD_LOOKBACK_CALENDAR_DAYS = 70
DAILY_LOOKBACK_CALENDAR_DAYS = 365
PREV_DAY_MAX_LOOKBACK = 5
CORR_SHORT = 20
CORR_LONG = 60
ABNORMAL_AMOUNT_CHG_PCT = 100.0
# 成交额前 75 结构分析（#294 票 B）：52 周窗口 = 复盘日 T 前推 365 自然日内的全部交易日
# （M1）；窗口内交易日 < 20 的股票不计算、不排序（M6）；30 日上榜窗口 T-30..T-1（不含
# 当日，M7），排序来源 query_amount_rank（stock_daily_qfq.amount 全市场逐日重排，M8）；
# 每榜取前 10、第 10 名并列时向后全取（M10）。
TOP75_52W_CALENDAR_DAYS = DAILY_LOOKBACK_CALENDAR_DAYS
TOP75_52W_MIN_ROWS = 20
TOP75_30D_TRADING_DAYS = 30
TOP75_RANK_TOP_N = 10
TOP75_INSUFFICIENT_STATUS = "未满20日"
TOP75_INSUFFICIENT_NOTE = "上市交易日未满 20 日，不计算"
TOP75_MISSING_SERIES_STATUS = "序列缺失"
TOP75_MISSING_SERIES_NOTE = "日线序列不可用（已从个股分析剔除）"
TOP75_ATR_VIEW_BARS = 10
BOARD_HOT_TOP_N = 5
BOARD_LINKAGE_WINDOW_DAYS = 20
BOARD_LINKAGE_MIN_COMMON = 10
BOARD_LINKAGE_TOP_N = 10
_TOP75_RANK_TITLES = (
    ("a1_diff_max", "榜 A1 · 差值最大前 10"),
    ("a2_diff_min", "榜 A2 · 差值最小前 10"),
    ("a3_pct_rank_max", "榜 A3 · 分位最高前 10"),
    ("a4_pct_rank_min", "榜 A4 · 分位最低前 10"),
    ("b1_days_max", "榜 B1 · 次数最多前 10"),
    ("b2_days_min", "榜 B2 · 次数最少前 10"),
)
# 相对强弱（RS，探索类，#317 V4–V10）：RS = 板块 20 日累计涨跌幅 − 指数同窗累计涨跌幅，
# 对 9 个指数分别各算一条（V5）→ 样本板块 × 9 条曲线；板块样本 = 申万二级按 5 日累计
# 涨跌幅 top5 + bottom5（并列 board_code 升序，V6）；曲线取最近 20 个交易日（T-19..T）
# → 板块序列需 40 交易日（T-39..T，V7，即上面的 BOARD_HISTORY_TRADING_DAYS=40）；
# 斜率 = 20 点最小二乘（slope 管道，V8）。口径未经验证、不参与结论强度（V10）。
RS_WINDOW = 20
RS_BOARD_SAMPLE = 5
RS_SAMPLE_OFFSETS = (0, 5, 10, 15, 19)
RS_EXPLORATORY_LABEL = "探索类指标，口径未经验证"
# v4 技术分析（#338）：两个组合指标承载全部公式；runner 只编排，零新增 MCP 查询。
TECHNICAL_RULE_VERSION = "proposal.1"
TECHNICAL_OBSERVATION_BARS = 10
# 指数表现三表（#288 票 2，close 模式）：窗口类列统一含当日（D3）——MA5/MA20 与
# 20 日均额都取 ma 管道末点；近 5 日涨跌序列取最近 5 个交易日（含当日，D7）。
MA_WINDOWS = (5, 20)
AMOUNT_MA_WINDOW = 20
LAST5_TRADING_DAYS = 5
# 三表里「以当日为主」的 history 列：index_daily 当日行缺失时不以前一日序列结果冒充当日
_TODAY_AS_OF_HISTORY_KEYS = (
    "chg20", "rolling_min20", "rolling_max20", "range_position_pct",
)
# 板块轮动排名矩阵（#289 R1–R7）：每日榜单排名矩阵，一级/二级 × 涨幅/跌幅 × 最近 10 个
# 交易日（含当日，R3）。行 = 排名 1..10，列 = 交易日（新→旧，最左 = 当日）；同值按
# board_code 升序（R4），不剔负值行；change_percent 取原值不重算（R6）。零新增查询——
# 复用 step_boards_history 已取的 board_window（11 个交易日 market_boards 行）。
BOARD_ROTATION_DAYS = 10
BOARD_ROTATION_TOP_N = 10
# 三池（#291）：当日三池概览 + 当日板块分布（申万一级，L5）+ 10 日回溯（T-10..T-1，
# 不含当日，L2）。回溯窗口 10 个交易日 → +10 次 zt_pool 查询；当日三池个股申万归属
# 逐股查询（与「前 75 归属」同法的 point-in-time，79 次量级）。
POOL_TYPES = ("zt", "dt", "zb")
POOL_LABELS = {"zt": "涨停", "dt": "跌停", "zb": "炸板"}
ZT_LOOKBACK_TRADING_DAYS = 10
POOL_INDUSTRY_TOP_N = 5
# 当日池内个股明细（L12）原样透传的列：zt 有 consecutive_boards/reason_type/sealed_amount，
# dt 只有 limit_up_time/limit_up_type，zb 只有 limit_up_time/zb_info；缺列 → null（不补、不猜）。
_POOL_DETAIL_KEYS = (
    "stock_code", "stock_name", "latest_price", "change_percent",
    "limit_up_time", "limit_up_type", "consecutive_boards", "reason_type",
    "sealed_amount", "zb_info", "amount", "turnover_rate",
    "continue_day_text", "last_limit_time", "is_st", "is_new",
)
# 缺池判定（L7）：单日单池行数 0 时按台账归因——失败文本只认 detail 的
# `partial_error=` 段（成功池在 detail 里同样出现 `zt: rows=N`，不能全文匹配）。
_LEDGER_PARTIAL_ERROR_MARKER = "partial_error="
# 超时缺省为保守初值（待验证）：唯一观测证据是 issue #255 引用的 20261217 单次
# 复盘命令段合计 70–80 秒（不含 agent 回合与挂起事故），据此给单步 60s（与 server
# 侧 socket 60s 超时同量级）与整轮 900s；未做过跨日/跨市场长期样本验证，调整需
# 重新实测并记录日期、样本与成败。
DEFAULT_STEP_TIMEOUT_S = 60.0
DEFAULT_TOTAL_TIMEOUT_S = 900.0

# 60 分钟线三层消费（Spec #431 T13 / ADR 0036 / ADR 0039）
MINUTE60_WINDOW_START = "20260101"
MINUTE60_GAP_TAGS = (
    "minute60_not_backfilled",
    "minute60_day_missing",
    "minute60_incomplete",
    "minute60_layer_not_ready",
)
MINUTE60_BAR_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")
MINUTE60_PRIOR_TRADING_DAYS = 20
MINUTE60_NOTE = (
    "60m 全部数字为描述性/探索性（口径未验证），仅作时段结构描述；"
    "不得用尾盘/单根 60m 预测次日涨跌，不作买点或选股排序；"
    "收盘 CLV 取自日线、不由 60m 反推；下影线=承接已被证伪；"
    "未就绪层按层降级并回落日线 CLV，不跨层冒充"
)

# 收盘复盘核心输入 3 槽（ADR 0035 / #433 修订 ADR 0034）：`market_boards` /
# `zt_pool` / `index_daily`；`market_snapshot` 已移出核心，缺失只记 data_gaps、
# 不触发核心补采/中止，存在时仅作口径交叉披露。顺序即就绪台账展示顺序与「永久缺失」
# 统计口径。
CORE_INPUT_SLOTS: tuple[str, ...] = (
    "market_boards", "zt_pool", "index_daily",
)
# 替代就绪判据的日线覆盖槽（ADR 0035 §1）：`query_collection_log(section='stock_daily')`
# 为 ok 且 `query_amount_rank(trade_date, limit=top_n)` 当日回满 top_n 行；覆盖不足按
# 台账既有归因（无台账=未采集、error=采集失败）计入核心缺失分子；台账 ok 但名单为空/
# 骤降/未回满属异常缺口披露、不冒充就绪（不进永久缺失分子）。`market_indices` 仅量比
# 可选来源、`strong_stocks` 非核心参考项，同样不进本集合。
CORE_COVERAGE_SLOTS: tuple[str, ...] = ("stock_daily",)
STOCK_DAILY_LEDGER_SECTION = "stock_daily"
STOCK_DAILY_STEEP_DROP_RATIO = 0.8
# 断档三指标（ADR 0035 §2）：成交额相对常态的前 5 交易日均额口径与中位数对照。
DRAWDOWN_AMOUNT_LOOKBACK_DAYS = 5
# 板块「放量贴地暴跌」探针（ADR 0035 §4 / #421）：仅申万官方
# `market_boards.board_type='industry_l2'`；阈值为 2026-12-24 用户决策、未验证
# （研究报告原标定为前 5 日均额 × 1.2），命中频次与次日表现待复核，不写成已验证结论。
BOARD_CRASH_THRESHOLD_BASIS = (
    "2026-12-24 #421 用户决策阈值（未验证；研究原标定为前 5 日均额×1.2；"
    "命中频次与次日表现待复核）"
)
BOARD_CRASH_CHANGE_PCT = -5.0
BOARD_CRASH_AMOUNT_LOOKBACK_DAYS = 10
BOARD_CRASH_AMOUNT_RATIO = 1.5
BOARD_CRASH_CLV_MAX = 0.1
# 周线趋势成色标签（ADR 0035 §5 / #439）：runner 只经 MCP `query_weekly_qfq`
# 只读消费，不直查 SQL、不重算/改写 `stock_weekly_qfq`。`aggregate="breadth"`
# 取服务端规范周末日（ISO 周分组、当周行数 ≥1000 的最后一个交易日）；缺周不插值、
# 不生成占位行。只作结构成色与风控阈值，**不作下周涨跌择时器**（周线广度与下周上证
# 相关 ≈ 0）；阈值来自 #421 / ADR 0035 决策口径，不写成已验证择时结论。
WEEKLY_MA_SHORT = 10
WEEKLY_MA_LONG = 20
WEEKLY_MA_SLOPE_WEEKS = 4
WEEKLY_RET_WEEKS = 4
WEEKLY_HISTORY_LIMIT = 260
WEEKLY_MIN_CANONICAL_ROWS = 1000
WEEKLY_BIAS_WARN_PCT = 15.0
WEEKLY_BIAS_NO_CHASE_PCT = 20.0
WEEKLY_BIAS_HIGH_RISK_PCT = 30.0
WEEKLY_LABEL_DECLARATION = "周线标签只作结构成色与风控阈值，不作下周涨跌择时器"
WEEKLY_LABEL_BASIS = (
    "dist20 = close / MA20周 − 1（分层主口径）；"
    "bias10 = close / MA10周 − 1 仅作乖离风控阈值（>15% 警戒、>20% 禁追买、>30% 高危）；"
    "ret4 = 近 4 周涨幅（close / 4 周前 close − 1）及其自身历史分位；"
    "w_bull = close > MA10周 且 MA10周相对 4 周前上行；"
    "仅用规范周末日（ISO 周分组、当周行数 ≥1000 的最后一个交易日），缺周不插值；"
    "不使用「高于 10 周线 +40%」旧口径；只作结构成色与风控阈值，不作下周涨跌择时器"
)
WEEKLY_OLD_BASIS_RETIRED = "不使用「高于 10 周线 +40%」旧口径"
# 财报消费（ADR 0035 §8 / #439）：runner 只经 MCP `query_financials` 只读消费，
# 不直查 SQL、不触发上游；只作排雷 + 一致预期兑现门槛，不作增速排名预测因子/
# 选股排序因子/预测力声明。固定 `quarterly` 取 Q1–Q3 单季差分、`annual` 取 FY 去重；
# 报告期披露只用法定披露截止日保守近似并显式声明 `report_date_ms` 不可信；
# 金额单位万元（不换算）、`basic_eps` 元/股不套万元；银行 `operating_costs`/研发
# 100% NULL，毛利率与研发强度只算非银、缺失保持 null 不补零、不编造；缺季/缺行
# 返回空字段并披露、不伪造。
FINANCIALS_LIMIT = 8
FINANCIALS_AMOUNT_UNIT = "万元"
FINANCIALS_QUARTERS = ("Q1", "Q2", "Q3")
FINANCIALS_DECLARATION = (
    "财报只作排雷与一致预期兑现门槛（如 Q4 环比门槛、低 PE 陷阱等按 Spec/研究界限表述），"
    "不作增速排名预测因子、不作选股排序因子、不宣称预测力"
    "（研究：单季增速对当日跌幅 R²≈0.01%）"
)
FINANCIALS_PIT_FALLBACK = {
    "applied": True,
    "as_of_date": None,
    "rule": (
        "历史时点过滤只用法定披露截止日保守近似："
        "Q1(0331)→当年0430、H1(0630)→当年0831、Q3(0930)→当年1031、"
        "FY(1231)→次年0430；仅截止日 ≤ as_of_date 的行可见"
    ),
    "report_date_ms_trusted": False,
    "report_date_ms_used": False,
    "declaration": (
        "report_date_ms 为上游披露日毫秒戳原值，不可信、不作时点判据；"
        "过滤仅按法定披露截止日保守近似，不等于真实披露时刻"
    ),
}
FINANCIALS_BASIS = {
    "quarterly": (
        "固定取 Q1–Q3 单季：quarterly 是年累计，单季必须差分（Q1 取原值、"
        "Q2=H1−Q1、Q3=Q3累计−H1；服务端差分）；Q4 单季不派生，FY 见 annual"
    ),
    "annual": (
        "固定取 annual FY 并去重（同一 report_period 的 annual/quarterly 两类型"
        "同值并存时保留 annual 行；仅 quarterly Q4(1231) 存在时回退并标 quarterly_q4_fy）"
    ),
    "amount_unit": (
        "金额列为万元（ADR 0006；本次不换算）；basic_eps 为元/股不套万元；"
        "上游 null 保持 null 不补零"
    ),
    "pit": (
        "报告期披露只用法定披露截止日保守近似（Q1→当年0430、H1→当年0831、"
        "Q3→当年1031、FY→次年0430）并显式声明：report_date_ms 不可信、不作时点判据"
    ),
    "bank_policy": (
        "银行 operating_costs/研发 100% NULL：毛利率与研发强度只算非银，"
        "缺失保持 null 不补零、不编造"
    ),
    "missing_policy": "缺季/缺行返回空字段并披露，不伪造、不补零；空结果 count=0 非错误",
    "role": FINANCIALS_DECLARATION,
}
# 海外收盘锚点（ADR 0038 / #441）：runner 只经只读 MCP `query_overseas_daily`
# 消费（零外部请求、不直查 SQL、不需要 baostock 租约）。非核心「海外先行变量」，
# 缺失/滞后/错误只进 data_gaps 与披露段、不阻断核心复盘就绪，不进 A 股个股/板块
# 隔夜荐股预测打分或排序。报告正文固定只展示 4 锚点（其余 19 只只落库/MCP 可查、
# 不进正文默认表）。官方美股节假日与提前收盘日历未完整接入（待验证），保守披露
# 时点/滞后，null/旧行不得说成已确认的昨夜新收盘。
OVERSEAS_ANCHORS: tuple[str, ...] = ("SOX", "IXIC", "NVDA", "HXC")
OVERSEAS_ANCHOR_NAMES = {
    "SOX": "费城半导体",
    "IXIC": "纳斯达克综指",
    "NVDA": "英伟达",
    "HXC": "纳斯达克中国金龙",
}
OVERSEAS_ANCHOR_LIMIT = 40
OVERSEAS_ROLE = (
    "非核心「海外先行变量」：只管开盘方向与外部情绪映射，"
    "不进 A 股个股/板块隔夜荐股预测打分或排序"
)
OVERSEAS_DECLARATION = (
    "非核心海外先行变量：只作开盘方向/外部情绪映射，"
    "不进 A 股个股/板块隔夜荐股预测打分或排序；"
    "缺失或滞后只披露，不阻断收盘复盘就绪；"
    "其余 19 只只落库/MCP 可查、不进正文默认表"
)
OVERSEAS_NON_ANCHOR_POLICY = "其余 19 只只落库/MCP 可查，不进正文默认表"
OVERSEAS_BASIS = (
    "美股正式收盘原始事实（不复权原价/点位：股票美元、指数点位；volume 股、"
    "amount 万美元；trade_date 为美股交易日自证）；"
    "实际收盘时点以行内 quote_time 为准（提前收盘日照实存，不硬编码 16:00）；"
    "daily_k 回补行 pre_close/change_percent/quote_time 恒 NULL，"
    "不以相邻不复权收盘硬算；指数行 volume/amount 恒 NULL"
)
OVERSEAS_CALENDAR_DISCLOSURE = (
    "官方美股节假日日历与提前收盘日历未完整接入（待验证）；"
    "is_latest_expected 三态 true/false/null 按保守口径给出，"
    "null/旧行不视为已确认的昨夜新收盘，不硬编码猜测美股节假日日期"
)
OVERSEAS_SOURCE = (
    "query_overseas_daily（MCP 只读；零外部请求、不直查 SQL、不需要 baostock 租约）"
)
# 妙想窄池增强槽位（ADR 0037 / #444）：runner 只经 T9 只读 MCP
# `query_consensus_forecast` / `query_stock_fund_flow` 与既有只读 `query_collection_log`
# 消费（零外部请求、不直查 SQL、不触发 MX/上游、不写库）；两槽均为**非核心增强槽位、
# 非预测因子**，只进「排雷 + 一致预期兑现门槛」与辅助交叉证据，不作独立买点、
# 不进隔夜预测打分或选股排序；缺失/未采/MX 故障/TTL 过期/旧数据只记 data_gaps 与披露，
# 不阻断收盘复盘核心就绪。
MX_CONSENSUS_LEDGER_SECTION = "consensus_forecast"
MX_FLOW_LEDGER_SECTION = "stock_fund_flow"
MX_LEDGER_QUERY_LIMIT = 10
# 窄池前 75 × 最多 3 个预测年度（FY1–FY3）= 225 行；limit 取 250 留余量（T9 上限 1000）。
MX_CONSENSUS_LIMIT = 250
# 资金流触发子集 ≤ 窄池前 75 行；limit 取 200 覆盖（T9 缺省 200、上限 1000）。
MX_FLOW_LIMIT = 200
# TTL=14 自然日（ADR 0037，上海自然日；按 fetched_at 与复盘日之差保守计，>=14 视为过期）。
MX_CONSENSUS_TTL_DAYS = 14
# 资金流无 TTL 定义（只落当日截面）；保守披露口径：fetched_at 所在上海自然日须等于
# 复盘日（年龄 0），年龄 > 0 天视为旧数据只披露、不阻断。
MX_FLOW_FETCHED_AT_MAX_AGE_DAYS = 0
MX_SOURCE = (
    "query_consensus_forecast/query_stock_fund_flow + query_collection_log"
    "（MCP 只读；零外部请求、不直查 SQL、不触发 MX 上游、不写库）"
)
MX_CONSENSUS_ROLE = (
    "非核心增强槽位、非预测因子：只进「排雷 + 一致预期兑现门槛」小节"
    "（如 Q4 环比门槛、低 PE 陷阱等按 Spec/研究边界表述），不作独立买点、"
    "不进隔夜预测打分或选股排序"
)
MX_FLOW_ROLE = (
    "非核心增强槽位、非预测因子：个股主力资金流只作辅助交叉证据，"
    "不作独立买点、不进隔夜预测打分或选股排序"
)
MX_CONSENSUS_DECLARATION = (
    "非核心增强槽位、非预测因子：一致预期只进「排雷 + 一致预期兑现门槛」"
    "（Q4 环比门槛、低 PE 陷阱等按 Spec/研究边界表述），不作独立买点、"
    "不进隔夜预测打分或选股排序；缺失/未采/MX 故障/TTL 过期或 fetched_at 偏老"
    "只记 data_gaps 与披露，不阻断收盘复盘核心就绪；历史 as-of 序列仅上线后"
    "逐日积累，非 PIT、不回填"
)
MX_FLOW_DECLARATION = (
    "非核心增强槽位、非预测因子：个股主力资金流只作辅助交叉证据，"
    "不作独立买点、不宣称预测力、不进隔夜预测打分或选股排序；"
    "缺失/未采/MX 故障/旧数据只记 data_gaps 与披露，不阻断收盘复盘核心就绪；"
    "只落当日截面、不开放历史回填/p4；不是板块/概念资金流"
)
MX_CONSENSUS_BASIS = (
    "机构一致预期：net_profit_forecast_wan 万元（ADR 0006）、yoy_pct 百分数值原值"
    "（不除以 100）、target_fiscal_year 按 as_of_date 所在自然年 = FY1 滚动；"
    "只经 T9 只读 MCP query_consensus_forecast 取数（缺省每只股票最新 as_of_date 行），"
    "台账 detail 经只读 query_collection_log(section=\"consensus_forecast\") 解析；"
    "TTL=14 自然日按 fetched_at 与复盘日（上海自然日）之差保守判断；"
    "历史 as-of 序列非 PIT、不回填"
)
MX_FLOW_BASIS = (
    "个股主力资金流：main_net_inflow_wan / super_large_net_inflow_wan 万元（ADR 0006）；"
    "只经 T9 只读 MCP query_stock_fund_flow 取数（显式 trade_date=复盘日，只认当日截面），"
    "台账 detail 经只读 query_collection_log(section=\"stock_fund_flow\") 解析；"
    "reason 固定顺序词表 new_in,new_in_streak,vol_surge,gain_top5,loss_top5；"
    "as_of_ts 为上游实时块分钟戳；ADR 0037 未定义资金流 TTL，fetched_at 年龄"
    "按复盘日（上海自然日）保守披露（>0 天视为旧数据只披露）；不开放历史回填/p4"
)
# 就绪检查探针（close 模式）：表 → 台账 section 名、查询工具与参数工厂。
# `index_daily` 核心槽位复用 step_index_history 已取回的 9 指数序列派生（零额外查询）；
# `stock_daily` 覆盖槽由 query_amount_rank + 当日台账派生；`market_snapshot` 与
# `lhb_basic` 均非核心（快照仅交叉披露、缺失只记 data_gaps）。midday 午市沿用
# 既有探针顺序与旧核心集（ADR 0034 §1，行为不变）。
READINESS_PROBES: tuple[
    tuple[str, str, str, Callable[[str], dict]], ...
] = (
    ("market_boards", "boards", "query_board_data",
     lambda day: {"table": "market_boards", "trade_date": day}),
    ("zt_pool", "zt_pool", "query_board_data",
     lambda day: {"table": "zt_pool", "trade_date": day}),
    ("market_snapshot", "market_snapshot", "query_snapshot",
     lambda day: {"trade_date": day, "aggregate": "breadth,amount"}),
    ("lhb_basic", "lhb", "query_board_data",
     lambda day: {"table": "lhb_basic", "trade_date": day}),
)
# midday 午市追加探针与旧核心集（ADR 0034 §1：午市就绪口径与行为不变）。
MIDDAY_EXTRA_PROBES: tuple[
    tuple[str, str, str, Callable[[str], dict]], ...
] = (
    ("strong_stocks", "strong_stocks", "query_board_data",
     lambda day: {"table": "strong_stocks", "trade_date": day}),
    ("market_indices", "indices", "query_board_data",
     lambda day: {"table": "market_indices", "trade_date": day,
                  "code": MAJOR_INDICES[0]}),
)
MIDDAY_READINESS_PROBES: tuple[
    tuple[str, str, str, Callable[[str], dict]], ...
] = (
    ("market_snapshot", "market_snapshot", "query_snapshot",
     lambda day: {"trade_date": day, "aggregate": "breadth,amount"}),
    ("market_boards", "boards", "query_board_data",
     lambda day: {"table": "market_boards", "trade_date": day}),
    ("zt_pool", "zt_pool", "query_board_data",
     lambda day: {"table": "zt_pool", "trade_date": day}),
    *MIDDAY_EXTRA_PROBES,
    ("lhb_basic", "lhb", "query_board_data",
     lambda day: {"table": "lhb_basic", "trade_date": day}),
)
MIDDAY_CORE_SLOTS: tuple[str, ...] = (
    "market_snapshot", "market_boards", "zt_pool", "strong_stocks", "market_indices",
)
INDEX_DAILY_LEDGER_SECTION = "index_daily"
# 采集台账 status → 就绪判定中文标签（`_verdict` / `_index_daily_verdict` 共用）
_LEDGER_STATUS_VERDICT = {
    "error": "采集失败",
    "empty": "上游确认无数据",
    "planned_absent": "计划缺席",
}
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
        # #433 本地消费：query_amount_rank 提供的当日/历史全市场日线聚合
        self.market_daily_by_date: dict[str, dict] = {}
        self.market_daily_missing_days: list[str] = []
        self.market_daily_series: dict = {}
        self.snapshot_cross: dict | None = None
        self.daily_market_block: dict = {}
        self.drawdown_indicators: dict = {}
        self.board_crash_probe: dict = {}
        # #439：周线趋势成色标签与财报排雷/兑现门槛消费块（只读 MCP；非核心）
        self.weekly_labels: dict = {}
        self.financials: dict = {}
        # #441：海外收盘锚点（只读 MCP `query_overseas_daily`；非核心海外先行变量）
        self.overseas_anchors: dict = {}
        # #444：妙想窄池增强槽位（只读 MCP query_consensus_forecast / query_stock_fund_flow
        # + 只读 query_collection_log；非核心、非预测因子）
        self.mx_consensus: dict = {}
        self.mx_flow: dict = {}
        # #443：60 分钟线三层消费（指数 / 全市场个股聚合 / 窄池逐股明细，独立就绪）
        self.minute60: dict = {}
        self.index_rows: dict[str, list[dict]] = {}
        self.index_names: dict[str, str] = {}
        self.market_indices: dict[str, dict] = {}
        self.top_rows: list[dict] = []
        # 板块轮动排名矩阵（#289）：由 board_window 派生，零新增查询
        self.board_rotation: dict = {}
        # 三池（#291）：当日三池行（就绪探测已取则复用）、逐股申万归属、10 日回溯与缺口
        self.zt_pool_today: list[dict] | None = None
        self.pool_industry: dict[str, dict | None] = {}
        self.pool_industry_failed: set[str] = set()
        self.pool_section: dict = {}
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
        # 成交额前 75 结构分析（#294 票 B）：52 周中位/分位（表 A、榜 A1–A4）与
        # 30 日上榜次数（表 B、榜 B1–B2）
        self.top75_52w: list[dict] = []
        self.top75_30d_rank: list[dict] = []
        self.top75_30d_meta: dict = {}
        # 归因增强（v5.1）：前75上榜节奏/ATR风险、热门板块、历史对比与板块联动
        self.top75_membership_by_day: dict[str, set[str]] = {}
        self.top75_amount_by_day: dict[str, float] = {}
        self.top75_flow: dict = {}
        self.top75_atr_risk: dict = {}
        self.hot_boards: dict = {}
        self.board_history_compare: dict = {}
        self.board_linkage: dict = {}
        self.board_history_anchors: dict = {}
        # 相对强弱（RS，探索类，#317）：10 板块 × 9 指数 × 20 点 + 斜率 + 采样点
        self.board_rs: dict = {}
        # v4：board_series 复用板块窗口重排；technical 只存两个管道的结果，不在此计算公式。
        self.board_series: dict[tuple[str, str], list[dict]] = {}
        self.technical: dict = {}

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

    def _call_optional(self, tool: str, params: dict, label: str) -> dict | None:
        """非核心可选面查询：status!=ok 只记 data_gaps，不进 failures、不阻断核心。"""
        payload = self.call(tool, params)
        if payload.get("status") != "ok":
            self.gap(
                f"{label} 可选查询不可用（status={payload.get('status')}）："
                f"{str(payload.get('error') or '无错误信息')[:200]}"
            )
            return None
        return payload

    def _remember_market_summary(self, day: str, payload: dict) -> None:
        summary = payload.get("market_summary")
        if isinstance(summary, dict):
            self.market_daily_by_date[day] = summary
        elif day not in self.market_daily_missing_days:
            self.market_daily_missing_days.append(day)

    @staticmethod
    def _top_rows_from_amount_rank(payload: dict) -> list[dict]:
        """query_amount_rank 响应 → runner 前 N 行（保留旧 top_rows 字段形状）。"""
        details = {
            str(item.get("stock_code")): item
            for item in payload.get("details") or []
            if isinstance(item, dict)
        }
        rows: list[dict] = []
        for row in payload.get("rows") or []:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            detail = details.get(code) or {}
            rows.append(
                {
                    "stock_code": code,
                    "stock_name": detail.get("stock_name"),
                    "amount": (
                        row.get("amount")
                        if row.get("amount") is not None
                        else detail.get("amount")
                    ),
                    "change_percent": detail.get("change_percent"),
                    "latest_price": detail.get("latest_price"),
                    "high": detail.get("high"),
                    "low": detail.get("low"),
                }
            )
        return rows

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

        probes = READINESS_PROBES if self.mode == "close" else MIDDAY_READINESS_PROBES
        for table, section, tool, params_for in probes:
            if self.mode == "close" and table == "market_snapshot":
                # ADR 0035 §1：快照已移出收盘复盘核心输入——只作交叉披露，缺失仅记
                # data_gaps，不触发核心补采/中止、不进核心缺失分子。
                payload = self._call_optional(
                    tool, params_for(day), "market_snapshot 交叉披露"
                )
                count = 0
                if payload is not None:
                    aggregates = payload.get("aggregates") or {}
                    self.snapshot_aggregates = aggregates or None
                    total = (aggregates.get("breadth") or {}).get("total") or {}
                    count = sum(
                        int(total.get(key, 0) or 0) for key in ("up", "down", "flat")
                    )
                ledger_row = self.ledger_latest.get(section)
                self.readiness[table] = {
                    "rows": count,
                    "verdict": self._verdict(count, ledger_row),
                    "ledger": _ledger_summary(ledger_row),
                    "role": "non_core_cross_check",
                }
                if count == 0:
                    self.gap(
                        "market_snapshot 非核心交叉披露缺失（只记 data_gaps，"
                        "不阻断核心就绪、不触发补采）"
                    )
                continue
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
                    if table == "zt_pool":
                        # 当日三池行在就绪探测已取回：三池步骤复用，不重复查询（#291）
                        self.zt_pool_today = list(payload.get("rows") or [])
            ledger_row = self.ledger_latest.get(section)
            self.readiness[table] = {
                "rows": count,
                "verdict": self._verdict(count, ledger_row),
                "ledger": _ledger_summary(ledger_row),
            }
        if self.mode == "close":
            self._stock_daily_coverage_readiness()

    def _stock_daily_coverage_readiness(self) -> None:
        """3 槽替代就绪判据（ADR 0035 §1）：stock_daily 台账 ok + 前 75 当日回满。"""
        day = self.trade_date
        payload = self.call_ok(
            "query_amount_rank", {"trade_date": day, "limit": self.top_n}
        )
        ledger_row = self.ledger_latest.get(STOCK_DAILY_LEDGER_SECTION)
        count = 0
        if payload is not None:
            rows = list(payload.get("rows") or [])
            count = len(rows)
            self.top_rows = self._top_rows_from_amount_rank(payload)
            self._remember_market_summary(day, payload)
        verdict = self._stock_daily_verdict(count, self.top_n, ledger_row)
        self.readiness[STOCK_DAILY_LEDGER_SECTION] = {
            "rows": count,
            "required": self.top_n,
            "verdict": verdict,
            "ledger": _ledger_summary(ledger_row),
        }
        if verdict != "就绪":
            self.gap(
                f"stock_daily 覆盖 {count}/{self.top_n} 行（判定：{verdict}）"
            )
        if verdict.startswith("台账 ok"):
            self.gap(
                f"stock_daily 覆盖异常缺口披露：台账 ok 但 query_amount_rank "
                f"回 {count}/{self.top_n} 行——不冒充就绪"
            )

    @staticmethod
    def _stock_daily_verdict(
        count: int, required: int, ledger_row: dict | None
    ) -> str:
        """日线覆盖就绪归因（ADR 0035 §1）：回满才就绪；台账 ok 但名单异常单独披露。"""
        if count >= required and count > 0:
            return "就绪"
        if ledger_row is None:
            return "未采集"
        status = ledger_row.get("status")
        if status == "ok":
            if count <= 0:
                return "台账 ok 但名单为空（异常缺口）"
            ratio = count / required if required else 0.0
            if ratio < STOCK_DAILY_STEEP_DROP_RATIO:
                return "台账 ok 但名单骤降（异常缺口）"
            return "台账 ok 但名单未回满（异常缺口）"
        return _LEDGER_STATUS_VERDICT.get(status, f"未知台账状态:{status}")

    @staticmethod
    def _verdict(count: int, ledger_row: dict | None) -> str:
        """就绪判定（词汇与 SKILL.md 数据就绪台账一致）。"""
        if count > 0:
            return "就绪"
        if ledger_row is None:
            return "未采集"
        status = ledger_row.get("status")
        if status == "ok":
            return "台账 ok 但查询为空"
        return _LEDGER_STATUS_VERDICT.get(status, f"未知台账状态:{status}")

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
        # close 模式核心就绪槽位派生自本轮已取回的 9 条序列（零额外 MCP 查询）；
        # midday 午市不套用收盘复盘核心输入口径（ADR 0034 §1）
        if self.mode == "close":
            self._index_daily_readiness()

    def _index_daily_readiness(self) -> None:
        """`index_daily` 核心槽位（ADR 0034 §3）：当日行齐全即就绪，不被旧台账推翻。

        当日行不齐或缺 code 时按 `section="index_daily"` 最新台账归因：无行=未采集、
        `error`=采集失败、`empty`=上游确认无数据、`ok` 但缺行=异常缺口披露。
        `rows` 记当日行齐全的指数个数（9 = 全部齐全），不是表内总行数。
        """
        day = self.trade_date
        missing = [
            code
            for code in MAJOR_INDICES
            if not any(
                str(row.get("trade_date")) == day
                for row in self.index_rows.get(code) or []
            )
        ]
        ready = len(MAJOR_INDICES) - len(missing)
        ledger_row = self.ledger_latest.get(INDEX_DAILY_LEDGER_SECTION)
        verdict = (
            "就绪"
            if not missing
            else self._index_daily_verdict(ledger_row)
        )
        self.readiness["index_daily"] = {
            "rows": ready,
            "verdict": verdict,
            "ledger": _ledger_summary(ledger_row),
        }
        if missing:
            self.gap(
                f"index_daily 核心输入当日行 {ready}/{len(MAJOR_INDICES)}，"
                f"缺 {', '.join(missing)}（台账判定：{verdict}）"
            )

    @staticmethod
    def _index_daily_verdict(ledger_row: dict | None) -> str:
        """`index_daily` 缺当日行时的台账归因（与 `_verdict` 共用状态词汇）。"""
        if ledger_row is None:
            return "未采集"
        status = ledger_row.get("status")
        if status == "ok":
            return "台账 ok 但当日行缺失"
        return _LEDGER_STATUS_VERDICT.get(status, f"未知台账状态:{status}")

    def step_market_indices(self) -> None:
        day = self.trade_date
        missing: list[str] = []
        for code in MAJOR_INDICES:
            payload = self.call_ok(
                "query_board_data",
                {"table": "market_indices", "trade_date": day, "code": code},
            )
            rows = (payload or {}).get("rows") or []
            if not rows:
                missing.append(code)
                continue
            self.market_indices[code] = rows[0]
        if missing:
            # 量比是可选项，不进核心：只记一条汇总缺口，不逐 code 刷屏
            self.gap(
                f"market_indices 量比快照缺 {len(missing)}/{len(MAJOR_INDICES)} 个指数"
                f"（{', '.join(missing)}）：表 1 量比列显示「—」"
            )

    def step_snapshot(self) -> None:
        """主口径改为 stock_daily_qfq 日线聚合（ADR 0035 §2）。

        前 N 名单与当日全市场汇总已在 step_readiness 由 query_amount_rank 取回，
        本步不再从 market_snapshot 取主数据；快照存在时仅生成交叉披露块，缺失只记
        data_gaps，不触发核心补采/中止。
        """
        day = self.trade_date
        if self.mode != "close":
            # midday 午市行为不变（ADR 0034 §1）：仍经 query_snapshot 取广度与前 N
            self._step_snapshot_midday(day)
            return
        if not self.top_rows:
            self.gap("成交额前 75 名单为空（query_amount_rank 未返回行）")
        if day not in self.market_daily_by_date:
            self.gap(
                "日线聚合 market_summary 缺失（query_amount_rank 未返回），"
                "广度/量能主口径不可用"
            )
        snapshot_total = (
            ((self.snapshot_aggregates or {}).get("breadth") or {}).get("total") or {}
        )
        snapshot_amount = (self.snapshot_aggregates or {}).get("amount") or {}
        snapshot_available = bool(self.snapshot_aggregates) and (
            sum(int(snapshot_total.get(key, 0) or 0)
                for key in ("up", "down", "flat", "no_price")) > 0
            or float(snapshot_amount.get("total_amount") or 0.0) > 0
        )
        if snapshot_available:
            breadth = snapshot_total
            amount = snapshot_amount
            cross = {
                "available": True,
                "source": "market_snapshot",
                "status": "cross_disclosure_only",
                "basis": (
                    "快照口径（最新价 vs 昨收 / change_percent 回退，含北交所），"
                    "仅并列交叉披露、不混算"
                ),
                "up": int(breadth.get("up") or 0),
                "down": int(breadth.get("down") or 0),
                "flat": int(breadth.get("flat") or 0),
                "no_price": int(breadth.get("no_price") or 0),
                "amount_total": float(amount.get("total_amount") or 0.0),
                "amount_unit": "万元",
            }
            daily = self.market_daily_by_date.get(day)
            if daily:
                cross["count_diff_vs_daily"] = {
                    key: int(cross[key]) - int(daily.get(key) or 0)
                    for key in ("up", "down", "flat")
                }
                cross["note"] = (
                    "两口径家数差并列披露、不混算；差异归因（北交所/新股/停牌/退市）未验证"
                )
            self.snapshot_cross = cross
        else:
            self.snapshot_cross = {
                "available": False,
                "source": "market_snapshot",
                "status": "data_gap",
                "note": (
                    "market_snapshot 非核心交叉披露缺失，仅记 data_gaps，不阻断复盘"
                ),
            }

    def _step_snapshot_midday(self, day: str) -> None:
        """midday 午市沿用既有快照主口径（ADR 0034 §1 行为不变）。"""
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
            and str(row.get("section") or "boards") == "boards"  # 只归因 boards 段
        ]
        bad_days = [
            row["trade_date"]
            for row in self.board_ledger
            if row.get("status") == "error"
        ]
        if bad_days:
            self.gap(f"boards 台账在窗口内采集失败：{', '.join(sorted(bad_days))}")
        if self.mode == "close":
            self._fetch_board_history_anchors()

    def _fetch_board_history_anchors(self) -> None:
        """查询去年同月/去年全年对比锚点日（仅 close；少量只读 MCP 请求）。

        目标日无数据时向相邻自然日最多试探 5 天，缺失记 gap；任何失败不阻断复盘。
        """
        day = self.trade_date
        year = int(day[:4])
        month = day[4:6]
        daypart = day[6:8]
        specs = [
            ("last_year_same_start", f"{year - 1}{month}01"),
            ("last_year_same_end", f"{year - 1}{month}{daypart}"),
            ("last_year_full_start", f"{year - 1}0102"),
            ("last_year_full_end", f"{year - 1}1231"),
        ]
        anchors: dict[str, dict] = {}
        for key, target in specs:
            found: tuple[str, list[dict]] | None = None
            for shift in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5):
                candidate = shift_date(target, shift)
                payload = self.call_ok(
                    "query_board_data",
                    {"table": "market_boards", "trade_date": candidate},
                )
                rows = [
                    r
                    for r in ((payload or {}).get("rows") or [])
                    if r.get("board_type") in ("industry_l1", "industry_l2")
                ]
                if rows:
                    found = (candidate, rows)
                    break
            if found:
                anchors[key] = {"trade_date": found[0], "rows": found[1]}
            else:
                self.gap(f"历史板块对比：{key} 基准日 {target} 无可用数据")
        self.board_history_anchors = anchors


    # ------------------------------------------------------------ 三池（#291）

    def step_zt_pool(self) -> None:
        """三池（涨停/跌停/炸板）：当日概览 + 当日板块分布 + 10 日回溯（T-10..T-1，不含当日）。

        L1–L7：回溯只做今日三池个股的 10 日轨迹；窗口不含当日（L2）；只列窗口内至少
        一次入选的今日个股（L3）；`consecutive_boards` 取同花顺源原值不重算（L4）；
        板块归属只做当日三池个股的申万一级聚合（逐股 point-in-time，L5）；缺池按台账
        detail 的 `partial_error=` 段判「未采集」，该日该池不补 0、计数为可得日下界（L7）。
        """
        day = self.trade_date
        rows = self.zt_pool_today
        if rows is None:
            payload = self.call_ok(
                "query_board_data", {"table": "zt_pool", "trade_date": day}
            )
            rows = list((payload or {}).get("rows") or [])
            self.zt_pool_today = rows
        if not rows:
            self.gap(f"zt_pool 当日无行，三池概览与当日板块分布不可算（{day}）")

        by_pool: dict[str, list[dict]] = {pool: [] for pool in POOL_TYPES}
        for row in rows:
            pool = str(row.get("pool_type") or "")
            if pool in by_pool:
                by_pool[pool].append(row)
        counts = {pool: len(by_pool[pool]) for pool in POOL_TYPES}
        # 当日三池个股去重：代码 → 今日所属池 + 今日 consecutive_boards 原值
        today: dict[str, dict] = {}
        for pool in POOL_TYPES:
            for row in by_pool[pool]:
                code = str(row.get("stock_code") or "")
                if not code:
                    continue
                entry = today.setdefault(
                    code,
                    {
                        "stock_code": code,
                        "stock_name": row.get("stock_name"),
                        "pools": [],
                        "consecutive_boards": None,
                    },
                )
                if pool not in entry["pools"]:
                    entry["pools"].append(pool)
                if pool == "zt":
                    entry["consecutive_boards"] = _consecutive_boards(row)
        for entry in today.values():
            entry["pools"] = [p for p in POOL_TYPES if p in entry["pools"]]

        today_detail = {
            pool: [
                _pool_row_entry(row)
                for row in sorted(by_pool[pool], key=_pool_detail_order(pool))
            ]
            for pool in POOL_TYPES
        }
        distribution, distribution_missing = _consecutive_distribution(by_pool["zt"])
        zb_rate = _zb_rate_pct(counts["zt"], counts["zb"])
        if zb_rate is None:
            self.gap("zt_pool 当日涨停 + 炸板家数为 0，炸板率不可算（报告标「—」）")
        is_st_counts: dict[str, dict[str, int]] = {}
        for pool in POOL_TYPES:
            st = non_st = unknown = 0
            for row in by_pool[pool]:
                flag = _is_st_flag(row)
                if flag is True:
                    st += 1
                elif flag is False:
                    non_st += 1
                else:
                    unknown += 1
            is_st_counts[pool] = {"st": st, "non_st": non_st, "unknown": unknown}
        overview = {
            "counts": counts,
            "total": sum(counts.values()),
            "unique_stocks": len(today),
            "zb_rate_pct": zb_rate,
            "zb_rate_formula": "炸板家数 ÷（涨停家数 + 炸板家数）× 100",
            "consecutive_boards_distribution": distribution,
            "max_consecutive_boards": (
                distribution[0]["consecutive_boards"] if distribution else None
            ),
            "missing_consecutive_boards_rows": distribution_missing,
            "is_st_counts": is_st_counts,
            "st_basis": (
                "ST 只读 zt_pool.is_st 原值（1 是 / 0 否 / null 未知；官方池含 ST）；"
                "不使用 stock_daily_qfq.is_st（2026-12-02 起大面积 NULL），"
                "不新增名称前缀过滤"
            ),
            "registration_basis": (
                "当日三池行数（zt/dt/zb 各自计数）；consecutive_boards 为 null 的涨停行"
                "不计入分布与最高连板（不补 1）；连板梯队与晋级率以 limit_up.close 的"
                "promote 输出为准"
            ),
        }

        # 当日三池个股的申万一级归属（逐股 point-in-time，L5：只做当日，10 日板块矩阵另票）
        for code in sorted(today):
            payload = self.call_ok(
                "query_board_data",
                {"table": "sw_industry_class", "trade_date": day, "code": code},
            )
            if payload is None:
                self.pool_industry_failed.add(code)
                self.gap(f"{code} sw_industry_class 归属查询失败（三池），按归属未确认处理")
                continue
            industry_rows = payload.get("rows") or []
            self.pool_industry[code] = industry_rows[0] if industry_rows else None
        buckets: dict[tuple[str, str], dict] = {}
        unattributed = {pool: 0 for pool in POOL_TYPES}
        unattributed_codes: list[str] = []
        for code, entry in today.items():
            industry = self.pool_industry.get(code) or {}
            if not industry.get("level1_name"):
                unattributed_codes.append(code)
                for pool in entry["pools"]:
                    unattributed[pool] += 1
                continue
            key = (str(industry.get("level1_code") or ""), str(industry["level1_name"]))
            bucket = buckets.setdefault(
                key,
                {
                    "level1_code": industry.get("level1_code"),
                    "level1_name": industry.get("level1_name"),
                    **{pool: 0 for pool in POOL_TYPES},
                    "total": 0,
                },
            )
            for pool in entry["pools"]:
                bucket[pool] += 1
                bucket["total"] += 1
        level1 = sorted(
            buckets.values(),
            key=lambda b: (-b["zt"], -b["total"], str(b["level1_code"])),
        )
        if unattributed_codes:
            self.gap(
                f"三池当日个股申万一级归属未确认 {len(unattributed_codes)} 只："
                f"{', '.join(sorted(unattributed_codes))}"
            )

        # 10 日回溯（L1–L4）：窗口 T-10..T-1（不含当日），只保留今日三池个股的轨迹
        window = self._lookback_trading_days(day, ZT_LOOKBACK_TRADING_DAYS)
        ledger_map = self._zt_pool_ledger_map()
        history: dict[str, dict] = {}
        day_entries: list[dict] = []
        missing_days: list[dict] = []
        for wday in window:
            payload = self.call_ok(
                "query_board_data", {"table": "zt_pool", "trade_date": wday}
            )
            wrows = list((payload or {}).get("rows") or [])
            wcounts = {pool: 0 for pool in POOL_TYPES}
            for row in wrows:
                pool = str(row.get("pool_type") or "")
                if pool not in wcounts:
                    continue
                wcounts[pool] += 1
                code = str(row.get("stock_code") or "")
                if code not in today:  # L3：非今日三池个股不进回溯表
                    continue
                entry = history.setdefault(
                    code,
                    {
                        "zt": 0,
                        "dt": 0,
                        "zb": 0,
                        "max_consecutive_boards": None,
                        "zt_dates": [],
                    },
                )
                entry[pool] += 1
                if pool == "zt":
                    entry["zt_dates"].append(wday)  # 窗口按升序遍历 → 日期串天然升序
                    boards = _consecutive_boards(row)
                    if boards is not None:
                        current = entry["max_consecutive_boards"]
                        entry["max_consecutive_boards"] = (
                            boards if current is None else max(current, boards)
                        )
            ledger_row = ledger_map.get(wday)
            verdicts = {
                pool: _pool_day_verdict(
                    wcounts[pool], sum(wcounts.values()), pool, ledger_row
                )
                for pool in POOL_TYPES
            }
            missing = [
                pool
                for pool in POOL_TYPES
                if verdicts[pool] not in ("就绪", "上游确认无数据")
            ]
            day_entries.append(
                {
                    "trade_date": wday,
                    "counts": wcounts,
                    "verdicts": verdicts,
                    "missing_pools": missing,
                    "ledger": _ledger_summary(ledger_row),
                }
            )
            if missing:
                detail = "；".join(f"{pool}={verdicts[pool]}" for pool in missing)
                missing_days.append(
                    {"trade_date": wday, "pools": missing, "verdicts": verdicts}
                )
                self.gap(
                    f"zt_pool 回溯窗口 {wday} 缺"
                    f"{'/'.join(POOL_LABELS[p] for p in missing)}池（{detail}）——"
                    "该日该池不补 0，回溯次数为可得日下界（L7）"
                )

        lookback_rows = [
            {
                "stock_code": code,
                "stock_name": today[code]["stock_name"],
                "today_pools": today[code]["pools"],
                "today_consecutive_boards": today[code]["consecutive_boards"],
                "zt_count": entry["zt"],
                "dt_count": entry["dt"],
                "zb_count": entry["zb"],
                "max_consecutive_boards": entry["max_consecutive_boards"],
                "zt_dates": entry["zt_dates"],
            }
            for code, entry in history.items()
        ]
        lookback_rows.sort(
            key=lambda r: (
                -r["zt_count"],
                -r["dt_count"],
                -r["zb_count"],
                r["stock_code"],
            )
        )
        self.pool_section = {
            "trade_date": day,
            "overview": overview,
            # 当日池内个股明细（L12）：zt 保留 reason_type/连板/封单额等旧块输入；
            # dt 只有 limit_up_time/limit_up_type（不做连板跌停、不做题材归因）；
            # zb 给 zb_info 原值 + 首封时间（时间分布由 agent 自行排序，不在 runner 聚合）
            "today": today_detail,
            "industry": {
                "level1": level1,
                "top_gainers": [b for b in level1 if b["zt"] > 0][:POOL_INDUSTRY_TOP_N],
                "unattributed": {**unattributed, "total": sum(unattributed.values())},
                "unattributed_codes": sorted(unattributed_codes),
                "query_failed": sorted(self.pool_industry_failed),
                "basis": (
                    "申万成分字典 point-in-time（sw_industry_class，effective_date ≤ "
                    "trade_date），逐股查询；只覆盖当日三池个股，不含 10 日窗口"
                ),
            },
            "lookback": {
                "window": window,
                "window_start": window[0] if window else None,
                "window_end": window[-1] if window else None,
                "excludes_trade_date": True,
                "days": day_entries,
                "missing_days": missing_days,
                "rows": lookback_rows,
                "total_today_stocks": len(today),
                "omitted_count": len(today) - len(lookback_rows),
                "basis": (
                    "窗口内 pool_type 行数（不含当日）；最高连板取 consecutive_boards "
                    "同花顺源原值（无涨停行 → null）；缺池日按可得日下界计数"
                ),
            },
        }

    def _zt_pool_ledger_map(self) -> dict[str, dict]:
        """zt_pool 台账行（trade_date → 该日最新行），回溯窗口缺池归因用（L7）。"""
        ledger = self.call_ok(
            "query_collection_log", {"section": "zt_pool", "limit": 500}
        )
        mapping: dict[str, dict] = {}
        for row in (ledger or {}).get("rows") or []:
            if str(row.get("section") or "zt_pool") != "zt_pool":
                continue
            row_day = str(row.get("trade_date") or "")
            if row_day and row_day not in mapping:  # 完成时间倒序 → 首次即最新
                mapping[row_day] = row
        return mapping

    def _lookback_trading_days(self, end_exclusive: str, count: int) -> list[str]:
        """回溯窗口交易日（T-count..T-1，不含当日，L2，升序）。

        交易日历取九条 `index_daily` 序列日期并集（与第一节同源，零新增查询）；不足
        count 个时按工作日回溯补齐并记 data_gaps（缺池与否仍由台账判定）。
        """
        calendar = [
            day
            for day in _trading_calendar(self.index_rows)
            if day < end_exclusive
        ]
        days = calendar[-count:]
        if len(days) < count:
            self.gap(
                f"指数日历仅 {len(days)} 个交易日早于 {end_exclusive}（目标 {count} 个），"
                "回溯窗口（三池 / 30 日成交额排行）按工作日回溯补齐"
            )
            cursor = shift_date(end_exclusive, -1)
            while len(days) < count:
                if parse_date(cursor).weekday() < 5 and cursor not in days:
                    days.append(cursor)
                cursor = shift_date(cursor, -1)
            days.sort()
        return days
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

    def step_amount_rank(self) -> None:
        """今日前 75 的 30 日上榜次数（#294 M7/M8）：窗口 T-30..T-1（不含当日）逐日调
        `query_amount_rank(trade_date=日, limit=top_n)`（共 30 次），统计今日前 75 各只
        在过去 30 个交易日进入全市场成交额前 75 的天数。排序来源为 `stock_daily_qfq`
        全市场逐日 `amount` 降序重排；#433 起同批响应另带 `market_summary`，缓存为
        断档指标（前 5 日均额与两日广度累计）的日汇总，零额外请求。
        某日无行 → 记 gap，次数为可得日下界（不补 0）。
        """
        day = self.trade_date
        window = self._lookback_trading_days(day, TOP75_30D_TRADING_DAYS)
        names: dict[str, Any] = {}
        counts: dict[str, int] = {}
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            names[code] = row.get("stock_name")
            counts[code] = 0
        missing_days: list[str] = []
        if not counts:
            self.gap("成交额前 75 名单为空，30 日上榜次数不可算（#294 M7）")
        for wday in window:
            payload = self.call_ok(
                "query_amount_rank",
                {"trade_date": wday, "limit": self.top_n},
            )
            if payload is not None:
                self._remember_market_summary(wday, payload)
            rows = (payload or {}).get("rows") or []
            if not rows:
                missing_days.append(wday)
                continue
            day_codes: set[str] = set()
            day_amount = 0.0
            for item in rows:
                code = str(item.get("stock_code") or "")
                if code:
                    day_codes.add(code)
                    day_amount += _as_float(item.get("amount")) or 0.0
                if code in counts:
                    counts[code] += 1
            self.top75_membership_by_day[wday] = day_codes
            self.top75_amount_by_day[wday] = day_amount
        if missing_days:
            self.gap(
                f"query_amount_rank 在 30 日窗口缺 {len(missing_days)} 个交易日"
                f"（{', '.join(sorted(missing_days))}）：30 日上榜次数为可得日下界"
            )
        self.top75_30d_meta = {
            "window": window,
            "window_start": window[0] if window else None,
            "window_end": window[-1] if window else None,
            "excludes_trade_date": True,
            "missing_days": sorted(missing_days),
            "query_count": len(window),
        }
        self.top75_30d_rank = [
            {
                "code": code,
                "stock_name": names.get(code),
                "days": days,
            }
            for code, days in sorted(
                counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]

    def step_minute60(self) -> None:
        """60 分钟线三层消费（Spec #431 T13；只读 MCP，零外部取数）。

        三层独立就绪/降级：指数层（9 指数）、全市场个股聚合层、窄池逐股明细层
        （成交额前 75，核心池 100% 才出明细）。未就绪只记固定四标签 data_gaps，
        正文照抄台账；midday 午市不取 60m。
        """
        if self.mode != "close":
            self.minute60 = {
                "status": "skipped",
                "scope": "index+market+top75",
                "ready": False,
                "covered_symbols": 0,
                "missing_symbols": 0,
                "suspended_exempt": 0,
                "gap_tags": [],
                "data_gaps": [],
                "reason": "midday 午市不做 60m 消费（ADR 0036；零 MCP 请求）",
                "layers": {},
                "timeline": {},
                "note": MINUTE60_NOTE,
            }
            return
        target = self.trade_date
        if target < MINUTE60_WINDOW_START:
            tags = ["minute60_not_backfilled", "minute60_layer_not_ready"]
            for tag in tags:
                self.gap(tag)
            self.minute60 = {
                "status": "not_applicable",
                "scope": "index+market+top75",
                "ready": False,
                "covered_symbols": 0,
                "missing_symbols": 0,
                "suspended_exempt": 0,
                "gap_tags": tags,
                "data_gaps": tags,
                "layers": {},
                "timeline": {},
                "note": f"目标日 {target} 早于 60m 窗口下界 {MINUTE60_WINDOW_START}；" + MINUTE60_NOTE,
            }
            return

        prior_days = self._lookback_trading_days(target, MINUTE60_PRIOR_TRADING_DAYS)
        start = prior_days[0] if prior_days else target

        def _ordered_tags(tags: set[str]) -> list[str]:
            return [tag for tag in MINUTE60_GAP_TAGS if tag in tags]

        # ① 指数层：9 大指数，独立就绪
        index_details: list[dict] = []
        index_metrics: dict[str, dict] = {}
        index_missing: list[str] = []
        index_sources: dict[str, list[str]] = {}
        index_gaps: set[str] = set()
        for code in MAJOR_INDICES:
            payload = self.call(
                "query_index_minute60",
                {"index_code": code, "start": start, "end": target, "limit": 1000},
            )
            ready = False
            day_info: dict = {}
            source: list[str] = []
            amount_missing = False
            metrics = None
            if payload.get("status") == "ok":
                readiness = payload.get("readiness") or {}
                day_info = (readiness.get("days") or {}).get(target) or {}
                ready = bool(day_info.get("ready"))
                raw_source = day_info.get("source")
                if isinstance(raw_source, list):
                    source = sorted(str(item) for item in raw_source if item)
                elif raw_source:
                    source = [str(raw_source)]
                amount_missing = bool(day_info.get("amount_missing"))
                rows_by_day = _minute60_rows_by_day(payload.get("rows") or [])
                daily_row = _index_daily_row(self.index_rows.get(code), target)
                metrics = _minute60_metrics(
                    rows_by_day, target, daily_row, prior_days
                )
                if metrics is not None and ready:
                    index_metrics[code] = metrics
                if not ready:
                    if int(day_info.get("bar_count") or 0) == 0:
                        index_gaps.add("minute60_day_missing")
                    else:
                        index_gaps.add("minute60_incomplete")
            else:
                index_gaps.add("minute60_incomplete")
            if ready:
                index_sources[code] = source
            else:
                index_missing.append(code)
            index_details.append({
                "index_code": code,
                "ready": ready,
                "source": source,
                "amount_missing": amount_missing,
                "metrics": metrics,
                "bar_count": int(day_info.get("bar_count") or 0),
                "missing_bar_times": day_info.get("missing_bar_times") or [],
                "issues": day_info.get("issues") or [],
            })
        index_covered = len(MAJOR_INDICES) - len(index_missing)
        index_ready = index_covered == len(MAJOR_INDICES)
        if not index_ready:
            index_gaps.add("minute60_layer_not_ready")
        index_layer = {
            "scope": "index",
            "ready": index_ready,
            "covered_symbols": index_covered,
            "missing_symbols": len(index_missing),
            "missing_codes": index_missing,
            "suspended_exempt": 0,
            "indices": index_details,
            "metrics": index_metrics,
            "sources": index_sources,
            "data_gaps": _ordered_tags(index_gaps),
        }

        # ② 全市场个股聚合层：服务端聚合，不拉全市场分钟行
        market_payload = self.call(
            "query_minute60_qfq",
            {"aggregate": "market", "trade_date": target},
        )
        market_gaps: set[str] = set()
        if market_payload.get("status") == "ok":
            market_readiness = market_payload.get("readiness") or {}
            market_ready = bool(market_readiness.get("ready"))
            market_covered = int(market_readiness.get("covered_symbols") or 0)
            market_missing = int(market_readiness.get("missing_symbols") or 0)
            market_suspended = int(market_readiness.get("suspended_exempt") or 0)
            market_metrics = market_payload.get("metrics") or {}
            for tag in market_payload.get("data_gaps") or []:
                if tag in MINUTE60_GAP_TAGS:
                    market_gaps.add(tag)
            if not market_ready:
                market_gaps.add("minute60_layer_not_ready")
            market_layer = {
                "scope": "market",
                "ready": market_ready,
                "covered_symbols": market_covered,
                "missing_symbols": market_missing,
                "suspended_exempt": market_suspended,
                "coverage_ratio": market_readiness.get("coverage_ratio"),
                "threshold": market_readiness.get("threshold"),
                "threshold_note": market_readiness.get("threshold_note"),
                "pending_symbols": market_readiness.get("pending_symbols", 0),
                "pending_reasons": market_readiness.get("pending_reasons", []),
                "metrics": market_metrics,
                "metric_basis": market_payload.get("metric_basis") or {},
                "data_gaps": _ordered_tags(market_gaps),
            }
        else:
            market_ready = False
            market_covered = 0
            market_missing = 0
            market_suspended = 0
            market_gaps.update(
                {"minute60_incomplete", "minute60_layer_not_ready"}
            )
            market_layer = {
                "scope": "market",
                "ready": False,
                "covered_symbols": 0,
                "missing_symbols": 0,
                "suspended_exempt": 0,
                "metrics": {},
                "data_gaps": _ordered_tags(market_gaps),
            }

        # ③ 窄池逐股明细层（成交额前 75，核心池 100% 才出明细）
        top_codes = [
            str(row.get("stock_code"))
            for row in self.top_rows
            if row.get("stock_code")
        ]
        top_rows: list[dict] = []
        top_missing: list[str] = []
        top_suspended = 0
        top_gaps: set[str] = set()
        for code in top_codes:
            payload = self.call(
                "query_minute60_qfq",
                {"stock_code": code, "start": start, "end": target, "limit": 1000},
            )
            ready = False
            day_info: dict = {}
            metrics = None
            source: list[str] = []
            amount_missing = False
            suspended_exempt = False
            if payload.get("status") == "ok":
                readiness = payload.get("readiness") or {}
                day_info = (readiness.get("days") or {}).get(target) or {}
                ready = bool(day_info.get("ready"))
                suspended_exempt = bool(day_info.get("suspended_exempt"))
                if suspended_exempt:
                    top_suspended += 1
                    ready = True
                rows_by_day = _minute60_rows_by_day(payload.get("rows") or [])
                target_bars = rows_by_day.get(target) or []
                source = sorted({
                    str(row.get("source"))
                    for row in target_bars
                    if row.get("source")
                })
                amount_missing = bool(target_bars) and all(
                    row.get("amount") is None for row in target_bars
                )
                daily_rows = self.daily.get(code) or []
                daily_row = next(
                    (r for r in daily_rows if str(r.get("trade_date")) == target),
                    None,
                )
                if not suspended_exempt:
                    metrics = _minute60_metrics(
                        rows_by_day, target, daily_row, prior_days
                    )
                if not ready:
                    if int(day_info.get("bar_count") or 0) == 0:
                        top_gaps.add("minute60_day_missing")
                    else:
                        top_gaps.add("minute60_incomplete")
            else:
                top_gaps.add("minute60_incomplete")
            if ready:
                top_rows.append({
                    "stock_code": code,
                    "ready": True,
                    "suspended_exempt": suspended_exempt,
                    "source": source,
                    "amount_missing": amount_missing,
                    "metrics": metrics,
                })
            else:
                top_missing.append(code)
        top_expected = TOP_N
        top_ready = bool(
            top_codes
            and len(top_codes) >= top_expected
            and len(top_rows) == len(top_codes)
        )
        if not top_ready:
            top_gaps.add("minute60_layer_not_ready")
            if not top_codes:
                top_gaps.add("minute60_not_backfilled")
        top_layer = {
            "scope": "top75",
            "ready": top_ready,
            "covered_symbols": len(top_rows),
            "missing_symbols": len(top_missing),
            "missing_codes": top_missing,
            "suspended_exempt": top_suspended,
            "core_pool_expected": top_expected,
            "core_pool_complete": bool(top_codes and len(top_codes) >= top_expected),
            "detail": top_rows if top_ready else [],
            "data_gaps": _ordered_tags(top_gaps),
        }

        timeline = self._minute60_timeline(
            index_layer, top_rows, top_codes, top_ready
        )
        gaps = index_gaps | market_gaps | top_gaps
        all_ready = index_ready and market_ready and top_ready
        gap_tags = _ordered_tags(gaps)
        for tag in gap_tags:
            self.gap(tag)
        covered_total = index_covered + market_covered + len(top_rows)
        missing_total = len(index_missing) + market_missing + len(top_missing)
        self.minute60 = {
            "status": "ok" if all_ready else "degraded",
            "scope": "index+market+top75",
            "ready": all_ready,
            "covered_symbols": covered_total,
            "missing_symbols": missing_total,
            "suspended_exempt": market_suspended + top_suspended,
            "gap_tags": gap_tags,
            "data_gaps": gap_tags,
            "layers": {
                "index": index_layer,
                "market": market_layer,
                "top75": top_layer,
            },
            "timeline": timeline,
            "note": MINUTE60_NOTE,
        }

    def _minute60_timeline(
        self,
        index_layer: dict,
        top_rows: list[dict],
        top_codes: list[str],
        top_ready: bool,
    ) -> dict:
        """指数层 + 前75已就绪子集的 4 时段时序摘要（仅 close，partial 显式披露）。"""
        index_items = [
            item
            for item in (index_layer.get("indices") or [])
            if isinstance(item.get("metrics"), dict)
        ]
        top_items = [
            item
            for item in top_rows
            if isinstance(item.get("metrics"), dict)
        ]
        period_defs = (
            ("first_hour_return", "09:30-10:30"),
            ("return_1030_1130", "10:30-11:30"),
            ("return_1130_1400", "11:30-14:00"),
            ("return_1400_1500", "14:00-15:00"),
        )
        periods: list[dict] = []
        for key, label in period_defs:
            i_vals = [
                _as_float((item.get("metrics") or {}).get(key))
                for item in index_items
            ]
            i_vals = [v for v in i_vals if v is not None]
            t_vals = [
                _as_float((item.get("metrics") or {}).get(key))
                for item in top_items
            ]
            t_vals = [v for v in t_vals if v is not None]
            periods.append(
                {
                    "period": label,
                    "index_avg_pct": (
                        round(statistics.mean(i_vals) * 100, 4) if i_vals else None
                    ),
                    "index_up_count": sum(1 for v in i_vals if v > 0),
                    "index_covered": len(i_vals),
                    "focus_avg_pct": (
                        round(statistics.mean(t_vals) * 100, 4) if t_vals else None
                    ),
                    "focus_up_count": sum(1 for v in t_vals if v > 0),
                    "focus_covered": len(t_vals),
                }
            )
        tail_vals = [
            _as_float((item.get("metrics") or {}).get("tail_volume_ratio"))
            for item in top_items
        ]
        tail_vals = [v for v in tail_vals if v is not None]
        expected = len(top_codes)
        covered = len(top_items)
        ratio = round(covered / expected, 4) if expected else 0.0
        low_coverage = bool(expected and covered < expected * 0.5)
        return {
            "basis": (
                "指数层为9大指数60m；焦点池为成交额前75中60m已就绪子集；"
                "partial/low_coverage 时仅作方向参考，不代表全市场"
            ),
            "focus_pool": {
                "expected": expected,
                "covered": covered,
                "coverage_ratio": ratio,
                "partial": bool(covered < expected),
                "all_ready": bool(top_ready),
                "low_coverage": low_coverage,
            },
            "periods": periods,
            "tail_volume_ratio_avg": (
                round(statistics.mean(tail_vals), 6) if tail_vals else None
            ),
            "focus_covered_for_tail": len(tail_vals),
            "note": (
                "仅描述T日4时段路径；焦点池为覆盖子集，partial/low_coverage "
                "不得称为全市场；不得用单根或尾盘60m预测次日涨跌或作买点"
            ),
        }

    def step_indicators(self) -> None:
        self._index_metrics()
        self._index_corr()
        self._market_vol_price()
        self._top_metrics()
        self._top75_52w()
        self._board_chg()
        self._board_rotation()
        self._board_rs()
        # #433 本地消费派生（全部进程内计算，零新增 MCP 请求）
        self._finalize_market_daily()
        self._drawdown_indicators()
        self._board_crash_probe()
        self._technical_states()
        # v5.1 归因增强（全部复用已取数据，零新增 MCP 请求）
        self._top75_flow()
        self._top75_atr_risk()
        self._hot_boards()
        self._board_history_compare()
        self._board_linkage()

    # ------------------------------------------------------------ 周线标签 / 财报（#439）

    def step_weekly_labels(self) -> None:
        if self.mode != "close":
            self.weekly_labels = {
                "status": "skipped",
                "reason": "midday 午市不做周线标签消费（ADR 0035 close 模式口径）",
                "role": "结构成色与风控阈值（不作下周涨跌择时器）",
                "declaration": WEEKLY_LABEL_DECLARATION,
                "basis": WEEKLY_LABEL_BASIS,
                "old_basis_retired": WEEKLY_OLD_BASIS_RETIRED,
                "thresholds": {
                    "bias10_warn_pct": WEEKLY_BIAS_WARN_PCT,
                    "bias10_no_chase_pct": WEEKLY_BIAS_NO_CHASE_PCT,
                    "bias10_high_risk_pct": WEEKLY_BIAS_HIGH_RISK_PCT,
                },
                "rows": [],
            }
            return
        self.weekly_labels = self._collect_weekly_labels()

    def _weekly_empty_entry(self, row: dict, status: str) -> dict:
        return {
            "stock_code": str(row.get("stock_code") or ""),
            "stock_name": row.get("stock_name"),
            **_weekly_empty_labels(status),
        }

    def _collect_weekly_labels(self) -> dict:
        """周线四项标签（ADR 0035 §5）：只经 MCP `query_weekly_qfq` 只读消费。"""
        day = self.trade_date
        block: dict[str, Any] = {
            "status": "ok",
            "role": "结构成色与风控阈值（不作下周涨跌择时器）",
            "declaration": WEEKLY_LABEL_DECLARATION,
            "basis": WEEKLY_LABEL_BASIS,
            "old_basis_retired": WEEKLY_OLD_BASIS_RETIRED,
            "source": (
                "query_weekly_qfq（MCP 只读；不直查 SQL、不重算/改写 stock_weekly_qfq）"
            ),
            "as_of_trade_date": day,
            "min_canonical_rows": WEEKLY_MIN_CANONICAL_ROWS,
            "thresholds": {
                "bias10_warn_pct": WEEKLY_BIAS_WARN_PCT,
                "bias10_no_chase_pct": WEEKLY_BIAS_NO_CHASE_PCT,
                "bias10_high_risk_pct": WEEKLY_BIAS_HIGH_RISK_PCT,
            },
            "ma_windows": {
                "short": WEEKLY_MA_SHORT,
                "long": WEEKLY_MA_LONG,
                "slope_weeks": WEEKLY_MA_SLOPE_WEEKS,
                "ret_weeks": WEEKLY_RET_WEEKS,
            },
            "canonical_week_basis": {
                "min_rows": WEEKLY_MIN_CANONICAL_ROWS,
                "rule": (
                    "按 ISO 周分组，取当周 stock_weekly_qfq 行数 ≥ "
                    f"{WEEKLY_MIN_CANONICAL_ROWS} 的最后一个交易日作为规范周末日"
                ),
                "missing_week_policy": "缺周不插值、不生成占位行；非规范周不参与任何周线标签",
            },
            "canonical_weeks": {
                "count": 0,
                "first_trade_date": None,
                "last_trade_date": None,
                "last_iso_year": None,
                "last_iso_week": None,
            },
            "excluded_weeks": [],
            "rows": [],
        }
        top_rows = list(self.top_rows or [])
        breadth = self.call_ok(
            "query_weekly_qfq",
            {
                "aggregate": "breadth",
                "end": day,
                "limit": WEEKLY_HISTORY_LIMIT,
            },
        )
        if breadth is None:
            block["status"] = "degraded"
            self.gap(
                "周线标签：query_weekly_qfq(aggregate='breadth') 规范周末日聚合不可用，"
                "全部标签留 null（不阻断核心复盘）"
            )
            block["rows"] = [
                self._weekly_empty_entry(row, "weekly_basis_unavailable")
                for row in top_rows
            ]
            return block
        basis_raw = breadth.get("canonical_week_basis")
        if isinstance(basis_raw, dict):
            if basis_raw.get("min_rows") is not None:
                block["canonical_week_basis"]["min_rows"] = int(
                    basis_raw.get("min_rows") or WEEKLY_MIN_CANONICAL_ROWS
                )
            if basis_raw.get("rule"):
                block["canonical_week_basis"]["rule"] = basis_raw["rule"]
            if basis_raw.get("missing_week_policy"):
                block["canonical_week_basis"]["missing_week_policy"] = basis_raw[
                    "missing_week_policy"
                ]
        canonical: list[dict] = []
        for item in breadth.get("weeks") or []:
            if not isinstance(item, dict):
                continue
            try:
                canonical.append(
                    {
                        "iso_year": int(item["iso_year"]),
                        "iso_week": int(item["iso_week"]),
                        "trade_date": str(item["trade_date"]),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        canonical.sort(
            key=lambda item: (
                item["iso_year"],
                item["iso_week"],
                item["trade_date"],
            )
        )
        canonical_keys = {
            (item["iso_year"], item["iso_week"]) for item in canonical
        }
        excluded: list[dict] = []
        for item in breadth.get("excluded_weeks") or []:
            if not isinstance(item, dict):
                continue
            try:
                excluded.append(
                    {
                        "iso_year": int(item["iso_year"]),
                        "iso_week": int(item["iso_week"]),
                        "last_trade_date": str(item["last_trade_date"]),
                        "week_rows": int(item["week_rows"]),
                        "reason": str(item.get("reason") or "week_rows_below_min"),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        block["excluded_weeks"] = excluded
        if excluded:
            labels = [
                f"{item['iso_year']}-W{item['iso_week']:02d}"
                f"({item['last_trade_date']},rows={item['week_rows']})"
                for item in excluded
            ]
            self.gap(
                f"周线标签：规范周末日排除 {len(excluded)} 个非规范周"
                f"（当周行数 < {WEEKLY_MIN_CANONICAL_ROWS}，不参与任何周线标签、不插值）："
                + ", ".join(labels)
            )
        if not canonical:
            block["status"] = "degraded"
            self.gap(
                "周线标签：所选范围内无规范周末日（缺周不插值）；标签留 null、不阻断核心复盘"
            )
            block["rows"] = [
                self._weekly_empty_entry(row, "no_canonical_weeks")
                for row in top_rows
            ]
            return block
        last_week = canonical[-1]
        block["canonical_weeks"] = {
            "count": len(canonical),
            "first_trade_date": canonical[0]["trade_date"],
            "last_trade_date": last_week["trade_date"],
            "last_iso_year": last_week["iso_year"],
            "last_iso_week": last_week["iso_week"],
            "history_limit": WEEKLY_HISTORY_LIMIT,
        }
        rows_out: list[dict] = []
        for row in top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            payload = self.call_ok(
                "query_weekly_qfq",
                {
                    "stock_code": code,
                    "end": day,
                    "limit": WEEKLY_HISTORY_LIMIT,
                },
            )
            if payload is None:
                self.gap(
                    f"周线标签：{code} query_weekly_qfq 失败，标签留 null 并按数据缺口"
                    "披露（不阻断核心复盘）"
                )
                rows_out.append(self._weekly_empty_entry(row, "error"))
                continue
            raw_rows = payload.get("rows") or []
            if not raw_rows:
                self.gap(
                    f"周线标签：{code} 周线空结果（count=0），标签留 null、不插值"
                    "（不阻断核心复盘）"
                )
                rows_out.append(self._weekly_empty_entry(row, "no_data"))
                continue
            close_by_iso: dict[tuple[int, int], float] = {}
            for item in raw_rows:
                if not isinstance(item, dict):
                    continue
                td = str(item.get("trade_date") or "")
                if not td or td > day:
                    continue
                try:
                    parsed = parse_date(td)
                except ValueError:
                    continue
                iso = parsed.isocalendar()
                key = (int(iso[0]), int(iso[1]))
                if key not in canonical_keys:
                    continue  # 非规范周行不参与任何周线标签
                close = _as_float(item.get("close"))
                if close is None:
                    continue
                if key not in close_by_iso:
                    close_by_iso[key] = close
            labels = _weekly_labels_from_canonical(canonical, close_by_iso)
            entry = {"stock_code": code, "stock_name": row.get("stock_name"), **labels}
            missing = labels.get("missing_weeks") or []
            if missing:
                self.gap(
                    f"周线标签：{code} 规范周缺周 {', '.join(missing)}"
                    "（不插值，相关 MA/标签留 null）"
                )
            rows_out.append(entry)
        block["rows"] = rows_out
        return block

    def step_financials(self) -> None:
        if self.mode != "close":
            self.financials = {
                "status": "skipped",
                "reason": "midday 午市不做财报消费（ADR 0035 close 模式口径）",
                "role": FINANCIALS_DECLARATION,
                "declaration": FINANCIALS_DECLARATION,
                "amount_unit": FINANCIALS_AMOUNT_UNIT,
                "basis": dict(FINANCIALS_BASIS),
                "rows": [],
            }
            return
        self.financials = self._collect_financials()

    def _financial_pit_basis(self, source: dict | None, day: str) -> dict:
        """PIT 声明：只用服务端声明的法定披露截止日保守近似；report_date_ms 不可信。"""
        out = dict(FINANCIALS_PIT_FALLBACK)
        if isinstance(source, dict):
            for key in (
                "rule",
                "declaration",
                "as_of_date",
            ):
                if source.get(key) is not None:
                    out[key] = source[key]
        out["applied"] = True
        out["as_of_date"] = out.get("as_of_date") or day
        out["report_date_ms_trusted"] = False
        out["report_date_ms_used"] = False
        return out

    def _collect_financials(self) -> dict:
        """财报排雷/一致预期兑现门槛（ADR 0035 §8）：只经 MCP `query_financials`。"""
        day = self.trade_date
        block: dict[str, Any] = {
            "status": "ok",
            "role": FINANCIALS_DECLARATION,
            "declaration": FINANCIALS_DECLARATION,
            "source": (
                "query_financials（MCP 只读；不直查 SQL、不触发上游、不换算金额单位）"
            ),
            "as_of_trade_date": day,
            "amount_unit": FINANCIALS_AMOUNT_UNIT,
            "basis": dict(FINANCIALS_BASIS),
            "series_basis": {},
            "pit_basis": self._financial_pit_basis(None, day),
            "rows": [],
        }
        top_rows = list(self.top_rows or [])
        if not top_rows:
            block["status"] = "degraded"
            self.gap("财报消费：前 75 名单为空，财报字段留 null（不阻断核心复盘）")
            return block
        rows_out: list[dict] = []
        pit_source: dict | None = None
        series_source: dict | None = None
        for row in top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            name = row.get("stock_name")
            payload = self.call_ok(
                "query_financials",
                {
                    "stock_code": code,
                    "statement": "income",
                    "as_of_date": day,
                    "limit": FINANCIALS_LIMIT,
                },
            )
            if payload is None:
                self.gap(
                    f"财报消费：{code} query_financials 失败，空字段并披露"
                    "（不阻断核心复盘、不伪造）"
                )
                entry = _financial_entry_base(code, name, "error")
                entry["risk_flags"].append("财报查询失败（空字段披露，不伪造）")
                rows_out.append(entry)
                continue
            if pit_source is None and isinstance(payload.get("pit_basis"), dict):
                pit_source = payload["pit_basis"]
            if series_source is None and isinstance(payload.get("basis"), dict):
                series_source = payload["basis"]
            statements = payload.get("statements")
            statements = statements if isinstance(statements, dict) else {}
            income = statements.get("income")
            income = income if isinstance(income, dict) else {}
            annual_block = income.get("annual")
            annual_block = annual_block if isinstance(annual_block, dict) else {}
            quarterly_block = income.get("quarterly")
            quarterly_block = (
                quarterly_block if isinstance(quarterly_block, dict) else {}
            )
            annual_rows = [
                item
                for item in (annual_block.get("rows") or [])
                if isinstance(item, dict)
            ]
            # 固定 quarterly 取 Q1–Q3 单季（服务端已差分；此处再约束季度范围）
            quarterly_rows = [
                item
                for item in (quarterly_block.get("rows") or [])
                if isinstance(item, dict)
                and str(item.get("fiscal_quarter") or "") in FINANCIALS_QUARTERS
            ]
            server_gaps = [
                gap for gap in (income.get("data_gaps") or []) if isinstance(gap, dict)
            ]
            latest_annual = _latest_period_row(annual_rows)
            latest_quarter = _latest_period_row(quarterly_rows)
            entry = _financial_entry_base(code, name, "ok")
            entry["amount_unit"] = (
                payload.get("amount_unit") or FINANCIALS_AMOUNT_UNIT
            )
            entry["as_of_date"] = payload.get("as_of_date") or day
            entry["data_gaps"] = server_gaps
            entry["deduped_report_periods"] = list(
                annual_block.get("deduped_report_periods") or []
            )
            if latest_annual is not None:
                entry["annual"] = _fin_selected_row(latest_annual)
            if latest_quarter is not None:
                entry["quarterly"] = _fin_selected_row(latest_quarter, quarterly=True)
            if not annual_rows and not quarterly_rows:
                entry["status"] = "no_data"
            if latest_annual is None:
                self.gap(f"财报消费：{code} 无年度 FY 行（缺行披露，不伪造）")
                entry["risk_flags"].append("缺年度 FY 行（空字段不伪造）")
            if latest_quarter is None:
                self.gap(f"财报消费：{code} 无单季 Q1–Q3 行（缺季披露，不伪造）")
                entry["risk_flags"].append("缺单季 Q1–Q3 行（空字段不伪造）")
            if server_gaps:
                kinds = sorted(
                    {
                        str(gap.get("kind"))
                        for gap in server_gaps
                        if gap.get("kind")
                    }
                )
                self.gap(
                    f"财报消费：{code} 服务端披露缺口 {', '.join(kinds)}"
                    "（字段留 null 不伪造）"
                )
            if (
                latest_quarter is not None
                and latest_quarter.get("basis") == "missing_prior_cumulative"
            ):
                entry["risk_flags"].append("单季差分基期缺失（null 不伪造）")
            # 银行判定：申万一级 industry 归属（point-in-time，非银才计算毛利率/研发强度）
            industry = self.industry.get(code)
            industry = industry if isinstance(industry, dict) else {}
            is_bank: bool | None
            if industry:
                level1_code = str(industry.get("level1_code") or "")
                level1_name = str(industry.get("level1_name") or "")
                is_bank = level1_code == "480000" or "银行" in level1_name
            else:
                is_bank = None
            if is_bank is True:
                entry["bank_excluded"] = True
                entry["margin_note"] = (
                    "银行：operating_costs/研发 100% NULL，"
                    "毛利率/研发强度只算非银、不计算不补零"
                )
            else:
                entry["bank_excluded"] = False if is_bank is False else None
                if latest_quarter is None:
                    entry["gross_margin_pct"] = None
                    entry["rd_intensity_pct"] = None
                else:
                    oi = _as_float(latest_quarter.get("operating_income"))
                    oc = _as_float(latest_quarter.get("operating_costs"))
                    rd = _as_float(
                        latest_quarter.get("research_and_development_expenses")
                    )
                    entry["margin_basis_period"] = latest_quarter.get("report_period")
                    if oi is not None and oi != 0 and oc is not None:
                        entry["gross_margin_pct"] = round(
                            (oi - oc) / oi * 100, 4
                        )
                    else:
                        entry["gross_margin_pct"] = None
                        if is_bank is False:
                            entry["risk_flags"].append(
                                "非银营业成本缺失（null 不补零）"
                            )
                            self.gap(
                                f"财报消费：{code} 非银营业成本/营收缺失，"
                                "毛利率留 null（不补零）"
                            )
                        else:
                            entry["margin_note"] = (
                                "行业归属未确认或营业成本/营收缺失，"
                                "毛利率留 null（不补零）"
                            )
                    if oi is not None and oi != 0 and rd is not None:
                        entry["rd_intensity_pct"] = round(rd / oi * 100, 4)
                    else:
                        entry["rd_intensity_pct"] = None
                        if is_bank is False:
                            entry["risk_flags"].append(
                                "非银研发费用缺失（null 不补零）"
                            )
                            self.gap(
                                f"财报消费：{code} 非银研发费用缺失，"
                                "研发强度留 null（不补零）"
                            )
                        elif is_bank is None:
                            entry["margin_note"] = (
                                "行业归属未确认且研发费用缺失，"
                                "研发强度留 null（不补零）"
                            )
            quarterly_net = _as_float(
                (entry.get("quarterly") or {}).get("net_profit")
            )
            annual_net = _as_float((entry.get("annual") or {}).get("net_profit"))
            if quarterly_net is not None and quarterly_net < 0:
                entry["risk_flags"].append("最新单季净利润为负（排雷）")
            if annual_net is not None and annual_net < 0:
                entry["risk_flags"].append("最新年报净利润为负（排雷）")
            rows_out.append(entry)
        if isinstance(series_source, dict):
            block["series_basis"] = dict(series_source)
        block["pit_basis"] = self._financial_pit_basis(pit_source, day)
        if pit_source is None:
            self.gap(
                "财报消费：未取得服务端 PIT 声明，使用本地保守声明"
                "（仅法定披露截止日近似、report_date_ms 不可信）"
            )
        block["rows"] = rows_out
        return block

    # ------------------------------------------------------------ 海外收盘锚点（#441）

    def step_overseas_anchors(self) -> None:
        if self.mode != "close":
            self.overseas_anchors = {
                "status": "skipped",
                "reason": (
                    "midday 午市不做海外收盘锚点消费（ADR 0038 close 模式口径；零 MCP 请求）"
                ),
                "role": OVERSEAS_ROLE,
                "declaration": OVERSEAS_DECLARATION,
                "basis": OVERSEAS_BASIS,
                "source": OVERSEAS_SOURCE,
                "non_core": True,
                "overnight_scoring": False,
                "body_anchor_codes": list(OVERSEAS_ANCHORS),
                "non_anchor_policy": OVERSEAS_NON_ANCHOR_POLICY,
                "latest_trade_date": None,
                "is_latest_expected": None,
                "is_latest_expected_label": "—",
                "lag_note": None,
                "date_basis": None,
                "calendar_disclosure": OVERSEAS_CALENDAR_DISCLOSURE,
                "rows": [],
                "missing_codes": [],
                "error": None,
                "data_gaps": [],
            }
            return
        self.overseas_anchors = self._collect_overseas_anchors()

    def _collect_overseas_anchors(self) -> dict:
        """海外收盘 4 锚点（ADR 0038）：只经 MCP `query_overseas_daily` 只读消费。"""
        block: dict[str, Any] = {
            "status": "ok",
            "role": OVERSEAS_ROLE,
            "declaration": OVERSEAS_DECLARATION,
            "basis": OVERSEAS_BASIS,
            "source": OVERSEAS_SOURCE,
            "non_core": True,
            "overnight_scoring": False,
            "body_anchor_codes": list(OVERSEAS_ANCHORS),
            "non_anchor_policy": OVERSEAS_NON_ANCHOR_POLICY,
            "latest_trade_date": None,
            "is_latest_expected": None,
            "is_latest_expected_label": "—",
            "lag_note": None,
            "date_basis": None,
            "calendar_disclosure": OVERSEAS_CALENDAR_DISCLOSURE,
            "rows": [_overseas_empty_row(code) for code in OVERSEAS_ANCHORS],
            "missing_codes": list(OVERSEAS_ANCHORS),
            "error": None,
            "data_gaps": [],
        }
        gaps: list[str] = block["data_gaps"]

        def add_gap(message: str) -> None:
            gaps.append(message)
            self.gap(message)

        payload = self.call(
            "query_overseas_daily",
            {
                "codes": list(OVERSEAS_ANCHORS),
                "limit": OVERSEAS_ANCHOR_LIMIT,
            },
        )
        if payload.get("status") != "ok":
            error = str(
                payload.get("error") or payload.get("status") or "无错误信息"
            )[:200]
            block["status"] = "degraded"
            block["error"] = error
            block["lag_note"] = (
                "query_overseas_daily 不可用，4 锚点缺失（不伪造；"
                "不视作已确认的昨夜新收盘）"
            )
            add_gap(
                "海外收盘锚点：query_overseas_daily 不可用"
                f"（status={payload.get('status')}）：{error}；"
                "4 锚点缺失只记 data_gaps/披露、不阻断核心复盘（不补采、不换源、不伪造）"
            )
            return block
        raw_rows = [
            row
            for row in (payload.get("rows") or [])
            if isinstance(row, dict)
        ]
        latest_by_code: dict[str, dict] = {}
        for row in raw_rows:
            code = str(row.get("instrument_code") or "").strip().upper()
            if code not in OVERSEAS_ANCHORS:
                continue  # 严格过滤：其余 19 只不进正文默认表/汇总锚点
            trade_date = str(row.get("trade_date") or "")
            if not trade_date:
                continue
            prev = latest_by_code.get(code)
            if prev is None or trade_date > str(prev.get("trade_date") or ""):
                latest_by_code[code] = row
        rows_out: list[dict] = []
        missing: list[str] = []
        for code in OVERSEAS_ANCHORS:
            row = latest_by_code.get(code)
            if row is None:
                missing.append(code)
                rows_out.append(_overseas_empty_row(code))
            else:
                rows_out.append(_overseas_row_entry(code, row))
        block["rows"] = rows_out
        block["missing_codes"] = missing
        latest = payload.get("latest_trade_date")
        block["latest_trade_date"] = (
            str(latest) if latest is not None else None
        )
        expected = payload.get("is_latest_expected")
        if expected is not None and not isinstance(expected, bool):
            expected = None
        block["is_latest_expected"] = expected
        block["is_latest_expected_label"] = _overseas_latest_label(expected)
        lag_note = payload.get("lag_note")
        block["lag_note"] = (
            str(lag_note)
            if lag_note
            else "库内响应未提供 lag_note（待确认；保守不视为已确认的昨夜新收盘）"
        )
        date_basis = payload.get("date_basis")
        if isinstance(date_basis, dict):
            block["date_basis"] = date_basis
        if not raw_rows or not latest_by_code:
            block["status"] = "degraded"
            add_gap(
                "海外收盘锚点：query_overseas_daily 空结果（count=0，4 锚点无行）；"
                f"时点/滞后：{block['lag_note']}（不猜测最近交易日、不把旧行当"
                "昨夜新收盘；不阻断核心复盘、不补采）"
            )
            return block
        if missing:
            block["status"] = "degraded"
            add_gap(
                f"海外收盘锚点：锚点缺失 {', '.join(missing)}（无行不伪造）；"
                "缺失只记披露、不阻断核心复盘（其余锚点照常展示）"
            )
        if expected is not True:
            if expected is False:
                add_gap(
                    f"海外收盘锚点：最新美股交易日 {block['latest_trade_date'] or '—'} "
                    f"非最新/旧数据滞后（is_latest_expected=false）；{block['lag_note']}"
                    "（不当作昨夜新收盘；不阻断核心复盘）"
                )
            else:
                add_gap(
                    f"海外收盘锚点：最新美股交易日 {block['latest_trade_date'] or '—'} "
                    "是否昨夜新收盘待确认（is_latest_expected=null，可能休市/提前收盘/"
                    f"采集滞后）；{block['lag_note']}"
                    "（不视为已确认的昨夜新收盘；不阻断核心复盘）"
                )
        return block

    # ------------------------------------------------------------ 妙想增强槽位（#444）

    def _mx_ledger(
        self, section: str, day: str, add_gap: Callable[[str], None]
    ) -> tuple[dict | None, dict | None, dict]:
        """只读 `query_collection_log` 取该 section 当日最新台账行并解析 detail。"""
        payload = self.call(
            "query_collection_log",
            {"trade_date": day, "section": section, "limit": MX_LEDGER_QUERY_LIMIT},
        )
        parsed = _mx_parse_ledger_detail(None)
        if payload.get("status") != "ok":
            error = str(
                payload.get("error") or payload.get("status") or "无错误信息"
            )[:200]
            add_gap(
                f"MX 槽位：query_collection_log(section={section}) 不可用"
                f"（status={payload.get('status')}）：{error}；台账 detail 缺失只披露、"
                "不阻断核心复盘"
            )
            return None, {
                "status": payload.get("status"),
                "error": error,
                "query_error": True,
            }, parsed
        rows = [
            row
            for row in (payload.get("rows") or [])
            if isinstance(row, dict)
            and str(row.get("section") or "") == section
            and str(row.get("trade_date") or "") == day
        ]
        if not rows:
            add_gap(
                f"MX 槽位：无 {section} 台账行（未采集/台账启用前或未跑该 section）；"
                "只披露、不阻断核心复盘"
            )
            return None, None, parsed
        row = rows[0]  # 完成时间倒序 → 首行最新
        detail_raw = row.get("detail")
        detail_text = str(detail_raw) if detail_raw is not None else None
        parsed = _mx_parse_ledger_detail(detail_raw)
        ledger_block = {
            "status": row.get("status"),
            "source": row.get("source"),
            "rows": row.get("rows"),
            "error_kind": row.get("error_kind"),
            "detail": detail_text,
        }
        return row, ledger_block, parsed

    def step_mx_consensus(self) -> None:
        if self.mode != "close":
            self.mx_consensus = {
                "status": "skipped",
                "reason": (
                    "midday 午市不做妙想一致预期消费（ADR 0037 close 模式口径；"
                    "零 MCP 请求）"
                ),
                "role": MX_CONSENSUS_ROLE,
                "declaration": MX_CONSENSUS_DECLARATION,
                "basis": MX_CONSENSUS_BASIS,
                "source": MX_SOURCE,
                "non_core": True,
                "overnight_scoring": False,
                "predictive_factor": False,
                "independent_buy_point": False,
                "ttl_days": MX_CONSENSUS_TTL_DAYS,
                "collect_day": self.trade_date,
                "pool_date": None,
                "pool_fallback": None,
                "deferred_codes": None,
                "missing_codes": [],
                "unexpected_entities": [],
                "partial_error": None,
                "sample_stocks": 0,
                "sample_rows": 0,
                "as_of_dates": [],
                "fetched_at_age_days_max": None,
                "fetched_at_age_days_min": None,
                "ttl_expired": False,
                "ttl_expired_codes": [],
                "ttl_expired_row_count": 0,
                "ledger": None,
                "rows": [],
                "data_gaps": [],
                "error": None,
            }
            return
        self.mx_consensus = self._collect_mx_consensus()

    def _collect_mx_consensus(self) -> dict:
        """一致预期只读消费（ADR 0037）：只进排雷 + 一致预期兑现门槛小节。"""
        day = self.trade_date
        block: dict[str, Any] = {
            "status": "ok",
            "role": MX_CONSENSUS_ROLE,
            "declaration": MX_CONSENSUS_DECLARATION,
            "basis": MX_CONSENSUS_BASIS,
            "source": MX_SOURCE,
            "non_core": True,
            "overnight_scoring": False,
            "predictive_factor": False,
            "independent_buy_point": False,
            "ttl_days": MX_CONSENSUS_TTL_DAYS,
            "collect_day": day,
            "pool_date": None,
            "pool_fallback": None,
            "deferred_codes": None,
            "missing_codes": [],
            "unexpected_entities": [],
            "partial_error": None,
            "ignored_codes": [],
            "ledger": None,
            "selection": None,
            "query_limit": MX_CONSENSUS_LIMIT,
            "sample_stocks": 0,
            "sample_rows": 0,
            "as_of_dates": [],
            "fetched_at_age_days_max": None,
            "fetched_at_age_days_min": None,
            "fetched_at_age_basis": (
                "按 Asia/Shanghai 自然日：复盘日 − fetched_at 所在上海自然日（天；"
                ">=0 表示早于复盘日），>=14 自然日视为 TTL 过期（ADR 0037 保守口径）"
            ),
            "ttl_expired": False,
            "ttl_expired_codes": [],
            "ttl_expired_row_count": 0,
            "rows": [],
            "data_gaps": [],
            "error": None,
        }
        gaps: list[str] = block["data_gaps"]
        degraded = False

        def add_gap(message: str) -> None:
            if message not in gaps:
                gaps.append(message)
            self.gap(message)

        _, ledger_block, parsed = self._mx_ledger(
            MX_CONSENSUS_LEDGER_SECTION, day, add_gap
        )
        block["ledger"] = ledger_block
        block["pool_date"] = parsed["pool_date"]
        block["pool_fallback"] = parsed["pool_fallback"]
        block["deferred_codes"] = parsed["deferred_codes"]
        block["missing_codes"] = parsed["missing_codes"]
        block["unexpected_entities"] = parsed["unexpected_entities"]
        block["partial_error"] = parsed["partial_error"]
        block["ignored_codes"] = parsed["ignored_codes"]
        if ledger_block:
            ledger_status = ledger_block.get("status")
            if ledger_block.get("query_error"):
                degraded = True
            elif ledger_status == "error":
                degraded = True
                add_gap(
                    "MX 一致预期：consensus_forecast 台账 status=error"
                    f"（error_kind={ledger_block.get('error_kind')}；"
                    f"detail={ledger_block.get('detail')}）；采集失败/池不可用只披露、"
                    "不阻断核心复盘（不补采、不直查 SQL）"
                )
            elif ledger_status == "empty":
                degraded = True
                add_gap(
                    "MX 一致预期：consensus_forecast 台账 status=empty"
                    f"（无待采/无待刷新 no_due；detail={ledger_block.get('detail')}）；"
                    "上游确认无数据/无待刷新只披露、不阻断核心复盘"
                )
            elif ledger_status == "planned_absent":
                degraded = True
                add_gap(
                    "MX 一致预期：consensus_forecast 台账 status=planned_absent"
                    "（计划缺席，非故障）；只披露、不阻断核心复盘"
                )
        if (
            parsed["partial_error"]
            or parsed["missing_codes"]
            or parsed["unexpected_entities"]
        ):
            degraded = True
            add_gap(
                "MX 一致预期：partial_error 披露"
                f"（{parsed['partial_error'] or '细节见台账 detail'}）；"
                f"missing_codes={','.join(parsed['missing_codes']) or '无'}；"
                f"unexpected_entities="
                f"{','.join(parsed['unexpected_entities']) or '无'}；"
                "已校验通过行照落、缺失/多塞只披露、不阻断核心复盘"
            )
        if parsed["deferred_codes"]:
            degraded = True
            add_gap(
                f"MX 一致预期：deferred_codes={parsed['deferred_codes']}"
                "（超出每日 25 只预算顺延次日；台账 detail 只记计数，"
                "逐码名单在 CLI 响应）；顺延只披露、不阻断核心复盘"
            )
        if parsed["pool_fallback"] is True or (
            parsed["pool_date"] and parsed["pool_date"] != day
        ):
            degraded = True
            add_gap(
                f"MX 一致预期：pool_date={parsed['pool_date'] or '—'}"
                f"（pool_fallback={parsed['pool_fallback']}）；"
                "池日期非复盘日/回退最近有 qfq 行交易日，只披露、不阻断核心复盘"
            )

        payload = self.call(
            "query_consensus_forecast", {"limit": MX_CONSENSUS_LIMIT}
        )
        if payload.get("status") != "ok":
            error = str(
                payload.get("error") or payload.get("status") or "无错误信息"
            )[:200]
            block["status"] = "degraded"
            block["error"] = error
            add_gap(
                "MX 一致预期：query_consensus_forecast 不可用"
                f"（status={payload.get('status')}）：{error}；只披露、不阻断核心复盘"
                "（不补采、不直查 SQL、不换源）"
            )
            return block

        block["selection"] = payload.get("selection")
        raw_rows = [
            row
            for row in (payload.get("rows") or [])
            if isinstance(row, dict) and row.get("stock_code")
        ]
        if not raw_rows:
            block["status"] = "degraded"
            add_gap(
                "MX 一致预期：query_consensus_forecast 空结果（count=0）；"
                "无一致预期行只披露、不阻断核心复盘（不补采、不伪造）"
            )
            return block
        names = {
            str(row.get("stock_code")): row.get("stock_name")
            for row in (self.top_rows or [])
            if isinstance(row, dict) and row.get("stock_code")
        }
        rows_out: list[dict] = []
        ages: list[int] = []
        expired_codes: set[str] = set()
        expired_rows = 0
        missing_age = 0
        for row in raw_rows:
            code = str(row.get("stock_code"))
            fetched_at = row.get("fetched_at")
            age = _mx_fetched_at_age_days(fetched_at, day)
            if age is None:
                missing_age += 1
            else:
                ages.append(age)
            expired = age is not None and age >= MX_CONSENSUS_TTL_DAYS
            if expired:
                expired_rows += 1
                expired_codes.add(code)
            entry = {
                "stock_code": code,
                "stock_name": names.get(code),
                "as_of_date": row.get("as_of_date"),
                "target_fiscal_year": row.get("target_fiscal_year"),
                "net_profit_forecast_wan": _as_float(
                    row.get("net_profit_forecast_wan")
                ),
                "yoy_pct": _as_float(row.get("yoy_pct")),
                "fetched_at": fetched_at,
                "fetched_at_age_days": age,
                "ttl_expired": expired,
                "query_version": row.get("query_version"),
            }
            rows_out.append(entry)
        block["rows"] = rows_out
        block["sample_rows"] = len(rows_out)
        block["sample_stocks"] = len(
            {str(row.get("stock_code")) for row in rows_out}
        )
        block["as_of_dates"] = sorted(
            {
                str(row.get("as_of_date"))
                for row in rows_out
                if row.get("as_of_date")
            }
        )
        block["fetched_at_age_days_max"] = max(ages) if ages else None
        block["fetched_at_age_days_min"] = min(ages) if ages else None
        block["ttl_expired"] = bool(expired_codes)
        block["ttl_expired_codes"] = sorted(expired_codes)
        block["ttl_expired_row_count"] = expired_rows
        if missing_age:
            degraded = True
            add_gap(
                f"MX 一致预期：{missing_age} 行 fetched_at 缺失或不可解析，"
                "年龄留 null 保守披露（不阻断核心复盘）"
            )
        if expired_rows:
            degraded = True
            add_gap(
                f"MX 一致预期：{expired_rows} 行 fetched_at 年龄 >= TTL "
                f"{MX_CONSENSUS_TTL_DAYS} 自然日（最老 {max(ages)} 天；"
                "TTL 过期只披露、不补采、不阻断核心复盘）"
            )
        block["status"] = "degraded" if degraded else "ok"
        return block

    def step_mx_flow(self) -> None:
        if self.mode != "close":
            self.mx_flow = {
                "status": "skipped",
                "reason": (
                    "midday 午市不做妙想个股主力资金流消费（ADR 0037 close 模式口径；"
                    "零 MCP 请求）"
                ),
                "role": MX_FLOW_ROLE,
                "declaration": MX_FLOW_DECLARATION,
                "basis": MX_FLOW_BASIS,
                "source": MX_SOURCE,
                "non_core": True,
                "overnight_scoring": False,
                "predictive_factor": False,
                "independent_buy_point": False,
                "ttl_days": None,
                "collect_day": self.trade_date,
                "pool_date": None,
                "pool_size": None,
                "trigger_count": None,
                "deferred_codes": None,
                "missing_codes": [],
                "unexpected_entities": [],
                "partial_error": None,
                "sample_stocks": 0,
                "sample_rows": 0,
                "fetched_at_age_days_max": None,
                "fetched_at_age_days_min": None,
                "fetched_at_stale": False,
                "fetched_at_stale_codes": [],
                "ledger": None,
                "rows": [],
                "data_gaps": [],
                "error": None,
            }
            return
        self.mx_flow = self._collect_mx_flow()

    def _collect_mx_flow(self) -> dict:
        """个股主力资金流只读消费（ADR 0037）：只作辅助交叉证据。"""
        day = self.trade_date
        block: dict[str, Any] = {
            "status": "ok",
            "role": MX_FLOW_ROLE,
            "declaration": MX_FLOW_DECLARATION,
            "basis": MX_FLOW_BASIS,
            "source": MX_SOURCE,
            "non_core": True,
            "overnight_scoring": False,
            "predictive_factor": False,
            "independent_buy_point": False,
            "ttl_days": None,
            "ttl_note": (
                "ADR 0037 未定义资金流 TTL（仅当日截面）；fetched_at 年龄按复盘日"
                "（上海自然日）保守披露，>0 天视为旧数据只披露"
            ),
            "collect_day": day,
            "pool_date": None,
            "pool_size": None,
            "trigger_count": None,
            "deferred_codes": None,
            "deferred_note": (
                "ADR 0037 资金流触发子集不截断、无每日顺延（台账 detail 无 "
                "deferred_codes 字段）"
            ),
            "missing_codes": [],
            "unexpected_entities": [],
            "partial_error": None,
            "ignored_codes": [],
            "ledger": None,
            "query_limit": MX_FLOW_LIMIT,
            "reason_vocabulary": None,
            "sample_stocks": 0,
            "sample_rows": 0,
            "fetched_at_age_days_max": None,
            "fetched_at_age_days_min": None,
            "fetched_at_age_basis": (
                "按 Asia/Shanghai 自然日：复盘日 − fetched_at 所在上海自然日（天；"
                ">=0 表示早于复盘日），>0 天视为旧数据只披露（资金流无 TTL 定义）"
            ),
            "fetched_at_stale": False,
            "fetched_at_stale_codes": [],
            "rows": [],
            "data_gaps": [],
            "error": None,
        }
        gaps: list[str] = block["data_gaps"]
        degraded = False

        def add_gap(message: str) -> None:
            if message not in gaps:
                gaps.append(message)
            self.gap(message)

        _, ledger_block, parsed = self._mx_ledger(
            MX_FLOW_LEDGER_SECTION, day, add_gap
        )
        block["ledger"] = ledger_block
        block["pool_date"] = parsed["pool_date"]
        block["pool_size"] = parsed["pool_size"]
        block["trigger_count"] = parsed["trigger_count"]
        block["missing_codes"] = parsed["missing_codes"]
        block["unexpected_entities"] = parsed["unexpected_entities"]
        block["partial_error"] = parsed["partial_error"]
        block["ignored_codes"] = parsed["ignored_codes"]
        if parsed["deferred_codes"] is not None:
            block["deferred_codes"] = parsed["deferred_codes"]
        if ledger_block:
            ledger_status = ledger_block.get("status")
            if ledger_block.get("query_error"):
                degraded = True
            elif ledger_status == "error":
                degraded = True
                add_gap(
                    "MX 个股主力资金流：stock_fund_flow 台账 status=error"
                    f"（error_kind={ledger_block.get('error_kind')}；"
                    f"detail={ledger_block.get('detail')}）；采集失败/当日窄池不可用"
                    "只披露、不阻断核心复盘（不补采、不直查 SQL；资金流只认当日、"
                    "不沿用一致预期 pool_date 回退）"
                )
            elif ledger_status == "empty":
                degraded = True
                add_gap(
                    "MX 个股主力资金流：stock_fund_flow 台账 status=empty"
                    f"（no_trigger 触发子集为空/零请求；"
                    f"detail={ledger_block.get('detail')}）；只披露、不阻断核心复盘"
                )
            elif ledger_status == "planned_absent":
                degraded = True
                add_gap(
                    "MX 个股主力资金流：stock_fund_flow 台账 status=planned_absent"
                    "（计划缺席，非故障）；只披露、不阻断核心复盘"
                )
        if (
            parsed["partial_error"]
            or parsed["missing_codes"]
            or parsed["unexpected_entities"]
        ):
            degraded = True
            add_gap(
                "MX 个股主力资金流：partial_error 披露"
                f"（{parsed['partial_error'] or '细节见台账 detail'}）；"
                f"missing_codes={','.join(parsed['missing_codes']) or '无'}；"
                f"unexpected_entities="
                f"{','.join(parsed['unexpected_entities']) or '无'}；"
                "已校验通过行照落、缺失/多塞只披露、不阻断核心复盘"
            )
        if parsed["pool_date"] and parsed["pool_date"] != day:
            degraded = True
            add_gap(
                f"MX 个股主力资金流：pool_date={parsed['pool_date']}"
                "（资金流只认当日 trade_date、不沿用一致预期 pool_date 回退）；"
                "只披露、不阻断核心复盘"
            )

        payload = self.call(
            "query_stock_fund_flow",
            {"trade_date": day, "limit": MX_FLOW_LIMIT},
        )
        if payload.get("status") != "ok":
            error = str(
                payload.get("error") or payload.get("status") or "无错误信息"
            )[:200]
            block["status"] = "degraded"
            block["error"] = error
            add_gap(
                "MX 个股主力资金流：query_stock_fund_flow 不可用"
                f"（status={payload.get('status')}）：{error}；只披露、不阻断核心复盘"
                "（不补采、不直查 SQL、不换源）"
            )
            return block

        vocab = payload.get("reason_vocabulary")
        if isinstance(vocab, list):
            block["reason_vocabulary"] = [str(item) for item in vocab]
        raw_rows = [
            row
            for row in (payload.get("rows") or [])
            if isinstance(row, dict) and row.get("stock_code")
        ]
        if not raw_rows:
            block["status"] = "degraded"
            add_gap(
                "MX 个股主力资金流：query_stock_fund_flow 空结果（count=0）；"
                "无资金流行只披露、不阻断核心复盘（不补采、不伪造）"
            )
            return block
        names = {
            str(row.get("stock_code")): row.get("stock_name")
            for row in (self.top_rows or [])
            if isinstance(row, dict) and row.get("stock_code")
        }
        rows_out: list[dict] = []
        ages: list[int] = []
        stale_codes: set[str] = set()
        stale_rows = 0
        missing_age = 0
        for row in raw_rows:
            code = str(row.get("stock_code"))
            fetched_at = row.get("fetched_at")
            age = _mx_fetched_at_age_days(fetched_at, day)
            if age is None:
                missing_age += 1
            else:
                ages.append(age)
            stale = age is None or age > MX_FLOW_FETCHED_AT_MAX_AGE_DAYS
            if stale:
                stale_rows += 1
                stale_codes.add(code)
            entry = {
                "stock_code": code,
                "stock_name": names.get(code),
                "trade_date": row.get("trade_date"),
                "main_net_inflow_wan": _as_float(
                    row.get("main_net_inflow_wan")
                ),
                "super_large_net_inflow_wan": _as_float(
                    row.get("super_large_net_inflow_wan")
                ),
                "as_of_ts": row.get("as_of_ts"),
                "reason": row.get("reason"),
                "fetched_at": fetched_at,
                "fetched_at_age_days": age,
                "stale": stale,
            }
            rows_out.append(entry)
        block["rows"] = rows_out
        block["sample_rows"] = len(rows_out)
        block["sample_stocks"] = len(
            {str(row.get("stock_code")) for row in rows_out}
        )
        block["fetched_at_age_days_max"] = max(ages) if ages else None
        block["fetched_at_age_days_min"] = min(ages) if ages else None
        block["fetched_at_stale"] = bool(stale_codes)
        block["fetched_at_stale_codes"] = sorted(stale_codes)
        if missing_age:
            degraded = True
            add_gap(
                f"MX 个股主力资金流：{missing_age} 行 fetched_at 缺失或不可解析，"
                "年龄留 null 并标旧数据披露（不阻断核心复盘）"
            )
        if stale_rows and ages and max(ages) > MX_FLOW_FETCHED_AT_MAX_AGE_DAYS:
            degraded = True
            add_gap(
                f"MX 个股主力资金流：{stale_rows} 行 fetched_at 早于复盘日"
                f"（年龄最老 {max(ages)} 天；旧数据只披露、不补采、不阻断核心复盘）"
            )
        block["status"] = "degraded" if degraded else "ok"
        return block

    def _finalize_market_daily(self) -> None:
        """汇总主口径日线聚合块（ADR 0035 §2）并挂快照交叉披露。"""
        day = self.trade_date
        current = self.market_daily_by_date.get(day)
        window = self.top75_30d_meta.get("window") or []
        prev_day = window[-1] if window else None
        self.prev_trade_date = prev_day
        prev = self.market_daily_by_date.get(prev_day) if prev_day else None
        block: dict[str, Any] = {
            "trade_date": day,
            "source": "stock_daily_qfq",
            "basis": (
                "stock_daily_qfq 当日全市场（排除北交所）change_percent/amount 聚合"
            ),
            "excludes_bse": True,
            "amount_unit": "万元",
        }
        for key in (
            "total_rows", "up", "down", "flat", "no_change",
            "equal_weight_return_pct", "amount_total",
            "pending_count", "pending_codes",
            "quarantined_count", "quarantined_codes",
        ):
            block[key] = current.get(key) if current else None
        block["prev_trade_date"] = prev_day
        block["prev_amount_total"] = prev.get("amount_total") if prev else None
        block["prev_equal_weight_return_pct"] = (
            prev.get("equal_weight_return_pct") if prev else None
        )
        block["amount_chg_pct"] = _amount_pct_change(
            prev.get("amount_total") if prev else None,
            current.get("amount_total") if current else None,
        )
        if prev_day is None:
            self.gap("日线聚合前一交易日缺失（交易日历不足），成交额环比不可算")
        elif prev is None:
            self.gap(
                f"日线聚合前一交易日 {prev_day} market_summary 缺失，成交额环比不可算"
            )
        block["snapshot_cross"] = self.snapshot_cross
        self.daily_market_block = block
        self.market_daily_series = self._build_market_daily_series(window, day)

    def _build_market_daily_series(self, window: list[str], day: str) -> dict:
        """导出多日广度/等权/成交额序列（零新增 MCP 请求）。

        数据来自 30 日 amount_rank 同批缓存的 market_summary 与当日汇总；
        缺失交易日不进 rows，逐日列入 missing_dates，不插值、不补 0。
        """
        ordered = sorted(set(window) | {day})
        rows: list[dict] = []
        missing_dates: list[str] = []
        prev_present: dict | None = None
        for item_day in ordered:
            summary = self.market_daily_by_date.get(item_day)
            if not isinstance(summary, dict):
                missing_dates.append(item_day)
                prev_present = None
                continue
            prev_amount = (
                prev_present.get("amount_total") if prev_present else None
            )
            current_amount = summary.get("amount_total")
            chg_pct = None
            try:
                if (
                    prev_amount is not None
                    and current_amount is not None
                    and float(prev_amount) > 0
                    and float(current_amount) > 0
                ):
                    chg_pct = round(
                        (float(current_amount) / float(prev_amount) - 1) * 100, 4
                    )
            except (TypeError, ValueError):
                chg_pct = None
            row = {
                "trade_date": item_day,
                "total_rows": summary.get("total_rows"),
                "up": summary.get("up"),
                "down": summary.get("down"),
                "flat": summary.get("flat"),
                "no_change": summary.get("no_change"),
                "equal_weight_return_pct": summary.get("equal_weight_return_pct"),
                "amount_total": current_amount,
                "amount_chg_pct": chg_pct,
            }
            rows.append(row)
            prev_present = summary
        return {
            "basis": (
                "stock_daily_qfq 全市场（排除北交所）market_summary，"
                "30 日 amount_rank 同批缓存 + 当日汇总，零新增 MCP 请求"
            ),
            "excludes_bse": True,
            "amount_unit": "万元",
            "window": ordered,
            "rows": rows,
            "missing_dates": missing_dates,
            "note": (
                "缺失交易日不进 rows、不插值、不补 0；amount_chg_pct 仅在前一"
                "窗口交易日有有效汇总时计算，否则 null"
            ),
        }

    def _drawdown_indicators(self) -> None:
        """断档三指标（ADR 0035 §2）：连续下跌天数、两日累计跌幅、成交额相对常态。"""
        day = self.trade_date
        calendar = _trading_calendar(self.index_rows)
        # ① 上证连续下跌天数 = index_daily 上证收盘连跌交易日数
        down_days: int | None = None
        rows_000001 = sorted(
            self.index_rows.get("000001") or [],
            key=lambda row: str(row.get("trade_date")),
        )
        if not rows_000001 or str(rows_000001[-1].get("trade_date")) != day:
            self.gap(
                "断档指标·连续下跌天数：上证 index_daily 缺复盘日行，值记 null"
            )
        else:
            closes = [_as_float(row.get("close")) for row in rows_000001]
            if len(closes) < 2:
                self.gap(
                    "断档指标·连续下跌天数：上证 index_daily 不足 2 根，值记 null"
                )
            else:
                down_days = 0
                for index in range(len(closes) - 1, 0, -1):
                    cur, prev = closes[index], closes[index - 1]
                    if cur is None or prev is None:
                        down_days = None
                        self.gap(
                            "断档指标·连续下跌天数：上证 index_daily 收盘缺失，值记 null"
                        )
                        break
                    if cur < prev:
                        down_days += 1
                    else:
                        break
        # ② 两日累计跌幅：指数与日线聚合广度分列不混
        index_pct: float | None = None
        base_date: str | None = None
        if day not in calendar or calendar.index(day) < 2:
            self.gap(
                "断档指标·两日累计跌幅（指数）：交易日历不足 3 日或复盘日缺失，"
                "值记 null"
            )
        else:
            pos = calendar.index(day)
            base_date = calendar[pos - 2]
            close_by_day = {
                str(row.get("trade_date")): _as_float(row.get("close"))
                for row in rows_000001
            }
            cur_close = close_by_day.get(day)
            base_close = close_by_day.get(base_date)
            if cur_close is None or base_close is None or base_close == 0:
                self.gap(
                    f"断档指标·两日累计跌幅（指数）：缺 {base_date} 或 {day} 收盘，"
                    "值记 null"
                )
            else:
                index_pct = round((cur_close / base_close - 1) * 100, 4)
        window = self.top75_30d_meta.get("window") or []
        prev_day = window[-1] if window else None
        current = self.market_daily_by_date.get(day)
        prev = self.market_daily_by_date.get(prev_day) if prev_day else None
        breadth_daily: list[dict] = []
        missing_breadth: list[str] = []
        for label_day, summary in ((prev_day, prev), (day, current)):
            value = (
                summary.get("equal_weight_return_pct")
                if isinstance(summary, dict) else None
            )
            if not label_day or value is None:
                missing_breadth.append(str(label_day or "?"))
            else:
                breadth_daily.append(
                    {
                        "trade_date": label_day,
                        "equal_weight_return_pct": value,
                    }
                )
        breadth_pct: float | None = None
        if len(breadth_daily) == 2:
            r_prev = float(breadth_daily[0]["equal_weight_return_pct"]) / 100.0
            r_cur = float(breadth_daily[1]["equal_weight_return_pct"]) / 100.0
            breadth_pct = round(((1 + r_prev) * (1 + r_cur) - 1) * 100, 4)
        else:
            self.gap(
                f"断档指标·两日累计跌幅（广度）：缺 "
                f"{', '.join(missing_breadth)} 日线等权收益，值记 null"
            )
        # ③ 成交额相对常态 = 当日 ÷ 前 5 交易日（不含当日）均额 − 1，附中位数对照
        prev5 = window[-DRAWDOWN_AMOUNT_LOOKBACK_DAYS:]
        prev5_amounts: list[float | None] = []
        missing_amount_days: list[str] = []
        if len(prev5) < DRAWDOWN_AMOUNT_LOOKBACK_DAYS:
            self.gap(
                f"断档指标·成交额相对常态：前 {DRAWDOWN_AMOUNT_LOOKBACK_DAYS} "
                f"交易日窗口不足（仅 {len(prev5)} 日），值记 null"
            )
        for prior_day in prev5:
            summary = self.market_daily_by_date.get(prior_day)
            amount = summary.get("amount_total") if isinstance(summary, dict) else None
            if amount is None or float(amount) <= 0:
                missing_amount_days.append(prior_day)
                prev5_amounts.append(None)
            else:
                prev5_amounts.append(float(amount))
        today_amount = (
            current.get("amount_total") if isinstance(current, dict) else None
        )
        if today_amount is None or float(today_amount) <= 0:
            missing_amount_days.append(day)
        amount_block: dict[str, Any] = {
            "today_amount_total": _as_float(today_amount),
            "prev5_dates": prev5,
            "prev5_amounts": prev5_amounts,
            "prev5_mean_amount": None,
            "prev5_median_amount": None,
            "ratio_vs_mean": None,
            "pct_vs_mean": None,
            "ratio_vs_median": None,
            "basis": (
                "当日全市场（剔北交所）stock_daily_qfq amount 合计 ÷ 前 5 个交易日"
                "（不含当日）均额 − 1，另附前 5 日中位数对照；缺任一交易日该项 null"
            ),
        }
        if missing_amount_days or len(prev5) < DRAWDOWN_AMOUNT_LOOKBACK_DAYS:
            self.gap(
                "断档指标·成交额相对常态：缺交易日 "
                f"{', '.join(sorted(set(missing_amount_days)))}，值记 null"
            )
        elif today_amount is not None:
            amounts = [float(value) for value in prev5_amounts if value is not None]
            mean_amount = sum(amounts) / len(amounts)
            median_amount = float(statistics.median(amounts))
            today_value = float(today_amount)
            if mean_amount > 0:
                ratio = today_value / mean_amount
                amount_block["prev5_mean_amount"] = round(mean_amount, 4)
                amount_block["prev5_median_amount"] = round(median_amount, 4)
                amount_block["ratio_vs_mean"] = round(ratio, 6)
                amount_block["pct_vs_mean"] = round((ratio - 1) * 100, 4)
                if median_amount > 0:
                    amount_block["ratio_vs_median"] = round(
                        today_value / median_amount, 6
                    )
        self.drawdown_indicators = {
            "basis": (
                "① 上证连续下跌天数 = index_daily 上证(000001)收盘连跌交易日数；"
                "② 两日累计跌幅 = 上证 close/close_{T-2}−1 与日线聚合等权收益两日累计"
                "（(1+r_{T-1})(1+r_T)−1，分列不混）；③ 成交额相对常态 = 当日全市场"
                "（剔北交所）amount 合计 ÷ 前 5 交易日均额 − 1，附前 5 日中位数对照"
            ),
            "consecutive_down_days": {
                "value": down_days,
                "source": "index_daily 上证(000001) close",
                "trade_date": day,
            },
            "two_day_drop": {
                "index_pct": index_pct,
                "index_base_trade_date": base_date,
                "breadth_pct": breadth_pct,
                "breadth_daily": breadth_daily,
                "basis": (
                    "指数：上证 index_daily close/close_{T-2}−1；广度：日线聚合等权"
                    "收益两日累计 ((1+r_{T-1})(1+r_T)−1)×100；分列不混"
                ),
            },
            "amount_vs_normal": amount_block,
        }

    def _board_crash_probe(self) -> None:
        """板块放量贴地暴跌探针（ADR 0035 §4，用户决策阈值未验证）。

        仅申万官方 `market_boards.board_type='industry_l2'`；当日 change_percent
        ≤ -5.0、当日 amount ≥ 前 10 个交易日（不含当日）均额 × 1.5、且 CLV ≤ 0.1。
        `high == low` 一字不触发，仅旁注。current/trend 行同公式同口径。
        """
        day = self.trade_date
        calendar = _trading_calendar(self.index_rows)
        prior10: list[str] = []
        if day in calendar:
            pos = calendar.index(day)
            prior10 = calendar[max(0, pos - BOARD_CRASH_AMOUNT_LOOKBACK_DAYS):pos]
        if len(prior10) < BOARD_CRASH_AMOUNT_LOOKBACK_DAYS:
            self.gap(
                f"板块放量贴地暴跌探针：交易日历不足前 "
                f"{BOARD_CRASH_AMOUNT_LOOKBACK_DAYS} 个交易日，前 10 日均额不可算"
            )
        current_rows = [
            row
            for row in self.board_window.get(day, [])
            if str(row.get("board_type")) == "industry_l2"
        ]
        triggered: list[dict] = []
        excluded_one_word: list[dict] = []
        insufficient: list[dict] = []
        missing_days: set[str] = set()
        for row in current_rows:
            change_pct = _as_float(row.get("change_percent"))
            if change_pct is None or change_pct > BOARD_CRASH_CHANGE_PCT:
                continue
            board_code = str(row.get("board_code") or "")
            board_name = row.get("board_name")
            clv, clv_label = _clv_values(
                row.get("latest_price"), row.get("high"), row.get("low")
            )
            if clv_label == "一字":
                excluded_one_word.append(
                    {
                        "board_code": board_code,
                        "board_name": board_name,
                        "trade_date": day,
                        "change_percent": change_pct,
                        "amount": _as_float(row.get("amount")),
                        "clv_label": clv_label,
                        "note": "high==low（一字）不触发，仅旁注",
                    }
                )
                continue
            if clv is None or clv > BOARD_CRASH_CLV_MAX:
                continue
            if len(prior10) < BOARD_CRASH_AMOUNT_LOOKBACK_DAYS:
                insufficient.append(
                    {
                        "board_code": board_code,
                        "board_name": board_name,
                        "missing_days": prior10,
                    }
                )
                continue
            prior_amounts: list[float] = []
            board_missing: list[str] = []
            for prior_day in prior10:
                prior_row = next(
                    (
                        item for item in self.board_window.get(prior_day, [])
                        if str(item.get("board_type")) == "industry_l2"
                        and str(item.get("board_code") or "") == board_code
                    ),
                    None,
                )
                amount = (
                    _as_float(prior_row.get("amount")) if prior_row else None
                )
                if amount is None or amount <= 0:
                    board_missing.append(prior_day)
                else:
                    prior_amounts.append(amount)
            if board_missing:
                missing_days.update(board_missing)
                insufficient.append(
                    {
                        "board_code": board_code,
                        "board_name": board_name,
                        "missing_days": sorted(board_missing),
                        "note": "前 10 交易日缺额，探针不触发、不代填",
                    }
                )
                continue
            avg_amount = sum(prior_amounts) / len(prior_amounts)
            today_amount = _as_float(row.get("amount"))
            if avg_amount <= 0 or today_amount is None:
                continue
            if today_amount < avg_amount * BOARD_CRASH_AMOUNT_RATIO:
                continue
            triggered.append(
                {
                    "board_code": board_code,
                    "board_name": board_name,
                    "trade_date": day,
                    "change_percent": change_pct,
                    "amount": today_amount,
                    "prev10_avg_amount": round(avg_amount, 4),
                    "amount_ratio": round(today_amount / avg_amount, 4),
                    "clv": clv,
                    "clv_label": None,
                    "high": _as_float(row.get("high")),
                    "low": _as_float(row.get("low")),
                    "latest_price": _as_float(row.get("latest_price")),
                    "source": row.get("source"),
                }
            )
        if missing_days:
            self.gap(
                "板块放量贴地暴跌探针：前 10 交易日均额缺交易日 "
                f"{', '.join(sorted(missing_days))}（不代填、不触发）"
            )
        self.board_crash_probe = {
            "thresholds": {
                "change_percent_max": BOARD_CRASH_CHANGE_PCT,
                "amount_lookback_days": BOARD_CRASH_AMOUNT_LOOKBACK_DAYS,
                "amount_ratio_min": BOARD_CRASH_AMOUNT_RATIO,
                "clv_max": BOARD_CRASH_CLV_MAX,
            },
            "threshold_basis": BOARD_CRASH_THRESHOLD_BASIS,
            "scope": "market_boards.board_type='industry_l2'（申万官方；不含退役 industry/concept、不用自算 sw_amount_weighted）",
            "basis": (
                "当日 change_percent ≤ -5.0 且 当日 amount ≥ 前 10 个交易日"
                "（不含当日）均额 × 1.5 且 CLV ≤ 0.1；high==low 一字不触发仅旁注"
            ),
            "triggered": triggered,
            "excluded_one_word": excluded_one_word,
            "not_triggered_missing_history": insufficient,
            "missing_days": sorted(missing_days),
        }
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
            # 区间位置用同一条指数日线序列的末日收盘（与滚动窗口同源）；close 模式
            # 不以 market_indices.latest_price 兜底（ADR 0034 §3），midday 保留既有回退
            close = _index_range_close(rows, self.market_indices.get(code), self.mode)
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

    def _top75_52w(self) -> None:
        """52 周位置（#294 M1–M6）：窗口 = 复盘日 T 前推 365 自然日内交易日（top_daily
        已用同一 start 拉取，仍按 ≤ T 过滤）；`window_median` / `pct_rank` 走管道
        （`--on close`，窗口 = 该股窗口行数），差值 = 收盘 − 中位数（元，绝对差，M4）。
        窗口内交易日 < 20 的股票不计算、不排序，写 `未满20日` 标记与「上市交易日未满
        20 日，不计算」文案（M6）。输出顺序 = 表 A 顺序（分位降序，样本不足者列末）。
        """
        day = self.trade_date
        start = shift_date(day, -TOP75_52W_CALENDAR_DAYS)
        entries: list[dict] = []
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            rows = self.daily.get(code)
            window_rows = None
            if rows:
                window_rows = [
                    r for r in rows if start <= str(r.get("trade_date") or "") <= day
                ]
            entries.append(self._top75_52w_entry(code, row, window_rows))
        ranked = [e for e in entries if e["status"] == "ok"]
        ranked.sort(
            key=lambda e: (
                -(e["pct_rank"] if e["pct_rank"] is not None else -1.0),
                e["code"],
            )
        )
        rest = sorted(
            [e for e in entries if e["status"] != "ok"], key=lambda e: e["code"]
        )
        self.top75_52w = ranked + rest

    def _top75_52w_entry(
        self, code: str, row: dict, window_rows: list[dict] | None
    ) -> dict:
        entry: dict[str, Any] = {
            "code": code,
            "stock_name": row.get("stock_name"),
            "close": None,
            "median": None,
            "diff": None,
            "pct_rank": None,
            "rows": 0 if window_rows is None else len(window_rows),
            "status": TOP75_MISSING_SERIES_STATUS,
            "note": TOP75_MISSING_SERIES_NOTE,
        }
        if not window_rows:
            return entry
        if len(window_rows) < TOP75_52W_MIN_ROWS:
            entry["status"] = TOP75_INSUFFICIENT_STATUS
            entry["note"] = TOP75_INSUFFICIENT_NOTE
            return entry
        close = _as_float(window_rows[-1].get("close"))
        entry["close"] = None if close is None else round(close, 4)
        entry["status"] = "ok"
        entry["note"] = None
        window = len(window_rows)
        payload = {
            "status": "ok",
            "params": {"stock_code": code},
            "rows": window_rows,
        }
        median_point = self._indicator_last_point(
            ["window_median", "--window", str(window), "--on", "close", "--tail", "1"],
            payload,
            f"window_median:{code}",
            f"{code} 52 周中位数",
        )
        rank_point = self._indicator_last_point(
            ["pct_rank", "--window", str(window), "--on", "close", "--tail", "1"],
            payload,
            f"pct_rank:{code}",
            f"{code} 52 周分位",
        )
        if median_point is not None:
            entry["median"] = _point_last_value([median_point])
        if rank_point is not None:
            entry["pct_rank"] = _point_last_value([rank_point])
        if entry["median"] is not None and close is not None:
            entry["diff"] = round(close - entry["median"], 4)
        if entry["median"] is None or entry["pct_rank"] is None:
            entry["status"] = "指标缺失"
            entry["note"] = "52 周中位数/分位指标不可用（见数据缺口）"
        return entry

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
        self.board_series = series_by_board
        for row in today_rows:
            key = (str(row.get("board_type")), str(row.get("board_name")))
            clv, clv_label = _clv_values(
                row.get("latest_price"), row.get("high"), row.get("low")
            )
            metrics: dict[str, Any] = {
                "board_type": key[0],
                "board_name": key[1],
                "board_code": row.get("board_code"),
                "change_percent": row.get("change_percent"),
                "amount": row.get("amount"),
                "latest_price": row.get("latest_price"),
                "high": row.get("high"),
                "low": row.get("low"),
                "clv": clv,
                "clv_label": clv_label,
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

    def _board_rotation(self) -> None:
        """板块轮动排名矩阵（#289 R1–R7）：复用 board_window，零新增查询。

        R3 窗口 = 最近 10 个交易日（含当日）；缺日整列「—」并入 data_gaps、不跳过凑窗。
        R4 每日按 change_percent 降序（涨幅榜）/ 升序（跌幅榜），同值按 board_code 升序，
        不剔负值行。R6 取逐日 change_percent 原值，不做 `chg` 重算。榜单按日期新→旧。
        """
        calendar = sorted(set(_trading_calendar(self.index_rows)) | set(self.board_window))
        window = calendar[-BOARD_ROTATION_DAYS:]
        if len(window) < BOARD_ROTATION_DAYS:
            self.gap(
                f"板块轮动排名矩阵窗口仅 {len(window)} 个交易日"
                f"（目标 {BOARD_ROTATION_DAYS}），缺日列标「—」、不跳过凑窗"
            )
        ordered = list(reversed(window))  # 新→旧：最左 = 当日（R1）
        section: dict[str, Any] = {
            "top_n": BOARD_ROTATION_TOP_N,
            "window_days": window,
            "order": "desc_by_date",
            "basis": (
                "申万官网口径（current 当日 / trend 历史）；逐日 change_percent 原值，"
                "不做 chg 重算；同值按 board_code 升序；不剔负值行"
            ),
        }
        missing_dates: list[str] = []
        for board_type in ("industry_l1", "industry_l2"):
            gain: list[dict] = []
            loss: list[dict] = []
            for day in ordered:
                rows = [
                    row
                    for row in self.board_window.get(day, [])
                    if str(row.get("board_type")) == board_type
                ]
                if not rows and day not in missing_dates:
                    missing_dates.append(day)
                gain.append(
                    {"trade_date": day, "rows": _rank_board_rows(rows, descending=True)}
                )
                loss.append(
                    {"trade_date": day, "rows": _rank_board_rows(rows, descending=False)}
                )
            section[board_type] = {"gain": gain, "loss": loss}
        if missing_dates:
            self.gap(
                f"板块轮动排名矩阵缺交易日：{', '.join(sorted(missing_dates))}"
                "（申万官网无 industry_l1/l2 行）——该日期整列标「—」，不跳过凑窗（R3）"
            )
        self.board_rotation = section

    def _board_rs(self) -> None:
        """相对强弱曲线（#317 V3–V10，探索类）：RS_t = 板块 20 日累计涨跌幅 − 指数同窗
        累计涨跌幅（V4），对 9 个指数分别各算一条（V5，不设等权综合版）；板块样本 =
        申万二级按 5 日累计涨跌幅 top5 + bottom5（并列 board_code 升序，V6）；曲线取
        最近 20 个交易日（T-19..T，V7，复用 board_window 的 40 个交易日）；斜率 = 20 点
        最小二乘（slope 管道，V8）。口径未经验证、不参与结论强度（V10）。
        """
        sample_source = [
            m
            for m in self.board_metrics
            if str(m.get("board_type")) == "industry_l2" and m.get("chg5") is not None
        ]
        top = sorted(
            sample_source,
            key=lambda m: (-float(m["chg5"]), str(m.get("board_code") or "")),
        )[:RS_BOARD_SAMPLE]
        bottom = sorted(
            sample_source,
            key=lambda m: (float(m["chg5"]), str(m.get("board_code") or "")),
        )[:RS_BOARD_SAMPLE]
        samples: list[dict] = []
        seen: set[str] = set()
        for side, group in (("top5", top), ("bottom5", bottom)):
            for item in group:
                code = str(item.get("board_code") or item.get("board_name") or "")
                if not code or code in seen:
                    continue
                seen.add(code)
                samples.append({**item, "sample_side": side})
        section: dict[str, Any] = {
            "exploratory": True,
            "label": RS_EXPLORATORY_LABEL,
            "rs_window": RS_WINDOW,
            "board_days": len(self.board_window),
            "sample_size": RS_BOARD_SAMPLE,
            "sample_dates": [],
            "sample_point_dates": [],
            "boards": [
                {
                    "board_code": item.get("board_code"),
                    "board_name": item.get("board_name"),
                    "chg5": item.get("chg5"),
                    "sample_side": item["sample_side"],
                }
                for item in samples
            ],
            "indices": [],
            "series": [],
            "basis": (
                "RS = 板块 20 日累计涨跌幅 − 指数同窗累计涨跌幅（申万二级 latest_price "
                "序列走 chg --window 20）；斜率 = 20 点最小二乘（slope 指标，--window 20）；"
                "窗口 T-39..T 板块序列 40 交易日；探索类指标，口径未经验证"
            ),
        }
        if not samples:
            self.gap(
                "相对强弱（RS，探索类）：申万二级板块 5 日累计涨跌幅不可算，RS 曲线缺失"
            )
            self.board_rs = section
            return
        if len(samples) < RS_BOARD_SAMPLE * 2:
            self.gap(
                f"相对强弱（RS，探索类）：申万二级样本板块仅 {len(samples)} 个"
                f"（目标 top{RS_BOARD_SAMPLE} + bottom{RS_BOARD_SAMPLE}），按可得子集出"
            )
        rs_dates = _index_trading_dates(self.index_rows, n=RS_WINDOW)
        if len(rs_dates) < RS_WINDOW:
            self.gap(
                f"相对强弱（RS，探索类）：交易日历不足 {RS_WINDOW} 个交易日"
                f"（仅 {len(rs_dates)} 个），RS 曲线按可得日给出、斜率可能为 null"
            )
        series_by_board: dict[str, list[dict]] = {}
        for day in sorted(self.board_window):
            for row in self.board_window[day]:
                if str(row.get("board_type")) != "industry_l2":
                    continue
                code = str(row.get("board_code") or "")
                if code not in seen:
                    continue
                series_by_board.setdefault(code, []).append(
                    {
                        "trade_date": row.get("trade_date") or day,
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("latest_price"),
                        "volume": row.get("volume"),
                        "amount": row.get("amount"),
                        "change_percent": row.get("change_percent"),
                    }
                )
        board_chg: dict[str, dict[str, float]] = {}
        for item in samples:
            code = str(item.get("board_code") or "")
            series = sorted(
                series_by_board.get(code, []), key=lambda r: str(r.get("trade_date"))
            )
            board_chg[code] = {}
            if len(series) < RS_WINDOW + 1:
                continue
            out = self._indicator(
                ["chg", "--window", str(RS_WINDOW), "--tail", str(RS_WINDOW)],
                {"status": "ok", "params": {"board_code": code}, "rows": series},
                f"board_rs_chg20:{item.get('board_name')}",
            )
            if out is None:
                continue
            if out.get("status") != "ok":
                if out.get("status") == "insufficient_data":
                    self.gap(
                        f"板块 {item.get('board_name')} 20 日涨跌幅数据不足（RS 曲线）"
                    )
                continue
            board_chg[code] = _point_value_map(out.get("series") or [])
        index_chg: dict[str, dict[str, float]] = {}
        index_entries: list[dict] = []
        for code in MAJOR_INDICES:
            rows = self.index_rows.get(code) or []
            name = self.index_names.get(code) or (
                self.market_indices.get(code) or {}
            ).get("index_name")
            index_entries.append({"index_code": code, "index_name": name})
            index_chg[code] = {}
            if len(rows) < RS_WINDOW + 1:
                self.gap(
                    f"指数 {name or code} 序列不足 {RS_WINDOW + 1} 根，RS 曲线该指数腿缺失"
                )
                continue
            out = self._indicator(
                ["chg", "--window", str(RS_WINDOW), "--tail", str(RS_WINDOW)],
                {"status": "ok", "params": {"index_code": code}, "rows": rows},
                f"index_rs_chg20:{code}",
            )
            if out is None:
                continue
            if out.get("status") != "ok":
                if out.get("status") == "insufficient_data":
                    self.gap(
                        f"指数 {name or code} 20 日涨跌幅数据不足（RS 曲线）"
                    )
                continue
            index_chg[code] = _point_value_map(out.get("series") or [])
        curves: list[dict] = []
        incomplete = 0
        for item in samples:
            board_code = str(item.get("board_code") or "")
            board_map = board_chg.get(board_code) or {}
            for index in index_entries:
                index_code = index["index_code"]
                index_map = index_chg.get(index_code) or {}
                points: list[dict] = []
                for day in rs_dates:
                    board_value = board_map.get(day)
                    index_value = index_map.get(day)
                    rs = (
                        None
                        if board_value is None or index_value is None
                        else round(float(board_value) - float(index_value), 4)
                    )
                    points.append({"trade_date": day, "rs": rs})
                values = [point["rs"] for point in points]
                slope = None
                if len(values) == RS_WINDOW and all(v is not None for v in values):
                    slope = self._rs_slope(
                        points,
                        f"{item.get('board_name')}×{index['index_name'] or index_code}",
                    )
                else:
                    incomplete += 1
                curves.append(
                    {
                        "board_code": item.get("board_code"),
                        "board_name": item.get("board_name"),
                        "sample_side": item["sample_side"],
                        "index_code": index_code,
                        "index_name": index["index_name"],
                        "points": points,
                        "slope": slope,
                        "samples": [
                            points[i] for i in RS_SAMPLE_OFFSETS if i < len(points)
                        ],
                    }
                )
        if incomplete:
            self.gap(
                f"相对强弱（RS，探索类）：{incomplete}/{len(curves)} 条曲线 20 点不完整"
                "（板块或指数 20 日涨跌幅缺失），斜率为 null"
            )
        section["sample_dates"] = rs_dates
        section["sample_point_dates"] = [
            rs_dates[i] for i in RS_SAMPLE_OFFSETS if i < len(rs_dates)
        ]
        section["indices"] = index_entries
        section["series"] = curves
        self.board_rs = section

    def _rs_slope(self, points: list[dict], label: str) -> float | None:
        """20 点 RS 序列走 slope 管道（--window 20 --on close）；数据不齐 → None。"""
        rows = [
            {
                "trade_date": point["trade_date"],
                "open": point["rs"],
                "high": point["rs"],
                "low": point["rs"],
                "close": point["rs"],
                "volume": 0,
                "amount": 0,
                "change_percent": None,
            }
            for point in points
            if point["rs"] is not None
        ]
        if len(rows) < RS_WINDOW:
            return None
        out = self._indicator(
            ["slope", "--window", str(RS_WINDOW), "--on", "close", "--tail", "1"],
            {"status": "ok", "params": {"label": label}, "rows": rows},
            f"rs_slope:{label}",
        )
        if out is None:
            return None
        if out.get("status") != "ok":
            if out.get("status") == "insufficient_data":
                self.gap(f"RS 曲线斜率数据不足（{label}）：{out.get('message')}")
            return None
        return _point_last_value(out.get("series") or [])

    # ------------------------------------------------------------ v5.1 归因增强

    def _top75_flow(self) -> None:
        """前75成交集中度序列、上榜节奏（新进/连续）与高成交方向强弱（描述性）。"""
        day = self.trade_date
        top_codes = [
            str(r.get("stock_code"))
            for r in self.top_rows
            if r.get("stock_code")
        ]
        today_set = set(top_codes)
        by_day = dict(self.top75_membership_by_day)
        amt_by_day = dict(self.top75_amount_by_day)
        by_day[day] = today_set
        amt_by_day[day] = sum(
            _as_float(r.get("amount")) or 0.0 for r in self.top_rows
        )
        window = self.top75_30d_meta.get("window") or []
        days = sorted(set(window) | {day})
        share_rows: list[dict] = []
        missing_dates: list[str] = []
        for d in days:
            summary = self.market_daily_by_date.get(d)
            market_amt = (
                _as_float(summary.get("amount_total"))
                if isinstance(summary, dict)
                else None
            )
            top_amt = amt_by_day.get(d)
            if market_amt and market_amt > 0 and top_amt is not None:
                share_rows.append(
                    {
                        "trade_date": d,
                        "top_amount": round(top_amt, 4),
                        "market_amount": round(market_amt, 4),
                        "share_pct": round(top_amt / market_amt * 100, 4),
                    }
                )
            else:
                missing_dates.append(d)
        share_values = [row["share_pct"] for row in share_rows]
        today_share = next(
            (row["share_pct"] for row in share_rows if row["trade_date"] == day),
            None,
        )
        share_stats = None
        if share_values and today_share is not None:
            share_stats = {
                "latest": today_share,
                "mean": round(statistics.mean(share_values), 4),
                "median": round(statistics.median(share_values), 4),
                "min": min(share_values),
                "max": max(share_values),
                "pct_rank": round(
                    sum(1 for v in share_values if v <= today_share)
                    / len(share_values)
                    * 100,
                    2,
                ),
                "sample_days": len(share_values),
            }
        prev_day = window[-1] if window else None
        prev_set = by_day.get(prev_day, set()) if prev_day else set()
        entrants = sorted(today_set - prev_set)
        exits = sorted(prev_set - today_set)
        ordered_prior = sorted(self.top75_membership_by_day)
        streak_rows: list[dict] = []
        row_by_code = {
            str(r.get("stock_code")): r for r in self.top_rows
        }
        for code in top_codes:
            streak = 1
            for d in reversed(ordered_prior):
                if code in self.top75_membership_by_day.get(d, set()):
                    streak += 1
                else:
                    break
            days30 = sum(
                1 for d in window
                if code in self.top75_membership_by_day.get(d, set())
            )
            row = row_by_code.get(code) or {}
            streak_rows.append(
                {
                    "stock_code": code,
                    "streak_days": streak,
                    "days_in_30d": days30,
                    "change_percent": row.get("change_percent"),
                    "amount": row.get("amount"),
                }
            )
        streak_rows.sort(key=lambda r: (-r["streak_days"], r["stock_code"]))
        changes = [
            _as_float(r.get("change_percent"))
            for r in self.top_rows
            if _as_float(r.get("change_percent")) is not None
        ]
        up = sum(1 for v in changes if v > 0)
        down = sum(1 for v in changes if v < 0)
        flat = len(changes) - up - down
        equal_weight = (
            round(statistics.mean(changes), 4) if changes else None
        )
        up_ratio = round(up / len(changes), 4) if changes else None
        md = self.daily_market_block or {}
        market_total = (
            int(md.get("up") or 0)
            + int(md.get("down") or 0)
            + int(md.get("flat") or 0)
        )
        market_up_ratio = (
            round(int(md.get("up") or 0) / market_total, 4)
            if market_total
            else None
        )
        high_conc = bool(share_stats and share_stats["pct_rank"] >= 75)
        weak = bool(changes and up_ratio is not None and up_ratio < 0.5)
        if high_conc and weak:
            stage = (
                "前75成交占比处于自身30日高位且高成交方向多数下跌，"
                "呈拥挤/分歧阶段特征（描述性，未验证预测力）"
            )
        elif high_conc and not weak:
            stage = (
                "前75成交占比处于自身30日高位且高成交方向多数上涨，"
                "呈集中进攻阶段特征（描述性，未验证预测力）"
            )
        else:
            stage = (
                "前75成交占比未处于自身30日高位，结合上涨占比与大盘广度"
                "观察（描述性，未验证预测力）"
            )
        self.top75_flow = {
            "basis": (
                "前75来自 query_amount_rank 全市场成交额降序；占比分母为同日"
                "stock_daily_qfq 全市场（剔北交所）成交额；30日窗口为 T-30..T-1加当日；"
                "仅描述性，不构成预测"
            ),
            "window": {
                "start": window[0] if window else None,
                "end": window[-1] if window else None,
                "includes_today": True,
                "days": len(days),
            },
            "share_series": share_rows,
            "share_stats": share_stats,
            "missing_dates": missing_dates,
            "new_entrants": entrants,
            "new_entrants_count": len(entrants),
            "exits": exits,
            "exits_count": len(exits),
            "prev_membership_trade_date": prev_day,
            "streak_rows": streak_rows,
            "membership_buckets": {
                "persistent_20plus": sum(
                    1 for r in streak_rows if r["days_in_30d"] >= 20
                ),
                "frequent_10_19": sum(
                    1 for r in streak_rows if 10 <= r["days_in_30d"] < 20
                ),
                "new_or_streak1": sum(
                    1 for r in streak_rows if r["streak_days"] <= 1
                ),
            },
            "top75_breadth": {
                "up": up,
                "down": down,
                "flat": flat,
                "up_ratio": up_ratio,
                "equal_weight_return_pct": equal_weight,
                "market_up_ratio": market_up_ratio,
            },
            "stage_flags": {
                "high_concentration_pctile_ge_75": high_conc,
                "top75_up_ratio_below_50pct": weak,
            },
            "stage_note": stage,
        }

    def _top75_atr_risk(self) -> None:
        """前75 ATR 回撤观察：以近10日最高价为参考入场点，比较当前价回撤的 ATR 倍数。

        仅描述性（ATR14 来自 volatility_state 管道输出；不构成止损指令/买点）。
        """
        tech_top = {
            str(item.get("code")): item
            for item in (self.technical.get("top75") or [])
        }
        rows: list[dict] = []
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            item = tech_top.get(code) or {}
            price_series = (item.get("price_action") or {}).get("series") or []
            vol_latest = (item.get("volatility_state") or {}).get("latest") or {}
            atr_obj = vol_latest.get("atr")
            atr14 = (
                _as_float(atr_obj.get("atr14"))
                if isinstance(atr_obj, dict)
                else _as_float(vol_latest.get("atr14"))
            )
            closes = [
                _as_float(bar.get("close")) for bar in price_series
            ]
            closes = [v for v in closes if v is not None]
            highs = [
                _as_float(bar.get("high")) for bar in price_series
            ]
            highs = [v for v in highs if v is not None]
            close = closes[-1] if closes else _as_float(row.get("latest_price"))
            high5 = max(highs[-5:]) if highs else None
            high10 = max(highs[-TOP75_ATR_VIEW_BARS:]) if highs else None
            dist10 = None
            dist5 = None
            dd10_pct = None
            if atr14 and atr14 > 0 and close is not None:
                if high10 is not None and high10 > 0:
                    dist10 = round((high10 - close) / atr14, 4)
                    dd10_pct = round((high10 - close) / high10 * 100, 4)
                if high5 is not None:
                    dist5 = round((high5 - close) / atr14, 4)
            rows.append(
                {
                    "stock_code": code,
                    "status": item.get("status"),
                    "close": close,
                    "high5": high5,
                    "high10": high10,
                    "atr14": atr14,
                    "drawdown_from_high5_atr": dist5,
                    "drawdown_from_high10_atr": dist10,
                    "drawdown_from_high10_pct": dd10_pct,
                    "entered_1atr_zone": bool(
                        dist10 is not None and dist10 >= 1.0
                    ),
                    "entered_2atr_zone": bool(
                        dist10 is not None and dist10 >= 2.0
                    ),
                }
            )
        rows.sort(
            key=lambda r: -(
                r["drawdown_from_high10_atr"]
                if r["drawdown_from_high10_atr"] is not None
                else -999.0
            )
        )
        self.top75_atr_risk = {
            "basis": (
                "ATR14 取自 volatility_state 管道输出；以近10个交易日最高价为参考入场点，"
                "当前收盘较参考高点回撤 ≥1×ATR14 记入1ATR观察区、≥2×ATR14 记2ATR观察区；"
                "仅描述性风险刻度，不构成止损指令、买卖建议或预测"
            ),
            "lookback_bars": TOP75_ATR_VIEW_BARS,
            "thresholds": {"one_atr": 1.0, "two_atr": 2.0},
            "covered": len(rows),
            "entered_1atr_count": sum(
                1 for r in rows if r["entered_1atr_zone"]
            ),
            "entered_2atr_count": sum(
                1 for r in rows if r["entered_2atr_zone"]
            ),
            "rows": rows,
        }

    def _board_amount_ratio(
        self, series: list[dict], today: str, today_amount: Any, lookback: int
    ) -> float | None:
        prior = [
            point
            for point in series
            if str(point.get("trade_date")) < today
        ][-lookback:]
        if len(prior) < lookback:
            return None
        amounts = [_as_float(p.get("amount")) for p in prior]
        if any(a is None or a <= 0 for a in amounts):
            return None
        today_value = _as_float(today_amount)
        if today_value is None or today_value <= 0:
            return None
        avg = statistics.mean(amounts)  # type: ignore[arg-type]
        return round(today_value / avg, 4) if avg > 0 else None

    def _hot_boards(self) -> None:
        """当日热门板块（今日涨幅前5）＋10日排名、量能环比、领涨/容量票（来自前75）。"""
        levels: dict[str, dict] = {}
        for bt in ("industry_l1", "industry_l2"):
            rows = [
                r for r in self.board_metrics if r.get("board_type") == bt
            ]
            if not rows:
                levels[bt] = {"top_today": [], "top_10d": [], "board_count": 0}
                continue

            def _rank_map(metric: str) -> dict[str, int]:
                ordered = sorted(
                    [r for r in rows if r.get(metric) is not None],
                    key=lambda r: (
                        -(_as_float(r.get(metric)) or 0.0),
                        str(r.get("board_code") or ""),
                    ),
                )
                return {
                    str(r.get("board_name")): index + 1
                    for index, r in enumerate(ordered)
                }

            rank_today = _rank_map("change_percent")
            rank_5 = _rank_map("chg5")
            rank_10 = _rank_map("chg10")
            enriched: list[dict] = []
            for r in rows:
                name = str(r.get("board_name"))
                series = sorted(
                    self.board_series.get((bt, name), []),
                    key=lambda point: str(point.get("trade_date")),
                )
                ind_key = "level2_name" if bt == "industry_l2" else "level1_name"
                related = []
                for x in self.top_rows:
                    code = str(x.get("stock_code") or "")
                    industry = x.get("industry") or self.industry.get(code) or {}
                    if industry.get(ind_key) == name:
                        related.append({**x, "industry": industry})

                def _stock_brief(x: dict) -> dict:
                    return {
                        "stock_code": x.get("stock_code"),
                        "change_percent": x.get("change_percent"),
                        "amount": x.get("amount"),
                        "amount_chg": x.get("amount_chg"),
                        "clv": x.get("clv"),
                        "vol_price": x.get("vol_price"),
                    }

                leaders = [
                    _stock_brief(x)
                    for x in sorted(
                        related,
                        key=lambda x: -(
                            _as_float(x.get("change_percent")) or -999.0
                        ),
                    )[:3]
                ]
                capacity = [
                    _stock_brief(x)
                    for x in sorted(
                        related,
                        key=lambda x: -(_as_float(x.get("amount")) or 0.0),
                    )[:3]
                ]
                enriched.append(
                    {
                        "board_code": r.get("board_code"),
                        "board_name": name,
                        "change_percent": r.get("change_percent"),
                        "chg5": r.get("chg5"),
                        "chg10": r.get("chg10"),
                        "clv": r.get("clv"),
                        "rank_today": rank_today.get(name),
                        "rank_5d": rank_5.get(name),
                        "rank_10d": rank_10.get(name),
                        "amount_today": r.get("amount"),
                        "amount_ratio_5d": self._board_amount_ratio(
                            series, self.trade_date, r.get("amount"), 5
                        ),
                        "amount_ratio_10d": self._board_amount_ratio(
                            series, self.trade_date, r.get("amount"), 10
                        ),
                        "leaders": leaders,
                        "capacity_stocks": capacity,
                    }
                )
            top_today = sorted(
                enriched,
                key=lambda row: -(_as_float(row.get("change_percent")) or -999.0),
            )[:BOARD_HOT_TOP_N]
            top_10d = sorted(
                [row for row in enriched if row.get("chg10") is not None],
                key=lambda row: -(_as_float(row.get("chg10")) or 0.0),
            )[:BOARD_HOT_TOP_N]
            levels[bt] = {
                "board_count": len(enriched),
                "top_today": top_today,
                "top_10d": top_10d,
            }
        self.hot_boards = {
            "basis": (
                "热门板块=当日涨跌幅前5（同时给出5/10日排名）；量能比=当日成交额/前5、"
                "前10交易日均额；领涨票=前75内归属该板块当日涨幅前3，容量票=前75内"
                "成交额前3；仅描述，不作买卖建议或预测"
            ),
            "levels": levels,
        }

    def _board_history_compare(self) -> None:
        """本月 vs 上月（窗口内完整月）vs 去年同月/去年全年（少量只读锚点）。"""
        day = self.trade_date
        current_month = day[:6]
        month_keys = sorted(
            {str(d)[:6] for d in self.board_window if str(d)[:6] < current_month}
        )
        previous_month = month_keys[-1] if month_keys else None

        def _month_return(series: list[dict], month_key: str | None) -> float | None:
            if not month_key:
                return None
            points = sorted(
                [
                    p
                    for p in series
                    if str(p.get("trade_date", "")).startswith(month_key)
                    and _as_float(p.get("close")) is not None
                ],
                key=lambda p: str(p.get("trade_date")),
            )
            if len(points) < 2:
                return None
            first = _as_float(points[0].get("close"))
            last = _as_float(points[-1].get("close"))
            if first is None or last is None or first <= 0:
                return None
            return round((last / first - 1) * 100, 4)

        def _anchor_returns(
            start_key: str, end_key: str
        ) -> dict[tuple[str, str], float]:
            start_anchor = self.board_history_anchors.get(start_key) or {}
            end_anchor = self.board_history_anchors.get(end_key) or {}
            start_map = {
                (str(r.get("board_type")), str(r.get("board_name"))): _as_float(
                    r.get("latest_price")
                )
                for r in (start_anchor.get("rows") or [])
            }
            end_map = {
                (str(r.get("board_type")), str(r.get("board_name"))): _as_float(
                    r.get("latest_price")
                )
                for r in (end_anchor.get("rows") or [])
            }
            out: dict[tuple[str, str], float] = {}
            for key, start_value in start_map.items():
                end_value = end_map.get(key)
                if (
                    start_value is not None
                    and end_value is not None
                    and start_value > 0
                ):
                    out[key] = round((end_value / start_value - 1) * 100, 4)
            return out

        last_year_same = _anchor_returns(
            "last_year_same_start", "last_year_same_end"
        )
        last_year_full = _anchor_returns(
            "last_year_full_start", "last_year_full_end"
        )
        result: dict[str, dict] = {}
        for bt in ("industry_l1", "industry_l2"):
            rows = [
                r for r in self.board_metrics if r.get("board_type") == bt
            ]
            enriched: list[dict] = []
            for r in rows:
                key = (bt, str(r.get("board_name")))
                series = sorted(
                    self.board_series.get(key, []),
                    key=lambda point: str(point.get("trade_date")),
                )
                enriched.append(
                    {
                        "board_code": r.get("board_code"),
                        "board_name": r.get("board_name"),
                        "current_month_return_pct": _month_return(
                            series, current_month
                        ),
                        "previous_month_return_pct": _month_return(
                            series, previous_month
                        ),
                        "last_year_same_month_return_pct": last_year_same.get(key),
                        "last_year_full_return_pct": last_year_full.get(key),
                    }
                )
            metric_keys = (
                "current_month_return_pct",
                "previous_month_return_pct",
                "last_year_same_month_return_pct",
                "last_year_full_return_pct",
            )
            rank_maps: dict[str, dict[str, int]] = {}
            for metric in metric_keys:
                ordered = sorted(
                    [r for r in enriched if r.get(metric) is not None],
                    key=lambda r: (
                        -(_as_float(r.get(metric)) or 0.0),
                        str(r.get("board_code") or ""),
                    ),
                )
                rank_maps[metric] = {
                    str(r.get("board_name")): index + 1
                    for index, r in enumerate(ordered)
                }
            for row in enriched:
                name = str(row.get("board_name"))
                row["rank_current_month"] = rank_maps[
                    "current_month_return_pct"
                ].get(name)
                row["rank_previous_month"] = rank_maps[
                    "previous_month_return_pct"
                ].get(name)
                row["rank_last_year_same_month"] = rank_maps[
                    "last_year_same_month_return_pct"
                ].get(name)
                row["rank_last_year_full"] = rank_maps[
                    "last_year_full_return_pct"
                ].get(name)
                if (
                    row["rank_current_month"] is not None
                    and row["rank_previous_month"] is not None
                ):
                    row["rank_change_vs_previous_month"] = (
                        row["rank_previous_month"] - row["rank_current_month"]
                    )
                else:
                    row["rank_change_vs_previous_month"] = None

            def _top(metric: str, n: int = BOARD_HOT_TOP_N) -> list[dict]:
                return sorted(
                    [r for r in enriched if r.get(metric) is not None],
                    key=lambda r: -(_as_float(r.get(metric)) or 0.0),
                )[:n]

            improvements = sorted(
                [
                    r
                    for r in enriched
                    if r.get("rank_change_vs_previous_month") is not None
                ],
                key=lambda r: -(
                    _as_float(r.get("rank_change_vs_previous_month")) or 0.0
                ),
            )[:BOARD_HOT_TOP_N]
            result[bt] = {
                "top_current_month": _top("current_month_return_pct"),
                "top_previous_month": _top("previous_month_return_pct"),
                "rank_improvements": improvements,
            }
        self.board_history_compare = {
            "basis": (
                "本月=当前自然月至今（窗口内首末收盘价）；上月=窗口内完整上一自然月；"
                "去年同月/去年全年用只读历史锚点日收盘价对拍（锚点日见 history_anchors）；"
                "仅描述性历史对比，不作预测"
            ),
            "months": {
                "current": current_month,
                "previous": previous_month,
            },
            "history_anchors": {
                key: value.get("trade_date")
                for key, value in self.board_history_anchors.items()
            },
            "industry_l1": result.get("industry_l1", {}),
            "industry_l2": result.get("industry_l2", {}),
        }

    def _board_linkage(self) -> None:
        """申万一级/二级板块联动：评窗内日涨跌幅相关系数与同向比例（描述性）。"""
        date_window = sorted(self.board_window)[-BOARD_LINKAGE_WINDOW_DAYS:]
        series_maps: dict[tuple[str, str], dict[str, float]] = {}
        for key, points in self.board_series.items():
            series_maps[key] = {
                str(p.get("trade_date")): value
                for p in points
                if str(p.get("trade_date")) in date_window
                and (value := _as_float(p.get("change_percent"))) is not None
            }
        l1_keys = sorted(
            [k for k in series_maps if k[0] == "industry_l1"],
            key=lambda k: k[1],
        )
        l2_keys = sorted(
            [k for k in series_maps if k[0] == "industry_l2"],
            key=lambda k: k[1],
        )

        def _pair_stats(
            key_a: tuple[str, str], key_b: tuple[str, str]
        ) -> dict | None:
            map_a = series_maps.get(key_a) or {}
            map_b = series_maps.get(key_b) or {}
            common = [
                d for d in date_window
                if d in map_a and d in map_b
            ]
            if len(common) < BOARD_LINKAGE_MIN_COMMON:
                return None
            xs = [map_a[d] for d in common]
            ys = [map_b[d] for d in common]
            mx = statistics.mean(xs)
            my = statistics.mean(ys)
            sx = sum((x - mx) ** 2 for x in xs) ** 0.5
            sy = sum((y - my) ** 2 for y in ys) ** 0.5
            if sx == 0 or sy == 0:
                return None
            corr = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)
            same = sum(1 for x, y in zip(xs, ys) if x * y > 0) / len(common) * 100
            return {
                "left": key_a[1],
                "right": key_b[1],
                "corr": round(corr, 4),
                "same_direction_pct": round(same, 2),
                "common_days": len(common),
            }

        def _top_pairs(
            left: list[tuple[str, str]],
            right: list[tuple[str, str]],
            exclude_same: bool = False,
        ) -> list[dict]:
            pairs: list[dict] = []
            for i, key_a in enumerate(left):
                for j, key_b in enumerate(right):
                    if exclude_same and j <= i:
                        continue
                    if key_a == key_b:
                        continue
                    stats = _pair_stats(key_a, key_b)
                    if stats is not None:
                        pairs.append(stats)
            pairs.sort(key=lambda row: (-row["corr"], row["left"], row["right"]))
            return pairs[:BOARD_LINKAGE_TOP_N]

        l1_pairs = _top_pairs(l1_keys, l1_keys, exclude_same=True)
        l2_pairs = _top_pairs(l2_keys, l2_keys, exclude_same=True)
        l1_l2_pairs = _top_pairs(l1_keys, l2_keys)
        self.board_linkage = {
            "basis": (
                "最近20个交易日内申万官网日涨跌幅原值的皮尔逊相关与同向比例；"
                "跨级配对按所有一级×二级两两计算；仅历史描述，不作领先预测或交易建议"
            ),
            "window_days": date_window,
            "min_common_days": BOARD_LINKAGE_MIN_COMMON,
            "l1_pairs_top": l1_pairs,
            "l2_pairs_top": l2_pairs,
            "l1_l2_pairs_top": l1_l2_pairs,
            "counts": {
                "l1_boards": len(l1_keys),
                "l2_boards": len(l2_keys),
            },
        }

    # ------------------------------------------------------------ v4 技术状态（#338）

    def _technical_states(self) -> None:
        """复用已取日线运行 price_action / volatility_state；零新增 MCP 查询。

        关注池 = 9 指数 + RS 已有的板块极值样本 + 成交额前 75。midday 不计算未完结
        当日 K 线。所有形态、阈值和状态标签均由 indicator-tools 输出。
        """
        section: dict[str, Any] = {
            "status": "ok" if self.mode == "close" else "skipped",
            "rule_version": TECHNICAL_RULE_VERSION,
            "observation_bars": TECHNICAL_OBSERVATION_BARS,
            "basis": (
                "BOLL(20,2) / ATR(14) / MACD(12,26,9) 使用完整已有序列；最近 10 根仅为"
                "观察窗；amount 为统一量能口径；proposal.1 不提升核心结论强度"
            ),
            "indices": [],
            "boards": [],
            "top75": [],
        }
        if self.mode != "close":
            section["reason"] = "midday 当日 K 线未完结，首期仅 close 输出技术状态"
            self.technical = section
            return

        for code in MAJOR_INDICES:
            name = self.index_names.get(code) or (
                self.market_indices.get(code) or {}
            ).get("index_name")
            section["indices"].append(
                self._technical_entry("index", code, name or code, self.index_rows.get(code) or [])
            )
        for item in self.board_rs.get("boards") or []:
            name = str(item.get("board_name") or "")
            code = str(item.get("board_code") or name)
            rows = self.board_series.get(("industry_l2", name), [])
            section["boards"].append(
                self._technical_entry("board", code, name, rows)
            )
        for row in self.top_rows:
            code = str(row.get("stock_code") or "")
            if not code:
                continue
            section["top75"].append(
                self._technical_entry(
                    "stock", code, row.get("stock_name") or code, self.daily.get(code) or []
                )
            )
        entries = section["indices"] + section["boards"] + section["top75"]
        section["summary_counts"] = {
            "total": len(entries),
            "ok": sum(entry["status"] == "ok" for entry in entries),
            "insufficient_data": sum(
                entry["status"] == "insufficient_data" for entry in entries
            ),
            "no_data": sum(entry["status"] == "no_data" for entry in entries),
            "error": sum(entry["status"] == "error" for entry in entries),
        }
        self.technical = section

    def _technical_entry(
        self, kind: str, code: str, name: str, rows: list[dict]
    ) -> dict:
        entry: dict[str, Any] = {
            "kind": kind,
            "code": code,
            "name": name,
            "rows": len(rows),
            "status": "no_data",
            "price_action": None,
            "volatility_state": None,
        }
        if not rows:
            return entry
        payload = {
            "status": "ok",
            "params": {"code": code, f"{kind}_code": code},
            "rows": rows,
        }
        if kind == "stock":
            payload.update(self.daily_meta.get(code) or {})
        outputs: dict[str, dict | None] = {}
        for indicator in ("price_action", "volatility_state"):
            out = self._indicator(
                [indicator, "--tail", str(TECHNICAL_OBSERVATION_BARS)],
                payload,
                f"technical:{kind}:{code}:{indicator}",
            )
            outputs[indicator] = out
            entry[indicator] = out
            if out is not None and out.get("status") == "insufficient_data":
                self.gap(
                    f"技术状态 {kind} {code} {indicator} 数据不足："
                    f"{out.get('message') or '有效历史不足'}"
                )
        statuses = [(out or {}).get("status") for out in outputs.values()]
        if all(status == "ok" for status in statuses):
            entry["status"] = "ok"
        elif any(status not in ("ok", "insufficient_data") for status in statuses):
            entry["status"] = "error"
        elif any(status == "insufficient_data" for status in statuses):
            entry["status"] = "insufficient_data"
        else:
            entry["status"] = "error"
        return entry

    # ------------------------------------------------------------ 汇总与渲染

    def run(self) -> dict:
        steps = (
            ("readiness", self.step_readiness),
            ("index_history", self.step_index_history),
            ("market_indices", self.step_market_indices),
            ("snapshot", self.step_snapshot),
            ("boards_history", self.step_boards_history),
            ("zt_pool", self.step_zt_pool),
            ("lhb", self.step_lhb),
            ("top_daily", self.step_top_daily),
            ("top_industry", self.step_top_industry),
            ("amount_rank", self.step_amount_rank),
            ("indicators", self.step_indicators),
            ("weekly_labels", self.step_weekly_labels),
            ("financials", self.step_financials),
            ("overseas_anchors", self.step_overseas_anchors),
            ("mx_consensus", self.step_mx_consensus),
            ("mx_flow", self.step_mx_flow),
            ("minute60", self.step_minute60),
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
        if self.mode == "close":
            core_order = (*CORE_INPUT_SLOTS, *CORE_COVERAGE_SLOTS)
            readiness = {
                slot: self.readiness[slot]
                for slot in core_order
                if slot in self.readiness
            }
            readiness.update(
                {
                    table: info
                    for table, info in self.readiness.items()
                    if table not in readiness
                }
            )
            core_slots = core_order
        else:
            # midday 午市维持既有就绪台账顺序与旧核心集（ADR 0034 §1）
            readiness = dict(self.readiness)
            core_slots = MIDDAY_CORE_SLOTS
        snapshot_block = {
            "role": (
                "non_core_cross_check" if self.mode == "close" else "midday_primary"
            ),
            "available": bool(
                self.snapshot_cross and self.snapshot_cross.get("available")
            ),
            "aggregates": self.snapshot_aggregates,
            "prev_trade_date": self.prev_trade_date,
            "prev_aggregates": self.prev_aggregates,
            "amount_chg_pct": (
                self.daily_market_block.get("amount_chg_pct")
                if self.mode == "close" and self.daily_market_block
                else _amount_chg_pct(self.snapshot_aggregates, self.prev_aggregates)
            ),
            "top_count": len(self.top_rows),
            "cross": self.snapshot_cross,
        }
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
            "readiness": readiness,
            "core_missing_permanent": [
                slot
                for slot in core_slots
                if (self.readiness.get(slot) or {}).get("verdict")
                in ("未采集", "采集失败")
            ],
            "snapshot": snapshot_block,
            "market_daily": self.daily_market_block,
            "market_daily_series": self.market_daily_series,
            "drawdown_indicators": self.drawdown_indicators,
            "board_crash_probe": self.board_crash_probe,
            "top75_flow": self.top75_flow,
            "top75_atr_risk": self.top75_atr_risk,
            "hot_boards": self.hot_boards,
            "board_history_compare": self.board_history_compare,
            "board_linkage": self.board_linkage,
            "indices": [
                {
                    "index_code": code,
                    "index_name": self.index_names.get(code)
                    or (self.market_indices.get(code) or {}).get("index_name"),
                    "market": _market_row(self.market_indices.get(code)),
                    # 三表字段（D11）：daily / ma5 / ma20 / ma20_amount / ma_order /
                    # ma20_spread_pct / last5_change_pct，close 模式外键恒在、值 null
                    **(self.index_tables.get(code) or _empty_index_table()),
                    "clv": self._index_clv_fields(code)[0],
                    "clv_label": self._index_clv_fields(code)[1],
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
            # 板块轮动排名矩阵（#289 R1–R7）：industry_l1/industry_l2 × gain/loss，按日期新→旧
            "board_rotation": self.board_rotation,
            # 相对强弱曲线（#317 V4–V12，探索类）：10 板块 × 9 指数 × 20 点 + 斜率 + 采样点
            "board_rs": self.board_rs,
            # v4 技术状态（#338）：两个组合管道结果；midday status=skipped。
            "technical": self.technical,
            # 周线趋势成色标签与财报排雷/兑现门槛（#439，ADR 0035 §5/§8）；midday skipped
            "weekly_labels": self.weekly_labels,
            "financials": self.financials,
            # 海外收盘锚点 4 锚点与非核心披露（#441，ADR 0038）；midday skipped
            "overseas_anchors": self.overseas_anchors,
            # 妙想窄池增强槽位（#444，ADR 0037；非核心、非预测因子）；midday skipped
            "mx_consensus": self.mx_consensus,
            "mx_flow": self.mx_flow,
            # 60 分钟线三层消费（Spec #431 T13 / ADR 0036 / ADR 0039；midday skipped）
            "minute60": self.minute60,
            # 三池（#291 L1–L7）：当日概览 + 当日板块分布（申万一级）+ 10 日回溯（不含当日）
            "zt_pool": self.pool_section,
            "lhb": {
                table: {
                    "count": len(rows),
                    "rows": _lhb_preview(table, rows),
                }
                for table, rows in self.lhb.items()
            },
            "top75": [self._top_entry(row) for row in self.top_rows],
            # 成交额前 75 结构分析（#294 票 B）：52 周中位/分位（表 A）+ 30 日上榜次数（表 B）
            # 与六张榜（A1–A4 / B1–B2，并列全列）
            "top75_52w": self.top75_52w,
            "top75_30d_rank": self.top75_30d_rank,
            "top75_rankings": _top75_rankings_section(
                self.top75_52w,
                self.top75_30d_rank,
                self.top75_30d_meta,
                self.trade_date,
            ),
            "data_gaps": self.data_gaps,
            "failures": self.failures,
        }

    def _index_clv_fields(
        self, code: str
    ) -> tuple[float | None, str | None]:
        row = next(
            (
                item for item in self.index_rows.get(code) or []
                if str(item.get("trade_date")) == self.trade_date
            ),
            None,
        )
        if not row:
            return None, None
        return _clv_values(row.get("close"), row.get("high"), row.get("low"))

    def _top_clv_fields(
        self, code: str
    ) -> tuple[float | None, str | None]:
        row = next(
            (
                item for item in self.daily.get(code) or []
                if str(item.get("trade_date")) == self.trade_date
            ),
            None,
        )
        if not row:
            return None, None
        return _clv_values(row.get("close"), row.get("high"), row.get("low"))

    def _top_entry(self, row: dict) -> dict:
        code = str(row.get("stock_code") or "")
        industry = self.industry.get(code)
        metrics = self.top_metrics.get(code, {})
        clv, clv_label = self._top_clv_fields(code)
        entry = {
            "stock_code": code,
            "stock_name": row.get("stock_name"),
            "amount": row.get("amount"),
            "change_percent": row.get("change_percent"),
            "latest_price": row.get("latest_price"),
            "clv": clv,
            "clv_label": clv_label,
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


def _point_last_value(series: list[dict]) -> Any:
    """管道 series 末点的唯一数值列（排除 trade_date）；空 series → None。"""
    if not series:
        return None
    point = series[-1]
    return next((v for k, v in point.items() if k != "trade_date"), None)


def _point_value_map(series: list[dict]) -> dict[str, float]:
    """管道 series → {trade_date: 唯一数值列}（null 点跳过）。"""
    out: dict[str, float] = {}
    for point in series:
        value = next((v for k, v in point.items() if k != "trade_date"), None)
        if value is not None:
            out[str(point.get("trade_date"))] = value
    return out


def _top_with_ties(
    rows: list[dict], *, descending: bool = True, limit: int = TOP75_RANK_TOP_N
) -> list[dict]:
    """并列全列（#294 M10）：排序取前 limit，第 limit 名并列时向后全取。

    rows = [{"code", "stock_name", "value"}]；同值按 code 升序，不截断并列。
    """
    ordered = sorted(
        rows,
        key=lambda r: (
            -float(r["value"]) if descending else float(r["value"]),
            str(r.get("code") or ""),
        ),
    )
    if len(ordered) <= limit:
        return ordered
    threshold = float(ordered[limit - 1]["value"])
    if descending:
        return [r for r in ordered if float(r["value"]) >= threshold]
    return [r for r in ordered if float(r["value"]) <= threshold]


def _top75_rankings_section(
    entries_52w: list[dict],
    entries_30d: list[dict],
    meta_30d: dict,
    trade_date: str,
) -> dict:
    """六张榜（#294 M5/M10）：A1–A4 只收 52 周样本足够的股票（剔除样本不足者），
    B1–B2 覆盖今日前 75；并列全列。"""
    diff_rows = [
        {"code": e["code"], "stock_name": e.get("stock_name"), "value": e.get("diff")}
        for e in entries_52w
        if e.get("status") == "ok" and e.get("diff") is not None
    ]
    rank_rows = [
        {
            "code": e["code"],
            "stock_name": e.get("stock_name"),
            "value": e.get("pct_rank"),
        }
        for e in entries_52w
        if e.get("status") == "ok" and e.get("pct_rank") is not None
    ]
    days_rows = [
        {"code": e["code"], "stock_name": e.get("stock_name"), "value": e.get("days")}
        for e in entries_30d
        if e.get("days") is not None
    ]
    return {
        "top_n": TOP75_RANK_TOP_N,
        "tie_policy": "并列全列（第 10 名并列时向后全取，M10）",
        "window_52w": {
            "calendar_days": TOP75_52W_CALENDAR_DAYS,
            "start": shift_date(trade_date, -TOP75_52W_CALENDAR_DAYS),
            "end": trade_date,
            "min_rows": TOP75_52W_MIN_ROWS,
            "insufficient_note": TOP75_INSUFFICIENT_NOTE,
        },
        "window_30d": dict(meta_30d or {}),
        "a1_diff_max": _top_with_ties(diff_rows, descending=True),
        "a2_diff_min": _top_with_ties(diff_rows, descending=False),
        "a3_pct_rank_max": _top_with_ties(rank_rows, descending=True),
        "a4_pct_rank_min": _top_with_ties(rank_rows, descending=False),
        "b1_days_max": _top_with_ties(days_rows, descending=True),
        "b2_days_min": _top_with_ties(days_rows, descending=False),
        "basis": (
            "A1–A4：差值/分位取 52 周窗口管道输出（window_median / pct_rank，"
            "--on close，窗口 = 该股窗口行数），样本不足 20 日者剔除不排序；"
            "B1–B2：窗口 T-30..T-1（不含当日）逐日 query_amount_rank(limit=75) "
            "的入选天数；单位：差值 元、分位 0~100、次数 天"
        ),
    }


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


_MX_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_MX_LEDGER_INT_KEYS = (
    "ttl_days",
    "budget",
    "due",
    "batches",
    "pool_size",
    "trigger_count",
    "requests",
    "rows",
    "deferred_codes",
    "unfinished_codes",
)


def _mx_parse_ledger_detail(detail: Any) -> dict:
    """解析妙想两槽台账 detail（半结构化 `k=v; ...; partial_error: ...`）。

    披露字段只从只读台账 detail 提取；缺失保持 None/空列表，不猜不补。
    """
    text = str(detail).strip() if detail is not None else ""
    out: dict[str, Any] = {
        "raw": text or None,
        "pool_date": None,
        "pool_fallback": None,
        "ttl_days": None,
        "budget": None,
        "due": None,
        "batches": None,
        "pool_size": None,
        "trigger_count": None,
        "requests": None,
        "rows": None,
        "deferred_codes": None,
        "unfinished_codes": None,
        "ignored_codes": [],
        "missing_codes": [],
        "unexpected_entities": [],
        "partial_error": None,
        "no_due": False,
        "no_trigger": False,
        "pool_unavailable": "pool_unavailable" in text,
        "config_error": "config_error" in text,
        "quota_exhausted": "quota_exhausted" in text,
    }

    def _assign(key: str, value: str) -> None:
        value = value.strip()
        if key == "pool_date":
            out["pool_date"] = value or None
        elif key == "pool_fallback":
            lowered = value.lower()
            out["pool_fallback"] = (
                True if lowered == "true" else (False if lowered == "false" else None)
            )
        elif key in _MX_LEDGER_INT_KEYS:
            try:
                out[key] = int(value)
            except ValueError:
                out[key] = None
        elif key in ("ignored_codes", "missing_codes", "unexpected_entities"):
            items = [item.strip() for item in value.split(",") if item.strip()]
            out[key] = sorted(set(out[key]) | set(items))

    def _parse_segment(segment: str) -> None:
        if segment == "no_due":
            out["no_due"] = True
            return
        if segment == "no_trigger":
            out["no_trigger"] = True
            return
        if "=" not in segment:
            return
        key, value = segment.split("=", 1)
        _assign(key.strip(), value)

    tail: str | None = None
    for marker in ("partial_error:", "partial_error="):
        index = text.find(marker)
        if index != -1:
            tail = text[index + len(marker):].strip()
            break
    if tail is not None:
        out["partial_error"] = tail or None
    for segment in [part.strip() for part in text.split(";") if part.strip()]:
        if segment.startswith("partial_error"):
            continue
        _parse_segment(segment)
    if tail:
        for segment in [part.strip() for part in tail.split(";") if part.strip()]:
            _parse_segment(segment)
    return out


def _mx_fetched_at_age_days(fetched_at: Any, trade_date: str) -> int | None:
    """fetched_at（UTC ISO）所在上海自然日与复盘日之差（天；>=0 早于复盘日）。"""
    if not fetched_at:
        return None
    try:
        day = parse_date(str(trade_date))
    except (TypeError, ValueError):
        return None
    text = str(fetched_at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local_day = moment.astimezone(_MX_SHANGHAI_TZ).date()
    return (day - local_day).days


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


def _trading_calendar(index_rows: dict[str, list[dict]]) -> list[str]:
    """交易日历（升序）：九条 `index_daily` 序列日期的并集（指数共用交易日历）。"""
    return sorted(
        {
            str(row.get("trade_date"))
            for rows in index_rows.values()
            for row in rows
            if row.get("trade_date")
        }
    )


def _index_trading_dates(
    index_rows: dict[str, list[dict]], n: int = LAST5_TRADING_DAYS
) -> list[str]:
    """最近 n 个交易日：九条 `index_daily` 序列日期的并集（指数共用交易日历），升序。

    近 5 日涨跌序列表头按此对齐（#288 D7）——某指数缺日时该日值记 null、不把更早
    的交易日挤进 5 列（否则 5 列实际跨 6 个交易日）。
    """
    return _trading_calendar(index_rows)[-n:]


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


def _index_range_close(
    rows: list[dict] | None, market_row: dict | None, mode: str
) -> Any:
    """区间位置用的收盘价（ADR 0034 §3）：取 `index_daily` 末日行收盘。

    close 模式不用 `market_indices.latest_price` 兜底当日收盘/区间位置；`midday`
    保留既有快照回退（午市单表行为不变）。
    """
    close = rows[-1].get("close") if rows else None
    if close is None and mode != "close":
        close = (market_row or {}).get("latest_price")
    return close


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


def _rank_board_rows(
    rows: list[dict], *, descending: bool, limit: int = BOARD_ROTATION_TOP_N
) -> list[dict]:
    """板块每日榜单（#289 R4/R6）：按 change_percent 降序（涨幅榜）/ 升序（跌幅榜），
    同值按 board_code 升序（稳定可复现），不剔负值行；change_percent 取原值不重算。
    值缺失的行排在末位（不丢弃，仍在 10 行内）。"""
    def _key(row: dict) -> tuple:
        value = _as_float(row.get("change_percent"))
        code = str(row.get("board_code") or "")
        number = value if value is not None else 0.0
        return (value is None, -number if descending else number, code)

    ordered = sorted(rows, key=_key)[:limit]
    return [
        {
            "rank": index + 1,
            "board_code": row.get("board_code"),
            "board_name": row.get("board_name"),
            "change_percent": _as_float(row.get("change_percent")),
        }
        for index, row in enumerate(ordered)
    ]


def _is_st_flag(row: dict) -> bool | None:
    """`zt_pool.is_st` 原值归一：1/True→True，0/False→False，缺失/other→None。"""
    value = row.get("is_st")
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "t", "yes", "是"):
        return True
    if text in ("0", "false", "f", "no", "否"):
        return False
    return None


def _pool_row_entry(row: dict) -> dict:
    """当日池内个股明细（#291 L12）：原样透传池内已有列，缺列 → null。"""
    return {key: row.get(key) for key in _POOL_DETAIL_KEYS}


def _pool_detail_order(pool: str):
    """明细行序：涨停按连板降序再代码；跌停/炸板按首封时间升序再代码（时间分布可直读）。"""
    if pool == "zt":
        return lambda row: (
            -(_consecutive_boards(row) or 0),
            str(row.get("stock_code") or ""),
        )
    return lambda row: (
        str(row.get("limit_up_time") or "99:99"),
        str(row.get("stock_code") or ""),
    )


def _consecutive_boards(row: dict) -> int | None:
    """`consecutive_boards` 同花顺源原值（L4，不重算）；缺失/null → None（不补 1）。"""
    value = row.get("consecutive_boards")
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _consecutive_distribution(rows: list[dict]) -> tuple[list[dict], int]:
    """当日涨停行 `consecutive_boards` 原值分布（降序）+ 该列为 null 的行数。"""
    counts: dict[int, int] = {}
    missing = 0
    for row in rows:
        boards = _consecutive_boards(row)
        if boards is None:
            missing += 1
            continue
        counts[boards] = counts.get(boards, 0) + 1
    distribution = [
        {"consecutive_boards": boards, "count": count}
        for boards, count in sorted(counts.items(), reverse=True)
    ]
    return distribution, missing


def _zb_rate_pct(zt: int, zb: int) -> float | None:
    """炸板率 % = 炸板家数 ÷（涨停家数 + 炸板家数）× 100（唯一出处：第三节）。分母 0 → None。"""
    total = zt + zb
    if total <= 0:
        return None
    return round(zb / total * 100, 2)


def _pool_failed_in_ledger(detail: Any, pool: str) -> bool:
    """台账 detail 的 `partial_error=` 段是否点名该池失败（L7）。

    成功池在 detail 里同样以 `zt: rows=N` 出现，全文匹配会误判，只认 partial_error 段。
    """
    text = str(detail or "")
    index = text.find(_LEDGER_PARTIAL_ERROR_MARKER)
    if index < 0:
        return False
    segment = text[index + len(_LEDGER_PARTIAL_ERROR_MARKER):]
    return bool(re.search(rf"(?:^|;)\s*{re.escape(pool)}\s*:", segment))


def _pool_day_verdict(
    count: int, day_total: int, pool: str, ledger_row: dict | None
) -> str:
    """单日单池判定（L7）：「就绪」/「未采集」/「采集失败」/「上游确认无数据」。

    行数 0 时按台账归因：台账无行（启用前或未采集）按未采集同等；台账 error 为采集
    失败；detail 的 partial_error 段点名该池为未采集；台账 empty（no_data_for_date）
    或同日他池有行且无该池失败文本 = 上游确认无数据（正常空池）。
    """
    if count > 0:
        return "就绪"
    if ledger_row is None:
        return "未采集"
    status = str(ledger_row.get("status") or "")
    if status == "error":
        return "采集失败"
    if _pool_failed_in_ledger(ledger_row.get("detail"), pool):
        return "未采集"
    if status == "empty" or ledger_row.get("error_kind") == "no_data_for_date":
        return "上游确认无数据"
    if day_total > 0:
        return "上游确认无数据"
    return "未采集"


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
        "| 20日涨跌% | 20日区间位置% | 20日区间(低~高) | CLV |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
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
            f"| {span} | {_clv_text(item)} |"
        )
    lines.append("")
    lines.append("- CLV = (close − low)/(high − low)，high==low 标「一字」；只作承接证伪，CLV ≤ 0.1 不作买点、不进选股排序。")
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


def _fmt_signed(value: Any, digits: int = 2) -> str:
    """带符号 2 位小数（+1.05 / -0.32）；缺值 → 「—」。"""
    number = _as_float(value)
    if number is None:
        return "—"
    return f"{number:+.{digits}f}"

def _clv_text(row: dict) -> str:
    """CLV 展示：一字优先、缺值「—」、其余 4 位小数。"""
    label = row.get("clv_label")
    if label:
        return str(label)
    value = _as_float(row.get("clv"))
    return "—" if value is None else f"{value:.4f}"


def _render_board_rotation(summary: dict) -> list[str]:
    """板块轮动排名矩阵（#289 R1/R2）：四张表 = 一级/二级 × 涨幅/跌幅，各 10 行。"""
    lines: list[str] = []
    rotation = summary.get("board_rotation") or {}
    if not rotation:
        return lines
    titles = (
        ("industry_l1", "gain", "表 A · 一级行业每日涨幅前 10"),
        ("industry_l1", "loss", "表 B · 一级行业每日跌幅前 10"),
        ("industry_l2", "gain", "表 C · 二级行业每日涨幅前 10"),
        ("industry_l2", "loss", "表 D · 二级行业每日跌幅前 10"),
    )
    top_n = int(rotation.get("top_n") or BOARD_ROTATION_TOP_N)
    for board_type, side, title in titles:
        block = ((rotation.get(board_type) or {}).get(side)) or []
        lines.append(f"### {title}")
        lines.append("")
        if not block:
            lines.append("- 无数据（板块窗口缺失，见数据缺口）")
            lines.append("")
            continue
        dates = [str(day.get("trade_date") or "—") for day in block]
        lines.append("| 排名 | " + " | ".join(dates) + " |")
        lines.append("|---|" + "---|" * len(dates))
        for rank in range(1, top_n + 1):
            cells: list[str] = []
            for day in block:
                hit = next(
                    (r for r in day.get("rows") or [] if r.get("rank") == rank), None
                )
                if not hit:
                    cells.append("—")  # 缺日整列「—」或该日榜单不足 10 行
                else:
                    cells.append(
                        f"{hit.get('board_name')} "
                        f"{_fmt_signed(hit.get('change_percent'))}"
                    )
            lines.append(f"| {rank} | " + " | ".join(cells) + " |")
        lines.append("")
    lines.append(
        "口径：申万官网口径（current 当日 / trend 历史）；逐日 change_percent 原值"
        "（不做 chg 重算）；同值按 board_code 升序；不剔负值行；缺日整列「—」。"
    )
    lines.append("")
    return lines


def _render_pool_section(summary: dict) -> list[str]:
    """三池（#291）：概览 / 当日板块分布（申万一级）/ 10 日回溯 / 三池缺口。"""
    lines: list[str] = []
    pool = summary.get("zt_pool") or {}
    if not pool:
        return lines
    overview = pool.get("overview") or {}
    counts = overview.get("counts") or {}
    lines.append("### ① 三池概览")
    lines.append("")
    lines.append(
        "| 涨停家数 | 跌停家数 | 炸板家数 | 炸板率% | 最高连板 |"
    )
    lines.append("|---|---|---|---|---|")
    lines.append(
        f"| {counts.get('zt', '—')} | {counts.get('dt', '—')} "
        f"| {counts.get('zb', '—')} | {_fmt(overview.get('zb_rate_pct'))} "
        f"| {overview.get('max_consecutive_boards', '—')} |"
    )
    lines.append("")
    distribution = overview.get("consecutive_boards_distribution") or []
    if distribution:
        lines.append(
            "- 连板梯队（`consecutive_boards` 原值分布，"
            + "、".join(
                f"{item['consecutive_boards']} 板 {item['count']} 只"
                for item in distribution
            )
            + "）"
        )
    else:
        lines.append("- 连板梯队：无涨停行（或 consecutive_boards 全为 null）")
    lines.append(
        "- 口径：炸板率 = 炸板家数 ÷（涨停家数 + 炸板家数）× 100（全报告唯一出处）；"
        "连板梯队与晋级率以 `limit_up.close` 的 promote 输出为准，本表为原值分布。"
    )
    lines.append("")

    today = pool.get("today") or {}
    lines.append("### ①附 · 当日跌停 / 炸板明细（L12）")
    lines.append("")
    for key, title, extra_col, extra_attr in (
        ("dt", "跌停", "limit_up_type", "limit_up_type"),
        ("zb", "炸板", "zb_info", "zb_info"),
    ):
        rows = today.get(key) or []
        if not rows:
            lines.append(f"- {title}：当日无行")
            continue
        lines.append(f"| {title}代码 | 名称 | 涨跌幅% | 首封时间 | {extra_col} |")
        lines.append("|---|---|---|---|---|")
        for row in rows:
            lines.append(
                f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} "
                f"| {_fmt(_as_float(row.get('change_percent')))} "
                f"| {row.get('limit_up_time') or '—'} "
                f"| {row.get(extra_attr) or '—'} |"
            )
    lines.append("")
    lines.append(
        "- 口径：跌停只给家数 + 明细（不做连板跌停、不做跌停题材归因——dt 行无 "
        "`consecutive_boards`/`reason_type`）；炸板给家数 + `zb_info` 原值；"
        "ST 只读 `zt_pool.is_st` 原值（1 是 / 0 否 / null 未知；官方池含 ST），"
        "不使用 `stock_daily_qfq.is_st`，不新增名称前缀过滤。"
    )
    lines.append("")

    industry = pool.get("industry") or {}
    lines.append("### ③ 当日板块分布（申万一级，只列有家数的行业）")
    lines.append("")
    level1 = industry.get("level1") or []
    if level1:
        lines.append("| 一级行业 | 涨停 | 跌停 | 炸板 | 合计 |")
        lines.append("|---|---|---|---|---|")
        for bucket in level1:
            lines.append(
                f"| {bucket.get('level1_name') or bucket.get('level1_code')} "
                f"| {bucket.get('zt')} | {bucket.get('dt')} | {bucket.get('zb')} "
                f"| {bucket.get('total')} |"
            )
        lines.append("")
    else:
        lines.append("- 无（当日三池无行或归属未确认）")
        lines.append("")
    unattributed = industry.get("unattributed") or {}
    if unattributed.get("total"):
        lines.append(
            f"- 归属未确认 {unattributed.get('total')} 只（涨停 {unattributed.get('zt')} / "
            f"跌停 {unattributed.get('dt')} / 炸板 {unattributed.get('zb')}）："
            f"{', '.join(industry.get('unattributed_codes') or [])}"
        )
        lines.append("")
    lines.append(
        "- 口径：归属 = 申万成分字典 point-in-time（`effective_date ≤ trade_date`），"
        "逐股查询；只覆盖当日三池个股。"
    )
    lines.append("")

    lookback = pool.get("lookback") or {}
    lines.append("### ④ 10 日回溯（今日三池个股的窗口轨迹）")
    lines.append("")
    lines.append(
        f"- 窗口 {lookback.get('window_start') or '—'}–{lookback.get('window_end') or '—'}"
        f"（T-10..T-1，不含当日）；今日三池 {lookback.get('total_today_stocks')} 只，"
        f"窗口内至少一次入选 {len(lookback.get('rows') or [])} 只，"
        f"其余 {lookback.get('omitted_count')} 只不进表。"
    )
    lines.append("")
    rows = lookback.get("rows") or []
    if rows:
        lines.append(
            "| 代码 | 名称 | 今日池 | 今日连板 | 10日涨停 | 10日跌停 | 10日炸板 "
            "| 最高连板 | 涨停日期串 |"
        )
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for row in rows:
            pools = "/".join(POOL_LABELS.get(p, p) for p in row.get("today_pools") or [])
            dates = row.get("zt_dates") or []
            lines.append(
                f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} | {pools} "
                f"| {_fmt(row.get('today_consecutive_boards'), 0)} "
                f"| {row.get('zt_count')} | {row.get('dt_count')} | {row.get('zb_count')} "
                f"| {_fmt(row.get('max_consecutive_boards'), 0)} "
                f"| {', '.join(dates) or '—'} |"
            )
        lines.append("")
    else:
        lines.append("- 无（窗口内今日三池个股均无入选记录）")
        lines.append("")
    lines.append(
        "- 口径：次数 = 窗口内 `pool_type` 行数（不含当日）；最高连板 = 窗口内涨停行 "
        "`consecutive_boards` 同花顺源原值（无涨停行 → 「—」）；缺池日不补 0，"
        "次数为可得日下界。"
    )
    lines.append("")

    lines.append("### ⑥ 三池数据缺口（缺池日）")
    lines.append("")
    missing_days = lookback.get("missing_days") or []
    if missing_days:
        lines.append("| 交易日 | 缺池 | 判定 | 台账 detail |")
        lines.append("|---|---|---|---|")
        day_map = {d.get("trade_date"): d for d in lookback.get("days") or []}
        for item in missing_days:
            day = item.get("trade_date")
            verdicts = item.get("verdicts") or {}
            ledger = (day_map.get(day) or {}).get("ledger") or {}
            lines.append(
                f"| {day} | {'/'.join(POOL_LABELS.get(p, p) for p in item.get('pools') or [])} "
                f"| {'；'.join(f'{p}={verdicts.get(p)}' for p in item.get('pools') or [])} "
                f"| {(ledger.get('detail') or '—')} |"
            )
        lines.append("")
    else:
        lines.append("- 无（窗口内三池逐日齐全）")
        lines.append("")
    lines.append(
        "- 判定：单日单池行数 0 且台账 `detail` 的 `partial_error=` 段点名该池 → 「未采集」，"
        "该日该池标「—」、不补 0；台账无行（启用前）按未采集同等；台账 `empty`（"
        "no_data_for_date）为上游确认无数据。"
    )
    lines.append("")
    lines.append(
        "- 换源注记：zt_pool 三池自 20261218 起由同花顺官方 REST（fuyao）单源采集"
        "（ADR 0024），官方池含 ST，涨跌停家数与炸板率按官方口径解释；换源日前后不作"
        "同口径跨日比较。"
    )
    lines.append("")
    return lines


def _index_name_map(summary: dict) -> dict[str, str]:
    """指数代码 → 中文名（#317 V1：全文以中文指数名指代，不裸代码）。"""
    mapping: dict[str, str] = {}
    for item in summary.get("indices") or []:
        code = str(item.get("index_code") or "")
        name = item.get("index_name")
        if code and name:
            mapping[code] = str(name)
    for section in (
        summary.get("index_corr") or {},
        summary.get("board_rs") or {},
    ):
        for entry in section.get("indices") or []:
            code = str(entry.get("index_code") or "")
            name = entry.get("index_name")
            if code and name:
                mapping.setdefault(code, str(name))
    return mapping


def _render_top75_52w(summary: dict) -> list[str]:
    """§四 新增：表 A（52 周位置）、榜 A1–A4、表 B（30 日上榜次数）、榜 B1–B2（#294）。"""
    lines: list[str] = []
    rankings = summary.get("top75_rankings") or {}
    window_52w = rankings.get("window_52w") or {}
    window_30d = rankings.get("window_30d") or {}

    lines.append("### 表 A · 52 周位置（今日前 75，按分位降序）")
    lines.append("")
    lines.append("| 代码 | 名称 | 收盘 | 52 周中位数 | 差值(元) | 分位% |")
    lines.append("|---|---|---|---|---|---|")
    for entry in summary.get("top75_52w") or []:
        if entry.get("status") == "ok":
            lines.append(
                f"| {entry.get('code')} | {entry.get('stock_name') or '—'} "
                f"| {_fmt(_as_float(entry.get('close')))} "
                f"| {_fmt(_as_float(entry.get('median')))} "
                f"| {_fmt_signed(entry.get('diff'))} "
                f"| {_fmt(_as_float(entry.get('pct_rank')))} |"
            )
        elif entry.get("status") == TOP75_INSUFFICIENT_STATUS:
            note = TOP75_INSUFFICIENT_NOTE
            lines.append(
                f"| {entry.get('code')} | {entry.get('stock_name') or '—'} "
                f"| {note} | {note} | {note} | {note} |"
            )
        else:
            lines.append(
                f"| {entry.get('code')} | {entry.get('stock_name') or '—'} "
                "| — | — | — | — |"
            )
    lines.append("")
    skipped = [
        entry
        for entry in summary.get("top75_52w") or []
        if entry.get("status") not in ("ok", TOP75_INSUFFICIENT_STATUS)
    ]
    if skipped:
        lines.append(
            "- 未计算（序列/指标缺失）："
            + "、".join(
                f"{entry.get('code')}（{entry.get('note') or entry.get('status')}）"
                for entry in skipped
            )
        )
        lines.append("")
    lines.append(
        f"- 表 A 口径：窗口 = 复盘日 T 前推 {window_52w.get('calendar_days', 365)} "
        f"自然日内的全部交易日（{window_52w.get('start') or '—'}–"
        f"{window_52w.get('end') or '—'}，样本根数见 `top75_52w[].rows`）；"
        "中位数 / 分位取 `window_median` / `pct_rank` 管道输出（`--on close`，窗口 = "
        "该股窗口行数）；差值(元) = 收盘 − 52 周中位数（绝对差，正 = 高于中位）；"
        "分位% = 该股当前收盘价在其 52 周收盘序列里的排名百分位"
        "（≤ 当前值的根数 ÷ 有效根数 × 100，0~100）——与「20 日区间位置」"
        "((c−low)/(high−low)) **不是同一口径，名字不得混用**；窗口内交易日 < "
        f"{window_52w.get('min_rows', 20)} 的股票写「{TOP75_INSUFFICIENT_NOTE}」、"
        "不出数不参与排序；每榜前 10，第 10 名并列时向后全取。"
    )
    lines.append("")

    value_formats = {
        "a1_diff_max": lambda v: _fmt_signed(v),
        "a2_diff_min": lambda v: _fmt_signed(v),
        "a3_pct_rank_max": lambda v: _fmt(_as_float(v)),
        "a4_pct_rank_min": lambda v: _fmt(_as_float(v)),
        "b1_days_max": lambda v: _fmt(_as_float(v), 0),
        "b2_days_min": lambda v: _fmt(_as_float(v), 0),
    }
    for key, title in _TOP75_RANK_TITLES:
        rows = rankings.get(key) or []
        lines.append(f"### {title}")
        lines.append("")
        if not rows:
            lines.append("- 无（样本不足或数据缺失）")
            lines.append("")
            continue
        lines.append("| 代码 | 名称 | 值 |")
        lines.append("|---|---|---|")
        for row in rows:
            lines.append(
                f"| {row.get('code')} | {row.get('stock_name') or '—'} "
                f"| {value_formats[key](row.get('value'))} |"
            )
        lines.append("")

    lines.append("### 表 B · 30 日上榜次数（今日前 75）")
    lines.append("")
    lines.append("| 代码 | 名称 | 上榜次数 |")
    lines.append("|---|---|---|")
    for entry in summary.get("top75_30d_rank") or []:
        lines.append(
            f"| {entry.get('code')} | {entry.get('stock_name') or '—'} "
            f"| {entry.get('days')} |"
        )
    lines.append("")
    lines.append(
        f"- 表 B 注：窗口 `{window_30d.get('window_start') or '—'}–"
        f"{window_30d.get('window_end') or '—'}`（T-30..T-1，不含当日）；"
        "全市场成交额按 `stock_daily_qfq.amount` 降序逐日重排、每日取前 75；"
        "单位万元（ADR 0006）。某日无行 → 次数为可得日下界（见数据缺口）。"
    )
    lines.append("")
    return lines


def _render_rs_summary_line(summary: dict) -> str:
    """§五 正文只给一句 RS 文字概括（#317 V9）；明细进附录。"""
    section = summary.get("board_rs") or {}
    curves = section.get("series") or []
    label = RS_EXPLORATORY_LABEL
    if not curves:
        return f"- 相对强弱（RS，{label}）：无（见数据缺口）"
    by_board: dict[str, list[float]] = {}
    for curve in curves:
        slope = curve.get("slope")
        if slope is None:
            continue
        by_board.setdefault(str(curve.get("board_name")), []).append(float(slope))
    if not by_board:
        return f"- 相对强弱（RS，{label}）：斜率不可算（见数据缺口）"
    means = {
        name: round(sum(values) / len(values), 4)
        for name, values in by_board.items()
    }
    best = max(means, key=lambda name: means[name])
    worst = min(means, key=lambda name: means[name])
    return (
        f"- 相对强弱（RS，{label}）：申万二级 {len(means)} 个样本板块相对 "
        f"{len(section.get('indices') or [])} 个指数的 20 日 RS 斜率均值最高 "
        f"{best}（{_fmt_signed(means[best], 4)}%/交易日）、最低 {worst}"
        f"（{_fmt_signed(means[worst], 4)}%/交易日）；{len(curves)} 条曲线明细见附录"
    )


def _render_board_rs_appendix(summary: dict) -> list[str]:
    """附录：10 板块 × 9 指数 = 90 条 RS 曲线的采样点与斜率（#317 V9），探索类。"""
    section = summary.get("board_rs") or {}
    curves = section.get("series") or []
    if not section:
        return []
    lines: list[str] = []
    lines.append(f"## 附录 · 相对强弱（RS）曲线（{RS_EXPLORATORY_LABEL}）")
    lines.append("")
    lines.append(
        "- 样本：申万二级按 5 日累计涨跌幅 top"
        f"{section.get('sample_size', RS_BOARD_SAMPLE)} + bottom"
        f"{section.get('sample_size', RS_BOARD_SAMPLE)}（并列 board_code 升序）；"
        f"RS = 板块 {section.get('rs_window', RS_WINDOW)} 日累计涨跌幅 − 指数同窗"
        "累计涨跌幅，对 9 个指数分别各算一条；斜率 = 20 点最小二乘（%/交易日）。"
    )
    lines.append(f"- 口径：{section.get('basis') or '—'}")
    lines.append("")
    if not curves:
        lines.append("- 无（见数据缺口）")
        lines.append("")
        return lines
    sample_dates = section.get("sample_point_dates") or [
        str(point.get("trade_date")) for point in curves[0].get("samples") or []
    ]
    lines.append(
        "| 板块 | 指数 | 斜率(%/交易日) | " + " | ".join(sample_dates) + " |"
    )
    lines.append("|---|---|---|" + "---|" * len(sample_dates))
    for curve in curves:
        by_date = {
            str(point.get("trade_date")): point.get("rs")
            for point in curve.get("points") or []
        }
        cells = " | ".join(_fmt_signed(by_date.get(day)) for day in sample_dates)
        lines.append(
            f"| {curve.get('board_name') or '—'} "
            f"| {curve.get('index_name') or curve.get('index_code') or '—'} "
            f"| {_fmt_signed(curve.get('slope'), 4)} | {cells} |"
        )
    lines.append("")
    lines.append(
        f"- 注：{RS_EXPLORATORY_LABEL}，不参与结论强度；20 点完整序列与斜率见 "
        "`summary.json` → `board_rs.series[]`（每条含 `points` / `slope` / `samples`）。"
    )
    lines.append("")
    return lines


def _render_technical(summary: dict) -> list[str]:
    """v4 技术状态末点表；最近 10 根完整序列留在 summary.json，由报告附录选摘。"""
    section = summary.get("technical") or {}
    lines = ["## 六、技术状态（proposal.1，待回测）", ""]
    if section.get("status") == "skipped":
        lines.append(f"- {section.get('reason') or '当前模式不计算技术状态'}")
        lines.append("")
        return lines
    lines.append(
        "| 对象 | 类别 | 当日 K 线 | 额5/20 | %b | ATR% | 背景 | MACD | 触发 | 前触发确认 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    kind_labels = {"index": "指数", "board": "板块", "stock": "个股"}
    for group in ("indices", "boards", "top75"):
        for entry in section.get(group) or []:
            if entry.get("status") != "ok":
                continue
            price = (entry.get("price_action") or {}).get("latest") or {}
            amount = ((entry.get("price_action") or {}).get("amount") or {}).get("latest") or {}
            latest = (entry.get("volatility_state") or {}).get("latest") or {}
            boll = latest.get("boll") or {}
            atr = latest.get("atr") or {}
            background = latest.get("background") or {}
            macd = latest.get("macd") or {}
            trigger = latest.get("trigger") or {}
            confirmation = latest.get("confirmation") or {}
            if macd.get("bias") != "neutral" or macd.get("cross_type"):
                macd_text = "/".join(
                    str(value)
                    for value in (macd.get("bias"), macd.get("cross_type"))
                    if value
                )
            else:
                macd_text = macd.get("arrangement") or "neutral"
            lines.append(
                f"| {entry.get('name')} | {kind_labels.get(entry.get('kind'), entry.get('kind'))} "
                f"| {'/'.join(price.get('tags') or []) or '—'} "
                f"| {_fmt(amount.get('amount_ratio_5_20'))} "
                f"| {_fmt(boll.get('percent_b'))} | {_fmt(atr.get('atr_pct'))} "
                f"| {background.get('state') or '—'} | {macd_text} "
                f"| {trigger.get('direction') or '—'} | {confirmation.get('result') or '—'} |"
            )
    counts = section.get("summary_counts") or {}
    lines.append("")
    lines.append(
        f"- 覆盖 {counts.get('ok', 0)}/{counts.get('total', 0)}；"
        f"数据不足 {counts.get('insufficient_data', 0)}，无序列 {counts.get('no_data', 0)}，"
        f"错误 {counts.get('error', 0)}。最近 10 根完整 K 线、BOLL/ATR/MACD 与触发条件见 "
        "`summary.json.technical`；proposal.1 不提升核心结论强度。"
    )
    lines.append("")
    return lines


def _render_weekly_labels(summary: dict) -> list[str]:
    block = summary.get("weekly_labels") or {}
    lines = ["## 附：周线趋势成色标签（只作结构成色与风控阈值）", ""]
    lines.append(
        f"- 声明：{block.get('declaration') or WEEKLY_LABEL_DECLARATION}"
    )
    lines.append(f"- 口径：{block.get('basis') or WEEKLY_LABEL_BASIS}")
    lines.append(
        f"- 旧口径：{block.get('old_basis_retired') or WEEKLY_OLD_BASIS_RETIRED}"
    )
    if block.get("status") == "skipped":
        lines.append("- 状态：midday 午市跳过（仅 close 模式消费）")
        lines.append("")
        return lines
    cw = block.get("canonical_weeks") or {}
    if cw:
        lines.append(
            f"- 规范周末日：最近 {cw.get('last_trade_date') or '—'}"
            f"（ISO {cw.get('last_iso_year') or '—'}-W{cw.get('last_iso_week') or '—'}），"
            f"窗口 {cw.get('count')} 个规范周；缺周不插值、非规范周不参与任何标签"
        )
    excluded = block.get("excluded_weeks") or []
    if excluded:
        text = "、".join(
            f"{item.get('iso_year')}-W{int(item.get('iso_week') or 0):02d}"
            f"({item.get('last_trade_date')},rows={item.get('week_rows')})"
            for item in excluded
        )
        lines.append(
            f"- 排除非规范周：{len(excluded)} 个（当周行数 < "
            f"{block.get('min_canonical_rows') or WEEKLY_MIN_CANONICAL_ROWS}，"
            f"不参与任何标签）：{text}"
        )
    rows = block.get("rows") or []
    if not rows:
        lines.append("- 无周线标签行")
        lines.append("")
        return lines
    lines.append(
        "| 代码 | 名称 | 规范周末日 | 收盘 | dist20% | bias10% | 乖离档位 "
        "| ret4% | ret4历史分位% | w_bull | 说明 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        w_bull = row.get("w_bull")
        w_text = "是" if w_bull is True else ("否" if w_bull is False else "—")
        notes: list[str] = []
        if row.get("status") != "ok":
            notes.append(str(row.get("status") or "—"))
        if row.get("missing_weeks"):
            notes.append("缺周不插值:" + ",".join(row["missing_weeks"]))
        lines.append(
            f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} "
            f"| {row.get('week_trade_date') or '—'} | {_fmt(row.get('close'))} "
            f"| {_fmt(row.get('dist20_pct'))} | {_fmt(row.get('bias10_pct'))} "
            f"| {row.get('bias10_level') or '—'} | {_fmt(row.get('ret4_pct'))} "
            f"| {_fmt(row.get('ret4_pct_rank'))} | {w_text} "
            f"| {'；'.join(notes) or '—'} |"
        )
    lines.append("")
    lines.append(
        "- 周线标签只作结构成色与风控阈值，不作下周涨跌择时器"
        "（周线广度与下周上证相关 ≈ 0）。"
    )
    lines.append("")
    return lines


def _render_financials_section(summary: dict) -> list[str]:
    block = summary.get("financials") or {}
    lines = ["## 附：财报排雷与一致预期兑现门槛（非预测因子）", ""]
    lines.append(
        f"- 声明：{block.get('role') or block.get('declaration') or FINANCIALS_DECLARATION}"
    )
    lines.append(
        f"- 金额单位：{block.get('amount_unit') or FINANCIALS_AMOUNT_UNIT}"
        "（本次不换算；basic_eps 为元/股不套万元）"
    )
    basis = block.get("basis") or FINANCIALS_BASIS
    if isinstance(basis, dict):
        lines.append(f"- 季度口径：{basis.get('quarterly') or '—'}")
        lines.append(f"- 年度口径：{basis.get('annual') or '—'}")
        lines.append(f"- 银行口径：{basis.get('bank_policy') or '—'}")
        lines.append(f"- 缺口口径：{basis.get('missing_policy') or '—'}")
    if block.get("status") == "skipped":
        lines.append("- 状态：midday 午市跳过（仅 close 模式消费）")
        lines.append("")
        return lines
    pit = block.get("pit_basis") or {}
    if pit:
        lines.append(
            f"- PIT 口径：{pit.get('rule') or '—'}；"
            f"report_date_ms_trusted={pit.get('report_date_ms_trusted')}、"
            f"report_date_ms_used={pit.get('report_date_ms_used')}；"
            f"{pit.get('declaration') or '—'}"
        )
    rows = block.get("rows") or []
    if not rows:
        lines.append("- 无财报消费行")
        lines.append("")
        return lines
    lines.append(
        "| 代码 | 名称 | 最新单季 | 单季营收(万元) | 单季净利(万元) | 最新年报 "
        "| 年报净利(万元) | 毛利率%(非银) | 研发强度%(非银) | 风险标记/说明 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        quarter = row.get("quarterly") or {}
        annual = row.get("annual") or {}
        if row.get("bank_excluded") is True:
            margin_text = "银行不适用"
            rd_text = "银行不适用"
        else:
            margin_text = _fmt(row.get("gross_margin_pct"))
            rd_text = _fmt(row.get("rd_intensity_pct"))
        notes = [str(flag) for flag in (row.get("risk_flags") or [])]
        if row.get("margin_note"):
            notes.append(str(row["margin_note"]))
        if row.get("status") != "ok":
            notes.append(str(row.get("status")))
        lines.append(
            f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} "
            f"| {quarter.get('report_period') or '—'}"
            f"({quarter.get('fiscal_quarter') or '—'}/{quarter.get('basis') or '—'}) "
            f"| {_fmt(quarter.get('operating_income'))} "
            f"| {_fmt(quarter.get('net_profit'))} "
            f"| {annual.get('report_period') or '—'}"
            f"({annual.get('basis') or '—'}) "
            f"| {_fmt(annual.get('net_profit'))} "
            f"| {margin_text} | {rd_text} | {'；'.join(notes) or '—'} |"
        )
    lines.append("")
    lines.append(
        "- 财报只作排雷与一致预期兑现门槛，不作增速排名预测因子、"
        "不作选股排序因子、不宣称预测力。"
    )
    lines.append("")
    return lines


def _overseas_empty_row(code: str, note: str = "缺失（无行，不伪造）") -> dict:
    return {
        "instrument_code": code,
        "name": OVERSEAS_ANCHOR_NAMES.get(code),
        "asset_type": None,
        "trade_date": None,
        "open": None,
        "high": None,
        "low": None,
        "close": None,
        "pre_close": None,
        "change_percent": None,
        "volume": None,
        "amount": None,
        "quote_time": None,
        "source": None,
        "fetch_method": None,
        "fetched_at": None,
        "status": "missing",
        "note": note,
    }


def _overseas_row_entry(code: str, row: dict) -> dict:
    fetch_method = row.get("fetch_method")
    if fetch_method == "quote":
        note = "报价行（官方昨收/涨跌幅/实际收盘时刻）"
    elif fetch_method == "daily_k":
        note = "日K回补（无官方昨收/涨跌幅/时刻，NULL 不硬算）"
    else:
        note = "—"
    volume_raw = row.get("volume")
    if volume_raw is None:
        volume = None
    else:
        try:
            volume = int(volume_raw)
        except (TypeError, ValueError):
            volume = None
    return {
        "instrument_code": code,
        "name": OVERSEAS_ANCHOR_NAMES.get(code),
        "asset_type": row.get("asset_type"),
        "trade_date": row.get("trade_date"),
        "open": _as_float(row.get("open")),
        "high": _as_float(row.get("high")),
        "low": _as_float(row.get("low")),
        "close": _as_float(row.get("close")),
        "pre_close": _as_float(row.get("pre_close")),
        "change_percent": _as_float(row.get("change_percent")),
        "volume": volume,
        "amount": _as_float(row.get("amount")),
        "quote_time": row.get("quote_time"),
        "source": row.get("source"),
        "fetch_method": fetch_method,
        "fetched_at": row.get("fetched_at"),
        "status": "ok",
        "note": note,
    }


def _overseas_latest_label(value: Any) -> str:
    if value is True:
        return (
            "是（最近已收盘美股交易日；仍按保守口径，"
            "官方节假日与提前收盘日历未完整接入待验证）"
        )
    if value is False:
        return "否（非昨夜新收盘/旧数据滞后）"
    return "待确认（不视为已确认的昨夜新收盘；可能休市/提前收盘/采集滞后）"


def _overseas_latest_raw(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "null"


def _render_overseas_anchors(summary: dict) -> list[str]:
    block = summary.get("overseas_anchors") or {}
    lines = ["## 附：海外收盘锚点（非核心海外先行变量，正文固定 4 锚点）", ""]
    lines.append(
        f"- 声明：{block.get('declaration') or OVERSEAS_DECLARATION}"
    )
    lines.append(f"- 口径：{block.get('basis') or OVERSEAS_BASIS}")
    anchors = (
        block.get("body_anchor_codes") or list(OVERSEAS_ANCHORS)
    )
    anchors_text = "、".join(
        f"{code}（{OVERSEAS_ANCHOR_NAMES.get(code, code)}）" for code in anchors
    )
    lines.append(
        f"- 正文固定 4 锚点：{anchors_text}；"
        f"{block.get('non_anchor_policy') or OVERSEAS_NON_ANCHOR_POLICY}"
    )
    lines.append(
        "- 日历保守披露："
        f"{block.get('calendar_disclosure') or OVERSEAS_CALENDAR_DISCLOSURE}"
    )
    if block.get("status") == "skipped":
        lines.append(
            f"- 状态：midday 午市跳过（{block.get('reason') or '仅 close 模式消费'}）；"
            "非核心、不阻断核心复盘"
        )
        lines.append("")
        return lines
    expected = block.get("is_latest_expected")
    lines.append(
        f"- 最近已收盘美股交易日（latest_trade_date）：{block.get('latest_trade_date') or '—'}；"
        f"是否昨夜新收盘（is_latest_expected={_overseas_latest_raw(expected)}）："
        f"{block.get('is_latest_expected_label') or _overseas_latest_label(expected)}"
    )
    lines.append(f"- 时点/滞后说明：{block.get('lag_note') or '—'}")
    if block.get("status") == "degraded":
        detail = block.get("error") or block.get("lag_note") or "缺失/不可用"
        lines.append(
            f"- 状态：降级（{detail}；缺失/错误只披露，不补采、不换源、"
            "不阻断核心复盘；缺失行不伪造）"
        )
    else:
        lines.append(
            "- 状态：ok（非核心海外先行变量，不进 A 股个股/板块隔夜荐股预测打分或排序）"
        )
    lines.append("")
    lines.append(
        "| 锚点 | 名称 | 交易日 | 收盘 | 涨跌幅% | 昨收 | 开盘 | 最高 | 最低 "
        "| 成交量(股) | 成交额(万美元) | 收盘时点(UTC) | 取数方式 | 说明 |"
    )
    lines.append("|" + "---|" * 14)
    for row in block.get("rows") or []:
        code = row.get("instrument_code")
        if row.get("status") != "ok":
            fields = [str(code), str(row.get("name") or "—")] + ["—"] * 11 + [
                str(row.get("note") or "缺失（未落库该锚点，不伪造）")
            ]
            lines.append("| " + " | ".join(fields) + " |")
            continue
        quote = row.get("quote_time")
        if quote:
            quote_text = str(quote)
        elif row.get("fetch_method") == "daily_k":
            quote_text = "—（日K回补无时刻）"
        else:
            quote_text = "—"
        fields = [
            str(code),
            str(row.get("name") or "—"),
            str(row.get("trade_date") or "—"),
            _fmt(row.get("close"), 4),
            _fmt(row.get("change_percent"), 2),
            _fmt(row.get("pre_close"), 4),
            _fmt(row.get("open"), 4),
            _fmt(row.get("high"), 4),
            _fmt(row.get("low"), 4),
            _fmt(row.get("volume"), 0),
            _fmt(row.get("amount"), 4),
            quote_text,
            str(row.get("fetch_method") or "—"),
            str(row.get("note") or "—"),
        ]
        lines.append("| " + " | ".join(fields) + " |")
    lines.append("")
    lines.append(
        "- 说明：实际收盘时点以行内 quote_time 为准（提前收盘日照实存，不硬编码 16:00）；"
        "daily_k 回补行 pre_close/change_percent/quote_time 恒 NULL、不用相邻不复权收盘硬算；"
        "指数行 volume/amount 恒 NULL；价格保留美元/点位原始不复权价，"
        "amount 为万美元（不换算人民币）。"
    )
    if block.get("missing_codes"):
        lines.append(
            f"- 缺失锚点：{', '.join(block['missing_codes'])}"
            "（已记 data_gaps，不伪造；不阻断核心复盘）"
        )
    lines.append("")
    return lines


def _render_mx_consensus(summary: dict) -> list[str]:
    block = summary.get("mx_consensus") or {}
    lines = [
        "## 附：机构一致预期（排雷 + 一致预期兑现门槛；非核心、非预测因子）",
        "",
    ]
    lines.append(f"- 定位：{block.get('role') or MX_CONSENSUS_ROLE}")
    lines.append(f"- 声明：{block.get('declaration') or MX_CONSENSUS_DECLARATION}")
    lines.append(f"- 口径：{block.get('basis') or MX_CONSENSUS_BASIS}")
    lines.append(f"- 来源：{block.get('source') or MX_SOURCE}")
    if block.get("status") == "skipped":
        lines.append(
            f"- 状态：midday 午市跳过（{block.get('reason') or '仅 close 模式消费'}）；"
            "非核心、不阻断核心复盘"
        )
        lines.append("")
        return lines
    ledger = block.get("ledger") or {}
    if ledger.get("query_error"):
        ledger_text = (
            f"query_error status={ledger.get('status')} "
            f"error={ledger.get('error')}（台账 detail 缺失只披露）"
        )
    else:
        ledger_text = (
            f"status={ledger.get('status')} source={ledger.get('source')} "
            f"rows={ledger.get('rows')} error_kind={ledger.get('error_kind')}"
            if ledger
            else "无台账行（未采集/台账启用前）"
        )
    lines.append(f"- 采集台账（consensus_forecast）：{ledger_text}")
    age_max = block.get("fetched_at_age_days_max")
    age_min = block.get("fetched_at_age_days_min")
    lines.append(
        f"- 池日期 pool_date：{block.get('pool_date') or '—'}；"
        f"回退 pool_fallback={block.get('pool_fallback')}；"
        f"样本数：{block.get('sample_stocks', 0)} 只 / "
        f"{block.get('sample_rows', 0)} 行；"
        f"TTL={block.get('ttl_days', MX_CONSENSUS_TTL_DAYS)} 自然日"
    )
    deferred = block.get("deferred_codes")
    lines.append(
        f"- 顺延 deferred_codes：{deferred if deferred is not None else '—'}"
        "（台账 detail 只记计数，逐码名单在 CLI 响应）"
    )
    lines.append(
        f"- 披露：partial_error={block.get('partial_error') or '无'}；"
        f"missing_codes={', '.join(block.get('missing_codes') or []) or '无'}；"
        f"unexpected_entities="
        f"{', '.join(block.get('unexpected_entities') or []) or '无'}"
    )
    lines.append(
        f"- fetched_at 年龄：最老 {age_max if age_max is not None else '—'} 天 / "
        f"最新 {age_min if age_min is not None else '—'} 天；"
        f"TTL 过期={block.get('ttl_expired')}（过期行 "
        f"{block.get('ttl_expired_row_count', 0)}，代码："
        f"{', '.join(block.get('ttl_expired_codes') or []) or '无'}）；"
        f"as_of_date：{', '.join(block.get('as_of_dates') or []) or '—'}"
    )
    if block.get("status") == "degraded":
        detail = block.get("error") or (
            "缺失/未采/partial_error/顺延/过期/旧数据（见 data_gaps）"
        )
        lines.append(
            f"- 状态：降级（{detail}；只披露、不补采、不直查 SQL、不阻断核心复盘）"
        )
    else:
        lines.append(
            "- 状态：ok（非核心增强槽位、非预测因子；"
            "不作独立买点、不进隔夜预测打分或选股排序）"
        )
    rows = block.get("rows") or []
    if not rows:
        lines.append("- 无一致预期行（缺失只披露、不伪造、不阻断核心复盘）")
        lines.append("")
        return lines
    lines.append(
        "| 代码 | 名称 | as_of_date | 预测年度 | 预测净利润(万元) | 同比%(原值) "
        "| fetched_at | fetched_at 年龄(天) | TTL | query_version |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        age = row.get("fetched_at_age_days")
        ttl_text = (
            "过期"
            if row.get("ttl_expired")
            else ("—" if age is None else "正常")
        )
        lines.append(
            f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} "
            f"| {row.get('as_of_date') or '—'} "
            f"| {row.get('target_fiscal_year') or '—'} "
            f"| {_fmt(row.get('net_profit_forecast_wan'))} "
            f"| {_fmt(row.get('yoy_pct'))} "
            f"| {row.get('fetched_at') or '—'} "
            f"| {age if age is not None else '—'} "
            f"| {ttl_text} | {row.get('query_version') or '—'} |"
        )
    lines.append("")
    lines.append(
        "- 边界：一致预期只进「排雷 + 一致预期兑现门槛」（Q4 环比门槛、"
        "低 PE 陷阱等按 Spec/研究边界表述），非预测因子、非核心增强槽位、"
        "不作独立买点、不进隔夜预测打分或选股排序；历史 as-of 序列非 PIT、不回填。"
    )
    lines.append("")
    return lines


def _render_mx_flow(summary: dict) -> list[str]:
    block = summary.get("mx_flow") or {}
    lines = [
        "## 附：个股主力资金流（辅助交叉证据；非核心、非预测因子）",
        "",
    ]
    lines.append(f"- 定位：{block.get('role') or MX_FLOW_ROLE}")
    lines.append(f"- 声明：{block.get('declaration') or MX_FLOW_DECLARATION}")
    lines.append(f"- 口径：{block.get('basis') or MX_FLOW_BASIS}")
    lines.append(f"- 来源：{block.get('source') or MX_SOURCE}")
    if block.get("status") == "skipped":
        lines.append(
            f"- 状态：midday 午市跳过（{block.get('reason') or '仅 close 模式消费'}）；"
            "非核心、不阻断核心复盘"
        )
        lines.append("")
        return lines
    ledger = block.get("ledger") or {}
    if ledger.get("query_error"):
        ledger_text = (
            f"query_error status={ledger.get('status')} "
            f"error={ledger.get('error')}（台账 detail 缺失只披露）"
        )
    else:
        ledger_text = (
            f"status={ledger.get('status')} source={ledger.get('source')} "
            f"rows={ledger.get('rows')} error_kind={ledger.get('error_kind')}"
            if ledger
            else "无台账行（未采集/台账启用前）"
        )
    lines.append(f"- 采集台账（stock_fund_flow）：{ledger_text}")
    lines.append(
        f"- 池日期 pool_date：{block.get('pool_date') or '—'}；"
        f"pool_size={block.get('pool_size') if block.get('pool_size') is not None else '—'}；"
        f"trigger_count="
        f"{block.get('trigger_count') if block.get('trigger_count') is not None else '—'}；"
        f"样本数：{block.get('sample_stocks', 0)} 只 / "
        f"{block.get('sample_rows', 0)} 行"
    )
    lines.append(
        f"- TTL：{block.get('ttl_days') if block.get('ttl_days') is not None else '—'}"
        f"（{block.get('ttl_note') or 'ADR 0037 未定义资金流 TTL'}）"
    )
    deferred = block.get("deferred_codes")
    lines.append(
        f"- 顺延 deferred_codes：{deferred if deferred is not None else '—'}"
        f"（{block.get('deferred_note') or 'ADR 0037 资金流不截断、无每日顺延'}）"
    )
    lines.append(
        f"- 披露：partial_error={block.get('partial_error') or '无'}；"
        f"missing_codes={', '.join(block.get('missing_codes') or []) or '无'}；"
        f"unexpected_entities="
        f"{', '.join(block.get('unexpected_entities') or []) or '无'}"
    )
    age_max = block.get("fetched_at_age_days_max")
    age_min = block.get("fetched_at_age_days_min")
    lines.append(
        f"- fetched_at 年龄：最老 {age_max if age_max is not None else '—'} 天 / "
        f"最新 {age_min if age_min is not None else '—'} 天；"
        f"旧数据={block.get('fetched_at_stale')}（代码："
        f"{', '.join(block.get('fetched_at_stale_codes') or []) or '无'}）"
    )
    if block.get("status") == "degraded":
        detail = block.get("error") or (
            "缺失/未采/partial_error/旧数据（见 data_gaps）"
        )
        lines.append(
            f"- 状态：降级（{detail}；只披露、不补采、不直查 SQL、不阻断核心复盘）"
        )
    else:
        lines.append(
            "- 状态：ok（非核心增强槽位、非预测因子；只作辅助交叉证据，"
            "不作独立买点、不进隔夜预测打分或选股排序）"
        )
    rows = block.get("rows") or []
    if not rows:
        lines.append("- 无个股主力资金流行（缺失只披露、不伪造、不阻断核心复盘）")
        lines.append("")
        return lines
    lines.append(
        "| 代码 | 名称 | 交易日 | 主力净流入(万元) | 超大单净流入(万元) | reason "
        "| as_of_ts | fetched_at | fetched_at 年龄(天) | 旧数据 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        age = row.get("fetched_at_age_days")
        lines.append(
            f"| {row.get('stock_code')} | {row.get('stock_name') or '—'} "
            f"| {row.get('trade_date') or '—'} "
            f"| {_fmt(row.get('main_net_inflow_wan'))} "
            f"| {_fmt(row.get('super_large_net_inflow_wan'))} "
            f"| {row.get('reason') or '—'} "
            f"| {row.get('as_of_ts') or '—'} "
            f"| {row.get('fetched_at') or '—'} "
            f"| {age if age is not None else '—'} "
            f"| {'是' if row.get('stale') else '否'} |"
        )
    lines.append("")
    lines.append(
        "- 边界：个股主力资金流只作辅助交叉证据，非预测因子、非核心增强槽位、"
        "不作独立买点、不进隔夜预测打分或选股排序；不是板块/概念资金流；"
        "只落当日截面、不开放历史回填/p4。"
    )
    lines.append("")
    return lines


def render_markdown(summary: dict) -> str:
    lines: list[str] = []
    day = summary["trade_date"]
    index_labels = _index_name_map(summary)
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
    if summary.get("mode") == "close":
        daily = summary.get("market_daily") or {}
        cross = daily.get("snapshot_cross") or (snapshot.get("cross") or {})
        lines.append("")
        lines.append(
            f"- 涨跌家数（主口径：stock_daily_qfq 全市场，剔北交所）：上涨 {daily.get('up', '—')} "
            f"/ 下跌 {daily.get('down', '—')} / 平盘 {daily.get('flat', '—')} "
            f"/ 无涨跌幅 {daily.get('no_change', '—')}（样本 {daily.get('total_rows', '—')} 行）"
        )
        lines.append(
            f"- 等权收益（主口径）：{_fmt(_as_float(daily.get('equal_weight_return_pct')))}%"
        )
        lines.append(
            f"- 成交额（主口径，万元）：{_fmt(_as_float(daily.get('amount_total')))} 万元"
            f"（{_fmt_wan_to_yi(daily.get('amount_total'))} 亿元），"
            f"前一日 {daily.get('prev_trade_date') or '—'}，环比 {_fmt(daily.get('amount_chg_pct'))}%"
        )
        if cross.get("available"):
            diff = cross.get("count_diff_vs_daily") or {}
            lines.append(
                f"- 交叉披露（market_snapshot 快照口径，仅并列不混算）：上涨 {cross.get('up', '—')} "
                f"/ 下跌 {cross.get('down', '—')} / 平盘 {cross.get('flat', '—')} "
                f"/ 无价 {cross.get('no_price', '—')}；两口径家数差：上涨 {diff.get('up', '—')} "
                f"/ 下跌 {diff.get('down', '—')} / 平盘 {diff.get('flat', '—')}"
            )
        else:
            lines.append(
                f"- 交叉披露（market_snapshot 快照口径）：缺失（{cross.get('note') or '仅记 data_gaps'}）"
            )
        series = (summary.get("market_daily_series") or {}).get("rows") or []
        if series:
            lines.append("")
            lines.append("### 多日广度与成交额（主口径）")
            lines.append("")
            lines.append("| 交易日 | 上涨 | 下跌 | 平盘 | 等权收益% | 成交额(万元) | 环比% |")
            lines.append("|---|---|---|---|---|---|---|")
            for row in series[-6:]:
                lines.append(
                    f"| {row.get('trade_date')} | {row.get('up', '—')} "
                    f"| {row.get('down', '—')} | {row.get('flat', '—')} "
                    f"| {_fmt(_as_float(row.get('equal_weight_return_pct')))} "
                    f"| {_fmt(_as_float(row.get('amount_total')))} "
                    f"| {_fmt(_as_float(row.get('amount_chg_pct')))} |"
                )
        dd = summary.get("drawdown_indicators") or {}
        lines.append("")
        lines.append("### 断档指标")
        lines.append("")
        down = dd.get("consecutive_down_days") or {}
        lines.append(
            f"- 上证连续下跌天数：{down.get('value', '—')} 个交易日（index_daily 上证收盘连跌）"
        )
        two = dd.get("two_day_drop") or {}
        lines.append(
            f"- 两日累计跌幅：指数（上证 close/close_{{T-2}}−1，基准 "
            f"{two.get('index_base_trade_date') or '—'}）{_fmt(two.get('index_pct'))}%；"
            f"日线聚合等权收益两日累计 {_fmt(two.get('breadth_pct'))}%（分列不混）"
        )
        amount = dd.get("amount_vs_normal") or {}
        lines.append(
            f"- 成交额相对常态：当日 {_fmt(amount.get('today_amount_total'))} 万元 ÷ 前 5 日均额 "
            f"{_fmt(amount.get('prev5_mean_amount'))} 万元 − 1 = {_fmt(amount.get('pct_vs_mean'))}%"
            f"（前 5 日中位数 {_fmt(amount.get('prev5_median_amount'))} 万元，对照倍数 "
            f"{_fmt(amount.get('ratio_vs_median'))}）；缺任一日 null"
        )
    else:
        breadth = (
            ((snapshot.get("aggregates") or {}).get("breadth") or {}).get("total")
            or {}
        )
        lines.append("")
        lines.append(
            f"- 涨跌家数（全市场）：上涨 {breadth.get('up', '—')} / 下跌 {breadth.get('down', '—')} "
            f"/ 平盘 {breadth.get('flat', '—')} / 无价 {breadth.get('no_price', '—')}"
        )
        lines.append(
            f"- 两市成交额（万元）：{_fmt((((snapshot.get('aggregates') or {}).get('amount') or {}).get('total_amount')))}"
            f"，前一日 {snapshot.get('prev_trade_date') or '—'}，环比 {_fmt(snapshot.get('amount_chg_pct'))}%"
        )

    lines.append("## 二、板块轮动（申万官网 industry_l1/l2）")
    lines.append("")
    boards = summary["boards"]
    lines.append(f"- 窗口交易日：{', '.join(boards['window_days']) or '—'}")
    lines.append("")
    lines.append("| 板块 | 类型 | 当日涨跌% | 5日% | 10日% | 成交额(万元) | CLV |")
    lines.append("|---|---|---|---|---|---|---|")
    for row in sorted(
        boards["rows"],
        key=lambda r: -(float(r.get("change_percent") or 0.0)),
    )[:20]:
        lines.append(
            f"| {row.get('board_name')} | {row.get('board_type')} "
            f"| {_fmt(row.get('change_percent'))} | {_fmt(row.get('chg5'))} "
            f"| {_fmt(row.get('chg10'))} | {_fmt(row.get('amount'))} "
            f"| {_clv_text(row)} |"
        )
    lines.append("")
    lines.append("")
    lines.append(
        f"（板块共 {boards['count']} 行，表内仅列当日涨幅前 20；完整数据见 summary.json）"
    )
    lines.append("")
    lines.append(
        "口径（本表）：当日涨跌取申万官网 current；5/10 日列为 chg 管道末点（不同源，"
        "缺日标「—」）；CLV 只作承接证伪，不出买点、不进选股排序。"
    )
    lines.append("")
    probe = summary.get("board_crash_probe") or {}
    lines.append("### 板块放量贴地暴跌探针（申万官方 industry_l2）")
    lines.append("")
    lines.append(f"- 阈值：{probe.get('threshold_basis') or '—'}")
    lines.append(f"- 口径：{probe.get('basis') or '—'}")
    triggered = probe.get("triggered") or []
    if triggered:
        lines.append("| 板块 | 涨跌幅% | 成交额(万元) | 前10日均额(万元) | 倍数 | CLV |")
        lines.append("|---|---|---|---|---|---|")
        for item in triggered:
            lines.append(
                f"| {item.get('board_name')} | {_fmt(item.get('change_percent'))} "
                f"| {_fmt(item.get('amount'))} | {_fmt(item.get('prev10_avg_amount'))} "
                f"| {_fmt(item.get('amount_ratio'))} | {_fmt(item.get('clv'), 4)} |"
            )
    else:
        lines.append("- 命中：无")
    excluded = probe.get("excluded_one_word") or []
    if excluded:
        lines.append(
            "- 一字排除（high==low，不触发仅旁注）："
            + "、".join(
                f"{item.get('board_name')}（{_fmt(item.get('change_percent'))}%）"
                for item in excluded
            )
        )
    lines.append("")
    lines.extend(_render_board_rotation(summary))
    lines.append("## 三、涨停/连板（三池 zt/dt/zb）")
    lines.append("")
    lines.extend(_render_pool_section(summary))
    lines.append("## 三附、龙虎榜（独立块，预览前 10；不写与涨停的因果）")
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
        "| 代码 | 名称 | 成交额(万元) | 涨跌幅% | 一级行业 | 二级行业 | 生效日 | 所属指数 | 20日相关 | 额环比% | 量价 | 异常放量 | CLV |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in summary["top75"]:
        industry = row.get("industry") or {}
        benchmark = row.get("benchmark")
        lines.append(
            f"| {row['stock_code']} | {row.get('stock_name') or '—'} "
            f"| {_fmt(_as_float(row.get('amount')))} | {_fmt(_as_float(row.get('change_percent')))} "
            f"| {_industry_label(row)} | {industry.get('level2_name') or '—'} "
            f"| {row.get('industry_effective_date') or '—'} "
            f"| {index_labels.get(benchmark, benchmark) or '—'} "
            f"| {_fmt(row.get('corr_20'), 4)} | {_fmt(row.get('amount_chg'))} "
            f"| {row.get('vol_price') or '—'} | {'是' if row.get('abnormal_amount') else '否'} "
            f"| {_clv_text(row)} |"
        )
    lines.append("")
    lines.append(
        "- 前 75 来源：query_amount_rank（stock_daily_qfq 当日 amount 降序）；"
        "CLV 只作承接证伪，CLV ≤ 0.1 不作买点、不进选股排序。"
    )
    lines.append("")
    lines.extend(_render_top75_52w(summary))

    lines.append("## 五、相关性与量价")
    lines.append("")
    for name, corr in summary["index_corr"].items():
        lines.append(f"### 指数相关性 {name}（aligned={corr.get('aligned_length')}，覆盖 {corr.get('coverage')}）")
        symbols = corr.get("symbols") or []
        if symbols:
            # #317 V1：行列头为纯中文指数名（不裸代码）；summary.json 仍保留代码键
            labels = [index_labels.get(code, code) for code in symbols]
            lines.append("| | " + " | ".join(labels) + " |")
            lines.append("|---|" + "---|" * len(symbols))
            matrix = corr.get("matrix") or {}
            for a in symbols:
                row = matrix.get(a) or {}
                lines.append(
                    f"| {index_labels.get(a, a)} | "
                    + " | ".join(_fmt(row.get(b), 4) for b in symbols)
                    + " |"
                )
        lines.append("")
    lines.append(_render_rs_summary_line(summary))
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

    lines.extend(_render_technical(summary))
    lines.extend(_render_board_rs_appendix(summary))
    lines.extend(_render_weekly_labels(summary))
    lines.extend(_render_financials_section(summary))
    lines.extend(_render_overseas_anchors(summary))
    lines.extend(_render_mx_consensus(summary))
    lines.extend(_render_mx_flow(summary))
    lines.extend(_render_minute60(summary))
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


def _bias10_level(pct: float | None) -> str | None:
    """bias10 仅作乖离风控阈值（严格 >，ADR 0035 §5）。"""
    if pct is None:
        return None
    if pct > WEEKLY_BIAS_HIGH_RISK_PCT:
        return "高危（>30%）"
    if pct > WEEKLY_BIAS_NO_CHASE_PCT:
        return "禁追买（>20%）"
    if pct > WEEKLY_BIAS_WARN_PCT:
        return "警戒（>15%）"
    return "正常"


def _weekly_empty_labels(status: str) -> dict:
    return {
        "status": status,
        "week_trade_date": None,
        "iso_year": None,
        "iso_week": None,
        "close": None,
        "ma20": None,
        "dist20": None,
        "dist20_pct": None,
        "ma10": None,
        "bias10": None,
        "bias10_pct": None,
        "bias10_level": None,
        "ma10_4w_ago": None,
        "ret4": None,
        "ret4_pct": None,
        "ret4_pct_rank": None,
        "ret4_history_samples": 0,
        "w_bull": None,
        "missing_weeks": [],
    }


def _weekly_mean(values: list[float | None]) -> float | None:
    """窗口均值：任一缺失即 None（缺周不插值、不以相邻周补造）。"""
    if not values or any(value is None for value in values):
        return None
    nums = [float(value) for value in values if value is not None]
    return sum(nums) / len(nums)


def _weekly_labels_from_canonical(
    canonical: list[dict], close_by_iso: dict[tuple[int, int], float]
) -> dict:
    """按规范周末日轴计算周线四项标签（ADR 0035 §5）。

    - `dist20 = close / MA20周 − 1`（分层主口径）
    - `bias10 = close / MA10周 − 1`（仅乖离风控阈值）
    - `ret4` = 近 4 周涨幅（close/4 周前 close − 1）及自身历史分位
    - `w_bull` = close > MA10周 且 MA10周相对 4 周前上行
    仅消费规范周轴；缺周不插值（窗口内有缺周时该 MA 及依赖标签留 null）。
    """
    out = _weekly_empty_labels("no_canonical_weeks")
    if not canonical:
        return out
    weeks = sorted(
        canonical,
        key=lambda item: (
            int(item["iso_year"]),
            int(item["iso_week"]),
            str(item["trade_date"]),
        ),
    )
    last = weeks[-1]
    last_key = (int(last["iso_year"]), int(last["iso_week"]))
    out["week_trade_date"] = str(last["trade_date"])
    out["iso_year"] = last_key[0]
    out["iso_week"] = last_key[1]
    keys = [(int(item["iso_year"]), int(item["iso_week"])) for item in weeks]
    present: list[float | None] = [close_by_iso.get(key) for key in keys]
    recent_start = max(0, len(weeks) - WEEKLY_MA_LONG)
    out["missing_weeks"] = [
        str(weeks[idx]["trade_date"])
        for idx in range(recent_start, len(weeks))
        if present[idx] is None
    ]
    history: list[float] = []
    for idx in range(WEEKLY_RET_WEEKS, len(present)):
        prior = present[idx - WEEKLY_RET_WEEKS]
        current = present[idx]
        if prior is None or current is None or prior == 0:
            continue
        history.append(current / prior - 1.0)
    out["ret4_history_samples"] = len(history)
    if last_key not in close_by_iso or present[-1] is None:
        out["status"] = "no_latest_week" if len(weeks) else "no_canonical_weeks"
        return out
    latest = float(present[-1])
    out["close"] = round(latest, 6)
    ma20 = (
        _weekly_mean(present[-WEEKLY_MA_LONG:])
        if len(present) >= WEEKLY_MA_LONG
        else None
    )
    if ma20 is not None and ma20 > 0:
        dist20 = latest / ma20 - 1.0
        out["ma20"] = round(ma20, 6)
        out["dist20"] = round(dist20, 6)
        out["dist20_pct"] = round(dist20 * 100, 4)
    ma10 = (
        _weekly_mean(present[-WEEKLY_MA_SHORT:])
        if len(present) >= WEEKLY_MA_SHORT
        else None
    )
    if ma10 is not None and ma10 > 0:
        bias10 = latest / ma10 - 1.0
        bias10_pct = round(bias10 * 100, 4)
        out["ma10"] = round(ma10, 6)
        out["bias10"] = round(bias10, 6)
        out["bias10_pct"] = bias10_pct
        out["bias10_level"] = _bias10_level(bias10_pct)
    ma10_prev: float | None = None
    if len(present) >= WEEKLY_MA_SHORT + WEEKLY_MA_SLOPE_WEEKS:
        ma10_prev = _weekly_mean(
            present[
                -(WEEKLY_MA_SHORT + WEEKLY_MA_SLOPE_WEEKS):
                -WEEKLY_MA_SLOPE_WEEKS
            ]
        )
        if ma10_prev is not None:
            out["ma10_4w_ago"] = round(ma10_prev, 6)
    if ma10 is not None and ma10_prev is not None:
        out["w_bull"] = bool(latest > ma10 and ma10 > ma10_prev)
    if len(present) >= WEEKLY_RET_WEEKS + 1:
        base = present[-1 - WEEKLY_RET_WEEKS]
        if base is not None and base != 0:
            ret4 = latest / base - 1.0
            out["ret4"] = round(ret4, 6)
            out["ret4_pct"] = round(ret4 * 100, 4)
            if history:
                out["ret4_pct_rank"] = round(
                    sum(1 for value in history if value <= ret4)
                    / len(history)
                    * 100,
                    4,
                )
    if any(
        out[field] is not None
        for field in ("dist20", "bias10", "ret4", "w_bull")
    ):
        out["status"] = "ok"
    else:
        out["status"] = "insufficient_history"
    return out


def _latest_period_row(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    return max(rows, key=lambda item: str(item.get("report_period") or ""))


def _fin_selected_row(row: dict, *, quarterly: bool = False) -> dict:
    """财报单行摘要：字段原值照搬（万元，不换算、不补零）。"""
    out = {
        "report_period": row.get("report_period"),
        "report_type": row.get("report_type"),
        "fiscal_period": row.get("fiscal_period"),
        "basis": row.get("basis"),
        "operating_income": row.get("operating_income"),
        "operating_costs": row.get("operating_costs"),
        "research_and_development_expenses": row.get(
            "research_and_development_expenses"
        ),
        "net_profit": row.get("net_profit"),
        "parent_holder_net_profit": row.get("parent_holder_net_profit"),
        "basic_eps": row.get("basic_eps"),
    }
    if quarterly:
        out["fiscal_quarter"] = row.get("fiscal_quarter")
    if row.get("missing_report_periods") is not None:
        out["missing_report_periods"] = list(
            row.get("missing_report_periods") or []
        )
    return out


def _financial_entry_base(code: str, name: Any, status: str) -> dict:
    return {
        "stock_code": code,
        "stock_name": name,
        "status": status,
        "role": FINANCIALS_DECLARATION,
        "amount_unit": FINANCIALS_AMOUNT_UNIT,
        "as_of_date": None,
        "bank_excluded": None,
        "gross_margin_pct": None,
        "rd_intensity_pct": None,
        "margin_basis_period": None,
        "margin_note": None,
        "annual": None,
        "quarterly": None,
        "deduped_report_periods": [],
        "risk_flags": [],
        "data_gaps": [],
    }


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except ValueError:
        return None

def _minute60_rows_by_day(rows: list[dict]) -> dict[str, list[dict]]:
    by_day: dict[str, list[dict]] = {}
    for row in rows:
        day = str(row.get("trade_date") or "")
        if day:
            by_day.setdefault(day, []).append(row)
    return by_day


def _minute60_valid_bars(by_day: dict[str, list[dict]], day: str) -> list[dict] | None:
    bars = sorted(
        by_day.get(day) or [], key=lambda row: str(row.get("bar_time") or "")
    )
    if len(bars) != 4:
        return None
    suffixes = []
    for bar in bars:
        bar_time = str(bar.get("bar_time") or "")
        if len(bar_time) != 17 or not bar_time.isdigit():
            return None
        if bar_time[:8] != day:
            return None
        suffixes.append(bar_time[8:])
    if set(suffixes) != set(MINUTE60_BAR_SUFFIXES):
        return None
    for bar in bars:
        for field in ("open", "high", "low", "close"):
            if _as_float(bar.get(field)) is None:
                return None
    return bars


def _minute60_tail_ratio(bars: list[dict] | None) -> float | None:
    if bars is None:
        return None
    volumes = [_as_float(bar.get("volume")) for bar in bars]
    if any(v is None for v in volumes):
        return None
    total = sum(v for v in volumes if v is not None)
    if total <= 0:
        return None
    return volumes[-1] / total


def _minute60_metrics(
    by_day: dict[str, list[dict]],
    target: str,
    daily_row: dict | None,
    prior_days: list[str],
) -> dict | None:
    bars = _minute60_valid_bars(by_day, target)
    if bars is None:
        return None
    opens = [_as_float(bar.get("open")) for bar in bars]
    closes = [_as_float(bar.get("close")) for bar in bars]
    if any(v is None for v in opens + closes) or opens[0] <= 0:
        return None
    tail_ratio = _minute60_tail_ratio(bars)
    clv, clv_label = (None, None)
    if daily_row is not None:
        clv, clv_label = _clv_values(
            daily_row.get("close"),
            daily_row.get("high"),
            daily_row.get("low"),
        )
    tail_mean = None
    tail_vs_20d = None
    if len(prior_days) >= MINUTE60_PRIOR_TRADING_DAYS:
        prior_ratios = []
        for day in prior_days[-MINUTE60_PRIOR_TRADING_DAYS:]:
            ratio = _minute60_tail_ratio(_minute60_valid_bars(by_day, day))
            if ratio is None:
                prior_ratios = []
                break
            prior_ratios.append(ratio)
        if len(prior_ratios) == MINUTE60_PRIOR_TRADING_DAYS:
            tail_mean = statistics.mean(prior_ratios)
            if tail_ratio is not None and tail_mean > 0:
                tail_vs_20d = tail_ratio / tail_mean

    def _ret(num, den):
        if num is None or den is None or den == 0:
            return None
        return round(num / den - 1.0, 8)

    return {
        "first_hour_return": _ret(closes[0], opens[0]),
        "return_1030_1130": _ret(closes[1], closes[0]),
        "return_1130_1400": _ret(closes[2], closes[1]),
        "return_1400_1500": _ret(closes[3], closes[2]),
        "tail_volume_ratio": round(tail_ratio, 8) if tail_ratio is not None else None,
        "tail_volume_ratio_20d_mean": (
            round(tail_mean, 8) if tail_mean is not None else None
        ),
        "tail_volume_ratio_vs_20d": (
            round(tail_vs_20d, 8) if tail_vs_20d is not None else None
        ),
        "close_clv": clv,
        "close_clv_label": clv_label,
    }


def _minute60_pct(value: Any) -> str:
    number = _as_float(value)
    if number is None:
        return "—"
    return _fmt_signed(number * 100.0, 2) + "%"


def _minute60_ratio(value: Any) -> str:
    number = _as_float(value)
    if number is None:
        return "—"
    return f"{number:.2f}x"


def _render_minute60(summary: dict) -> list[str]:
    block = summary.get("minute60") or {}
    lines = ["## 60 分钟线（探索性/描述性，不进选股排序）", ""]
    if summary.get("mode") != "close" or block.get("status") == "skipped":
        lines.append(
            f"- 状态：midday 午市跳过（{block.get('reason') or '仅 close 模式消费'}）"
        )
        lines.append("")
        return lines
    if not block:
        lines.append("- 状态：未产出 60m 台账")
        lines.append("")
        return lines
    lines.append(
        f"- 台账：status={block.get('status')} scope={block.get('scope')} "
        f"ready={block.get('ready')} covered_symbols={block.get('covered_symbols')} "
        f"missing_symbols={block.get('missing_symbols')} "
        f"suspended_exempt={block.get('suspended_exempt')} "
        f"gap_tags={','.join(block.get('gap_tags') or []) or '无'}"
    )
    lines.append(
        "- 口径：60m 数字仅描述性/探索性（口径未验证）；未就绪层按层降级并回落日线 CLV；"
        "不得用尾盘/单根 60m 预测次日涨跌，不作买点；收盘 CLV 取自日线、不由 60m 反推；"
        "下影线=承接已被证伪。"
    )
    layers = block.get("layers") or {}
    index_layer = layers.get("index") or {}
    if index_layer:
        lines.append("")
        lines.append(
            f"### 指数层（ready={index_layer.get('ready')}，"
            f"covered={index_layer.get('covered_symbols')}/9）"
        )
        if not index_layer.get("ready"):
            lines.append(
                "- 未就绪：本层降级；指数段沿用日线 CLV，不以未就绪 60m 补齐或冒充。"
            )
        rows = index_layer.get("indices") or []
        if rows:
            lines.append(
                "| 指数 | 就绪 | 首小时 | 10:30–11:30 | 11:30–14:00 | 14:00–15:00 "
                "| 尾盘量占比 | 20日量比 | CLV |"
            )
            lines.append("|---|---|---|---|---|---|---|---|---|")
            for item in rows:
                metrics = item.get("metrics") or {}
                lines.append(
                    f"| {_index_name_map(summary).get(item.get('index_code'), item.get('index_code'))} "
                    f"| {'是' if item.get('ready') else '否'} "
                    f"| {_minute60_pct(metrics.get('first_hour_return'))} "
                    f"| {_minute60_pct(metrics.get('return_1030_1130'))} "
                    f"| {_minute60_pct(metrics.get('return_1130_1400'))} "
                    f"| {_minute60_pct(metrics.get('return_1400_1500'))} "
                    f"| {_minute60_pct(metrics.get('tail_volume_ratio'))} "
                    f"| {_minute60_ratio(metrics.get('tail_volume_ratio_vs_20d'))} "
                    f"| {_fmt(metrics.get('close_clv'), 4)} |"
                )
    market_layer = layers.get("market") or {}
    if market_layer:
        lines.append("")
        lines.append(
            f"### 全市场个股聚合层（ready={market_layer.get('ready')}，"
            f"covered={market_layer.get('covered_symbols')} "
            f"missing={market_layer.get('missing_symbols')} "
            f"suspended_exempt={market_layer.get('suspended_exempt')} "
            f"coverage={_fmt(market_layer.get('coverage_ratio'), 4)}）"
        )
        if not market_layer.get("ready"):
            lines.append("- 未就绪：整层降级，不用覆盖子集出「全市场」数字。")
        metrics = market_layer.get("metrics") or {}
        if metrics:
            first = metrics.get("first_hour_return") or {}
            lines.append(
                f"- 首小时涨跌均值 {_minute60_pct(first.get('mean'))}"
                f"（样本 {first.get('sample_count', 0)}）；"
                f"10:30–11:30 均值 {_minute60_pct((metrics.get('return_1030_1130') or {}).get('mean'))}；"
                f"11:30–14:00 均值 {_minute60_pct((metrics.get('return_1130_1400') or {}).get('mean'))}；"
                f"14:00–15:00 均值 {_minute60_pct((metrics.get('return_1400_1500') or {}).get('mean'))}"
            )
            tail = metrics.get("tail_volume_ratio") or {}
            clv = metrics.get("close_clv") or {}
            lines.append(
                f"- 尾盘量占比均值 {_minute60_pct(tail.get('mean'))}"
                f"（20日量比 {_minute60_ratio(tail.get('mean_ratio_vs_20d'))}，"
                f"样本 {tail.get('vs_20d_sample_count', 0)}）；"
                f"收盘 CLV 均值 {_fmt(clv.get('mean'), 4)}"
                f"（一字/缺失 {clv.get('null_count', 0)}）"
            )
    top_layer = layers.get("top75") or {}
    if top_layer:
        lines.append("")
        lines.append(
            f"### 窄池逐股明细层（ready={top_layer.get('ready')}，"
            f"covered={top_layer.get('covered_symbols')}/"
            f"{top_layer.get('core_pool_expected')}，"
            f"missing={top_layer.get('missing_symbols')}）"
        )
        if not top_layer.get("ready"):
            lines.append("- 未就绪：核心池未达 100%，不出逐股明细（不截断/不冒充）。")
        detail = top_layer.get("detail") or [] if top_layer.get("ready") else []
        if detail:
            lines.append(
                "| 代码 | 首小时 | 10:30–11:30 | 11:30–14:00 | 14:00–15:00 "
                "| 尾盘量占比 | 20日量比 | CLV |"
            )
            lines.append("|---|---|---|---|---|---|---|---|")
            for row in detail[:20]:
                metrics = row.get("metrics") or {}
                lines.append(
                    f"| {row.get('stock_code')} "
                    f"| {_minute60_pct(metrics.get('first_hour_return'))} "
                    f"| {_minute60_pct(metrics.get('return_1030_1130'))} "
                    f"| {_minute60_pct(metrics.get('return_1130_1400'))} "
                    f"| {_minute60_pct(metrics.get('return_1400_1500'))} "
                    f"| {_minute60_pct(metrics.get('tail_volume_ratio'))} "
                    f"| {_minute60_ratio(metrics.get('tail_volume_ratio_vs_20d'))} "
                    f"| {_fmt(metrics.get('close_clv'), 4)} |"
                )
            if len(detail) > 20:
                lines.append(f"- 明细共 {len(detail)} 只；正文前 20 只，完整见 summary.json")
    lines.append("")
    return lines


def _clv_values(
    close: Any, high: Any, low: Any
) -> tuple[float | None, str | None]:
    """收盘位置 CLV = (close − low) / (high − low)（#421 / ADR 0035 §3）。

    `high == low`（一字/无振幅）→ `(None, "一字")`，不以 0 或 1 代替；
    缺任一值或 high < low → (None, None)。只作承接证伪，`CLV ≤ 0.1` 不作买点、
    不进选股排序。
    """
    c, h, l = _as_float(close), _as_float(high), _as_float(low)
    if c is None or h is None or l is None:
        return None, None
    if h == l:
        return None, "一字"
    if h < l:
        return None, None
    return round((c - l) / (h - l), 4), None


def _amount_pct_change(prev_value: Any, current_value: Any) -> float | None:
    """成交额环比%（当前/前值 − 1 × 100）；缺值或前值 ≤0 → None。"""
    prev, current = _as_float(prev_value), _as_float(current_value)
    if prev is None or current is None or prev <= 0:
        return None
    return round((current / prev - 1) * 100, 4)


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
        help="板块历史取多少个交易日（默认 40，20 日 RS 曲线需 40 交易日）",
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
