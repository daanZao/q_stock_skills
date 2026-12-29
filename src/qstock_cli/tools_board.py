"""fetch 能力面核心：fetch_board_snapshot 盘面快照落库（#241 起本模块只留写侧；
`query_board_data` 库内查询在 `qstock_core.read_model.board`）。

工具函数层（server.py）只做薄包装；本层是测试接缝：注入 fake 适配器 +
真实 PG 测试库（见 tests/）。盘面快照契约（issue #5）：按 section
盘面快照契约（issue #5）：按 section（indices/boards/zt_pool/auction_snapshot/auction_opportunity/strong_stocks/lhb）
各表按业务键 upsert，重复执行幂等。核心 section fail-fast（issue #47，
ADR 0007）：CORE_SECTIONS 显式声明核心 section 集，任一核心 section 因
upstream_unreachable（连接级故障）失败 → 工具整体 error，响应携带
per-section 明细（成败/已落库行数/error_kind/逐源 attempted_sources）；
fetch_failed（非连接级）与 no_data_for_date（上游正常响应空结果）不触发。
中途失败不回滚：per-section 独立 commit，已落库 section 保留，
调用方可用 sections 参数只重试失败分段（幂等）。lhb 永不进核心集：
盘中 lhb_basic 为空返回 rows:0 + note + empty_kind=no_data_for_date
（龙虎榜盘后发布是正常语义），lhb 抓取失败按三态结构化返回
（status error + error_kind + 逐源明细），与"未发布"可区分；
lhb 子项或席位详情部分失败落已得数据并报 partial_error；历史 basic 部分失败
保留旧日，详情部分失败保存有效 basic 与其他父记录详情。

indices 段白名单定点补漏（issue #49）：生产链腾讯批量报价口径已全量覆盖
9 大指数白名单（含科创50 000688），全命中时零补抓请求；补漏机制为口径性
缺失的兜底保留。indices 段抓取后对照 MAJOR_INDICES 白名单（复用 tools_init
清单，单一事实来源）检查覆盖，缺谁按单 code 补抓补落库
（fetch_index_spot_with_fallback）。补漏失败不静默也不触发核心 section
fail-fast——section 维持 ok，失败按三态分类进 patch failed 明细（复用
ADR 0007 命名：upstream_unreachable 带 retry_advice / fetch_failed /
全源口径不含该指数 no_data_for_date）。

承载源（issue #117/#121，spec #111）：indices section 由腾讯批量报价承载
（唯一覆盖量比字段、含 000688），fallback 链 腾讯 → 新浪
（default_index_spot_adapters）；东财口径已随 #121 摘除，白名单补漏机制保留
（腾讯 9 指数全命中时零补抓请求）。注入适配器时（测试）全 section 沿用注入。

**indices 段 fuyao 灾备显式开关（issue #314，ADR 0026 §5）**：`fallback="fuyao"` 时，
indices section 在**主源链（腾讯 → 新浪）全败之后**才按显式降级取一次 fuyao 当日
9 大指数截面（`qstock_cli.fuyao_fallback.degrade_market_indices`）；降级行
`volume_ratio` 恒 NULL（上游无源）并在响应与台账同时披露；行 `trade_date` 取
**本地交易日历**（`last_closed_trading_day`，fuyao 快照 `data.timestamp` 是响应时刻
不是行情日期）；`market_indices` 无 `source` 列 → 每次降级写一行 `collection_log`
（detail 记降级面、原因、缺失字段）归因，不得从单条台账反推整表来源。
白名单只有 indices 段：其余 section 一律不降级。默认关闭（`fallback=None`）时
行为与现役完全一致，fuyao 不进任何 `default_*` 自动链；非 close 实时 section 的
历史日期防线不解除（ADR 0007 §3）。

服务端防线（issue #78，ADR 0007 §3 与 ADR 0031）：boards/indices/
auction_snapshot/auction_opportunity 为实时语义 section（REALTIME_SECTIONS）。
非 close 入口对历史日期一律返回 unsupported（detail=realtime_section_no_backfill）
零落库；非 close 当日 indices 落库前校验非空行级日期==请求日期（不符
date_mismatch 零落库，原契约容忍 trade_date=None）。CLI `close`（`close_eod=True`）
走 ADR 0031 收盘门禁：仅 `indices`/`boards` 豁免历史拒收——indices（当日及
已收盘历史）逐源验证主源与源内补漏行 `trade_date == effective`，主源不符换源、
全源不符零写 `date_mismatch`（正常空 `[]` 按 `no_data_for_date`），fuyao 仅当日
主源链全败可降级、显式历史禁用；显式历史 boards 走申万 trend 验证。竞价两段
（`auction_snapshot`/`auction_opportunity`）不在 ADR 0031 豁免内，在 close 显式
历史目标仍按 `realtime_section_no_backfill` 拒收。防线拒收落采集台账（issue #77）。

boards 行业段申万承接（issue #118，spec #111）：boards section 的 fallback
链独立解析为申万官网单源（default_boards_adapters，一级 31 + 二级 124 双级
实时快照，board_type=industry_l1/industry_l2），东财 industry/concept 口径
退役、不再入链（口径断代不混排）；申万专属能力（板块清单/历史/分析报表/
分类文件）经 SwSResearchAdapter 申万专属协议供调度 CLI 调用。申万不发布的
量比/领涨股/资金流三字段按 #113 第四态语义废弃：PLANNED_ABSENT_BOARD_FIELDS
机器可读声明进 boards 响应与台账 detail，列恒 NULL 不报故障；板块历史回补
（1999 起）走 scheduler backfill --source sw，申万官网 current/trend 缺失时复盘
只披露缺口；库内自算 query_sw_board_daily 仅供研究/诊断，不作正式降级。

第四态 planned_absent（issue #113，spec #111/#102，ADR 0007 补记）：已定方向
待接线的 section 在 PLANNED_ABSENT_SECTIONS 登记后以第四态占位——循环内最先
判定，不抓取、零落库、不计 failed_sections、不触发核心 section fail-fast、
全占位时整体仍 ok；每运行落一条 planned_absent 占位台账（历史模式就绪归因
由此区分"计划缺席"与"未采集"）。永久弃用面不占位：直接从 ALL_SECTIONS /
调度采集清单删除（如概念维度资金流字段，见 daily-review skill）。

zt_pool/strong_stocks 承载切换（issue #120，spec #111，ADR 0012；zt_pool 换源见
ADR 0024，issue #269）——仅生产路径（调用方未注入适配器）生效，注入 fake 的
测试走原 fetch 路径：

- zt_pool → 同花顺官方 fuyao REST（FuyaoAdapter，ADR 0024 §2 唯一自动采集源，
  issue #269 涨停池 + issue #271 跌停/炸板池；旧 dataapi ThsAdapter 保留代码但
  不再被自动采集调用、不做自动回退）：三池（`pool_type` = zt 涨停 / dt 跌停 /
  zb 炸板）**各自独立成败**（用户 2026-12-19 决策，与 #269 之前旧源语义一致）——
  逐池 fetch_section_with_fallback([adapter], f"{pool}_pool", max_retries=0)
  （串行节流与 rate_limited 有界退避在适配器内，工具层不叠同源重试）+
  replace_zt_pool_day 按 (trade_date, pool_type) 逐池整日整池原子替换（ADR 0024
  §3，不再走 upsert_board_rows 的按键 upsert）。至少一池成功段即 ok（失败池进
  partial_error）；三池全失败段 error（error_kind 各池聚合，连接级 →
  upstream_unreachable 触发核心 section 中止线）。台账"每日一次"守卫已按
  「只补缺的」细化（issue #290）：以**行**为准——某日某池在 zt_pool 已有行即
  跳过上游、不覆盖既有行；三池均有行 = 整日跳过；当日已有 ok 台账行但个别池
  无行时，只对缺失池重抓（不被守卫拦死）。缺 HITHINK_FINANCE_API_KEY 或上游
  2003 为配置错误：本次需抓的池皆失败、段按 error 上报、不写任何行。
- strong_stocks → 库内自算（tools_strong，#215）：固定 qfq 60 日新高 ∪
  zt_pool 近 10 日多次涨停；必需输入缺失按 no_data_for_date 正常语义跳过，
  pending/混合隔离仅阻断新高分支，非故障不中止。
"""

import logging
from datetime import datetime, timezone
from typing import Any, Sequence, cast

from .adapters import (
    BoardAdapter,
    LhbAdapter,
    default_adapters,
    default_boards_adapters,
    default_index_spot_adapters,
    default_lhb_adapters,
)
from qstock_core.domain.errors import FetchError
from qstock_core.domain.codes import market_of
from .adapters._lhb_detail import seat_problem
from .adapters.lhb_fuyao_adapter import (
    LHB_FUYAO_SWITCH_DATE,
    statistic_window_spans_switch,
)
from qstock_core.utils.dates import (
    add_days,
    is_trading_day,
    last_closed_trading_day,
    normalize_date,
    today_str,
)
from qstock_core.runtime.db import connect
from qstock_core.runtime.fallback import (
    DEFAULT_MAX_RETRIES,
    UPSTREAM_RETRY_ADVICE,
    AllSourcesFailed,
    aggregate_error_kind,
    aggregate_patch_error_kind,
    with_retry_fallback,
)
from .fetch_chain import (
    fetch_index_spot_with_fallback,
    fetch_section_with_fallback,
    fetch_sw_board_list_with_fallback,
)
from .fuyao_fallback import (
    FuyaoDegradeError,
    degrade_market_indices,
    market_indices_degrade_detail,
    validate_fallback,
)
from qstock_core.read_model.ledger import already_collected
from qstock_cli.ledger import record_collection, summarize_attempted
from qstock_core.domain.output import error as _error
from qstock_cli.repository import BOARD_SECTION_TABLES, LHB_STATISTIC_WINDOW_DAYS, recompute_lhb_statistic, replace_lhb_basic_day, replace_lhb_details_day, replace_lhb_yyb_day, replace_zt_pool_day, upsert_board_history, upsert_board_rows, upsert_lhb_day
from qstock_core.read_model.repository import select_board_rows, select_complete_lhb_detail_parent_keys, select_lhb_statistic
from qstock_core.domain.indices import MAJOR_INDICES
from .adapters._sw_board import SW_LEVEL_TYPES
from .tools_backfill import CIRCUIT_BREAKER_CONSECUTIVE_FAILURES, SW_BACKFILL_SOURCE

log = logging.getLogger(__name__)

ALL_SECTIONS = (
    "indices", "boards", "zt_pool", "auction_snapshot", "auction_opportunity",
    "strong_stocks", "lhb", "snapshot", "index_daily", "stock_daily",
    "index_minute60", "mx_consensus", "mx_flow",
)
# 缺省 section 集（sections=None）：保持既有盘面七段；ADR 0029 的 snapshot /
# index_daily / stock_daily 只在显式列出时抓取（CLI `close` 的 CLOSE_SECTIONS 含齐）。
DEFAULT_SECTIONS = (
    "indices", "boards", "zt_pool", "auction_snapshot", "auction_opportunity",
    "strong_stocks", "lhb",
)

# 核心 section 集（issue #47）：任一核心 section 因 upstream_unreachable 失败
# 即整体 error。lhb 永不进核心集（盘中"未发布"是常态）；新增 section 默认非核心，
# 入核心集需显式更新本常量。ADR 0029 的三个新增面（snapshot/index_daily/
# stock_daily）明确为非核心，不进本集合。
CORE_SECTIONS = ("indices", "boards", "zt_pool", "strong_stocks")

# 实时语义 section（issue #78，ADR 0007 补记）：上游接口只有当日实时口径，
# 历史日期回补不支持——对历史日期调用返回 unsupported + detail，零落库。
# snapshot（全市场快照）仅当日可得，历史日期同样拒收（ADR 0031 只豁免 close
# 的 boards/indices 历史补采）。
REALTIME_SECTIONS = (
    "indices", "boards", "auction_snapshot", "auction_opportunity",
    "snapshot", "index_daily", "stock_daily", "index_minute60",
    "mx_consensus", "mx_flow",
)
# ADR 0031 仅豁免 close 的 boards/indices 历史补采；竞价两段与 ADR 0029 新增
# 三段（snapshot 实时截面 / index_daily / stock_daily 当日增量）在 close
# 历史目标一律拒收（零上游、零业务写入；历史补数走 index/morning 固定入口）
CLOSE_EOD_HISTORY_SECTIONS = ("indices", "boards")
REALTIME_NO_BACKFILL = "realtime_section_no_backfill"

# close 新增段的台账 section 映射（ADR 0029 / issue #356）：snapshot 面落
# market_snapshot（与独立 snapshot 命令/复盘就绪探针同一台账 section）。
SECTION_LEDGER_NAMES = {
    "snapshot": "market_snapshot",
    "mx_consensus": "consensus_forecast",
    "mx_flow": "stock_fund_flow",
}
# close 内部顺序（ADR 0029 §2）：仅把 stock_daily（raw+qfq）提前到最前，其余
# section 保持传入/CLOSE_SECTIONS 原相对顺序——zt_pool 仍先于 strong_stocks，
# strong_stocks 自算同时依赖当日 zt_pool 台账与 stock_daily_qfq 行。
CLOSE_INTERNAL_PRIORITY = {"stock_daily": 0}

