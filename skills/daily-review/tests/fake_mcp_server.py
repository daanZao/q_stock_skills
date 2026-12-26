"""mcp_dump / review_runner 测试用 fake MCP stdio server：录制的 JSON-RPC 响应，不依赖真实 PG/网络。

逐行读 stdin 的 JSON-RPC 消息：
- initialize → 录制握手响应（响应前先发一条 server 通知，验证客户端跳过通知）；
- notifications/initialized → 不响应；
- tools/call → 按工具名与 arguments 分派确定性载荷：

  特殊 trade_date（对任何工具生效）："error" → isError 工具错误；"badjson" → text 非 JSON。
  环境变量 FAKE_MCP_HANG_ON=<tool> → 该工具的请求不响应（挂起检测测试用）。
  环境变量 FAKE_MCP_INDEX_END=<yyyymmdd> → query_index_daily 序列末日改为该日
  （模拟 index_daily 当日行尚未落库的滞后，验证「不以前一日行冒充当日」）。
  环境变量 FAKE_MCP_INDEX_COUNT=<n> → query_index_daily 序列根数改为 n（窗口深度不足场景）。
  环境变量 FAKE_MCP_INDEX_OMIT_CODE=<code> → 该指数序列去掉末行（当日行只缺一个指数）。
  环境变量 FAKE_MCP_INDEX_DAILY_LEDGER=<status> → 采集台账追加 section="index_daily" 行
  （status ∈ error/empty/ok/planned_absent；缺省无该 section 行，模拟「未采集」）。
  环境变量 FAKE_MCP_MARKET_INDICES_ERROR=<text> → market_indices 查询返回 status=error
  （模拟 quote 报价行日期不符的 date_mismatch）。
  环境变量 FAKE_MCP_MARKET_INDICES_EMPTY=1 → market_indices 查询返回 0 行（截面缺失）。
  环境变量 FAKE_MCP_CALL_LOG=<path> → 每次 tools/call 追加一行 JSON（会话数与调用顺序断言用）。

  工具分派：
  环境变量 FAKE_MCP_OVERSEAS_* → query_overseas_daily 场景（#441）：
  ERROR / EMPTY / STALE / HOLIDAY / EARLY_CLOSE / DAILY_K / MISSING_ANCHOR /
  EXTRA_NON_ANCHOR（默认 4 锚点最新已收盘 quote 行）。
  环境变量 FAKE_MCP_MX_* → 妙想两槽只读消费场景（#444，形状对齐 query_consensus_forecast /
  query_stock_fund_flow 与台账 section consensus_forecast / stock_fund_flow）：
  CONSENSUS_{ERROR,EMPTY,NO_LEDGER,LEDGER_ERROR,PARTIAL,STALE,DEFERRED,POOL_FALLBACK}、
  FLOW_{ERROR,EMPTY,NO_LEDGER,POOL_UNAVAILABLE,PARTIAL,STALE}、MX_LEDGER_ERROR（台账查询失败）。
  - query_snapshot：aggregate → 聚合载荷；order_by/limit → 成交额前 N 行；其余 → 小快照载荷；
  - query_index_daily：index_code → 以 end（缺省 20261014）为末日的 60 个工作日行；
  - query_board_data：market_indices / market_boards / zt_pool / strong_stocks /
    lhb_stock_statistic / lhb_yyb_capital / lhb_yyb_most / sw_industry_class；
  - query_daily_qfq：stock_code → 以 end 为末日的 60 个工作日行（代码派生步长/方向，
    SHORT_HISTORY_CODE 只给 10 根）；北交所代码返回 empty_kind=outside_qfq_universe；
    FAILING_CODE 返回 status=error（降级测试用）；
  - query_amount_rank：trade_date → 全市场当日成交额前 limit 行（rank/stock_code/amount），
    用于 30 日上榜次数（#294 M7/M8）；
  - query_collection_log：固定台账行（boards / zt_pool / ...）。
  market_boards：2 个申万一级 + 10 个申万二级行（#317 V6 板块 RS 样本 top5+bottom5）。
  zt_pool（三池，#291）：ZT_ANCHOR 当日返回 zt 3 / dt 1 / zb 2 行；回溯窗口 T-10..T-1
  逐日确定性产出（含缺池日与只出现在窗口内的 600099）、台账行带 partial_error 段。
  环境变量 FAKE_MCP_ZT_LEDGER_OFF=1 → 不返回窗口台账行（验证「台账无行按未采集同等」）。
  环境变量 FAKE_MCP_BOARDS_HOLE=<yyyymmdd> → 该交易日 market_boards 无行（排名矩阵缺日列）。

成交额前 N 的代码表以 _TOP_CODES 为准（含北交所代码，验证 Universe 外降级）。
"""

import json
import os
import sys
import time
from datetime import date, timedelta

SNAPSHOT_ROWS = [
    {"stock_code": "600519", "latest_price": 10.0, "pre_close": 9.0, "amount": 100.0},
    {"stock_code": "600001", "latest_price": 8.0, "pre_close": 8.5, "amount": 50.0},
    {"stock_code": "000001", "latest_price": 12.0, "pre_close": 12.0, "amount": 200.0},
    {"stock_code": "300750", "latest_price": None, "pre_close": 20.0, "amount": 300.0},
    {"stock_code": "430047", "latest_price": 5.0, "pre_close": 4.0, "amount": 10.0},
    {"stock_code": "830799", "latest_price": 3.0, "pre_close": 4.0, "amount": None},
]

SNAPSHOT_PAYLOAD = {
    "status": "ok",
    "tool": "query_snapshot",
    "params": {"trade_date": "20261014"},
    "trade_date": "20261014",
    "count": len(SNAPSHOT_ROWS),
    "rows": SNAPSHOT_ROWS,
}

MAJOR_INDICES = (
    "000001", "399001", "399006", "000300", "000016", "000905", "000688",
    "000852", "000680",
)

# 成交额前 75 的代码表：70 只沪市 + 2 只深市 + 1 只创业板 + 2 只北交所
TOP_CODES = (
    [f"6005{i:02d}" for i in range(70)] + ["000001", "000002", "300001", "430047", "830799"]
)
FAILING_CODE = "600569"  # query_daily_qfq 返回 error，验证单股失败降级
FAILING_INDUSTRY_CODE = "600568"  # sw_industry_class 返回 error，验证归属查询失败可区分
SHORT_HISTORY_CODE = "600567"  # 日线仅 10 根，验证 52 周窗口 <20 日不计算（#294 M6）
BSE_PREFIXES = ("4", "8", "9")
# 周线 / 财报只读消费场景码（#439 fake，形状对齐服务端 query_weekly_qfq / query_financials）
WEEKLY_BIAS_WARN_CODE = "600511"  # bias10 ≈ +17% → 警戒（>15%）
WEEKLY_BIAS_NO_CHASE_CODE = "600512"  # bias10 ≈ +25% → 禁追买（>20%）
WEEKLY_BIAS_HIGH_CODE = "600513"  # bias10 ≈ +34% → 高危（>30%）
WEEKLY_MISSING_WEEK_CODE = "600514"  # 缺一个规范周（不插值）
WEEKLY_EMPTY_CODE = "600515"  # 空结果 count=0
WEEKLY_ERROR_CODE = "600516"  # status=error
WEEKLY_BEAR_CODE = "600518"  # 下行序列 → w_bull=False
WEEKLY_CANONICAL_WINDOW = 60
WEEKLY_EXCLUDED_WEEK_INDEX = 20  # 一个非规范周（当周行数 999，不参与标签）
# 非银顶部样本（其余代码默认申万一级「银行」）：
NON_BANK_TOP_CODES = {
    "600520": ("110000", "农林牧渔", "110200", "种植业"),
    "600521": ("110000", "农林牧渔", "110200", "种植业"),
    "600522": ("370000", "医药生物", "370100", "化学制药"),
    "600523": ("370000", "医药生物", "370100", "化学制药"),
    "600524": ("370000", "医药生物", "370100", "化学制药"),
}
FINANCIALS_NON_BANK_MARGIN_CODE = "600520"
FINANCIALS_NON_BANK_MISSING_RD_CODE = "600521"
FINANCIALS_MISSING_QUARTER_CODE = "600522"
FINANCIALS_EMPTY_CODE = "600523"
FINANCIALS_ERROR_CODE = "600524"
# 海外收盘锚点只读消费场景码（#441 fake，形状对齐服务端 query_overseas_daily）
OVERSEAS_ANCHORS = ("SOX", "IXIC", "NVDA", "HXC")
OVERSEAS_DEFAULT_LATEST = "20261217"
OVERSEAS_EXTRA_NON_ANCHORS = ("SPX", "TSM")  # 仅 FAKE_MCP_OVERSEAS_EXTRA_NON_ANCHOR 注入
# 妙想窄池槽位只读消费场景（#444 fake，形状对齐服务端 query_consensus_forecast /
# query_stock_fund_flow 与 collection_log section consensus_forecast/stock_fund_flow）
MX_DEFAULT_DAY = "20261217"
MX_CONSENSUS_FETCHED_AT = "2026-12-17T12:10:00+00:00"
MX_FLOW_FETCHED_AT = "2026-12-17T12:20:00+00:00"
MX_FLOW_AS_OF_TS = "2026-12-17T07:30:00+00:00"  # 15:30 Asia/Shanghai

BOARDS = (
    ("industry_l1", "480000", "银行"),
    ("industry_l1", "110000", "农林牧渔"),
) + tuple(
    ("industry_l2", code, name)
    for code, name in (
        ("480100", "银行Ⅱ"),
        ("110200", "种植业"),
        ("430100", "房地产开发"),
        ("490100", "证券Ⅱ"),
        ("630100", "电池"),
        ("710100", "计算机设备"),
        ("730100", "半导体"),
        ("340100", "白酒Ⅱ"),
        ("370100", "化学制药"),
        ("280100", "军工电子Ⅱ"),
    )
)

