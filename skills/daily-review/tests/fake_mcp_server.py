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
    ] + ([] if os.environ.get("FAKE_MCP_ZT_LEDGER_OFF") else _zt_window_ledger_rows())

def _dispatch(tool: str, args: dict) -> dict:
    trade_date = args.get("trade_date")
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
            level1_code, level1_name, level2_code, level2_name = POOL_INDUSTRY_BY_CODE.get(
                code, ("480000", "银行", "480100", "银行Ⅱ")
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
        rows = _ledger_rows()
        return {
            "status": "ok",
            "tool": tool,
            "params": args,
            "count": len(rows),
            "rows": rows,
        }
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