# 第四态登记处（issue #113，spec #111/#102）：已定方向待接线的
# section → 缺席原因（决策依据）。在册 section 占位不抓：响应 status=
# "planned_absent"，落 planned_absent 占位台账，不计失败、不进异常报告。
# 接线完成即从本字典删除该 section 即恢复采集；测试用 monkeypatch 替换本字典。
PLANNED_ABSENT_SECTIONS: dict[str, str] = {}

# 板块段字段级第四态（issue #118，spec #111/#113 语义）：申万官网不发布、
# 按决策永久废弃的 boards 字段 → 废弃原因。申万承接后 market_boards 的该列
# 恒 NULL 是决策性缺席而非数据缺口：响应以 planned_absent_fields 机器可读
# 声明（不误报故障、不进 data_gaps），daily-review 报告不设对应栏目。
# 资金流不在表列（原东财资金接口承载的报表栏目，#113 已从报告删除）。
PLANNED_ABSENT_BOARD_FIELDS: dict[str, str] = {
    "fund_flow": (
        "主力资金净流入：申万官网不发布板块资金流，随东财链路永久弃用"
        "（spec #111/#113，issue #118）；报告不设该栏目、不入 data_gaps"
    ),
    "volume_ratio": "量比：申万官网接口不提供板块量比，永久弃用（issue #118）",
    "leading_stock": (
        "领涨股：申万官网接口不发布板块领涨股，永久弃用；可选增强为"
        "成分×全市场快照派生（spec #111 列为演进项，本期不实施）"
    ),
    "leading_change": "领涨股涨跌幅：随领涨股字段一并弃用（issue #118）",
}

_LHB_EMPTY_NOTE = "当日无龙虎榜数据（龙虎榜盘后发布）"

# D4（issue #313）口径变更披露：`lhb_basic`/`lhb_stock_detail` **没有 source 列**
# （ADR 0026 §5.5 既定限制）→ 当日实际承载源只能靠 `collection_log.detail` 归因，
# 响应 note 同步披露（"三处披露" = 台账 detail + 响应 note + 文档/ADR 0027）。
_LHB_FUYAO_NOTE = (
    "lhb_basic 主源=同花顺官方 fuyao REST（ADR 0027，切换日 {switch} 起；"
    "切换日之前与一年窗口外一律走交易所官方）："
    "buy/sell/net 为同花顺聚合口径、total_amount 置 NULL（上游无对应字段）、"
    "只落 range_days=1 当日榜（3 日/10 日区间榜不落库）、lhb_reason 取同日交易所"
    "官方披露的上榜原因（官方披露整轮失败则当日不出行）；"
    "存量行是交易所官方口径的真实历史，不回填不覆盖"
)
_LHB_MIXED_STAT_NOTE = (
    "lhb_stock_statistic 窗口 {start}~{end} 跨口径切换日 {switch}："
    "该快照是「前段交易所官方口径 + 后段同花顺聚合口径」的混合窗口，"
    "统计公式未改，按原样披露"
)


def lhb_section_max_retries(chain: Sequence[Any], trade_date: str) -> int:
    """lhb section 的工具层链级重试次数（ADR 0027 §11，评审 R1）。

    **按实际链成员判定**，不一刀切：链上有适配器声明「该交易日由 fuyao 承载」
    （`carries_fuyao_lhb(trade_date)`，即 `FuyaoLhbAdapter` 且过了切换日 + 一年窗口
    两道闸门）→ 返回 0；否则返回 `DEFAULT_MAX_RETRIES`（既有语义）。

    fuyao 承载时工具层**不叠同源重试**：`FuyaoRestClient._request` 内已有 3 次限流 +
    3 次网络退避预算（ADR 0024/0027 §11「龙虎榜每日 1 次请求」），外层再叠
    `max_retries=2` 会把单日最坏请求数放大到 12 次（同 zt_pool 的 `max_retries=0`
    先例）。切换日之前 / 一年窗口外由交易所官方承载的日期不走 fuyao，**保留**链级
    既有重试语义。
    """
    for adapter in chain:
        probe = getattr(adapter, "carries_fuyao_lhb", None)
        if callable(probe) and probe(trade_date):
            return 0
    return DEFAULT_MAX_RETRIES


def _lhb_statistic_window(trade_date: str) -> dict:
    """`lhb_stock_statistic` 重算窗口（近 60 日历日）与切换日的关系。"""
    window_start = add_days(trade_date, -LHB_STATISTIC_WINDOW_DAYS)
    return {
        "start": window_start,
        "end": trade_date,
        "days": LHB_STATISTIC_WINDOW_DAYS,
        "switch_date": LHB_FUYAO_SWITCH_DATE,
        "mixed": statistic_window_spans_switch(
            trade_date, LHB_STATISTIC_WINDOW_DAYS
        ),
    }


def _lhb_disclosure(data: dict, trade_date: str) -> dict:
    """lhb 响应里的机器可读披露（ADR 0027）；无可披露项时返回空 dict。"""
    info = dict(data.get("lhb_disclosure") or {})
    out: dict = {}
    basic_source = data.get("lhb_basic_source")
    if basic_source:
        out["basic_source"] = basic_source
        if data.get("lhb_detail_source"):
            out["detail_source"] = data["lhb_detail_source"]
        out["switch_date"] = info.get("switch_date") or LHB_FUYAO_SWITCH_DATE
    if info.get("window"):
        out["window"] = info["window"]
    if data.get("lhb_range_days_dropped"):
        out["range_days_dropped"] = data["lhb_range_days_dropped"]
    for key in ("fuyao_only_rows", "range_reason_rows", "detail_rows_unparented"):
        if key in info:
            out[key] = info[key]
    if info.get("official_uncovered"):
        out["official_uncovered"] = info["official_uncovered"]
    if basic_source == "fuyao":
        # 口径变更的两个必披露项（ADR 0027）
        out["total_amount"] = "NULL（fuyao 无对应字段，不伪造）"
        out["lhb_reason"] = "交易所官方披露的上榜原因（非 fuyao limit_reason）"
    stat = _lhb_statistic_window(trade_date)
    if stat["mixed"]:
        out["statistic_window"] = stat
    return out


def _lhb_disclosure_notes(disclosure: dict) -> list[str]:
    """响应 note 文案（人读）。"""
    notes: list[str] = []
    if disclosure.get("basic_source") == "fuyao":
        notes.append(_LHB_FUYAO_NOTE.format(switch=LHB_FUYAO_SWITCH_DATE))
    if disclosure.get("statistic_window"):
        stat = disclosure["statistic_window"]
        notes.append(
            _LHB_MIXED_STAT_NOTE.format(
                start=stat["start"], end=stat["end"], switch=stat["switch_date"]
            )
        )
    return notes


def _lhb_disclosure_detail(disclosure: dict) -> str:
    """台账 `collection_log.detail` 片段（照既有 `key=value; ...` 风格）。"""
    parts: list[str] = []
    if disclosure.get("basic_source"):
        parts.append(f"lhb_basic_source={disclosure['basic_source']}")
    if disclosure.get("detail_source"):
        parts.append(f"lhb_detail_source={disclosure['detail_source']}")
    if disclosure.get("switch_date"):
        parts.append(f"lhb_switch={disclosure['switch_date']}")
    if disclosure.get("range_days_dropped"):
        parts.append(
            "range_days_dropped=" + ",".join(
                f"{key}:{value}"
                for key, value in sorted(disclosure["range_days_dropped"].items())
            )
        )
    for key in ("fuyao_only_rows", "range_reason_rows", "detail_rows_unparented"):
        if key in disclosure:
            parts.append(f"{key}={disclosure[key]}")
    if disclosure.get("official_uncovered"):
        parts.append(
            "official_uncovered=" + ",".join(disclosure["official_uncovered"])
        )
    if disclosure.get("statistic_window"):
        stat = disclosure["statistic_window"]
        parts.append(
            f"statistic_window=mixed({stat['start']}~{stat['end']},"
            f"switch={stat['switch_date']})"
        )
    return "; ".join(parts)

# zt_pool 重试建议（ADR 0024，issue #269）：官方 fuyao REST 只写限流机制、不公布任何
# 数值；rate_limited 已由适配器按有界退避处理完，daily_limited 为今日额度上限——
# 再重试无用，故给人工建议（不再沿用旧 dataapi 的 IP 封禁措辞）。
_ZT_POOL_RETRY_ADVICE = (
    "同花顺官方 fuyao REST：连接级失败可稍后人工重跑；限流（HTTP 429 + code=4001）"
    "rate_limited 需降频，daily_limited 为今日额度已上限、重试无用、等次日采集窗口；"
    "可用 qstock-scheduler limitpool --probe 探测接口与 Key 状态"
)


# 三池池标识（与 fuyao_adapter.POOLS 同集合；此处不 import 适配器常量，生产路径
# 由 `_zt_pool_section` 内的局部 import 才加载适配器模块）
_ZT_POOL_POOLS = ("zt", "dt", "zb")