# 三池（#291）：锚定 ZT_ANCHOR（与 test_review_runner.TRADE_DATE 一致）。
ZT_ANCHOR = "20261217"
# 今日三池行：zt 3 / dt 1 / zb 2。600002/600005 在回溯窗口内无记录（验证 L3 只列有历史的）
ZT_TODAY_POOLS: dict[str, list[tuple[str, int | None]]] = {
    "zt": [("600001", 3), ("600002", 1), ("600003", 5)],
    "dt": [("600004", None)],
    "zb": [("600005", None), ("600006", None)],
}
# 回溯窗口 T-10..T-1（下标 = _weekdays(ZT_ANCHOR, 11)[:-1] 升序下标）每日缺池
ZT_WINDOW_MISSING: dict[int, tuple[str, ...]] = {
    1: ("dt", "zb"),
    4: ("zt",),
    7: ("zt", "dt", "zb"),
}
# 三池个股的申万一级归属（其余代码一律银行，保持既有归属测试不变）
POOL_INDUSTRY_BY_CODE = {
    "600004": ("490000", "非银金融", "490100", "证券Ⅱ"),
    "600005": ("430000", "房地产", "430100", "房地产开发"),
    "600006": ("430000", "房地产", "430100", "房地产开发"),
}


def _weekdays(end: str, count: int) -> list[str]:
    day = date(int(end[0:4]), int(end[4:6]), int(end[6:8]))
    out: list[str] = []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day.strftime("%Y%m%d"))
        day -= timedelta(days=1)
    return list(reversed(out))


def _bars(
    end: str, count: int = 60, seed: float = 10.0, step: float = 0.1
) -> list[dict]:
    rows = []
    span = abs(step)
    for i, d in enumerate(_weekdays(end, count)):
        close = seed + i * step
        rows.append(
            {
                "trade_date": d,
                "open": round(close - span / 2, 4),
                "high": round(close + span, 4),
                "low": round(close - span, 4),
                "close": round(close, 4),
                "volume": 1000 + i * 10,
                "amount": 100000.0 + i * 1000.0,
                "amplitude": 1.5,
                "change_percent": round((close / (close - step) - 1) * 100, 4) if i else 0.0,
                "change_amount": step,
                "turnover_rate": 1.0,
            }
        )
    return rows


def _stock_bars(end: str, code: str) -> list[dict]:
    """个股日线（#294/#317 测试用）：按代码派生步长与方向，使 52 周中位/分位有区分度；
    SHORT_HISTORY_CODE 只给 10 根（验证「未满20日」不计算、不排序）。"""
    count = 10 if code == SHORT_HISTORY_CODE else 60
    num = int(code) if code.isdigit() else 0
    seed = 20.0 + (num % 3)
    step = 0.05 + (num % 5) * 0.02
    return _bars(end, count=count, seed=seed, step=-step if num % 2 == 0 else step)


def _index_rows(end: str, index_code: str, count: int = 60) -> list[dict]:
    rows = []
    for i, row in enumerate(_bars(end, count, seed=3000.0 + int(index_code) % 100)):
        rows.append(
            {
                "index_code": index_code,
                "source": "fake",
                **{k: v for k, v in row.items()},
            }
        )
    return rows


def _board_rows(trade_date: str) -> list[dict]:
    """交易日（工作日）返回申万双级行，周末无行（模拟 current/trend 只落交易日）。"""
    try:
        day = date(
            int(trade_date[0:4]), int(trade_date[4:6]), int(trade_date[6:8])
        )
    except (ValueError, TypeError):
        return []
    if day.weekday() >= 5:
        return []
    if trade_date == os.environ.get("FAKE_MCP_BOARDS_HOLE"):
        return []  # 模拟当日 trend 缺日（验证排名矩阵缺日整列「—」，R3）
    base = (day.toordinal() % 17) * 0.1
    rows = []
    for i, (board_type, code, name) in enumerate(BOARDS):
        close = 1000.0 + i * 100 + base
        rows.append(
            {
                "trade_date": trade_date,
                "board_type": board_type,
                "board_code": code,
                "board_name": name,
                "latest_price": round(close, 4),
                "change_percent": round(0.5 + i * 0.1, 4),
                "change_amount": 1.0,
                "volume": 10000 + i,
                "amount": 500000.0 + i * 1000,
                "amplitude": 2.0,
                "high": round(close + 5, 4),
                "low": round(close - 5, 4),
                "open": round(close - 1, 4),
                "pre_close": round(close - 2, 4),
                "volume_ratio": None,
                "stock_count": None,
                "leading_stock": None,
                "leading_change": None,
                "source": "swsresearch",
            }
        )
    target = next(
        (row for row in rows
         if row["board_type"] == "industry_l2" and row["board_code"] == "480100"),
        None,
    )
    if target is not None:
        if trade_date == os.environ.get("FAKE_MCP_BOARD_CRASH_DAY"):
            # 放量贴地暴跌探针样本：跌 -6%、成交额 2,000,000（前 10 日均额约 502,000×10
            # 各日同额）、CLV=(1002.5-1000)/(1050-1000)=0.05 ≤ 0.1
            target.update(
                change_percent=-6.0, latest_price=1002.5, high=1050.0,
                low=1000.0, amount=2000000.0,
            )
        if trade_date == os.environ.get("FAKE_MCP_BOARD_ONE_WORD_DAY"):
            # high==low 一字：不触发、仅旁注
            target.update(
                change_percent=-6.0, latest_price=1000.0, high=1000.0,
                low=1000.0, amount=2000000.0,
            )
    return rows


def _top_rows(limit: int) -> list[dict]:
    rows = []
    for i, code in enumerate(TOP_CODES[:limit]):
        rows.append(
            {
                "trade_date": "20261014",
                "stock_code": code,
                "stock_name": f"股票{code}",
                "latest_price": 10.0 + i * 0.01,
                "pre_close": 9.9,
                "change_percent": round(1.0 + i * 0.01, 4),
                "amount": round(100000000.0 - i * 1000.0, 2),
            }
        )
    return rows


def _market_summary(trade_date: str) -> dict:
    """当日 stock_daily_qfq 全市场（排除北交所）聚合（#433 fake）。"""
    try:
        ordinal = date(
            int(trade_date[0:4]), int(trade_date[4:6]), int(trade_date[6:8])
        ).toordinal()
    except (ValueError, TypeError):
        ordinal = 0
    up = 18 + ordinal % 3
    down = 12 + ordinal % 2
    flat = 2
    no_change = 1
    equal_weight_return_pct = round(-0.5 + (ordinal % 7) * 0.15, 4)
    amount_total = round(850000.0 + (ordinal % 5) * 1000.0, 2)
    if os.environ.get("FAKE_MCP_MARKET_SUMMARY_EMPTY"):
        return {
            "trade_date": trade_date,
            "basis": "stock_daily_qfq 当日全市场（排除北交所）change_percent/amount 聚合",
            "excludes_bse": True,
            "total_rows": 0,
            "up": 0, "down": 0, "flat": 0, "no_change": 0,
            "equal_weight_return_pct": None,
            "amount_total": 0.0,
            "amount_unit": "万元",
            "pending_count": 0, "pending_codes": [],
            "quarantined_count": 0, "quarantined_codes": [],
        }
    if trade_date in (
        os.environ.get("FAKE_MCP_MARKET_SUMMARY_ZERO_DAYS") or ""
    ).split(","):
        equal_weight_return_pct = None
        amount_total = 0.0
    return {
        "trade_date": trade_date,
        "basis": "stock_daily_qfq 当日全市场（排除北交所）change_percent/amount 聚合",
        "excludes_bse": True,
        "total_rows": up + down + flat + no_change,
        "up": up,
        "down": down,
        "flat": flat,
        "no_change": no_change,
        "equal_weight_return_pct": equal_weight_return_pct,
        "amount_total": amount_total,
        "amount_unit": "万元",
        "pending_count": 0,
        "pending_codes": [],
        "quarantined_count": 0,
        "quarantined_codes": [],
    }


def _amount_rank_rows(trade_date: str, limit: int) -> list[dict]:
    """全市场按日成交额排行（#433：默认回满 limit；可用 SKIP_MOD/ROWS 注入缺口）。"""
    try:
        day = date(
            int(trade_date[0:4]), int(trade_date[4:6]), int(trade_date[6:8])
        )
    except (ValueError, TypeError):
        return []
    ordinal = day.toordinal()
    pool = TOP_CODES[:limit]
    skip_mod = int(os.environ.get("FAKE_MCP_AMOUNT_RANK_SKIP_MOD") or 0)
    rows = []
    for i, code in enumerate(pool):
        if skip_mod and (i + ordinal) % skip_mod == 0:
            continue
        rows.append(
            {
                "rank": len(rows) + 1,
                "stock_code": code,
                "amount": round(1000000.0 - i * 100.0, 2),
            }
        )
    override_count = os.environ.get("FAKE_MCP_AMOUNT_RANK_ROWS")
    if override_count is not None:
        rows = rows[: int(override_count)]
        for index, row in enumerate(rows, start=1):
            row["rank"] = index
    return rows


def _aggregate_payload(trade_date: str, up: int) -> dict:
    if os.environ.get("FAKE_MCP_SNAPSHOT_MISSING"):
        return {
            "status": "ok",
            "tool": "query_snapshot",
            "params": {"trade_date": trade_date, "aggregate": "breadth,amount"},
            "trade_date": trade_date,
            "aggregates": {
                "breadth": {
                    "total": {"up": 0, "down": 0, "flat": 0, "no_price": 0},
                    "by_market": {
                        m: {"up": 0, "down": 0, "flat": 0, "no_price": 0}
                        for m in ("sh", "sz", "bj")
                    },
                },
                "amount": {
                    "total_amount": 0.0,
                    "by_market": {"sh": 0.0, "sz": 0.0, "bj": 0.0},
                },
            },
        }
    return {
        "status": "ok",
        "tool": "query_snapshot",
        "params": {"trade_date": trade_date, "aggregate": "breadth,amount"},
        "trade_date": trade_date,
        "aggregates": {
            "breadth": {
                "total": {"up": up, "down": 10, "flat": 2, "no_price": 1},
                "by_market": {
                    "sh": {"up": up, "down": 5, "flat": 1, "no_price": 0},
                    "sz": {"up": 0, "down": 5, "flat": 1, "no_price": 1},
                    "bj": {"up": 0, "down": 0, "flat": 0, "no_price": 0},
                },
            },
            "amount": {
                "total_amount": 900000.0 if up else 800000.0,
                "by_market": {"sh": 500000.0, "sz": 400000.0, "bj": 0.0},
            },
        },
    }


def _zt_window_days() -> list[str]:
    """回溯窗口 T-10..T-1（不含当日）：与 runner 同源的九指数日历工作日近似。"""
    return _weekdays(ZT_ANCHOR, 11)[:-1]


def _zt_window_pools(index: int) -> dict[str, list[tuple[str, int | None]]]:
    """窗口第 index 个交易日的三池行（缺池日对应池为空）。"""
    missing = set(ZT_WINDOW_MISSING.get(index, ()))
    pools: dict[str, list[tuple[str, int | None]]] = {"zt": [], "dt": [], "zb": []}
    if "zt" not in missing:
        pools["zt"].append(("600001", (index % 5) + 1))
        if index in (2, 8):
            pools["zt"].append(("600003", 3 if index == 2 else 5))
        if index % 2 == 0:  # 600099 只出现在窗口、不在今日三池 → 验证 L3 排除
            pools["zt"].append(("600099", 1))
    if "dt" not in missing:
        if index % 2 == 0:
            pools["dt"].append(("600004", None))
        if index == 3:
            pools["dt"].append(("600001", None))  # 涨停股在窗口内的跌停轨迹
    if "zb" not in missing and index % 3 == 0:
        pools["zb"].append(("600006", None))
    return pools


def _zt_pool_rows(trade_date: str) -> list[dict]:
    """三池行：今日（ZT_ANCHOR）与回溯窗口 T-10..T-1 各自确定性产出，其余日期无行。"""
    if trade_date == ZT_ANCHOR:
        pools = ZT_TODAY_POOLS
    else:
        window = _zt_window_days()
        if trade_date not in window:
            return []
        pools = _zt_window_pools(window.index(trade_date))
    rows: list[dict] = []
    for pool, entries in pools.items():
        for code, boards in entries:
            row = {
                "trade_date": trade_date,
                "stock_code": code,
                "stock_name": f"股票{code}",
                "pool_type": pool,
                "consecutive_boards": boards,
                # ST 口径（#433）：只读 zt_pool.is_st 原值（1 是 / 0 否 / null 未知）
                "is_st": (
                    1 if code == "600003" else (None if code == "600006" else 0)
                ),
            }
            if trade_date == ZT_ANCHOR:
                # 池内列填充（L12 口径）：zt 有题材/封单额/封板时间，dt 只有时间+板型，
                # zb 只有时间 + zb_info；其余列为 null
                row.update(
                    {
                        "zt": {
                            "limit_up_time": "09:31",
                            "limit_up_type": "连板" if (boards or 0) > 1 else "首板",
                            "reason_type": "题材A",
                            "sealed_amount": 12000.0,
                            "change_percent": 10.0,
                        },
                        "dt": {
                            "limit_up_time": "10:15",
                            "limit_up_type": "首封",
                            "change_percent": -10.0,
                        },
                        "zb": {
                            "limit_up_time": "13:20",
                            "zb_info": "2",
                            "change_percent": 3.2,
                        },
                    }[pool]
                )
            rows.append(row)
    return rows


def _zt_window_ledger_rows() -> list[dict]:
    """回溯窗口逐日的 zt_pool 台账行（缺池日带 partial_error 段，L7 判定输入）。"""
    rows: list[dict] = []
    for index, day in enumerate(_zt_window_days()):
        pools = _zt_window_pools(index)
        counts = {pool: len(entries) for pool, entries in pools.items()}
        total = sum(counts.values())
        missing = ZT_WINDOW_MISSING.get(index, ())
        if len(missing) == 3:  # 三池全失败 → 段 error（error_kind 聚合）
            status, error_kind = "error", "upstream_unreachable"
        elif total:
            status, error_kind = "ok", None
        else:
            status, error_kind = "empty", "no_data_for_date"
        # detail 与行数自洽：成功池写 `rows=N`，失败池只在 partial_error 段点名
        parts = [f"{pool}: rows={counts[pool]}" for pool in ("zt", "dt", "zb")]
        if missing:
            parts.append(
                "partial_error=" + "; ".join(f"{pool}: 上游失败" for pool in missing)
            )
        detail = "; ".join(parts)
        rows.append(
            {
                "trade_date": day,
                "section": "zt_pool",
                "status": status,
                "source": "fuyao",
                "rows": total,
                "error_kind": error_kind,
                "detail": detail,
            }
        )
    return rows


def _mx_ledger_rows() -> list[dict]:
    """妙想两槽台账行（#444 fake）：section consensus_forecast / stock_fund_flow。"""
    rows: list[dict] = []
    if not os.environ.get("FAKE_MCP_MX_CONSENSUS_NO_LEDGER"):
        pool_date = (
            "20261216"
            if os.environ.get("FAKE_MCP_MX_CONSENSUS_POOL_FALLBACK")
            else "20261217"
        )
        pool_fallback = (
            "true" if os.environ.get("FAKE_MCP_MX_CONSENSUS_POOL_FALLBACK") else "false"
        )
        deferred = (
            5
            if os.environ.get("FAKE_MCP_MX_CONSENSUS_DEFERRED")
            else 0
        )
        status, error_kind, written = "ok", None, 4
        detail = (
            f"pool_date={pool_date}; pool_fallback={pool_fallback}; "
            f"ttl_days=14; budget=25; due={4 + deferred}; batches=1; "
            f"requests=1; rows=4; deferred_codes={deferred}"
        )
        if os.environ.get("FAKE_MCP_MX_CONSENSUS_EMPTY"):
            status, written = "empty", 0
            detail = (
                f"pool_date={pool_date}; pool_fallback={pool_fallback}; "
                "ttl_days=14; budget=25; due=0; batches=0; requests=0; "
                "rows=0; deferred_codes=0; no_due"
            )
        if os.environ.get("FAKE_MCP_MX_CONSENSUS_LEDGER_ERROR"):
            status, error_kind, written = "error", "pool_unavailable", 0
            detail = "pool_unavailable: stock_daily_qfq 无可用成交额行"
        if os.environ.get("FAKE_MCP_MX_CONSENSUS_PARTIAL"):
            status, written = "ok", 3
            detail = (
                f"pool_date={pool_date}; pool_fallback={pool_fallback}; "
                "ttl_days=14; budget=25; due=4; batches=1; requests=1; "
                "rows=3; deferred_codes=0; "
                "partial_error: missing_codes=600502; "
                "unexpected_entities=01398.HK"
            )
        rows.append(
            {
                "trade_date": MX_DEFAULT_DAY,
                "section": "consensus_forecast",
                "status": status,
                "source": "mx-data",
                "rows": written,
                "error_kind": error_kind,
                "detail": detail,
            }
        )
    if not os.environ.get("FAKE_MCP_MX_FLOW_NO_LEDGER"):
        status, error_kind, written = "ok", None, 2
        detail = (
            "pool_date=20261217; pool_size=75; trigger_count=2; "
            "requests=1; rows=2"
        )
        if os.environ.get("FAKE_MCP_MX_FLOW_EMPTY"):
            status, written = "empty", 0
            detail = (
                "pool_date=20261217; pool_size=75; trigger_count=0; "
                "requests=0; rows=0; no_trigger"
            )
        if os.environ.get("FAKE_MCP_MX_FLOW_POOL_UNAVAILABLE"):
            status, error_kind, written = "error", "pool_unavailable", 0
            detail = (
                "pool_unavailable: 当日 stock_daily_qfq 无行"
                "（资金流只认当日，不回退）"
            )
        if os.environ.get("FAKE_MCP_MX_FLOW_PARTIAL"):
            status, written = "ok", 1
            detail = (
                "pool_date=20261217; pool_size=75; trigger_count=2; "
                "requests=1; rows=1; partial_error: missing_codes=600503; "
                "unexpected_entities=01398.HK"
            )
        rows.append(
            {
                "trade_date": MX_DEFAULT_DAY,
                "section": "stock_fund_flow",
                "status": status,
                "source": "mx-data",
                "rows": written,
                "error_kind": error_kind,
                "detail": detail,
            }
        )
    return rows