def _zt_pool_existing_pools(conn, trade_date: str) -> set[str]:
    """当日 `zt_pool` 已有行的池集合（issue #290「只补缺的」判据）。

    只认三池词表内的 `pool_type`；空集 = 当日三池全无行。
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT pool_type FROM zt_pool WHERE trade_date = %s",
            (trade_date,),
        )
        return {row[0] for row in cur.fetchall() if row[0] in _ZT_POOL_POOLS}


def _zt_pool_section(conn, trade_date: str, started) -> dict:
    """zt_pool 段（ADR 0024，issue #269/#271）：同花顺官方 fuyao REST 三池抓取 +
    逐池整日整池替换（`pool_type` = zt 涨停 / dt 跌停 / zb 炸板）。

    **三池各自独立成败**（用户 2026-12-19 决策，与 #269 之前旧源语义一致）：
    逐池经 FuyaoAdapter + `fetch_section_with_fallback([adapter], f"{pool}_pool",
    trade_date, max_retries=0)`（内核按 `getattr(a, f"fetch_{section}")` 调
    `fetch_zt_pool` / `fetch_dt_pool` / `fetch_zb_pool`）抓取；单池失败记录该池
    error 并继续其余池。

    - 至少一池成功 → 段 `status="ok"`、`rows` 为该交易日三池落库总行数（既有 +
      本次写入）、`source="fuyao"`；有池失败时 `res["partial_error"] = "dt:
      ...; zb: ..."`；每池 `data is None` 时给 note（保留旧行）。台账记
      ok/empty 一行（`rows>0` 为 ok，否则 empty + `no_data_for_date`），
      `detail` 含逐池 attempted 摘要与 partial_error。全部池成功且当日三池皆
      0 行 → 段 `empty_kind="no_data_for_date"`（既有语义）。
    - 本次需抓的池全失败 → 段 `status="error"`、`error_kind` 取各池聚合（任一
      连接级 → `upstream_unreachable`，带 `_ZT_POOL_RETRY_ADVICE`）、
      `attempted_sources` 合并各池；台账记 error 一行。核心 section 中止线由
      `fetch_board_snapshot` 按既有规则判定。

    「每日一次」守卫——**已按「只补缺的」细化（issue #290）**：判据从「当日台账
    已有 ok/empty 行」改为**当日该池在 `zt_pool` 是否已有行**（`_zt_pool_existing_pools`）。
    官方池接口收盘后只发一次，重复执行不重复消耗额度：

    - 某池当日已有行 → 该池**跳过上游、不覆盖既有行**（不整日重抓、不覆盖已有
      历史数据）；当日三池全部有行 → 整日跳过，台账记 ok + `skip:` 明细。
    - 当日已有 ok 台账行但个别池无行 → 只对**缺失池**重抓（不被守卫拦死，
      失败/缺池可修复后补采）。
    - error 不在守卫之列：失败的池本来就没有行，下次运行自然仍在缺失池里。
    - 已知边界：上游确认「当日该池 0 家」的池落不出行，与「未采集」在行数上不可
      区分，故下次运行仍会重抓该池（不伪造空标记，原样重抓）。

    抓取经 FuyaoAdapter（ADR 0024 §2 唯一自动采集源；串行节流与 rate_limited 有界
    退避在适配器内，工具层不叠同源重试，max_retries=0）；旧 dataapi 薄封装
    ThsAdapter 保留代码但不再被调用、不做自动回退。落库走 replace_zt_pool_day 按
    `(trade_date, pool_type)` 整日整池原子替换（ADR 0024 §3）：`data is None`
    （未取到/上游异常）保留旧行不删不写，空列表（上游确认当日该池为空）删空该日
    该池；本轮只对**无行**的池执行替换，已有行的池根本不进上游。缺
    HITHINK_FINANCE_API_KEY 或上游 2003 为配置错误：本次需抓的池皆失败、段按
    error 上报（zt_pool 属核心 section）、不静默跳过、不回退旧源、不写任何行。

    口径：官方池含 ST（不伪造过滤，原样落库）；时间取首次（zt `limit_up_time`、
    dt `first_limit_time`、zb 首封 `first_seal_time`——实测有而官方文档未列，待
    官方确认）；`amount`（`turnover` 元÷10000→万元）与 `zb_info`（`open_times`
    文本）只有炸板池有源，其余无源列一律 NULL 不伪造。
    """
    from .adapters.fuyao_adapter import FuyaoAdapter

    existing_pools = _zt_pool_existing_pools(conn, trade_date)
    missing_pools = [p for p in _ZT_POOL_POOLS if p not in existing_pools]
    skipped_pools = [p for p in _ZT_POOL_POOLS if p in existing_pools]
    if not missing_pools:
        n = len(select_board_rows(conn, "zt_pool", "trade_date", "stock_code",
                                  trade_date))
        record_collection(
            conn, trade_date=trade_date, section="zt_pool", status="ok", rows=n,
            detail="skip: 每日一次纪律（当日三池均已有行，跳过上游请求）",
            started_at=started,
        )
        return {
            "rows": n,
            "status": "ok",
            "note": "当日三池均已落库（每日一次纪律），跳过上游请求",
            "requested_pools": [],
            "fetched_pools": [],
            "skipped_pools": skipped_pools,
            "written_rows": 0,
        }
    adapter = FuyaoAdapter()
    total_rows = 0
    source = adapter.name
    succeeded: list[str] = []
    failed: dict[str, str] = {}
    attempted_all: list[dict] = []
    notes: list[str] = []
    detail_parts: list[str] = []
    if skipped_pools:
        detail_parts.append(
            f"skip: {','.join(skipped_pools)} 当日已有行（不重抓不覆盖）"
        )
    for pool in missing_pools:
        try:
            r = fetch_section_with_fallback(
                [adapter], f"{pool}_pool", trade_date, max_retries=0
            )
        except AllSourcesFailed as e:
            failed[pool] = str(e)
            attempted_all.extend(e.attempted)
            detail_parts.append(f"{pool}: {summarize_attempted(e.attempted)}")
            continue
        data = r["data"]
        # 整日整池替换（ADR 0024 §3）：None（未取到/上游异常）保留旧行不删不写；
        # 空列表（上游确认当日池为空）删空该日该池。
        n = replace_zt_pool_day(conn, trade_date, pool, data)
        total_rows += n
        source = r["source"]
        succeeded.append(pool)
        attempted_summary = summarize_attempted(r.get("attempted_sources"))
        part = f"{pool}: rows={n}"
        if data is None:
            notes.append(f"{pool} 本次未确认当日池内容（rows=None）：保留旧行不做替换")
            part += "（rows=None 保留旧行）"
        if attempted_summary:
            part += f"; {attempted_summary}"
        detail_parts.append(part)
    if not succeeded:
        kind = aggregate_error_kind(attempted_all)
        entry = {
            "rows": 0,
            "status": "error",
            "error": "; ".join(f"{p}: {msg}" for p, msg in failed.items()),
            "error_kind": kind,
            "attempted_sources": attempted_all,
            "requested_pools": list(missing_pools),
            "fetched_pools": [],
            "skipped_pools": skipped_pools,
            "written_rows": 0,
        }
        if kind == "upstream_unreachable":
            entry["retry_advice"] = _ZT_POOL_RETRY_ADVICE
        detail = summarize_attempted(attempted_all)
        if skipped_pools:
            detail = f"skip: {','.join(skipped_pools)} 当日已有行; {detail}"
        record_collection(
            conn, trade_date=trade_date, section="zt_pool", status="error",
            source=adapter.name, error_kind=kind,
            detail=detail,
            started_at=started,
        )
        return entry
    partial_error = "; ".join(f"{p}: {msg}" for p, msg in failed.items())
    day_rows = len(select_board_rows(conn, "zt_pool", "trade_date", "stock_code",
                                     trade_date))
    res: dict = {
        "rows": day_rows,
        "source": source,
        "status": "ok",
        "requested_pools": list(missing_pools),
        "fetched_pools": succeeded,
        "skipped_pools": skipped_pools,
        "written_rows": total_rows,
    }
    if partial_error:
        res["partial_error"] = partial_error
    if notes:
        res["note"] = "; ".join(notes)
    if not failed and day_rows == 0:
        res["empty_kind"] = "no_data_for_date"
    detail = "; ".join(p for p in detail_parts if p)
    if partial_error:
        detail = f"{detail}; partial_error={partial_error}".strip("; ")
    record_collection(
        conn,
        trade_date=trade_date,
        section="zt_pool",
        status="ok" if day_rows > 0 else "empty",
        source=source,
        rows=day_rows,
        error_kind=None if day_rows > 0 else "no_data_for_date",
        detail=detail,
        started_at=started,
    )
    return res


def _strong_stocks_section(conn, trade_date: str, started) -> dict:
    """strong_stocks 段：复用固定 qfq 派生核心，原子替换并披露分支状态。"""
    from .derived_replay import replace_strong_day_rows
    from .tools_strong import compute_strong_result

    computed = compute_strong_result(conn, trade_date)
    rows = computed["rows"]
    disclosure = {
        "pending_codes": computed["pending_codes"],
        "quarantined_codes": computed["quarantined_codes"],
    }
    if rows is None:
        gaps = {
            key: computed[key]
            for key in ("qfq_days_missing", "zt_pool_days_missing", "stock_list_rows")
        }
        note = "固定 qfq/zt_pool 输入不完整，跳过自算；不得只计算单一分支"
        record_collection(
            conn, trade_date=trade_date, section="strong_stocks",
            status="empty", source="selfcalc", rows=0,
            error_kind="no_data_for_date",
            detail=f"selfcalc_skip: {gaps}", started_at=started,
        )
        return {
            "rows": 0,
            "status": "ok",
            "source": "selfcalc",
            "empty_kind": "no_data_for_date",
            "note": note,
            "input_gaps": gaps,
            **disclosure,
        }
    n = replace_strong_day_rows(conn, trade_date, rows)
    record_collection(
        conn, trade_date=trade_date, section="strong_stocks",
        status="empty" if not rows else "ok", source="selfcalc", rows=n,
        detail=(
            "selfcalc: stock_daily_qfq 60日新高 ∪ zt_pool 近10日多次涨停；"
            f"pending={len(computed['pending_codes'])}，"
            f"mixed_adjustflag={len(computed['quarantined_codes'])}（仅影响新高分支）"
        ),
        started_at=started,
    )
    res: dict = {
        "rows": n, "source": "selfcalc", "status": "ok",
        "price_basis": "qfq", **disclosure,
    }
    if not rows:
        res["empty_kind"] = "no_data_for_date"
    return res


def _auction_snapshot_section(
    conn, trade_date: str, started, adapter: Any = None
) -> dict:
    """auction_snapshot 段（issue #340，Spec #309 簇 B 行 B1 续）：集合竞价快照按
    「当日采集池」落库。

    生产路径走 `tools_auction.fetch_auction_snapshot(pool=True, trade_date=...)`
    ——池 = 当日 `zt_pool` 三池 ∪ 当日成交额前 75（`stock_daily_qfq`，**不含指数**；
    2026-12-21 探针实测 `auction/snapshot` 对指数代码返回 `3001 Target not found`），
    定义只写一份（`auction_pool.compute_auction_pool`），与
    `qstock-scheduler auction-snapshot --pool` 共用；`--codes` / `--all-market`
    语义不变。

    - **台账**：段名与 `collection_log.section` 同为 `auction_snapshot`，行由
      `fetch_auction_snapshot` 自己落（`ok`/`empty`/`error`/`planned_absent`），
      本段不重复记账。
    - **实时防线**：本段在 `REALTIME_SECTIONS` 内，历史日期在进入本函数前即被
      拒收（`unsupported` + `realtime_section_no_backfill`，零请求零落库）；
      未来日期同样拒收（同一 detail），不把今天的竞价盖到未来日期上。
    - **缺源策略**（2026-12-21 grilling 拍板）：按已有源建池照落，漏了哪些源
      进 `pool.missing_sources` 与台账 `detail` 披露；**只有全源无池**才按
      `error` 上报（`error_kind=fetch_failed`，零请求零落行，不改口径）。
    - **不进 `CORE_SECTIONS`**：与 lhb 同族可选段（缺失不触发核心中止线）。
    - `adapter` 是测试注入接缝（显式传 adapters 时用注入的第一个，缺省
      `FuyaoAdapter()`）。
    """
    from .tools_auction import fetch_auction_snapshot

    if trade_date > today_str():
        record_collection(
            conn,
            trade_date=trade_date,
            section="auction_snapshot",
            status="error",
            error_kind="unsupported",
            detail=(
                f"guard_reject: auction_snapshot 为实时语义 section，"
                f"拒绝未来日期采集（{trade_date}）"
            ),
            started_at=started,
        )
        return {
            "rows": 0,
            "status": "error",
            "error": f"auction_snapshot 为实时语义 section，不支持未来日期（{trade_date}）",
            "error_kind": "unsupported",
            "detail": REALTIME_NO_BACKFILL,
        }
    result = fetch_auction_snapshot(
        pool=True, trade_date=trade_date, adapter=adapter
    )
    status = result.get("status")
    pool_block = result.get("pool")
    if status == "planned_absent":
        return {
            "rows": 0,
            "status": "planned_absent",
            "planned_absent_reason": result.get("planned_absent_reason"),
            "note": result.get("note"),
        }
    if status != "ok":
        entry: dict = {
            "rows": 0,
            "status": "error",
            "error": result.get("error"),
            "error_kind": result.get("error_kind"),
        }
        if result.get("attempted_sources"):
            entry["attempted_sources"] = result["attempted_sources"]
        if result.get("retry_advice"):
            entry["retry_advice"] = result["retry_advice"]
        if pool_block is not None:
            entry["pool"] = pool_block
        return entry
    res: dict = {
        "rows": result.get("rows", 0),
        "source": result.get("source"),
        "status": "ok",
        "batches": result.get("batches"),
        "response": result.get("response"),
    }
    if pool_block is not None:
        res["pool"] = pool_block
    if result.get("partial_error"):
        res["partial_error"] = result["partial_error"]
    if result.get("empty_kind"):
        res["empty_kind"] = result["empty_kind"]
        res["note"] = result.get("note")
    return res

def _auction_opportunity_section(
    conn, trade_date: str, started, adapter: Any = None
) -> dict:
    """auction_opportunity 段（issue #341）：当日**集合竞价个股机会**落库。

    生产路径走 `tools_opportunity.fetch_auction_opportunity(adapter=...)`
    （fuyao `special-data/auction-stock-opportunities`，串行翻页到
    `pagination.has_next=false`；单日 840 条 ÷ size 上限 20 → **约 42 请求/轮**，用户
    2026-12-21 决策接受，不做截断、**不是已验证结论**）。术语按上游叙述「集合竞价
    个股机会」，与 `abnormal_monitor`（严重异动/重点监控）是两回事、禁止互称。
    - **口径**：上游归类 = O3（`warn_type`/`warn_name`/`grade`/`explain`/
      `related_block` 逐字落库、不二次分类、不翻译标签；ADR 0032）。
    - **台账**：段名与 `collection_log.section` 同为 `auction_opportunity`，行由
      `fetch_auction_opportunity` 自己落（`ok`/`empty`/`error`/`planned_absent`），
      本段不重复记账；`detail` 披露 `mode`/`requests=N`/`rows_fetched`/`written`/
      `upstream_total`/`duplicates`。
    - **实时防线**：本段在 `REALTIME_SECTIONS` 内，历史日期在进入本函数前即被拒收
      （`unsupported` + `realtime_section_no_backfill`，零请求零落库）；未来日期同样
      拒收（同一 detail）。
    - **时点门**：非交易日 / 交易日 09:25 前 → `planned_absent`（零请求、占位台账，
      段 status=planned_absent，不计失败）。
    - **不进 `CORE_SECTIONS`**：与 lhb / auction_snapshot 同族可选段。
    - `adapter` 是测试注入接缝（显式传 adapters 时用注入的第一个，缺省
      `FuyaoOpportunityAdapter()`）。
    """
    from .tools_opportunity import fetch_auction_opportunity

    if trade_date > today_str():
        record_collection(
            conn,
            trade_date=trade_date,
            section="auction_opportunity",
            status="error",
            error_kind="unsupported",
            detail=(
                f"guard_reject: auction_opportunity 为实时语义 section，"
                f"拒绝未来日期采集（{trade_date}）"
            ),
            started_at=started,
        )
        return {
            "rows": 0,
            "status": "error",
            "error": f"auction_opportunity 为实时语义 section，不支持未来日期（{trade_date}）",
            "error_kind": "unsupported",
            "detail": REALTIME_NO_BACKFILL,
        }
    result = fetch_auction_opportunity(adapter=adapter)
    status = result.get("status")
    if status == "planned_absent":
        return {
            "rows": 0,
            "status": "planned_absent",
            "planned_absent_reason": result.get("planned_absent_reason"),
            "note": result.get("note"),
        }
    if status != "ok":
        entry: dict = {
            "rows": 0,
            "status": "error",
            "error": result.get("error"),
            "error_kind": result.get("error_kind"),
        }
        if result.get("attempted_sources"):
            entry["attempted_sources"] = result["attempted_sources"]
        if result.get("retry_advice"):
            entry["retry_advice"] = result["retry_advice"]
        return entry
    res: dict = {
        "rows": result.get("rows", 0),
        "source": result.get("source"),
        "status": "ok",
        "mode": result.get("mode"),
        "requests": result.get("requests"),
        "duplicates": result.get("duplicates"),
        "upstream_total": result.get("upstream_total"),
        "disclosure": result.get("disclosure"),
    }
    if result.get("empty_kind"):
        res["empty_kind"] = result["empty_kind"]
    return res


def _parse_sections(sections) -> list[str]:
    """None → DEFAULT_SECTIONS（盘面七段）；CSV 字符串或列表 → 子集。未知 section 抛 ValueError。"""
    if sections is None:
        return list(DEFAULT_SECTIONS)
    if isinstance(sections, str):
        selected = [s.strip() for s in sections.split(",") if s.strip()]
    else:
        selected = list(sections)
    unknown = [s for s in selected if s not in ALL_SECTIONS]
    if unknown:
        raise ValueError(f"未知 section: {unknown}（可选: {', '.join(ALL_SECTIONS)}）")
    if not selected:
        raise ValueError(f"sections 为空（可选: {', '.join(ALL_SECTIONS)}）")
    return selected


def _upsert_section(conn, section: str, data, trade_date: str) -> int:
    """把一个 section 的抓取结果落库，返回总行数。"""
    total = 0
    for table, date_col, key_cols, fields in BOARD_SECTION_TABLES[section]:
        rows = data[table] if section == "lhb" else data
        total += upsert_board_rows(
            conn, table, date_col, key_cols, fields, trade_date, rows
        )
    return total


def _patch_major_indices(
    adapters: Sequence[Any], data: list[dict]
) -> tuple[list[dict], dict | None]:
    """indices 段白名单定点补漏（issue #49）：对照 MAJOR_INDICES 检查覆盖，
    缺者按单 code 补抓，返回 (含补抓行的行列表, patch 报告)。

    白名单全命中返回 (原数据, None)——零补抓请求。补抓失败不抛错（不拖垮
    section、不触发 fail-fast），按三态分类记入报告 failed 明细并 log；
    全源口径不含该指数（empty）归 no_data_for_date——正常语义，但覆盖目标
    未达成，同样列入 failed 明细。
    """
    present = {row.get("index_code") for row in data}
    missing = [code for code, _ in MAJOR_INDICES if code not in present]
    if not missing:
        return data, None
    rows = list(data)
    patched = []
    failed = {}
    for code in missing:
        try:
            r = fetch_index_spot_with_fallback(adapters, code)
        except AllSourcesFailed as e:
            kind = aggregate_patch_error_kind(e.attempted)
            entry = {
                "error": str(e),
                "error_kind": kind,
                "attempted_sources": e.attempted,
            }
            if kind == "upstream_unreachable":
                entry["retry_advice"] = UPSTREAM_RETRY_ADVICE
            failed[code] = entry
            log.warning("indices 段白名单补漏失败 %s: %s", code, e)
            continue
        rows += r["rows"]
        patched.append({"index_code": code, "source": r["source"]})
    report: dict = {"patched": patched}
    if failed:
        report["failed"] = failed
    return rows, report

def _close_section_error(
    conn,
    section: str,
    effective: str,
    started,
    *,
    kind: str,
    error: str,
    ledger_detail: str,
    extra: dict | None = None,
    ledger_source: str | None = None,
) -> dict:
    """构造 close section error 响应并落 error 台账（典型错误返回共用）。"""
    res: dict = {
        "rows": 0,
        "status": "error",
        "error": error,
        "error_kind": kind,
    }
    if kind == "date_mismatch":
        res["detail"] = "date_mismatch"
    if kind == "upstream_unreachable":
        res["retry_advice"] = UPSTREAM_RETRY_ADVICE
    if extra:
        res.update(extra)
    record_collection(
        conn,
        trade_date=effective,
        section=section,
        status="error",
        source=ledger_source,
        rows=0,
        error_kind=kind,
        detail=ledger_detail,
        started_at=started,
    )
    return res


def _indices_fuyao_degrade(
    conn,
    effective: str,
    started,
    attempted: list[dict],
    *,
    require_target_date: bool = False,
    extra_note: str | None = None,
) -> dict:
    """主源链全败后的 fuyao 当日降级写入与披露（非 close 与 close 当日共用）。

    `require_target_date=True`（close 当日）时，若本地日历判定的降级 trade_date
    与目标 effective 不等（时钟异常），拒绝写入并报 `date_mismatch`。
    """
    try:
        deg = degrade_market_indices(main_attempted=attempted)
    except FuyaoDegradeError as fde:
        entry = {
            "rows": 0,
            "status": "error",
            "error": str(fde),
            "error_kind": fde.error_kind,
            "attempted_sources": attempted + fde.fuyao_attempted,
        }
        if fde.retry_advice:
            entry["retry_advice"] = fde.retry_advice
        ledger_detail = f"{summarize_attempted(attempted)}; {fde.detail}"
        if extra_note:
            ledger_detail = f"{extra_note}; {ledger_detail}"
        record_collection(
            conn,
            trade_date=effective,
            section="indices",
            status="error",
            error_kind=fde.error_kind,
            detail=ledger_detail,
            started_at=started,
        )
        return entry
    if require_target_date and deg["trade_date"] != effective:
        reason = (
            f"fuyao 降级 trade_date={deg['trade_date']} 与目标 {effective} 不一致"
            "（本地交易日历异常），拒绝写入"
        )
        record_collection(
            conn,
            trade_date=effective,
            section="indices",
            status="error",
            rows=0,
            error_kind="date_mismatch",
            detail=f"{reason}; {summarize_attempted(attempted)}",
            started_at=started,
        )
        return {
            "rows": 0,
            "status": "error",
            "error": reason,
            "error_kind": "date_mismatch",
            "detail": "date_mismatch",
            "attempted_sources": attempted,
        }
    written = _upsert_section(conn, "indices", deg["rows"], deg["trade_date"])
    # 本表无 source 列：每次降级写一行台账归因（detail=动作摘要，不是原始响应）
    ledger_detail = (
        f"{summarize_attempted(attempted)}; "
        + market_indices_degrade_detail(deg["trade_date"], effective)
    )
    if extra_note:
        ledger_detail = f"{extra_note}; {ledger_detail}"
    record_collection(
        conn,
        trade_date=deg["trade_date"],
        section="indices",
        status="ok",
        source=deg["source"],
        rows=written,
        detail=ledger_detail,
        started_at=started,
    )
    res = {
        "rows": written,
        "source": deg["source"],
        "status": "ok",
        "fallback": deg["source"],
        "degraded": True,
        "trade_date": deg["trade_date"],
        "missing_fields": deg["missing_fields"],
        "disclosure": deg["disclosure"],
        "attempted_sources": attempted,
    }
    if written == 0:
        res["empty_kind"] = "no_data_for_date"
    if extra_note:
        res["note"] = extra_note
    return res


def _close_indices_rows_verified(data, effective: str) -> bool:
    """close indices 日期/结构验证：list[dict] 且每行 trade_date 非空且 == effective。"""
    return isinstance(data, list) and all(
        isinstance(row, dict)
        and isinstance(row.get("trade_date"), str)
        and bool(row["trade_date"])
        and row["trade_date"] == effective
        for row in data
    )


def _close_indices_section(
    conn, chain: Sequence[Any], effective: str, today: str, fallback: str | None, started
) -> dict:
    """ADR 0031 §3（issue #379）：close 当日及已收盘历史 indices 逐源日期证明。

    - 单源抓取异常沿用 DEFAULT_MAX_RETRIES 同源重试；返回后日期缺失/不符/
      结构不可验证（含白名单补漏行）即整源作废、不做同源重试、零写入并转下一源，
      逐源 `failure_kind` 按 ADR 0007 词表记 `other`（`reason=date_mismatch`）。
    - 空列表 [] 沿用正常空不触发 fallback；fuyao 仅当日主源链全败（含网络全败与
      日期证明全败）且显式 fallback="fuyao" 时降级，历史目标禁用降级。
    - 所有源未证明：混有连接故障且无成功源归 upstream_unreachable，否则有日期
      不符归 date_mismatch，本段零业务写入并保留库内既有行。
    """
    attempted: list[dict] = []
    saw_date_mismatch = False
    is_today = effective == today
    fuyao_note = (
        "fuyao 灾备历史禁用：close 显式历史目标缺行情日期证据，不按本地日历降级"
        if fallback == "fuyao" and not is_today
        else None
    )
    scope_label = "close 当日" if is_today else "close 历史"
    detail_label = "close_today_indices" if is_today else "close_history_indices"
    for adapter in chain:
        try:
            r = with_retry_fallback(
                [adapter],
                lambda a: a.fetch_indices(effective),
                DEFAULT_MAX_RETRIES,
            )
        except AllSourcesFailed as e:
            attempted.extend(e.attempted)
            continue
        data = r["result"]
        if isinstance(data, list) and not data:
            detail = f"{detail_label} empty no_data_for_date source={adapter.name}"
            if fuyao_note:
                detail = f"{detail}; {fuyao_note}"
            record_collection(
                conn,
                trade_date=effective,
                section="indices",
                status="empty",
                source=adapter.name,
                rows=0,
                error_kind="no_data_for_date",
                detail=detail,
                started_at=started,
            )
            res: dict = {
                "rows": 0,
                "status": "ok",
                "source": adapter.name,
                "empty_kind": "no_data_for_date",
            }
            if attempted:
                res["attempted_sources"] = attempted
            return res
        bad_reason = None
        patch = None
        if not _close_indices_rows_verified(data, effective):
            bad_reason = f"返回行 trade_date 缺失/不符/结构不可验证（须全部等于 {effective}）"
        else:
            data, patch = _patch_major_indices([adapter], data)
            if not _close_indices_rows_verified(data, effective):
                bad_reason = f"补漏后行 trade_date 缺失/不符/结构不可验证（须全部等于 {effective}）"
        if bad_reason is not None:
            saw_date_mismatch = True
            attempted.append(
                {
                    "source": adapter.name,
                    "attempts": 1,
                    "error": bad_reason,
                    "failure_kind": "other",
                    "reason": "date_mismatch",
                }
            )
            continue
        written = _upsert_section(conn, "indices", data, effective)
        detail_parts = [
            f"{detail_label} date_verified={effective} rows={written}",
        ]
        if fuyao_note:
            detail_parts.append(fuyao_note)
        attempted_summary = summarize_attempted(attempted)
        if attempted_summary:
            detail_parts.append(attempted_summary)
        if patch and patch.get("failed"):
            failed = patch["failed"]
            if isinstance(failed, dict):
                failed_desc = [
                    f"{code}:{info.get('error_kind', 'fetch_failed') if isinstance(info, dict) else info}"
                    for code, info in failed.items()
                ]
            else:
                failed_desc = [str(item) for item in failed]
            detail_parts.append(("patch_failed=" + ",".join(failed_desc))[:400])
        record_collection(
            conn,
            trade_date=effective,
            section="indices",
            status="ok" if written > 0 else "empty",
            source=adapter.name,
            rows=written,
            error_kind=None if written > 0 else "no_data_for_date",
            detail="; ".join(p for p in detail_parts if p),
            started_at=started,
        )
        res = {
            "rows": written,
            "status": "ok",
            "source": adapter.name,
        }
        if written == 0:
            res["empty_kind"] = "no_data_for_date"
        if patch:
            res["patch"] = patch
        if attempted:
            res["attempted_sources"] = attempted
        if fuyao_note:
            res["note"] = fuyao_note
        return res

    aggregated = aggregate_error_kind(attempted) if attempted else "fetch_failed"
    kind = (
        "upstream_unreachable"
        if aggregated == "upstream_unreachable"
        else "date_mismatch"
        if saw_date_mismatch
        else aggregated
    )
    if is_today and fallback == "fuyao":
        main_reason = (
            "主源日期证明未通过（含 trade_date 缺失/不符）"
            if saw_date_mismatch
            else "主源抓取失败"
        )
        return _indices_fuyao_degrade(
            conn,
            effective,
            started,
            attempted,
            require_target_date=True,
            extra_note=f"{main_reason}，按 ADR 0026/0031 降级 fuyao 当日截面（缺失字段见 missing_fields）",
        )
    detail = (
        ("fuyao 灾备历史禁用（ADR 0031）; " if fuyao_note else "")
        + f"guard_reject: {scope_label} indices 全源未通过日期证明 "
        + (summarize_attempted(attempted) or "无候选源")
    )
    extra: dict = {"attempted_sources": attempted}
    if fuyao_note:
        extra["note"] = fuyao_note
    return _close_section_error(
        conn,
        "indices",
        effective,
        started,
        kind=kind,
        error=f"indices 全源无法证明目标日 {effective} 行情归属",
        ledger_detail=detail,
        extra=extra,
    )


def _close_hist_boards_rows_verified(rows, board: dict, effective: str) -> bool:
    """trend 行验证：list 且每行 dict、trade_date==effective、board_code/board_type 与目标板一致。"""
    expected_type = SW_LEVEL_TYPES.get(cast(int, board.get("level")))
    return (
        isinstance(rows, list)
        and expected_type is not None
        and all(
            isinstance(row, dict)
            and isinstance(row.get("trade_date"), str)
            and row["trade_date"] == effective
            and row.get("board_code") == board.get("board_code")
            and row.get("board_type") == expected_type
            for row in rows
        )
    )


def _close_hist_boards_section(
    conn, adapters: Sequence[Any] | None, effective: str, started
) -> dict:
    """ADR 0031 §4–§5（issue #379）：close 显式历史 boards 申万 trend 单日补采。

    - 清单 `fetch_sw_board_list_with_fallback`；逐板串行 `with_retry_fallback`：
      优先 `fetch_sw_board_trend_rows(b)` 取未过滤全历史，先验全部行 bargaindate
      映射 `trade_date` 为非空字符串（任何缺失/不可解析即整段拒收），再筛
      `trade_date == effective` 的行验 board_code/board_type（筛后为空为正常空）；
      适配器未实现该方法（测试 fake）回退 `fetch_sw_board_history(b, D, D)` 切片验证。
      自带串行节流（生产 SwSResearchAdapter 0.4s/请求），不并发。
    - 日期/结构污染：循环期只存内存已验证行、不 upsert；任一板污染立即
      `conn.rollback()` 并中止剩余板块，本段零业务写入、台账 section="boards"。
    - 逐板 AllSourcesFailed：保留其他已验证行、累计 attempted 并维护连续失败
      计数（ok/empty 重置），连续失败达 CIRCUIT_BREAKER_CONSECUTIVE_FAILURES 熔断。
    - 循环无日期污染后一次性 `upsert_board_history(..., "swsresearch")` 幂等写入，
      不走 backfill 台账跳过守卫；部分失败/熔断仍 section=error 并落汇总台账。
    """
    if adapters:
        sw_chain = list(adapters)
    else:
        from .adapters.sw_adapter import SwSResearchAdapter

        sw_chain = [SwSResearchAdapter()]
    base: dict = {
        "source": SW_BACKFILL_SOURCE,
        "fetch_method": "trend",
        "planned_absent_fields": dict(PLANNED_ABSENT_BOARD_FIELDS),
    }
    absent_note = "planned_absent_fields=" + ",".join(PLANNED_ABSENT_BOARD_FIELDS)

    try:
        board_result = fetch_sw_board_list_with_fallback(sw_chain)
    except AllSourcesFailed as e:
        kind = aggregate_error_kind(e.attempted)
        return _close_section_error(
            conn,
            "boards",
            effective,
            started,
            kind=kind,
            error=f"申万板块清单抓取失败: {e}",
            ledger_detail=f"fetch_method=trend; board_list 失败: {summarize_attempted(e.attempted)}",
            extra={**base, "written_rows": 0, "attempted_sources": e.attempted},
            ledger_source=SW_BACKFILL_SOURCE,
        )
    boards = board_result["boards"]
    if not boards:
        return _close_section_error(
            conn,
            "boards",
            effective,
            started,
            kind="fetch_failed",
            error="申万板块清单为空",
            ledger_detail="fetch_method=trend; board_list 为空",
            extra={**base, "written_rows": 0},
            ledger_source=SW_BACKFILL_SOURCE,
        )
    trend_sources: dict[str, None] = {}

    all_verified: list[dict] = []
    failed_boards: list[dict] = []
    failure_attempted: list[dict] = []
    ok_boards = empty_boards = 0
    consecutive_failures = 0
    aborted = False
    abort_reason = None
    total = len(boards)
    for idx, b in enumerate(boards, 1):
        def _fetch_one(a, board=b):
            fn = getattr(a, "fetch_sw_board_trend_rows", None)
            if callable(fn):
                return fn(board), True
            return a.fetch_sw_board_history(board, effective, effective), False

        try:
            r = with_retry_fallback(sw_chain, _fetch_one, DEFAULT_MAX_RETRIES)
        except AllSourcesFailed as e:
            bkind = aggregate_error_kind(e.attempted)
            failed_boards.append(
                {
                    "board_code": b["board_code"],
                    "board_name": b["board_name"],
                    "error": str(e),
                    "error_kind": bkind,
                }
            )
            failure_attempted.extend(e.attempted)
            consecutive_failures += 1
            if consecutive_failures >= CIRCUIT_BREAKER_CONSECUTIVE_FAILURES:
                aborted = True
                abort_reason = (
                    f"连续 {consecutive_failures} 个板块全源失败，"
                    f"熔断于第 {idx}/{total} 板（{b['board_name']}）"
                )
                log.warning("close 历史 boards aborted：%s", abort_reason)
                break
            continue
        raw_rows, unfiltered = r["result"]
        trend_sources[r["source"]] = None
        if unfiltered:
            # 未过滤全历史：先验全序列 bargaindate 映射非空，再筛目标日；
            # 合法的其他历史日期 trade_date != effective 不触发「不等于 D」拒收
            if isinstance(raw_rows, list) and all(
                isinstance(row, dict)
                and isinstance(row.get("trade_date"), str)
                and bool(row["trade_date"])
                for row in raw_rows
            ):
                rows = [row for row in raw_rows if row["trade_date"] == effective]
                rows_ok = _close_hist_boards_rows_verified(rows, b, effective)
            else:
                rows, rows_ok = [], False
        else:
            rows = raw_rows
            rows_ok = _close_hist_boards_rows_verified(rows, b, effective)
        if not rows_ok:
            conn.rollback()
            reason = (
                f"板块 {b['board_code']}/{b['board_name']} trend 行 trade_date/board_code/"
                f"board_type 缺失、与目标 {effective} 不符或结构不可验证"
            )
            discarded = len(all_verified)
            return _close_section_error(
                conn,
                "boards",
                effective,
                started,
                kind="date_mismatch",
                error=reason,
                ledger_detail=(
                    f"guard_reject: fetch_method=trend; {reason}; "
                    f"内存已验证 {discarded} 行全部未写入，整段零业务写入"
                ),
                extra={
                    **base,
                    "written_rows": 0,
                    "polluted_board": {
                        "board_code": b["board_code"],
                        "board_name": b["board_name"],
                        "reason": reason,
                    },
                    "discarded_verified_rows": discarded,
                },
                ledger_source=SW_BACKFILL_SOURCE,
            )
        all_verified.extend(rows)
        if rows:
            ok_boards += 1
        else:
            empty_boards += 1
        consecutive_failures = 0

    written = (
        upsert_board_history(conn, all_verified, SW_BACKFILL_SOURCE)
        if all_verified
        else 0
    )
    res_base = {
        **base,
        "trend_sources": list(trend_sources),
        "rows": written,
        "written_rows": written,
        "board_summary": {
            "total_boards": total,
            "ok_boards": ok_boards,
            "empty_boards": empty_boards,
            "failed_boards": len(failed_boards),
            "processed_boards": ok_boards + empty_boards + len(failed_boards),
        },
    }
    if failed_boards or aborted:
        kind = aggregate_error_kind(failure_attempted) if failure_attempted else "fetch_failed"
        failed_codes = ",".join(f["board_code"] for f in failed_boards[:20])
        res = {
            **res_base,
            "status": "error",
            "error_kind": kind,
            "error": (
                f"close 历史 boards 逐板上游失败 {len(failed_boards)} 个板块"
                f"（已保留已验证行 {written} 行，不就绪）"
            ),
            "failed_boards": failed_boards,
        }
        if failure_attempted:
            res["attempted_sources"] = failure_attempted
        if aborted:
            res["aborted"] = True
            res["abort_reason"] = abort_reason
        if kind == "upstream_unreachable":
            res["retry_advice"] = UPSTREAM_RETRY_ADVICE
        detail = (
            f"fetch_method=trend; source={SW_BACKFILL_SOURCE}; rows={written}; "
            f"failed_boards={len(failed_boards)}({failed_codes}); "
        )
        if aborted:
            detail += f"aborted=True; abort_reason={abort_reason}; "
        detail += absent_note
        record_collection(
            conn,
            trade_date=effective,
            section="boards",
            status="error",
            source=SW_BACKFILL_SOURCE,
            rows=written,
            error_kind=kind,
            detail=detail,
            started_at=started,
        )
        return res

    ledger_status = "ok" if written > 0 else "empty"
    ledger_kind = None if written > 0 else "no_data_for_date"
    detail = (
        f"fetch_method=trend; source={SW_BACKFILL_SOURCE}; rows={written}; {absent_note}"
        if written > 0
        else f"fetch_method=trend; source={SW_BACKFILL_SOURCE}; empty no_data_for_date; {absent_note}"
    )
    record_collection(
        conn,
        trade_date=effective,
        section="boards",
        status=ledger_status,
        source=SW_BACKFILL_SOURCE,
        rows=written,
        error_kind=ledger_kind,
        detail=detail,
        started_at=started,
    )
    res = {**res_base, "status": "ok"}
    if written == 0:
        res["empty_kind"] = "no_data_for_date"
    return res


_LHB_MARKETS = ("szse", "sse", "bse")


def _lhb_market(stock_code: str) -> str:
    return {"sh": "sse", "sz": "szse", "bj": "bse"}[market_of(stock_code)]


def _lhb_detail_market(stock_code: str) -> str | None:
    try:
        return market_of(stock_code)
    except FetchError as exc:
        if exc.kind == "unsupported":
            return None
        raise


def _lhb_detail_key_sets(
    rows: list[dict],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """父行 → 期望有官方席位明细的键集与「无法识别证券代码」键集。

    空 `lhb_reason` 的父行**不期望**官方席位明细：D4（#313/ADR 0027）起窗口内
    `lhb_basic` 由 fuyao 承载，**没有上榜原因的父行**只可能是 fuyao 独有行
    （科创板 `688xxx`——#303 实测交易所官方路径从未落这些行；可转债等非 A 股）
    或官方原因文本缺失的退化行，交易所官方本就没有它们的席位明细可挂。若不排除，
    每个 fuyao 日都会假报 `detail_missing`、并被回溯判成不完整日反复重采。
    """
    expected: set[tuple[str, str]] = set()
    unknown: set[tuple[str, str]] = set()
    for row in rows:
        reason = row.get("lhb_reason") or ""
        key = (row["stock_code"], reason)
        market = _lhb_detail_market(row["stock_code"])
        if market is None:
            unknown.add(key)
        elif market != "bj" and reason:
            expected.add(key)
    return expected, unknown


def _validated_lhb_details(data: dict, trade_date: str) -> tuple[list[dict], list[str]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    unknown: set[tuple[str, str]] = set()
    errors = list(data.get("detail_errors") or [])
    for row in data.get("lhb_stock_detail") or []:
        key = (row["stock_code"], row.get("lhb_reason") or "")
        row_date = row.get("trade_date")
        if row_date is not None and row_date != trade_date:
            errors.append(f"{key[0]} {key[1]}: 席位详情日期不符 {row_date} != {trade_date}")
            continue
        market = _lhb_detail_market(row["stock_code"])
        if market is None:
            unknown.add(key)
            continue
        if market == "bj":
            continue
        groups.setdefault(key, []).append(row)
    errors.extend(
        f"{code} {reason}: 无法识别证券代码，跳过席位详情"
        for code, reason in sorted(unknown)
    )
    invalid = {
        (row["stock_code"], row.get("lhb_reason") or "")
        for row in data.get("detail_invalid") or []
    }
    for key, rows in groups.items():
        if key in invalid:
            continue
        problem = seat_problem(rows)
        if problem:
            invalid.add(key)
            errors.append(f"{key[0]} {key[1]}: {problem}")
    return [
        row for key, rows in groups.items() if key not in invalid for row in rows
    ], errors


def _lhb_detail_source(data, primary_source, szse_primary, basic_fallback) -> str:
    sources = []
    for row in data.get("lhb_stock_detail") or []:
        source = primary_source
        if _lhb_market(row["stock_code"]) == "szse":
            if szse_primary and szse_primary["source"] != primary_source:
                source = szse_primary["source"]
            if basic_fallback and "szse" in basic_fallback["markets"]:
                source = basic_fallback["source"]
        if source not in sources:
            sources.append(source)
    return "+".join(sources) if sources else primary_source


def _merge_lhb_basic_fallback(data: dict, primary_source: str, fallback, trade_date: str) -> dict:
    errors = list(data.get("errors") or [])
    failed_markets = [
        error.split(":", 1)[0] for error in errors
        if error.split(":", 1)[0] in _LHB_MARKETS
    ]
    if not failed_markets:
        failed_markets = [
            market for market in _LHB_MARKETS
            if any(
                error.startswith("lhb_basic:") and f"{market}:" in error
                for error in errors
            )
        ]
    if not failed_markets:
        return data
    merged = dict(data)
    fallback_details: list[dict] = []
    fallback_detail_errors: list[str] = []
    try:
        fallback_rows = data.get("ths_basic_rows")
        if fallback_rows is None:
            fetch_fallback = getattr(fallback, "fetch_lhb", None)
            if fetch_fallback is not None:
                fallback_data = fetch_fallback(trade_date)
                fallback_rows = fallback_data["lhb_basic"]
                fallback_details = list(fallback_data.get("lhb_stock_detail") or [])
                fallback_detail_errors = list(fallback_data.get("detail_errors") or [])
            else:
                fallback_rows = fallback.fetch_lhb_basic(trade_date)
    except Exception as exc:  # noqa: BLE001 - 后备失败保留官方错误并中止当日历史写入
        merged["errors"] = errors + [f"ths: {exc}"]
        return merged
    try:
        mismatched_dates = sorted(
            {
                row.get("trade_date") for row in fallback_rows
                if row.get("trade_date") != trade_date
            }
        )
        if mismatched_dates:
            merged["errors"] = errors + [
                f"ths: 后备行日期不符 {mismatched_dates} != {trade_date}"
            ]
            return merged
        rows = list(data["lhb_basic"])
        keys = {(row["stock_code"], row.get("lhb_reason") or "") for row in rows}
        patched_markets = []
        patched_rows = 0
        for market in failed_markets:
            expected_market = {"szse": "sz", "sse": "sh", "bse": "bj"}[market]
            additions = [
                row for row in fallback_rows
                if _lhb_detail_market(row["stock_code"]) == expected_market
                and row.get("trade_date") == trade_date
            ]
            if not additions:
                continue
            patched_markets.append(market)
            for row in additions:
                key = (row["stock_code"], row.get("lhb_reason") or "")
                if key not in keys:
                    rows.append(row)
                    keys.add(key)
                    patched_rows += 1
    except Exception as exc:  # noqa: BLE001 - 合并异常同样不得污染旧日
        merged["errors"] = errors + [f"ths: 后备合并异常: {exc}"]
        return merged
    merged["lhb_basic"] = rows
    resolved = set(patched_markets)
    merged["errors"] = [
        error for error in errors
        if error.split(":", 1)[0] not in resolved
        and not (
            error.startswith("lhb_basic:")
            and not any(
                f"{market}:" in error and market not in resolved
                for market in _LHB_MARKETS
            )
        )
    ]
    if "szse" in resolved:
        merged["lhb_stock_detail"] = list(data.get("lhb_stock_detail") or []) + [
            row for row in fallback_details
            if _lhb_detail_market(row["stock_code"]) == "sz"
        ]
        if fallback_detail_errors:
            merged["detail_errors"] = list(data.get("detail_errors") or []) + fallback_detail_errors
    if patched_markets:
        merged["basic_fallback"] = {
            "source": fallback.name,
            "markets": patched_markets,
            "rows": patched_rows,
        }
        merged["primary_source"] = primary_source
    return merged


def _lhb_all_markets_failure_result(exc: AllSourcesFailed) -> dict:
    return {
        "source": exc.attempted[0]["source"] if exc.attempted else "exchange",
        "attempted_sources": exc.attempted,
        "data": {
            "lhb_basic": [],
            "lhb_yyb_capital": [],
            "lhb_yyb_most": [],
            "errors": [f"{market}: {exc}" for market in _LHB_MARKETS],
        },
    }


def _ledger_section(name: str) -> str:
    """close section 名 → 采集台账 section 名（`snapshot` 面落 `market_snapshot`）。"""
    return SECTION_LEDGER_NAMES.get(name, name)


def _close_snapshot_section(effective, snapshot_adapters):
    """close 的 snapshot 面（ADR 0029 / #356）：复用全市场快照固定抓取核心。"""
    from .tools_snapshot import fetch_market_snapshot

    result = fetch_market_snapshot(
        trade_date=effective, adapters=snapshot_adapters
    )
    if result.get("status") == "error":
        entry = {
            "rows": 0,
            "status": "error",
            "error": result.get("error") or "market snapshot 采集失败",
            "error_kind": result.get("error_kind") or "fetch_failed",
        }
        for key in ("detail", "attempted_sources", "retry_advice"):
            if result.get(key) is not None:
                entry[key] = result[key]
        return entry
    rows = int(result.get("rows_upserted") or 0)
    entry = {"rows": rows, "status": "ok", "source": result.get("source")}
    if rows == 0:
        entry["empty_kind"] = "no_data_for_date"
    return entry