def _ledger_rows() -> list[dict]:
    sections = [
        ("market_snapshot", "ok"),
        ("boards", "ok"),
        ("zt_pool", "ok"),
        ("strong_stocks", "ok"),
        ("indices", "ok"),
        ("lhb", "empty"),
    ]
    stock_daily_status = os.environ.get("FAKE_MCP_STOCK_DAILY_LEDGER", "ok")
    if stock_daily_status != "missing":
        sections.append(("stock_daily", stock_daily_status))
    index_daily_status = os.environ.get("FAKE_MCP_INDEX_DAILY_LEDGER")
    if index_daily_status:
        sections.append(("index_daily", index_daily_status))
    error_kind_by_status = {
        "error": "upstream_unreachable",
        "empty": "no_data_for_date",
    }
    return [
        {
            "trade_date": "20261217",
            "section": section,
            "status": status,
            "source": "fake",
            "rows": 10,
            "error_kind": error_kind_by_status.get(status),
            "detail": None,
        }
        for section, status in sections
    ] + (
        [] if os.environ.get("FAKE_MCP_ZT_LEDGER_OFF") else _zt_window_ledger_rows()
    ) + _mx_ledger_rows()

def _fridays_before(end: str, count: int) -> list[str]:
    try:
        day = date(int(end[:4]), int(end[4:6]), int(end[6:8]))
    except (ValueError, TypeError):
        day = date(2026, 12, 17)
    while day.weekday() != 4:
        day -= timedelta(days=1)
    out: list[str] = []
    for _ in range(count):
        out.append(day.strftime("%Y%m%d"))
        day -= timedelta(days=7)
    return list(reversed(out))


def _weekly_calendar(end: str) -> tuple[list[dict], list[dict]]:
    """规范周（最后周五）列表 + 1 个非规范周（当周行数 999，应被排除/忽略）。"""
    dates = _fridays_before(end, WEEKLY_CANONICAL_WINDOW)
    excluded_date = dates[WEEKLY_EXCLUDED_WEEK_INDEX]
    canonical: list[dict] = []
    for d in dates:
        if d == excluded_date:
            continue
        iso = date(int(d[:4]), int(d[4:6]), int(d[6:8])).isocalendar()
        canonical.append({"trade_date": d, "iso_year": iso[0], "iso_week": iso[1]})
    eiso = date(
        int(excluded_date[:4]), int(excluded_date[4:6]), int(excluded_date[6:8])
    ).isocalendar()
    excluded = [
        {
            "iso_year": eiso[0],
            "iso_week": eiso[1],
            "last_trade_date": excluded_date,
            "week_rows": 999,
            "reason": "week_rows_below_min",
        }
    ]
    return canonical, excluded


def _weekly_breadth_payload(end: str, args: dict) -> dict:
    if os.environ.get("FAKE_MCP_WEEKLY_BREADTH_ERROR"):
        return {
            "status": "error",
            "tool": "query_weekly_qfq",
            "error": "周线聚合失败（测试注入）",
        }
    canonical, excluded = _weekly_calendar(end)
    weeks = []
    span = max(len(canonical) - 1, 1)
    for idx, week in enumerate(canonical):
        up = 600 + (idx % 5) * 10
        down = 300
        flat = 50
        weeks.append(
            {
                "trade_date": week["trade_date"],
                "iso_year": week["iso_year"],
                "iso_week": week["iso_week"],
                "sample_count": 1000,
                "up": up,
                "down": down,
                "flat": flat,
                "no_change_percent": 0,
                "up_ratio": round(up / 1000.0, 4),
                "equal_weight_change_percent": round((up - down) / 1000.0, 4),
                "up_ratio_pct_rank": round(idx / span, 4),
                "equal_weight_change_pct_rank": round(idx / span, 4),
            }
        )
    limit = args.get("limit") or 260
    if isinstance(limit, int) and limit > 0:
        weeks = weeks[-limit:]
    return {
        "status": "ok",
        "tool": "query_weekly_qfq",
        "params": args,
        "mode": "aggregate",
        "aggregate": "breadth",
        "amount_unit": "万元",
        "canonical_week_basis": {
            "min_rows": 1000,
            "rule": (
                "按 ISO 周分组，取当周 stock_weekly_qfq 行数 ≥ 1000 的最后一个交易日"
                "作为规范周末日；仅该交易日的行参与广度聚合"
            ),
            "missing_week_policy": (
                "缺周不插值、不生成占位行（当周行数不足的伪周/未收全周列入 excluded_weeks）"
            ),
            "percentile_basis": (
                "percent_rank 在全部规范周上计算（0=最低、1=最高），"
                "不受 start/end/limit 截断影响"
            ),
            "breadth_rule": (
                "up/down/flat 按 change_percent >0 / <0 / =0 计数，NULL 计入 "
                "no_change_percent；up_ratio = up/(up+down+flat)（NULL 不计入分母）；"
                "equal_weight_change_percent = 非 NULL change_percent 等权平均（百分点）"
            ),
        },
        "range": {"start": args.get("start"), "end": args.get("end")},
        "count": len(weeks),
        "canonical_week_count": len(canonical),
        "sample_rows": len(weeks) * 1000,
        "weeks": weeks,
        "coverage": {
            "start": args.get("start"),
            "end": args.get("end"),
            "canonical_weeks_in_range": len(canonical),
            "returned_weeks": len(weeks),
            "excluded_weeks_in_range": len(excluded),
            "first_trade_date": weeks[0]["trade_date"] if weeks else None,
            "last_trade_date": weeks[-1]["trade_date"] if weeks else None,
        },
        "excluded_weeks": excluded,
        "data_gaps": [
            {
                "kind": "excluded_weeks",
                "count": len(excluded),
                "note": "当周行数不足 1000 的伪周/未收全周不参与广度聚合且不插值",
            }
        ],
    }


def _weekly_price_row(trade_date: str, close: float) -> dict:
    return {
        "trade_date": trade_date,
        "open": f"{round(close - 0.1, 4):.10f}",
        "high": f"{round(close + 0.1, 4):.10f}",
        "low": f"{round(close - 0.2, 4):.10f}",
        "close": f"{close:.10f}",
        "preclose": None,
        "volume": 1000,
        "amount": 5000.0,
        "adjustflag": 2,
        "turnover_rate": 1.0,
        "change_percent": None,
        "tradestatus": None,
        "is_st": None,
        "source": "local_derived",
        "value_origin": "local_derived",
        "qfq_anchor_date": trade_date,
        "adjustment_status": None,
    }


def _weekly_stock_payload(code: str, args: dict) -> dict:
    if code == WEEKLY_ERROR_CODE:
        return {
            "status": "error",
            "tool": "query_weekly_qfq",
            "error": "周线查询失败（测试注入）",
        }
    end = str(args.get("end") or "20261217")
    canonical, excluded = _weekly_calendar(end)
    rows: list[dict] = []
    if code != WEEKLY_EMPTY_CODE:
        n = len(canonical)
        if code == WEEKLY_BIAS_WARN_CODE:
            closes = [10.0 * (1.04**j) for j in range(n)]
        elif code == WEEKLY_BIAS_NO_CHASE_CODE:
            closes = [10.0 * (1.06**j) for j in range(n)]
        elif code == WEEKLY_BIAS_HIGH_CODE:
            closes = [10.0 * (1.08**j) for j in range(n)]
        elif code == WEEKLY_BEAR_CODE:
            closes = [10.0 + (n - 1 - j) for j in range(n)]
        else:
            closes = [10.0 + j for j in range(n)]
        pairs: list[tuple[str, float]] = []
        for j, (week, close) in enumerate(zip(canonical, closes)):
            if (
                code == WEEKLY_MISSING_WEEK_CODE
                and week["trade_date"] == canonical[40]["trade_date"]
            ):
                continue  # 缺一个规范周：不插值
            pairs.append((week["trade_date"], close))
        # 非规范周行（异常 close=999）：按规范周末日口径必须被忽略
        pairs.append((excluded[0]["last_trade_date"], 999.0))
        pairs.sort(key=lambda item: item[0])
        for d, close in pairs:
            rows.append(_weekly_price_row(d, close))
    start = args.get("start")
    end_arg = args.get("end")
    if start:
        rows = [r for r in rows if r["trade_date"] >= start]
    if end_arg:
        rows = [r for r in rows if r["trade_date"] <= end_arg]
    limit = args.get("limit") or 260
    if isinstance(limit, int) and limit > 0:
        rows = rows[-limit:]
    return {
        "status": "ok",
        "tool": "query_weekly_qfq",
        "params": args,
        "mode": "rows",
        "stock_code": code,
        "amount_unit": "万元",
        "range": {"start": start, "end": end_arg},
        "count": len(rows),
        "rows": rows,
        "note": (
            "按 trade_date 升序返回最近 limit 行；缺周不插值、不生成占位行（缺周即无行）；"
            "价格列为 10 位小数字符串，amount 为万元（ADR 0006）"
        ),
    }


_FINANCIALS_PIT = {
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
_FINANCIALS_BASIS = {
    "quarterly": (
        "quarterly 是年累计，单季必须差分：Q1 取原值、Q2=H1−Q1、"
        "Q3=Q3累计−H1；固定取 Q1–Q3，Q4 单季不派生（FY 见 annual）；"
        "资产负债表为时点值不做差分"
    ),
    "annual": (
        "annual 取 FY 并去重：同一 report_period 的 annual/quarterly 两类型"
        "同值并存时保留 annual 行；仅 quarterly Q4(1231) 存在时回退 FY 并标 "
        "quarterly_q4_fy"
    ),
    "order": "各序列按 report_period 升序返回最近 limit 期；缺季基期缺失时字段留 null 不伪造",
}


def _fin_row(
    report_period: str,
    *,
    report_type: str,
    fiscal_period: str,
    basis: str,
    fiscal_quarter: str | None = None,
    operating_income: float | None = None,
    operating_costs: float | None = None,
    research: float | None = None,
    net_profit: float | None = None,
    basic_eps: float | None = None,
    missing_report_periods: list[str] | None = None,
) -> dict:
    row = {
        "report_period": report_period,
        "report_type": report_type,
        "fiscal_year": int(report_period[:4]),
        "fiscal_period": fiscal_period,
        "period_end_ms": None,
        "report_date_ms": 1746000000000,
        "currency": "CNY",
        "source": "fuyao",
        "basis": basis,
        "operating_income": operating_income,
        "operating_costs": operating_costs,
        "operating_expenses": None,
        "sales_fee": None,
        "manage_fee": None,
        "research_and_development_expenses": research,
        "operating_profit": None,
        "interest_expenses": None,
        "profit_total": None,
        "income_tax_expense": None,
        "net_profit": net_profit,
        "parent_holder_net_profit": net_profit,
        "basic_eps": basic_eps,
    }
    if fiscal_quarter is not None:
        row["fiscal_quarter"] = fiscal_quarter
    if missing_report_periods is not None:
        row["missing_report_periods"] = missing_report_periods
    return row


def _financials_payload(code: str, args: dict) -> dict:
    if code == FINANCIALS_ERROR_CODE:
        return {
            "status": "error",
            "tool": "query_financials",
            "error": "财报查询失败（测试注入）",
        }
    annual_rows: list[dict] = []
    quarterly_rows: list[dict] = []
    deduped: list[str] = []
    gaps: list[dict] = []
    if code == FINANCIALS_EMPTY_CODE:
        gaps = [
            {"kind": "no_rows", "series": "annual", "note": "无可用年度（FY）行；不伪造"},
            {"kind": "no_rows", "series": "quarterly", "note": "无可用季度行；不伪造"},
        ]
    elif code == FINANCIALS_MISSING_QUARTER_CODE:
        annual_rows = [
            _fin_row(
                "20251231", report_type="annual", fiscal_period="FY",
                basis="annual_fy", operating_income=100000.0,
                operating_costs=60000.0, research=5000.0, net_profit=6000.0,
                basic_eps=1.8,
            )
        ]
        quarterly_rows = [
            _fin_row(
                "20260331", report_type="quarterly", fiscal_period="Q1",
                basis="q1_as_reported", fiscal_quarter="Q1",
                operating_income=32000.0, operating_costs=20000.0,
                research=1600.0, net_profit=1300.0, basic_eps=0.32,
            ),
            _fin_row(
                "20260930", report_type="quarterly", fiscal_period="Q3",
                basis="missing_prior_cumulative", fiscal_quarter="Q3",
                missing_report_periods=["20260630"],
            ),
        ]
        gaps = [
            {
                "kind": "missing_prior_cumulative",
                "report_period": "20260930",
                "fiscal_quarter": "Q3",
                "missing_report_periods": ["20260630"],
                "note": "单季差分基期缺失，字段留 null 不伪造",
            }
        ]
    else:
        bank = code not in NON_BANK_TOP_CODES
        is_margin_code = code == FINANCIALS_NON_BANK_MARGIN_CODE
        is_missing_rd_code = code == FINANCIALS_NON_BANK_MISSING_RD_CODE
        if is_margin_code:
            annual_cost, annual_rd = 70000.0, 9000.0
            q_cost, q_rd = 24000.0, 3200.0
        elif is_missing_rd_code:
            annual_cost, annual_rd = 75000.0, None
            q_cost, q_rd = 30000.0, None
        elif bank:
            annual_cost, annual_rd = None, None
            q_cost, q_rd = None, None
        else:
            annual_cost, annual_rd = 60000.0, 4000.0
            q_cost, q_rd = 22000.0, 2000.0
        annual_rows = [
            _fin_row(
                "20241231", report_type="annual", fiscal_period="FY",
                basis="annual_fy", operating_income=100000.0,
                operating_costs=annual_cost,
                research=annual_rd, net_profit=5000.0, basic_eps=1.5,
            ),
            _fin_row(
                "20251231", report_type="annual", fiscal_period="FY",
                basis="annual_fy", operating_income=120000.0,
                operating_costs=annual_cost,
                research=annual_rd, net_profit=6000.0, basic_eps=1.8,
            ),
        ]
        deduped = ["20251231"]
        quarterly_rows = [
            _fin_row(
                "20260331", report_type="quarterly", fiscal_period="Q1",
                basis="q1_as_reported", fiscal_quarter="Q1",
                operating_income=32000.0, operating_costs=q_cost,
                research=q_rd, net_profit=1300.0, basic_eps=0.32,
            ),
            _fin_row(
                "20260630", report_type="quarterly", fiscal_period="Q2",
                basis="single_quarter_diff", fiscal_quarter="Q2",
                operating_income=38000.0, operating_costs=q_cost,
                research=q_rd, net_profit=1500.0, basic_eps=0.37,
            ),
            _fin_row(
                "20260930", report_type="quarterly", fiscal_period="Q3",
                basis="single_quarter_diff", fiscal_quarter="Q3",
                operating_income=40000.0, operating_costs=q_cost,
                research=q_rd, net_profit=1700.0, basic_eps=0.43,
            ),
        ]
    income = {
        "table": "income_statement",
        "annual": {
            "count": len(annual_rows),
            "rows": annual_rows,
            "deduped_report_periods": deduped,
        },
        "quarterly": {"count": len(quarterly_rows), "rows": quarterly_rows},
        "data_gaps": gaps,
    }
    pit = dict(_FINANCIALS_PIT)
    pit["as_of_date"] = args.get("as_of_date")
    return {
        "status": "ok",
        "tool": "query_financials",
        "params": args,
        "stock_code": code,
        "thscode": f"{code}.SH",
        "amount_unit": "万元",
        "units": {
            "money": "万元",
            "basic_eps": "元/股",
            "note": (
                "金额列为万元（ADR 0006；上游原币元 ÷10000 在适配器映射层换算）；"
                "basic_eps 为元/股不套万元；上游 null 保持 null 不补零"
                "（银行等缺失科目不补零）"
            ),
        },
        "basis": dict(_FINANCIALS_BASIS),
        "as_of_date": args.get("as_of_date"),
        "pit_basis": pit,
        "statements": {"income": income},
    }


def _overseas_row(
    code: str,
    trade_date: str,
    *,
    asset_type: str,
    close: float,
    change_percent: float | None,
    pre_close: float | None,
    open_: float,
    high: float,
    low: float,
    volume: int | None,
    amount: float | None,
    quote_time: str | None,
    fetch_method: str = "quote",
) -> dict:
    return {
        "instrument_code": code,
        "asset_type": asset_type,
        "trade_date": trade_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "pre_close": pre_close,
        "change_percent": change_percent,
        "volume": volume,
        "amount": amount,
        "quote_time": quote_time,
        "source": "sina",
        "fetch_method": fetch_method,
        "fetched_at": "2026-12-18T00:20:00+00:00",
    }


def _overseas_date_basis(
    *,
    latest: str | None,
    ny_date: str,
    ny_time: str,
    global_latest: str | None,
) -> dict:
    return {
        "checked_at_utc": "2026-12-18T00:20:00+00:00",
        "ny_date": ny_date,
        "ny_time": ny_time,
        "regular_close_et": "16:00",
        "holiday_calendar_integrated": False,
        "early_close_calendar_integrated": False,
        "calendar_verified": False,
        "latest_trade_date_scope": (
            "所选白名单代码 + start_date/end_date 范围内的库内最新美股交易日"
            "（不受 limit 截断）"
        ),
        "global_latest_trade_date": global_latest,
        "conservative_note": (
            "官方美股节假日日历与提前收盘日历未完整接入（待验证）；"
            "is_latest_expected 为三态：true 仅按工作日+常规收盘 16:00 ET 且库内"
            "有当日/最近交易日行确认；false 仅当库内存在更晚交易日行的正证据；"
            "null 为待确认（可能休市/提前收盘/采集滞后等），一律不视为已确认的"
            "昨夜新收盘。不硬编码猜测美股节假日日期。"
        ),
    }


def _overseas_payload(args: dict) -> dict:
    requested = args.get("codes")
    if isinstance(requested, str):
        selected = [c.strip().upper() for c in requested.split(",") if c.strip()]
    elif isinstance(requested, (list, tuple)):
        selected = [
            str(c).strip().upper() for c in requested if str(c).strip()
        ]
    else:
        selected = list(OVERSEAS_ANCHORS)
    if os.environ.get("FAKE_MCP_OVERSEAS_ERROR"):
        return {
            "status": "error",
            "tool": "query_overseas_daily",
            "params": args,
            "error": "海外收盘查询失败（测试注入）",
            "error_kind": "query_failed",
        }
    empty = bool(os.environ.get("FAKE_MCP_OVERSEAS_EMPTY"))
    stale = bool(os.environ.get("FAKE_MCP_OVERSEAS_STALE"))
    holiday = bool(os.environ.get("FAKE_MCP_OVERSEAS_HOLIDAY"))
    early = bool(os.environ.get("FAKE_MCP_OVERSEAS_EARLY_CLOSE"))
    daily_k = bool(os.environ.get("FAKE_MCP_OVERSEAS_DAILY_K"))
    missing_anchor = bool(os.environ.get("FAKE_MCP_OVERSEAS_MISSING_ANCHOR"))
    extra_non_anchor = bool(
        os.environ.get("FAKE_MCP_OVERSEAS_EXTRA_NON_ANCHOR")
    )
    rows: list[dict] = []
    if empty:
        latest = None
        is_latest_expected = None
        lag_note = (
            "所选白名单代码/日期范围内无 overseas_daily 行（不猜测最近交易日；"
            "不把任何旧行当昨夜新收盘；是否尚未采集待确认）。"
        )
        ny_date, ny_time = "20261217", "16:30"
    else:
        quote_time = "2026-12-17T21:00:00+00:00"
        if stale:
            trade_date = "20261215"
            latest = trade_date
            is_latest_expected = False
            quote_time = "2026-12-15T21:00:00+00:00"
            lag_note = (
                "本次最新美股交易日为 20261215，早于库内白名单最新 20261217"
                "（库内已有更晚交易日数据）；该结果不是最新美股收盘，存在滞后/"
                "未覆盖。官方美股节假日/提前收盘日历未完整接入（待验证），"
                "不宣称其他日期为已确认昨夜新收盘。"
            )
            ny_date, ny_time = "20261217", "16:30"
        elif early:
            trade_date = "20261224"
            latest = trade_date
            is_latest_expected = None
            quote_time = "2026-12-24T18:00:00+00:00"  # 13:00 EST 提前收盘
            lag_note = (
                "当前美东 20261224 提前收盘日边界：实际收盘时刻以行内 "
                "quote_time 为准（如 13:00 ET 提前收盘，不硬编码 16:00）；"
                "官方提前收盘/节假日日历未完整接入（待验证），保守不判定为"
                "已确认的昨夜新收盘。"
            )
            ny_date, ny_time = "20261224", "13:05"
        elif holiday:
            trade_date = "20261216"
            latest = trade_date
            is_latest_expected = None
            quote_time = "2026-12-16T21:00:00+00:00"
            lag_note = (
                "当前美东 20261217 已过常规收盘 16:00 ET，但库内最新为前一工作日"
                " 20261216（当日 20261217 无行）；可能当日为美股节假日休市"
                "（官方日历未接入）或采集滞后，待确认；不将 20261216 视为"
                "已确认的昨夜新收盘。"
            )
            ny_date, ny_time = "20261217", "16:30"
        else:
            trade_date = OVERSEAS_DEFAULT_LATEST
            latest = trade_date
            is_latest_expected = True
            lag_note = (
                "当前美东 20261217 16:30（16:00 EST 后）已过常规收盘 16:00 ET；"
                "库内最新 20261217 为当日正式收盘，视为最近已收盘美股交易日。"
                "官方美股节假日与提前收盘日历未完整接入（待验证），按工作日+"
                "常规收盘时点保守判定；实际收盘时刻以行内 quote_time 为准。"
            )
            ny_date, ny_time = "20261217", "16:30"
        base_by_code = {
            "SOX": _overseas_row(
                "SOX", trade_date, asset_type="index", close=5100.25,
                change_percent=1.25, pre_close=5037.28, open_=5040.0,
                high=5112.0, low=5025.0, volume=None, amount=None,
                quote_time=quote_time,
            ),
            "IXIC": _overseas_row(
                "IXIC", trade_date, asset_type="index", close=20100.5,
                change_percent=-0.42, pre_close=20185.3, open_=20150.0,
                high=20220.0, low=20050.0, volume=None, amount=None,
                quote_time=quote_time,
            ),
            "NVDA": _overseas_row(
                "NVDA", trade_date, asset_type="stock", close=185.4321,
                change_percent=2.15, pre_close=181.53, open_=182.0,
                high=186.5, low=181.2, volume=123456789, amount=2345678.9012,
                quote_time=None if daily_k else quote_time,
                fetch_method="daily_k" if daily_k else "quote",
            ),
            "HXC": _overseas_row(
                "HXC", trade_date, asset_type="index", close=7200.12,
                change_percent=0.88, pre_close=7137.31, open_=7140.0,
                high=7222.0, low=7128.0, volume=None, amount=None,
                quote_time=quote_time,
            ),
            "SPX": _overseas_row(
                "SPX", trade_date, asset_type="index", close=6100.4,
                change_percent=0.35, pre_close=6079.1, open_=6085.0,
                high=6112.0, low=6070.0, volume=None, amount=None,
                quote_time=quote_time,
            ),
            "TSM": _overseas_row(
                "TSM", trade_date, asset_type="stock", close=200.5,
                change_percent=1.1, pre_close=198.32, open_=199.0,
                high=201.2, low=198.4, volume=45678901, amount=912345.6789,
                quote_time=quote_time,
            ),
        }
        if daily_k:
            nvda = base_by_code["NVDA"]
            nvda["pre_close"] = None
            nvda["change_percent"] = None
            nvda["quote_time"] = None
        if missing_anchor:
            base_by_code.pop("HXC", None)
        for code in selected:
            if code in base_by_code:
                rows.append(base_by_code[code])
        if extra_non_anchor:
            for code in OVERSEAS_EXTRA_NON_ANCHORS:
                if code not in selected:
                    rows.append(base_by_code[code])
        rows.sort(key=lambda row: (row["instrument_code"], row["trade_date"]))
        limit = args.get("limit")
        if isinstance(limit, int) and limit > 0 and len(rows) > limit:
            rows = rows[-limit:]
        latest = latest or None
    date_basis = _overseas_date_basis(
        latest=latest,
        ny_date=ny_date,
        ny_time=ny_time,
        global_latest=OVERSEAS_DEFAULT_LATEST,
    )
    return {
        "status": "ok",
        "tool": "query_overseas_daily",
        "params": args,
        "codes": selected,
        "range": {
            "start": args.get("start_date"),
            "end": args.get("end_date"),
        },
        "limit": args.get("limit"),
        "amount_unit": "万美元",
        "volume_unit": "股",
        "price_basis": (
            "未复权原始价：股票/ETF 为美元原价、指数为点位，不换算人民币"
        ),
        "units_note": (
            "价格保留上游原币原值（不复权、不换算人民币）；volume 为股"
            "（ADR 0008）；amount 为万美元（上游美元成交额 ÷10000，遵循 "
            "ADR 0006 万元单位、币种 USD、不换算人民币）；指数行 volume/amount "
            "恒 NULL；daily_k 回补行 pre_close/change_percent/quote_time 恒 NULL"
        ),
        "count": len(rows),
        "rows": rows,
        "latest_trade_date": latest,
        "is_latest_expected": is_latest_expected,
        "lag_note": lag_note,
        "date_basis": date_basis,
    }


def _mx_consensus_rows() -> list[dict]:
    """默认一致预期行（#444 fake，形状对齐 query_consensus_forecast）。"""
    return [
        {
            "stock_code": "600500", "as_of_date": "20261216",
            "target_fiscal_year": 2026, "net_profit_forecast_wan": 52000.0,
            "yoy_pct": 12.5, "fetched_at": MX_CONSENSUS_FETCHED_AT,
            "query_version": "mx-consensus-v1",
        },
        {
            "stock_code": "600500", "as_of_date": "20261216",
            "target_fiscal_year": 2027, "net_profit_forecast_wan": 60000.0,
            "yoy_pct": 15.4, "fetched_at": MX_CONSENSUS_FETCHED_AT,
            "query_version": "mx-consensus-v1",
        },
        {
            "stock_code": "600501", "as_of_date": "20261216",
            "target_fiscal_year": 2026, "net_profit_forecast_wan": 31000.0,
            "yoy_pct": -8.2, "fetched_at": MX_CONSENSUS_FETCHED_AT,
            "query_version": "mx-consensus-v1",
        },
        {
            "stock_code": "600502", "as_of_date": "20261216",
            "target_fiscal_year": 2026, "net_profit_forecast_wan": 18000.0,
            "yoy_pct": None, "fetched_at": MX_CONSENSUS_FETCHED_AT,
            "query_version": "mx-consensus-v1",
        },
    ]


def _mx_consensus_payload(args: dict) -> dict:
    if os.environ.get("FAKE_MCP_MX_CONSENSUS_ERROR"):
        return {
            "status": "error",
            "tool": "query_consensus_forecast",
            "params": args,
            "error": "一致预期查询失败（测试注入）",
            "error_kind": "query_failed",
        }
    rows = _mx_consensus_rows()
    if (
        os.environ.get("FAKE_MCP_MX_CONSENSUS_EMPTY")
        or os.environ.get("FAKE_MCP_MX_CONSENSUS_NO_LEDGER")
        or os.environ.get("FAKE_MCP_MX_CONSENSUS_LEDGER_ERROR")
    ):
        rows = []
    elif os.environ.get("FAKE_MCP_MX_CONSENSUS_PARTIAL"):
        rows = rows[:3]  # 缺 600502
    if os.environ.get("FAKE_MCP_MX_CONSENSUS_STALE"):
        for row in rows:
            row["fetched_at"] = "2026-12-01T12:10:00+00:00"  # 距 20261217 16 上海自然日
    return {
        "status": "ok",
        "tool": "query_consensus_forecast",
        "params": {
            "stock_code": args.get("stock_code"),
            "as_of_date": args.get("as_of_date"),
            "target_fiscal_year": args.get("target_fiscal_year"),
            "limit": args.get("limit", 200),
        },
        "stock_code": None,
        "as_of_date": None,
        "target_fiscal_year": None,
        "amount_unit": "万元",
        "yoy_unit": "百分数值（不除以 100）",
        "selection": (
            "exact_as_of_date" if args.get("as_of_date") else "latest_as_of_per_stock"
        ),
        "note": (
            "历史 as-of 序列仅上线后逐日积累，不是 PIT、不宣称历史回填；"
            "一致预期与主力资金流均非预测因子/非核心槽位，缺失只披露不阻断收盘复盘就绪"
        ),
        "count": len(rows),
        "rows": rows,
    }


def _mx_stock_fund_flow_rows() -> list[dict]:
    """默认个股主力资金流行（#444 fake，形状对齐 query_stock_fund_flow）。"""
    return [
        {
            "trade_date": MX_DEFAULT_DAY, "stock_code": "600500",
            "main_net_inflow_wan": 1234.5678,
            "super_large_net_inflow_wan": 500.25,
            "as_of_ts": MX_FLOW_AS_OF_TS,
            "reason": "new_in,vol_surge",
            "fetched_at": MX_FLOW_FETCHED_AT,
        },
        {
            "trade_date": MX_DEFAULT_DAY, "stock_code": "600503",
            "main_net_inflow_wan": -800.0,
            "super_large_net_inflow_wan": -350.5,
            "as_of_ts": MX_FLOW_AS_OF_TS,
            "reason": "loss_top5",
            "fetched_at": MX_FLOW_FETCHED_AT,
        },
    ]


def _mx_stock_fund_flow_payload(args: dict) -> dict:
    if os.environ.get("FAKE_MCP_MX_FLOW_ERROR"):
        return {
            "status": "error",
            "tool": "query_stock_fund_flow",
            "params": args,
            "error": "主力资金流查询失败（测试注入）",
            "error_kind": "query_failed",
        }
    rows = _mx_stock_fund_flow_rows()
    if (
        os.environ.get("FAKE_MCP_MX_FLOW_EMPTY")
        or os.environ.get("FAKE_MCP_MX_FLOW_NO_LEDGER")
        or os.environ.get("FAKE_MCP_MX_FLOW_POOL_UNAVAILABLE")
    ):
        rows = []
    elif os.environ.get("FAKE_MCP_MX_FLOW_PARTIAL"):
        rows = rows[:1]  # 缺 600503
    if os.environ.get("FAKE_MCP_MX_FLOW_STALE"):
        for row in rows:
            row["fetched_at"] = "2026-12-16T12:20:00+00:00"  # 距 20261217 1 天
    return {
        "status": "ok",
        "tool": "query_stock_fund_flow",
        "params": {
            "trade_date": args.get("trade_date"),
            "stock_code": args.get("stock_code"),
            "limit": args.get("limit", 200),
        },
        "trade_date": args.get("trade_date") or MX_DEFAULT_DAY,
        "stock_code": None,
        "amount_unit": "万元",
        "reason_vocabulary": [
            "new_in", "new_in_streak", "vol_surge", "gain_top5", "loss_top5",
        ],
        "note": (
            "历史 as-of 序列仅上线后逐日积累，不是 PIT、不宣称历史回填；"
            "一致预期与主力资金流均非预测因子/非核心槽位，缺失只披露不阻断收盘复盘就绪"
        ),
        "count": len(rows),
        "rows": rows,
    }


MINUTE60_SUFFIXES = ("103000000", "113000000", "140000000", "150000000")


def _minute60_day_rows(day: str, base: float = 100.0) -> list[dict]:
    out = []
    ohlc = (
        (base, base + 1, base - 0.5, base + 0.5),
        (base + 0.5, base + 1.5, base, base + 1.0),
        (base + 1.0, base + 2.0, base + 0.5, base + 1.5),
        (base + 1.5, base + 2.5, base + 1.0, base + 2.0),
    )
    for i, (suffix, (o, h, low, c)) in enumerate(zip(MINUTE60_SUFFIXES, ohlc)):
        out.append({
            "trade_date": day,
            "bar_time": day + suffix,
            "open": o, "high": h, "low": low, "close": c,
            "volume": 1000 * (i + 1), "amount": 1000.0 * (i + 1),
        })
    return out


def _minute60_index_payload(tool: str, args: dict) -> dict:
    code = str(args.get("index_code") or "")
    day = str(args.get("end") or args.get("trade_date") or "20261217")
    if os.environ.get("FAKE_MCP_MINUTE60_INDEX_ERROR_CODE") == code:
        return {"status": "error", "tool": tool, "error": "fake index 60m error",
                "error_kind": "fetch_failed"}
    rows = _minute60_day_rows(day, base=3000.0 + int(code) % 100)
    for row in rows:
        row["index_code"] = code
        row["source"] = "fake"
    day_info = {
        "trade_date": day, "bar_count": 4, "expected_bars": 4,
        "bar_times": ["10:30", "11:30", "14:00", "15:00"],
        "missing_bar_times": [], "complete_bars": True, "issues": [],
        "amount_missing": False, "ready": True, "source": ["fake"],
    }
    readiness = {
        "scope": "index", "ready": True, "applicable": True, "in_window": True,
        "target_trade_date": args.get("trade_date"), "target_days": [day],
        "expected_bars_per_day": 4,
        "standard_bar_times": ["10:30", "11:30", "14:00", "15:00"],
        "days": {day: day_info}, "missing_days": [], "incomplete_days": {},
        "amount_missing_days": [],
    }
    return {
        "status": "ok", "tool": tool, "index_code": code, "count": len(rows),
        "rows": rows, "readiness": readiness, "metadata": readiness,
    }


def _minute60_stock_payload(tool: str, args: dict) -> dict:
    if args.get("aggregate") == "market":
        day = str(args.get("trade_date") or "20261217")
        not_ready = bool(os.environ.get("FAKE_MCP_MINUTE60_MARKET_NOT_READY"))
        data_gaps = (
            ["minute60_day_missing", "minute60_layer_not_ready"]
            if not_ready else []
        )
        readiness = {
            "scope": "market", "trade_date": day,
            "ready": not not_ready, "applicable": True, "in_window": True,
            "threshold": 0.95, "threshold_note": "工程阈值、待验证",
            "universe_symbols": 75, "eligible_symbols": 75,
            "covered_symbols": 0 if not_ready else 75,
            "missing_symbols": 75 if not_ready else 0,
            "suspended_exempt": 1, "pending_symbols": 0,
            "pending_reasons": [], "coverage_ratio": 0.0 if not_ready else 1.0,
            "data_gaps": data_gaps,
        }
        base = {
            "mean": 0.005, "median": 0.004, "sample_count": 75,
            "positive_ratio": 0.6,
        }
        tail = {
            "mean": 0.25, "median": 0.24, "sample_count": 75,
            "mean_ratio_vs_20d": 1.04, "above_20d_ratio": 0.55,
            "vs_20d_sample_count": 75,
        }
        clv = {
            "mean": 0.6, "median": 0.62, "sample_count": 75,
            "low_clv_ratio": 0.1, "null_count": 0,
        }
        return {
            "status": "ok", "tool": tool, "mode": "aggregate",
            "aggregate": "market", "trade_date": day,
            "rows_returned": False, "count": 0 if not_ready else 75,
            "readiness": readiness, "metadata": readiness,
            "data_gaps": data_gaps,
            "metrics": {
                "first_hour_return": base, "return_1030_1130": base,
                "return_1130_1400": base, "return_1400_1500": base,
                "tail_volume_ratio": tail, "close_clv": clv,
            },
            "metric_basis": {"note": "fake 60m 指标"},
        }
    code = str(args.get("stock_code") or "")
    day = str(args.get("end") or args.get("trade_date") or "20261217")
    if os.environ.get("FAKE_MCP_MINUTE60_TOP_MISSING_CODE") == code:
        readiness = {
            "scope": "stock", "ready": False, "stock_code": code,
            "target_trade_date": args.get("trade_date"), "target_days": [day],
            "days": {day: {
                "trade_date": day, "bar_count": 0, "expected_bars": 4,
                "bar_times": [], "missing_bar_times": [], "complete_bars": False,
                "issues": ["day_missing"], "ready": False,
            }},
            "missing_days": [day], "incomplete_days": [],
            "suspended_no_row_days": [], "adjustment_pending": False,
        }
        return {
            "status": "ok", "tool": tool, "mode": "rows",
            "stock_code": code, "count": 0, "rows": [],
            "readiness": readiness, "metadata": readiness,
        }
    rows = _minute60_day_rows(day)
    for row in rows:
        row["stock_code"] = code
        row["source"] = "fake"
        row["adjustment_status"] = None
    day_info = {
        "trade_date": day, "bar_count": 4, "expected_bars": 4,
        "bar_times": ["10:30", "11:30", "14:00", "15:00"],
        "missing_bar_times": [], "complete_bars": True,
        "issues": [], "suspended_exempt": False, "ready": True,
    }
    readiness = {
        "scope": "stock", "ready": True, "stock_code": code,
        "target_trade_date": args.get("trade_date"), "target_days": [day],
        "days": {day: day_info}, "missing_days": [], "incomplete_days": {},
        "suspended_no_row_days": [], "adjustment_pending": False,
    }
    return {
        "status": "ok", "tool": tool, "mode": "rows", "stock_code": code,
        "count": len(rows), "rows": rows, "readiness": readiness,
        "metadata": readiness,
    }


def _dispatch(tool: str, args: dict) -> dict:
    trade_date = args.get("trade_date")
    if tool == "query_index_minute60":
        return _minute60_index_payload(tool, args)
    if tool == "query_minute60_qfq":
        return _minute60_stock_payload(tool, args)
    if tool == "query_snapshot":
        if args.get("aggregate"):
            return {
                "status": "ok",
                "tool": tool,
                "trade_date": trade_date,
                **{
                    k: v
                    for k, v in _aggregate_payload(trade_date or "", 20).items()
                    if k not in ("status", "tool", "trade_date")
                },
            }
        if args.get("order_by"):
            limit = int(args.get("limit") or 75)
            rows = _top_rows(limit)
            return {
                "status": "ok",
                "tool": tool,
                "params": args,
                "trade_date": trade_date,
                "count": len(rows),
                "rows": rows,
            }
        return SNAPSHOT_PAYLOAD
    if tool == "query_index_daily":
        end = os.environ.get("FAKE_MCP_INDEX_END") or args.get("end") or "20261014"
        index_code = str(args.get("index_code") or "")
        count = int(os.environ.get("FAKE_MCP_INDEX_COUNT") or 60)
        rows = _index_rows(end, index_code, count)
        if index_code == os.environ.get("FAKE_MCP_INDEX_OMIT_CODE"):
            rows = rows[:-1]  # 该指数当日行缺失（其余指数齐全）
        limit = args.get("limit")
        if isinstance(limit, int):
            rows = rows[-limit:]
        return {
            "status": "ok",
            "tool": tool,
            "index_code": index_code,
            "index_name": f"指数{index_code}",
            "count": len(rows),
            "rows": rows,
        }
    if tool == "query_board_data":
        table = args.get("table")
        if table == "market_indices":
            code = str(args.get("code") or "")
            indices_error = os.environ.get("FAKE_MCP_MARKET_INDICES_ERROR")
            if indices_error:
                return {
                    "status": "error",
                    "tool": tool,
                    "table": table,
                    "trade_date": trade_date,
                    "error": f"date_mismatch: {indices_error}",
                    "error_kind": "date_mismatch",
                }
            if os.environ.get("FAKE_MCP_MARKET_INDICES_EMPTY"):
                return {
                    "status": "ok",
                    "tool": tool,
                    "table": table,
                    "trade_date": trade_date,
                    "count": 0,
                    "rows": [],
                }
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": 1,
                "rows": [
                    {
                        "trade_date": trade_date,
                        "index_code": code,
                        "index_name": f"指数{code}",
                        "latest_price": 3000.0,
                        "change_percent": 0.5,
                        "amplitude": 1.2,
                        "volume_ratio": 1.1,
                        "amount": 400000.0,
                        "open": 2990.0,
                        "high": 3010.0,
                        "low": 2980.0,
                        "pre_close": 2985.0,
                    }
                ],
            }
        if table == "market_boards":
            rows = _board_rows(str(trade_date))
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": len(rows),
                "rows": rows,
            }
        if table == "zt_pool":
            rows = _zt_pool_rows(str(trade_date))
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": len(rows),
                "rows": rows,
            }
        if table == "strong_stocks":
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": 1,
                "rows": [{"trade_date": trade_date, "stock_code": "600001",
                          "reason": "60日新高"}],
            }
        if table == "lhb_basic":
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": 2,
                "rows": [
                    {"trade_date": trade_date, "stock_code": "600001",
                     "stock_name": "股票600001", "net_buy_amount": 1200.0,
                     "lhb_reason": "涨幅偏离值达7%"},
                    {"trade_date": trade_date, "stock_code": "600002",
                     "stock_name": "股票600002", "net_buy_amount": 800.0,
                     "lhb_reason": "换手率达20%"},
                ],
            }
        if table == "lhb_stock_statistic":
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": 1,
                "rows": [{"trade_date": trade_date, "stock_code": "600001",
                          "appear_count_3m": 5, "net_buy_3m": 3000.0}],
            }
        if table in ("lhb_yyb_capital", "lhb_yyb_most"):
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "count": 1,
                "rows": [{"trade_date": trade_date, "fetch_date": trade_date,
                          "seat_name": "机构专用",
                          "buy_amount": 5000.0, "net_buy_amount": 1000.0}],
            }
        if table == "sw_industry_class":
            code = str(args.get("code") or "")
            if code == FAILING_INDUSTRY_CODE:
                return {"status": "error", "tool": tool,
                        "error": "归属查询失败（测试注入）"}
            if not code or code.startswith(BSE_PREFIXES):
                return {
                    "status": "ok",
                    "tool": tool,
                    "table": table,
                    "trade_date": trade_date,
                    "count": 0,
                    "rows": [],
                }
            level1_code, level1_name, level2_code, level2_name = (
                POOL_INDUSTRY_BY_CODE.get(code)
                or NON_BANK_TOP_CODES.get(code)
                or ("480000", "银行", "480100", "银行Ⅱ")
            )
            return {
                "status": "ok",
                "tool": tool,
                "table": table,
                "trade_date": trade_date,
                "basis": "point_in_time",
                "count": 1,
                "rows": [
                    {
                        "stock_code": code,
                        "board_code": level2_code,
                        "effective_date": "20240101",
                        "level1_code": level1_code,
                        "level1_name": level1_name,
                        "level2_code": level2_code,
                        "level2_name": level2_name,
                    }
                ],
            }
        return {"status": "error", "tool": tool, "error": f"未知表: {table}"}
    if tool == "query_daily_qfq":
        code = str(args.get("stock_code") or "")
        end = args.get("end") or "20261014"
        if code == FAILING_CODE:
            return {"status": "error", "tool": tool, "error": "整窗含 adjustflag=3，不可用",
                    "error_kind": "mixed_adjustflag"}
        if code.startswith(BSE_PREFIXES):
            return {
                "status": "ok",
                "tool": tool,
                "params": {"stock_code": code},
                "price_basis": "qfq",
                "count": 0,
                "rows": [],
                "empty_kind": "outside_qfq_universe",
                "universe": {"included": False, "reason": "bse_excluded"},
                "note": "北交所代码在默认 qfq Universe 之外",
            }
        rows = []
        for row in _stock_bars(end, code):
            rows.append(
                {
                    **row,
                    "open": f"{row['open']:.10f}",
                    "high": f"{row['high']:.10f}",
                    "low": f"{row['low']:.10f}",
                    "close": f"{row['close']:.10f}",
                    "preclose": f"{row['open']:.10f}",
                    "price_basis": "qfq",
                    "value_origin": "upstream_qfq",
                    "qfq_anchor_date": row["trade_date"],
                }
            )
        return {
            "status": "ok",
            "tool": tool,
            "params": {"stock_code": code},
            "price_basis": "qfq",
            "count": len(rows),
            "rows": rows,
            "adjustment_pending": False,
            "pending_event_dates": [],
        }
    if tool == "query_amount_rank":
        limit = int(args.get("limit") or 75)
        stmt_date = str(trade_date or "")
        rows = _amount_rank_rows(stmt_date, limit)
        details = []
        for row in rows:
            code = str(row["stock_code"])
            try:
                bars = _stock_bars(stmt_date, code)
            except (ValueError, TypeError):
                bars = []
            last = bars[-1] if bars else {}
            details.append(
                {
                    **row,
                    "stock_name": f"股票{code}",
                    "latest_price": last.get("close"),
                    "change_percent": last.get("change_percent"),
                    "high": last.get("high"),
                    "low": last.get("low"),
                }
            )
        return {
            "status": "ok",
            "tool": tool,
            "params": args,
            "trade_date": trade_date,
            "amount_unit": "万元",
            "count": len(rows),
            "rows": rows,
            "details": details,
            "market_summary": _market_summary(stmt_date),
        }
    if tool == "query_collection_log":
        if os.environ.get("FAKE_MCP_MX_LEDGER_ERROR") and args.get("section") in (
            "consensus_forecast", "stock_fund_flow",
        ):
            return {
                "status": "error",
                "tool": tool,
                "params": args,
                "error": "台账查询失败（测试注入）",
                "error_kind": "query_failed",
            }
        rows = _ledger_rows()
        return {
            "status": "ok",
            "tool": tool,
            "params": args,
            "count": len(rows),
            "rows": rows,
        }
    if tool == "query_weekly_qfq":
        if args.get("aggregate"):
            return _weekly_breadth_payload(str(args.get("end") or "20261217"), args)
        code = str(args.get("stock_code") or "")
        if not code:
            return {
                "status": "error",
                "tool": tool,
                "error": "须指定 stock_code 或 aggregate='breadth'",
            }
        return _weekly_stock_payload(code, args)
    if tool == "query_overseas_daily":
        return _overseas_payload(args)
    if tool == "query_financials":
        code = str(args.get("stock_code") or "")
        if not code:
            return {"status": "error", "tool": tool, "error": "stock_code 必填"}
        return _financials_payload(code, args)
    if tool == "query_consensus_forecast":
        return _mx_consensus_payload(args)
    if tool == "query_stock_fund_flow":
        return _mx_stock_fund_flow_payload(args)
    return {"status": "ok", "tool": tool, "params": args, "count": 0, "rows": []}