def _close_index_daily_section(conn, effective, index_adapters):
    """close 的 index_daily 面（ADR 0029 / #356）：9 大指数尾行缺失即补。"""
    from .adapters import default_index_daily_adapters
    from .tools_morning import _index_daily_part

    adapters = (
        index_adapters
        if index_adapters is not None
        else default_index_daily_adapters()
    )
    try:
        part = _index_daily_part(conn, adapters, effective)
    except Exception as exc:  # noqa: BLE001 - 非核心新面逐段独立成败
        conn.rollback()
        record_collection(
            conn,
            trade_date=effective,
            section="index_daily",
            status="error",
            rows=0,
            error_kind="fetch_failed",
            detail=f"index_daily section 异常: {type(exc).__name__}: {exc}",
            started_at=datetime.now(timezone.utc),
        )
        return {
            "rows": 0,
            "status": "error",
            "error_kind": "fetch_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    items = list(part.get("filled") or [])
    failed = [item for item in items if item.get("status") != "ok"]
    rows = int(part.get("rows") or 0)
    if failed or part.get("status") == "error":
        kinds = [item.get("error_kind") or "fetch_failed" for item in failed]
        return {
            "rows": rows,
            "status": "error",
            "error_kind": kinds[0] if kinds else "fetch_failed",
            "error": "index_daily 抓取失败: " + ", ".join(
                str(item.get("index_code") or "?") for item in failed
            ),
            "filled": items,
        }
    sources = sorted({item["source"] for item in items if item.get("source")})
    entry = {"rows": rows, "status": "ok"}
    if sources:
        entry["source"] = ",".join(sources)
    return entry




def _close_index_minute60_section(effective: str, index_minute60_adapters) -> dict:
    """close 的 index_minute60 非核心面（Spec #431 T11 / ADR 0039）。

    复用 `fetch_index_minute60`（Sina→Tencent），逐指数写台账；本段失败只影响
    自身，不进 CORE_SECTIONS / 默认七段。20:30 前当日未齐时各指数为空，
    返回 ok + rows=0 + empty_kind（不伪造、不轮询、不等待）。
    """
    from .tools_index import fetch_index_minute60

    try:
        result = fetch_index_minute60(
            start=effective, end=effective,
            adapters=index_minute60_adapters,
        )
    except Exception as exc:  # noqa: BLE001 - 非核心段独立成败
        return {
            "rows": 0,
            "status": "error",
            "error_kind": "fetch_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    indices = list(result.get("indices") or [])
    errors = [item for item in indices if item.get("status") == "error"]
    rows = sum(int(item.get("rows") or 0) for item in indices if item.get("status") == "ok")
    sources = sorted({str(item["source"]) for item in indices if item.get("source")})
    entry: dict = {
        "rows": rows,
        "status": "error" if errors else "ok",
        "indices": [
            {
                key: item.get(key)
                for key in (
                    "index_code", "status", "rows", "source",
                    "fallback", "fallback_from", "amount_missing",
                    "error_kind", "error",
                )
                if key in item
            }
            for item in indices
        ],
        "requests": result.get("requests", 0),
    }
    if sources:
        entry["source"] = ",".join(sources)
    if errors:
        entry["error_kind"] = next(
            (item.get("error_kind") for item in errors if item.get("error_kind")),
            "fetch_failed",
        )
        entry["error"] = "index_minute60 抓取失败: " + ", ".join(
            str(item.get("index_code") or "?") for item in errors
        )
        entry["failed_indices"] = [item.get("index_code") for item in errors]
    elif rows == 0:
        entry["empty_kind"] = "no_data_for_date"
        entry["detail"] = "index_minute60 当日无行（20:30 前常为未齐；不伪造/不等待）"
    if result.get("aborted"):
        entry["aborted"] = True
        entry["abort_reason"] = result.get("abort_reason")
    return entry
def _close_stock_daily_section(conn, effective, started, stock_daily_adapter):
    """close 的 stock_daily 面（ADR 0029 / #356）：当日 raw + qfq 增量，复用 morning 核心。"""
    from qstock_core.runtime.baostock_errors import BaostockError
    from qstock_core.runtime.baostock_lock import baostock_error

    from .tools_morning import _stock_qfq_parts

    if stock_daily_adapter is None:
        from .adapters.baostock_adapter import BaostockAdapter

        stock_daily_adapter = BaostockAdapter()
    try:
        stock_part, qfq_part = _stock_qfq_parts(
            conn, stock_daily_adapter, effective
        )
    except BaostockError as exc:
        err = baostock_error(
            "close", {"trade_date": effective, "section": "stock_daily"}, exc
        )
        record_collection(
            conn,
            trade_date=effective,
            section="stock_daily",
            status="error",
            rows=0,
            error_kind=err.get("error_kind") or "fetch_failed",
            detail=str(exc)[:300],
            started_at=started,
        )
        return {
            "rows": 0,
            "status": "error",
            "error": err.get("error") or str(exc),
            "error_kind": err.get("error_kind") or "fetch_failed",
        }
    except Exception as exc:  # noqa: BLE001 - 非核心新面逐段独立成败
        conn.rollback()
        record_collection(
            conn,
            trade_date=effective,
            section="stock_daily",
            status="error",
            rows=0,
            error_kind="fetch_failed",
            detail=f"stock_daily section 异常: {type(exc).__name__}: {exc}",
            started_at=started,
        )
        return {
            "rows": 0,
            "status": "error",
            "error_kind": "fetch_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    if stock_part.get("status") == "skipped":
        return {
            "rows": 0,
            "status": "skipped",
            "source": None,
            "detail": stock_part.get("detail"),
            "skip_detail": stock_part.get("skip_detail"),
            "parts": {
                "stock_daily": stock_part,
                "stock_daily_qfq": qfq_part,
            },
        }
    raw_status = stock_part.get("status")
    qfq_status = qfq_part.get("status")
    failure_kinds: list[str] = []
    if raw_status == "error":
        failure_kinds.append(stock_part.get("error_kind") or "fetch_failed")
    if qfq_status in ("error", "partial_error"):
        failure_kinds.append(qfq_part.get("error_kind") or "fetch_failed")
    entry = {
        "rows": int(stock_part.get("rows") or 0),
        "source": stock_part.get("source"),
        "appended": qfq_part.get("appended", 0),
        "parts": {
            "stock_daily": stock_part,
            "stock_daily_qfq": qfq_part,
        },
    }
    if failure_kinds:
        entry["status"] = "error"
        entry["error_kind"] = failure_kinds[0]
        entry["error"] = (
            stock_part.get("error")
            or qfq_part.get("error")
            or "; ".join(failure_kinds)
        )
        return entry
    entry["status"] = "ok"
    if raw_status == "empty":
        entry["empty_kind"] = "no_data_for_date"
    return entry


def _close_mx_consensus_section(effective: str, started) -> dict:
    """close 的 mx_consensus 非核心面（#442 / ADR 0037）：复用窄池一致预期核心。

    工具函数自行落台账 section `consensus_forecast`；本段只返回 close section 结果。
    历史日期已由上游实时语义防线拒收（realtime_section_no_backfill），不会到此处。
    """
    from .tools_mx_consensus import fetch_consensus_forecast

    result = fetch_consensus_forecast(trade_date=effective)
    entry: dict = {
        "rows": int(result.get("rows") or 0),
        "status": "ok" if result.get("status") == "ok" else "error",
        "source": "mx-data",
        "requests": int(result.get("requests") or 0),
        "pool_date": result.get("pool_date"),
        "pool_fallback": result.get("pool_fallback"),
    }
    if result.get("empty_kind"):
        entry["empty_kind"] = result["empty_kind"]
    if result.get("deferred_codes"):
        entry["deferred_codes"] = result["deferred_codes"]
    if result.get("ignored_codes"):
        entry["ignored_codes"] = result["ignored_codes"]
    if result.get("partial_error"):
        entry["partial_error"] = result["partial_error"]
    if result.get("unfinished_codes"):
        entry["unfinished_codes"] = result["unfinished_codes"]
    if result.get("status") != "ok":
        entry["error"] = result.get("error") or "mx_consensus 采集失败"
        entry["error_kind"] = result.get("error_kind") or "fetch_failed"
        if result.get("retry_advice"):
            entry["retry_advice"] = result["retry_advice"]
    return entry


def _close_mx_flow_section(effective: str, started) -> dict:
    """close 的 mx_flow 非核心面（#442 / ADR 0037）：复用当日主力资金流核心。

    工具函数自行落台账 section `stock_fund_flow`；本段只返回 close section 结果。
    """
    from .tools_mx_flow import fetch_stock_fund_flow

    result = fetch_stock_fund_flow(trade_date=effective)
    entry: dict = {
        "rows": int(result.get("rows") or 0),
        "status": "ok" if result.get("status") == "ok" else "error",
        "source": "mx-data",
        "requests": int(result.get("requests") or 0),
        "pool_date": result.get("pool_date"),
        "trigger_count": result.get("trigger_count"),
    }
    if result.get("empty_kind"):
        entry["empty_kind"] = result["empty_kind"]
    if result.get("ignored_codes"):
        entry["ignored_codes"] = result["ignored_codes"]
    if result.get("partial_error"):
        entry["partial_error"] = result["partial_error"]
    if result.get("unfinished_codes"):
        entry["unfinished_codes"] = result["unfinished_codes"]
    if result.get("status") != "ok":
        entry["error"] = result.get("error") or "mx_flow 采集失败"
        entry["error_kind"] = result.get("error_kind") or "fetch_failed"
        if result.get("retry_advice"):
            entry["retry_advice"] = result["retry_advice"]
    return entry


def fetch_board_snapshot(
    trade_date: str | None = None,
    sections: str | Sequence[str] | None = None,
    adapters: Sequence[BoardAdapter] | None = None,
    lhb_adapters: Sequence[LhbAdapter] | None = None,
    lhb_history: bool = False,
    lhb_staging_rows: list[dict] | None = None,
    lhb_fallback=None,
    lhb_detail_only: bool = False,
    lhb_basic_source: str | None = None,
    fallback: str | None = None,
    close_eod: bool = False,
    snapshot_adapters: Sequence | None = None,
    index_adapters: Sequence | None = None,
    index_minute60_adapters: Sequence | None = None,
    stock_daily_adapter=None,
) -> dict:
    """抓取盘面快照并落库：各 section 独立 fallback 重试、独立成败报告。

    `fallback="fuyao"`＝显式灾备开关（ADR 0026 §5，issue #314）：只对 indices
    section 生效（`market_indices`），且只在主源链全败后；默认 `None`＝关闭、零漂移。

    `close_eod=True`（仅 CLI `close` 传入，ADR 0031 / issue #379）：
    统一收盘门禁（目标日须为交易日且不晚于 `last_closed_trading_day()`，否则
    零上游请求、零业务写入，整批拒绝并落审计台账）；indices（当日及已收盘历史）
    统一逐源验证主源行与源内补漏行 `trade_date == effective`，全源不能证明时
    当日可按显式 `fallback="fuyao"` 降级、历史禁用 fuyao；已收盘历史目标日的
    boards 改用申万 trend 验证。默认 `False` 时其他入口契约完全不变。

    lhb section 专用链（issue #114/#121，spec #111 定稿）：默认走
    default_lhb_adapters()（交易所官方单源，东财 legacy 兜底已摘除），其余
    section 用 adapters。调用方显式传 adapters 而未传 lhb_adapters 时，lhb 随
    adapters（测试 fake 注入的既有接缝保持兼容）；显式传 lhb_adapters 时 lhb 以它为准。

    收盘后批整合（ADR 0029 / issue #356）：`close_eod=True` 时新增非核心三段
    `snapshot`（`market_snapshot`）/ `index_daily` / `stock_daily`（raw + qfq），
    内部顺序固定 `stock_daily` → `strong_stocks` → 其余保持传入顺序；三段不参与
    `CORE_SECTIONS` fail-fast，逐段独立成败（`snapshot` 仍按实时语义拒历史日期）；
    `stock_daily` 复用 `tools_morning` 的共享当日守卫（已 ok 且 qfq 覆盖当日则
    跳过并记 skip 明细）。其余调用方不传 `close_eod` 时契约不变。
    """
    tool = "fetch_board_snapshot"
    params = {"trade_date": trade_date, "sections": sections}
    if trade_date is None:
        effective = today_str()
    else:
        try:
            effective = normalize_date(trade_date)
        except ValueError as e:
            return _error(tool, params, str(e))
    try:
        selected = _parse_sections(sections)
    except ValueError as e:
        return _error(tool, params, str(e))
    try:
        fallback = validate_fallback(fallback)
    except ValueError as e:
        return _error(tool, params, str(e))
    if fallback:
        params["fallback"] = fallback
    # adapters 为 None 保留到循环内按 section 解析生产链（indices 走腾讯→新浪，
    # issue #117；boards 行业段走申万官网单源链，issue #118；lhb 走交易所官方链，
    # issue #114/#121；zt_pool 生产路径走同花顺官方 fuyao REST（ADR 0024，issue #269）、
    # strong_stocks 走库内自算（issue #120），见循环内分支；其余走 default_adapters——清单链，issue #121
    # 定稿后盘面 section 均已各有专用链，本链仅兜底未来新增 section）；
    # 注入适配器（测试）时全 section 沿用注入
    injected = adapters is not None  # 测试注入走原 fetch 路径；生产路径见下
    conn, err = connect()
    if err:
        return _error(tool, params, err)
    results = {}
    try:
        today = today_str()
        close_gate_error: str | None = None
        if close_eod:
            last_closed = last_closed_trading_day()
            if not is_trading_day(effective):
                close_gate_error = f"目标日 {effective} 不是交易日"
            elif effective > last_closed:
                close_gate_error = (
                    f"目标日 {effective} 尚未收盘（最近已收盘交易日 {last_closed}）"
                )
        if close_eod:
            selected = sorted(
                selected, key=lambda name: CLOSE_INTERNAL_PRIORITY.get(name, 2)
            )
        for name in selected:
            started = datetime.now(timezone.utc)
            if close_gate_error is not None:
                record_collection(
                    conn,
                    trade_date=effective,
                    section=_ledger_section(name),
                    status="error",
                    rows=0,
                    error_kind="unsupported",
                    detail=f"close_target_not_closed: {close_gate_error}",
                    started_at=started,
                )
                results[name] = {
                    "rows": 0,
                    "status": "error",
                    "error": f"close 目标日未通过收盘门禁: {close_gate_error}",
                    "error_kind": "unsupported",
                    "detail": "close_target_not_closed",
                }
                continue
            if name in PLANNED_ABSENT_SECTIONS:
                # 第四态占位（issue #113）：已定方向待接线，不抓取零落库、不计
                # 失败；占位落账供历史模式就绪归因（计划缺席 ≠ 未采集 ≠ 故障）
                reason = PLANNED_ABSENT_SECTIONS[name]
                record_collection(
                    conn,
                    trade_date=effective,
                    section=name,
                    status="planned_absent",
                    rows=0,
                    detail=f"planned_absent: {reason}",
                    started_at=started,
                )
                results[name] = {
                    "rows": 0,
                    "status": "planned_absent",
                    "note": f"计划缺席（已定方向待接线）：{reason}",
                }
                continue
            if (
                effective < today
                and name in REALTIME_SECTIONS
                and not (close_eod and name in CLOSE_EOD_HISTORY_SECTIONS)
            ):
                # 服务端防线（issue #78）：实时语义 section 不可回补历史日期，零落库；
                # close_eod 仅豁免 ADR 0031 的 indices/boards，竞价实时段不豁免
                # 拒收也落账（issue #77）：被拒绝的历史回补尝试最值得审计
                record_collection(
                    conn,
                    trade_date=effective,
                    section=_ledger_section(name),
                    status="error",
                    error_kind="unsupported",
                    detail=f"guard_reject: {name} 为实时语义 section，拒绝历史日期回补",
                    started_at=started,
                )
                results[name] = {
                    "rows": 0,
                    "status": "error",
                    "error": f"{name} 为实时语义 section，不支持历史日期回补（{effective}）",
                    "error_kind": "unsupported",
                    "detail": REALTIME_NO_BACKFILL,
                }
                continue
            if name == "snapshot":
                results[name] = _close_snapshot_section(
                    effective, snapshot_adapters
                )
                continue
            if name == "index_daily":
                results[name] = _close_index_daily_section(
                    conn, effective, index_adapters
                )
                continue
            if name == "index_minute60":
                results[name] = _close_index_minute60_section(
                    effective, index_minute60_adapters
                )
                continue
            if name == "stock_daily":
                results[name] = _close_stock_daily_section(
                    conn, effective, started, stock_daily_adapter
                )
                continue
            if name == "mx_consensus":
                results[name] = _close_mx_consensus_section(effective, started)
                continue
            if name == "mx_flow":
                results[name] = _close_mx_flow_section(effective, started)
                continue
            # 生产链按 section 解析：indices 走腾讯→新浪指数快照链（issue #117），
            # boards 行业段走申万官网单源链（issue #118，申万故障时 daily-review
            # 降级用库内自算 query_sw_board_daily），lhb 走交易所官方单源链
            # （issue #114/#121）；注入适配器（测试）时全 section 沿用注入，显式传
            # lhb_adapters 时 lhb 以它为准
            if name == "zt_pool" and not injected:
                # 生产路径：同花顺官方 fuyao REST 涨停池（ADR 0024，issue #269）
                results[name] = _zt_pool_section(conn, effective, started)
                continue
            if name == "strong_stocks" and not injected:
                # 生产路径：库内自算（issue #120）
                results[name] = _strong_stocks_section(conn, effective, started)
                continue
            if close_eod and effective < today and name == "boards":
                results[name] = _close_hist_boards_section(
                    conn, adapters, effective, started
                )
                continue
            if name == "auction_snapshot":
                # 集合竞价快照按当日采集池落库（issue #340）：池=zt_pool 三池 ∪
                # 成交额前 75；注入适配器（测试）时用注入的第一个当上游接缝
                results[name] = _auction_snapshot_section(
                    conn,
                    effective,
                    started,
                    adapter=adapters[0] if injected and adapters else None,
                )
                continue
            if name == "auction_opportunity":
                # 集合竞价个股机会（issue #341）：同日实时口径，进 REALTIME_SECTIONS；
                # 注入适配器（测试）时用注入的第一个当上游接缝
                results[name] = _auction_opportunity_section(
                    conn,
                    effective,
                    started,
                    adapter=adapters[0] if injected and adapters else None,
                )
                continue
            chain: Sequence[Any]
            if adapters is not None:
                chain = (
                    lhb_adapters
                    if name == "lhb" and lhb_adapters is not None
                    else adapters
                )
            elif name == "indices":
                chain = default_index_spot_adapters()
            elif name == "boards":
                chain = default_boards_adapters()
            elif name == "lhb":
                chain = (
                    lhb_adapters
                    if lhb_adapters is not None
                    else default_lhb_adapters()
                )
            else:
                chain = default_adapters()
            if close_eod and name == "indices":
                results[name] = _close_indices_section(
                    conn, chain, effective, today, fallback, started
                )
                continue
            try:
                max_retries = (
                    lhb_section_max_retries(chain, effective)
                    if name == "lhb"
                    else DEFAULT_MAX_RETRIES
                )
                r = fetch_section_with_fallback(
                    chain, name, effective, max_retries=max_retries
                )
            except AllSourcesFailed as e:
                if name == "indices" and fallback is not None:
                    # 显式降级（ADR 0026 §5.2/§5.4）：仅 indices section、仅主源链
                    # （腾讯 → 新浪）全败时；白名单外的 section 不走这里
                    results[name] = _indices_fuyao_degrade(
                        conn, effective, started, e.attempted
                    )
                    continue
                if name == "lhb" and lhb_history and lhb_fallback is not None:
                    r = _lhb_all_markets_failure_result(e)
                else:
                    kind = aggregate_error_kind(e.attempted)
                    entry = {
                        "rows": 0,
                        "status": "error",
                        "error": str(e),
                        "error_kind": kind,
                        "attempted_sources": e.attempted,
                    }
                    if kind == "upstream_unreachable":
                        entry["retry_advice"] = UPSTREAM_RETRY_ADVICE
                    source = None
                    detail = summarize_attempted(e.attempted)
                    source_meta = next(
                        (
                            a.get("source_meta") for a in e.attempted
                            if a.get("source_meta", {}).get("szse_primary")
                        ),
                        None,
                    )
                    if source_meta:
                        primary = source_meta["szse_primary"]
                        source = e.attempted[0]["source"]
                        attempted_primary = (
                            primary["requested"]
                            if primary["source"] != primary["requested"]
                            else primary["source"]
                        )
                        if attempted_primary != source:
                            source = f"{attempted_primary}+{source}"
                        entry["source"] = source
                        entry["source_detail"] = {"szse_primary": primary}
                        note = f"szse_primary={primary['requested']}"
                        if primary["source"] != primary["requested"]:
                            note += f"->{primary['source']}"
                        note += f"({primary['rows']}行)"
                        if primary.get("error"):
                            note += f":{primary['error']}"
                        detail = f"{detail}; {note}" if detail else note
                    results[name] = entry
                    record_collection(
                        conn,
                        trade_date=effective,
                        section=name,
                        status="error",
                        source=source,
                        error_kind=kind,
                        detail=detail,
                        started_at=started,
                    )
                    continue
            data = r["data"]
            if name == "lhb" and lhb_history and lhb_fallback is not None:
                data = _merge_lhb_basic_fallback(
                    data, r["source"], lhb_fallback, effective
                )
            if name == "lhb":
                data = dict(data)
                (
                    data["lhb_stock_detail"], data["detail_errors"],
                ) = _validated_lhb_details(data, effective)
            source = r["source"]
            szse_primary = data.get("szse_primary") if name == "lhb" else None
            basic_fallback = data.get("basic_fallback") if name == "lhb" else None
            declared_source = data.get("lhb_source") if name == "lhb" else None
            if declared_source:
                # D4（#313/ADR 0027）：组合适配器显式声明当日真实承载源——窗口内
                # `fuyao+exchange`（basic 同花顺官方、席位明细交易所官方），窗口外
                # `exchange`（或历史链的 `ths+exchange`）。lhb 两表无 source 列，
                # 台账 source 是唯一归因，不从这里再推断别的组合。
                source = declared_source
            else:
                if szse_primary and szse_primary["source"] != r["source"]:
                    source = f"{szse_primary['source']}+{source}"
                if basic_fallback and basic_fallback["source"] not in source.split("+"):
                    source = f"{source}+{basic_fallback['source']}"
            patch = None
            if name == "indices":
                data, patch = _patch_major_indices(chain, data)
                # 行级日期校验（issue #78）：行级日期与请求日期不符即拒收零落库，
                # 防止上游返回陈旧交易日数据被静默计入请求日
                mismatched = sorted(
                    {
                        row["trade_date"]
                        for row in data
                        if row.get("trade_date") and row["trade_date"] != effective
                    }
                )
                if mismatched:
                    # 拒收也落账（issue #77）：被拒绝的污染尝试最值得审计
                    record_collection(
                        conn,
                        trade_date=effective,
                        section=name,
                        status="error",
                        error_kind="date_mismatch",
                        detail=f"guard_reject: indices 行级日期 {mismatched} != {effective}",
                        started_at=started,
                    )
                    results[name] = {
                        "rows": 0,
                        "status": "error",
                        "error": f"indices 行级日期与请求日期不符: {mismatched} != {effective}",
                        "detail": "date_mismatch",
                    }
                    continue
            if name == "lhb" and lhb_history and not lhb_detail_only and data.get("errors"):
                message = "; ".join(data["errors"])
                error_detail = message
                source_detail = {}
                if szse_primary:
                    source_detail["szse_primary"] = szse_primary
                    note = f"szse_primary={szse_primary['requested']}"
                    if szse_primary["source"] != szse_primary["requested"]:
                        note += f"->{szse_primary['source']}"
                    note += f"({szse_primary['rows']}行)"
                    error_detail += f"; {note}"
                if basic_fallback:
                    source_detail.update({
                        "primary": data["primary_source"],
                        "fallback": basic_fallback,
                    })
                    error_detail += (
                        f"; basic_fallback={basic_fallback['source']}:"
                        f"{','.join(basic_fallback['markets'])}"
                        f"({basic_fallback['rows']}行)"
                    )
                record_collection(
                    conn, trade_date=effective, section=name, status="error",
                    source=source, rows=0, error_kind="partial_error",
                    detail=error_detail, started_at=started,
                )
                results[name] = {
                    "rows": 0, "status": "error", "error": message,
                    "error_kind": "partial_error", "source": source,
                }
                if source_detail:
                    results[name]["source_detail"] = source_detail
                continue
            statistic_written = 0
            detail_written = 0
            detail_source = (
                (data.get("lhb_detail_source")
                 or _lhb_detail_source(data, r["source"], szse_primary, basic_fallback))
                if name == "lhb" else source
            )
            detail_parent_rows = data["lhb_basic"] if name == "lhb" else []
            if (
                name == "lhb" and basic_fallback is None
                and data.get("detail_parent_rows") is not None
            ):
                # D4：席位明细完整性以「能由交易所官方披露明细的父行」为准——
                # fuyao 独有的科创板/可转债行列不进期望集（官方本就没有它们的
                # 席位明细，不计缺失），否则每日都会假报 detail_missing。
                detail_parent_rows = data["detail_parent_rows"]
            if name == "lhb" and lhb_detail_only:
                source = lhb_basic_source or source
                detail_parent_rows = select_board_rows(
                    conn, "lhb_basic", "trade_date", "stock_code", effective
                )
                written = len(detail_parent_rows)
                statistic_written = len(select_lhb_statistic(conn, effective))
                detail_written = replace_lhb_details_day(
                    conn, effective, data.get("lhb_stock_detail") or []
                )
            elif name == "lhb" and lhb_history:
                written, statistic_written, detail_written = replace_lhb_basic_day(
                    conn, effective, data["lhb_basic"], lhb_staging_rows,
                    data.get("lhb_stock_detail") or [],
                )
            elif name == "lhb":
                written, detail_written = upsert_lhb_day(
                    conn, effective, data["lhb_basic"],
                    data.get("lhb_stock_detail") or [],
                )
                # 营业部两榜按交易日整体替换（ADR 0023）：trade_date 取抓取时刻最近
                # 已收盘交易日、fetch_date 记实际抓取日；子项失败传 None 保留旧行。
                yyb_errors = [
                    error for error in (data.get("errors") or [])
                    if error.startswith(("lhb_yyb_capital:", "lhb_yyb_most:"))
                ]
                written += replace_lhb_yyb_day(
                    conn,
                    last_closed_trading_day(),
                    today,
                    None if any(
                        e.startswith("lhb_yyb_capital:") for e in yyb_errors
                    ) else (data.get("lhb_yyb_capital") or []),
                    None if any(
                        e.startswith("lhb_yyb_most:") for e in yyb_errors
                    ) else (data.get("lhb_yyb_most") or []),
                )
            else:
                written = _upsert_section(conn, name, data, effective)
            res: dict = {
                "rows": written,
                "source": source,
                "status": "ok",
            }
            disclosure: dict = {}
            if szse_primary:
                res["source_detail"] = {"szse_primary": szse_primary}
            if basic_fallback:
                res.setdefault("source_detail", {}).update({
                    "primary": data["primary_source"],
                    "fallback": basic_fallback,
                })
            if name == "lhb" and lhb_detail_only:
                res["detail_repaired"] = True
                res.setdefault("source_detail", {})["preserved_basic"] = True
            if name == "boards":
                # 字段级第四态（issue #118）：申万不发布的三字段机器可读声明
                # （量比重申万官网不发布、领涨股不发布、资金流永久弃用），
                # 消费方按 planned_absent 语义处理——不报故障、不入 data_gaps
                res["planned_absent_fields"] = dict(PLANNED_ABSENT_BOARD_FIELDS)
            if patch:
                res["patch"] = patch
            if r["attempted_sources"]:
                res["attempted_sources"] = r["attempted_sources"]
            if name == "lhb":
                expected_details, unknown_details = _lhb_detail_key_sets(
                    detail_parent_rows
                )
                actual_details = select_complete_lhb_detail_parent_keys(conn, effective)
                detail_missing = len(expected_details - actual_details)
                detail_status = (
                    "ok" if detail_missing == 0
                    else "partial" if detail_written else "missing"
                )
                res.update({
                    "detail_rows": detail_written,
                    "detail_status": detail_status,
                    "detail_missing": detail_missing,
                    "detail_source": detail_source,
                })
                detail_errors = list(data.get("detail_errors") or [])
                detail_errors.extend(
                    f"{code} {reason}: 无法识别证券代码，跳过席位详情"
                    for code, reason in sorted(unknown_details)
                )
                if detail_missing:
                    detail_errors.append(f"席位详情缺失 {detail_missing} 个父记录")
                detail_errors = list(dict.fromkeys(detail_errors))
                non_detail_errors = list(data.get("errors") or [])
                partial_errors = non_detail_errors + detail_errors
                if partial_errors:
                    # 子项或席位详情部分失败：拿到什么落什么，但失败原因必须报告
                    res["partial_error"] = "; ".join(partial_errors)
                if non_detail_errors:
                    res["non_detail_partial_error"] = "; ".join(non_detail_errors)
                disclosure = _lhb_disclosure(data, effective)
                notes: list[str] = []
                if not data["lhb_basic"]:
                    res["empty_kind"] = "no_data_for_date"
                    notes.append(_LHB_EMPTY_NOTE)
                if disclosure:
                    res["lhb_disclosure"] = disclosure
                    notes.extend(_lhb_disclosure_notes(disclosure))
                if notes:
                    res["note"] = "; ".join(notes)
                # statistic 子表不在适配器承载（issue #114 定稿，spec 冲突修正）：
                # lhb_basic 落库后由库内近 60 日历日窗口滚动自算（DELETE+INSERT
                # 幂等，窗口滑出/上游修订自愈）；新浪 ggtj 回归 --check 对拍校验位
                res["rows"] += (
                    statistic_written
                    if lhb_history
                    else recompute_lhb_statistic(conn, effective)
                )
            elif not data:
                res["empty_kind"] = "no_data_for_date"
            detail = summarize_attempted(r["attempted_sources"])
            if szse_primary:
                note = f"szse_primary={szse_primary['requested']}"
                if szse_primary["source"] != szse_primary["requested"]:
                    note += f"->{szse_primary['source']}"
                note += f"({szse_primary['rows']}行)"
                if szse_primary.get("error"):
                    note += f":{szse_primary['error']}"
                detail = f"{detail}; {note}" if detail else note
            if basic_fallback:
                note = (
                    f"basic_fallback={basic_fallback['source']}:"
                    f"{','.join(basic_fallback['markets'])}({basic_fallback['rows']}行)"
                )
                detail = f"{detail}; {note}" if detail else note
            if name == "lhb" and data.get("errors"):
                note = "partial_error=" + "; ".join(data["errors"])
                detail = f"{detail}; {note}" if detail else note
            if name == "lhb":
                note = (
                    f"detail_rows={detail_written}; detail_status={detail_status}; "
                    f"detail_missing={detail_missing}; detail_source={detail_source}"
                )
                if detail_errors:
                    note += "; detail_error=" + "; ".join(detail_errors)
                if disclosure:
                    note += "; " + _lhb_disclosure_detail(disclosure)
                detail = f"{detail}; {note}" if detail else note
            if name == "boards":
                note = "planned_absent_fields=" + ",".join(
                    PLANNED_ABSENT_BOARD_FIELDS
                )
                detail = f"{detail} {note}" if detail else note
            record_collection(
                conn,
                trade_date=effective,
                section=name,
                status="ok" if res["rows"] > 0 else "empty",
                source=source,
                rows=res["rows"],
                error_kind=None if res["rows"] > 0 else "no_data_for_date",
                detail=detail,
                started_at=started,
            )
            results[name] = res
    finally:
        conn.close()
    failed = [
        k for k, v in results.items()
        if v["status"] not in ("ok", "planned_absent", "skipped")
    ]
    payload = {
        "tool": tool,
        "params": params,
        "trade_date": effective,
        "sections": results,
        "failed_sections": failed,
    }
    unreachable_core = [
        k
        for k in failed
        if k in CORE_SECTIONS
        and results[k].get("error_kind") == "upstream_unreachable"
    ]
    if unreachable_core:
        return {
            "status": "error",
            "error": f"核心 section 上游不可达: {', '.join(unreachable_core)}",
            "error_kind": "upstream_unreachable",
            "retry_advice": UPSTREAM_RETRY_ADVICE,
            **payload,
        }
    if len(failed) == len(results):
        if all(results[k].get("error_kind") == "unsupported" for k in failed):
            # 全部为防线拒收（实时 section 历史回补不支持，ADR 0007 补记）
            kind = "unsupported"
        else:
            kind = (
                "upstream_unreachable"
                if any(
                    results[k].get("error_kind") == "upstream_unreachable" for k in failed
                )
                else "fetch_failed"
            )
        out = {
            "status": "error",
            "error": f"全部 section 抓取失败: {', '.join(failed)}",
            "error_kind": kind,
            **payload,
        }
        if close_gate_error is not None:
            out["detail"] = "close_target_not_closed"
        if kind == "upstream_unreachable":
            out["retry_advice"] = UPSTREAM_RETRY_ADVICE
        return out
    return {"status": "ok", **payload}