def _respond(request_id, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}) + "\n")
    sys.stdout.flush()


def _tool_result(payload_text, is_error=False):
    result = {"content": [{"type": "text", "text": payload_text}]}
    if is_error:
        result["isError"] = True
    return result


def _log_call(entry: dict) -> None:
    log_path = os.environ.get("FAKE_MCP_CALL_LOG")
    if not log_path:
        return
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main():
    _log_call({"event": "session_start", "pid": os.getpid()})
    hang_tool = os.environ.get("FAKE_MCP_HANG_ON")
    iserror_tool = os.environ.get("FAKE_MCP_ISERROR_ON")
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        if method == "initialize":
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "method": "notifications/message",
                            "params": {"level": "info", "data": "fake ready"}}) + "\n"
            )
            _respond(message["id"], {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "serverInfo": {"name": "fake-qstock-mcp", "version": "0"},
            })
        elif method == "tools/call":
            name = message["params"].get("name")
            args = message["params"].get("arguments", {})
            _log_call({"event": "tools/call", "tool": name, "arguments": args})
            if hang_tool and name == hang_tool:
                time.sleep(30)  # 模拟挂起：不响应，等客户端超时
                continue
            if iserror_tool and name == iserror_tool:
                # 工具层 isError 且文本含"超时"：用于验证不被误判为挂起超时
                _respond(message["id"], _tool_result("上游超时：全部数据源失败", is_error=True))
                continue
            trade_date = args.get("trade_date")
            if trade_date == "error":
                _respond(message["id"], _tool_result("上游不可达：全部数据源失败", is_error=True))
            elif trade_date == "badjson":
                _respond(message["id"], _tool_result("not json"))
            else:
                payload = _dispatch(str(name), args)
                _respond(message["id"], _tool_result(json.dumps(payload)))
        # notifications/* 与其他方法不响应


if __name__ == "__main__":
    main()
