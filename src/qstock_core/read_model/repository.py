"""共享只读数据访问：各业务表的 SELECT 查询（issue #241）。

由 #241 对当时读写混合的落库模块（原 `repository.py`）按名拆分而来：这里只发 SELECT，
不写库、不建表、不提交事务；写路径留在入口侧（CLI 市场写入 / MCP 指定写例外）。
"""

import hashlib
import json
from datetime import timedelta, timezone
from qstock_core.utils.dates import add_days
from qstock_core.domain.fields import (
    BAR_FIELDS,
    CONSENSUS_FORECAST_FIELDS,
    FINANCIAL_STATEMENTS,
    LHB_STATISTIC_FIELDS,
    OVERSEAS_DAILY_FIELDS,
    SNAPSHOT_FIELDS,
    STOCK_FUND_FLOW_FIELDS,
)


def select_latest_qfq_trade_date(conn, stock_code: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(trade_date) FROM stock_daily_qfq WHERE stock_code=%s",
            (stock_code,),
        )
        row = cur.fetchone()[0]
    return str(row) if row is not None else None

def select_qfq_anchor_baseline(conn, stock_code: str) -> tuple[str | None, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT qfq_anchor_date, max(created_at) FROM stock_daily_qfq"
            " WHERE stock_code=%s AND qfq_anchor_date IS NOT NULL"
            " GROUP BY qfq_anchor_date ORDER BY qfq_anchor_date DESC LIMIT 1",
            (stock_code,),
        )
        row = cur.fetchone()
    if row is None:
        return None, None
    created_day = row[1].astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    return str(row[0]), created_day

_QFQ_BUSINESS_COLUMNS = (
    "trade_date", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turnover_rate", "tradestatus", "change_percent",
    "is_st", "source", "value_origin", "qfq_anchor_date", "adjustment_status",
)
_MINUTE60_BUSINESS_COLUMNS = (
    "trade_date", "bar_time", "open", "high", "low", "close", "preclose",
    "volume", "amount", "turnover_rate", "change_percent", "tradestatus",
    "is_st", "source",
)
# table → (columns, ORDER BY)；表名/列名为内部常量（#364 频率维度）
_QFQ_BUSINESS_SOURCES = {
    "d": ("stock_daily_qfq", _QFQ_BUSINESS_COLUMNS, "trade_date"),
    "w": ("stock_weekly_qfq", _QFQ_BUSINESS_COLUMNS, "trade_date"),
    "60": ("stock_minute60_raw", _MINUTE60_BUSINESS_COLUMNS, "trade_date, bar_time"),
}

def select_qfq_business_rows(
    conn, stock_code: str, start: str, end: str, *, frequency: str = "d"
) -> list[dict]:
    """读单票窗口内用于业务哈希的原始列（价格保持 Decimal）。

    `frequency` 选择表与列集（默认 `d`=stock_daily_qfq，#364 频率维度）：
    `60` 读 stock_minute60_raw 并按 (trade_date, bar_time) 排序；
    `w` 读 stock_weekly_qfq。未知频率抛 ValueError，不猜表。
    """
    try:
        table, columns, order_by = _QFQ_BUSINESS_SOURCES[frequency]
    except KeyError:
        raise ValueError(f"不支持的 qfq 业务表频率: {frequency!r}") from None
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(columns)} FROM {table}"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
            f" ORDER BY {order_by}",
            (stock_code, start, end),
        )
        return [dict(zip(columns, row)) for row in cur.fetchall()]


def select_minute60_qfq_rows(
    conn, stock_code: str, start: str, end: str
) -> list[dict]:
    """读单票窗口内 `stock_minute60_qfq` 的业务哈希列（#451：上游 qfq 初始化回读核验）。

    列集与 `frequency="60"` 的 raw 业务哈希列同构（不含 value_origin/qfq_anchor_date/
    adjustment_status），使 `business_hash(rows, "60")` 可直接用于读回比对。
    """
    columns = _MINUTE60_BUSINESS_COLUMNS
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(columns)} FROM stock_minute60_qfq"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, bar_time",
            (stock_code, start, end),
        )
        return [dict(zip(columns, row)) for row in cur.fetchall()]

def select_qfq_commit(
    conn, run_id: str, stock_code: str, *, frequency: str = "d"
) -> dict | None:
    """读提交台账；`frequency` 过滤同一 run 内的频率维度（默认 d）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT run_id, stock_code, frequency, target_hash, pre_hash, rows,"
            " first_date, last_date, anchor_date, window_start, window_end,"
            " committed_at"
            " FROM qfq_backfill_commit"
            " WHERE run_id=%s AND stock_code=%s AND frequency=%s",
            (run_id, stock_code, frequency),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return dict(zip(
        (
            "run_id", "stock_code", "frequency", "target_hash", "pre_hash",
            "rows", "first_date", "last_date", "anchor_date", "window_start",
            "window_end", "committed_at",
        ),
        row,
    ))

def select_qfq_mixed_window(
    conn, stock_code: str, start: str, end: str
) -> dict | None:
    """返回相交的混合提交窗口；无提交元数据时标 window_unverified，不伪造窗口。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.window_start, c.window_end FROM qfq_backfill_commit c"
            " JOIN stock_daily_qfq q ON q.stock_code=c.stock_code"
            " AND q.trade_date BETWEEN c.window_start AND c.window_end"
            " AND q.adjustflag=3"
            " WHERE c.stock_code=%s AND c.window_start IS NOT NULL"
            " AND c.window_end IS NOT NULL"
            " AND c.window_start <= %s AND c.window_end >= %s"
            " ORDER BY c.window_start, c.window_end LIMIT 1",
            (stock_code, end, start),
        )
        row = cur.fetchone()
    if row is None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM stock_daily_qfq"
                " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
                " AND adjustflag=3 LIMIT 1",
                (stock_code, start, end),
            )
            if cur.fetchone() is None:
                return None
        return {"start": None, "end": None, "window_unverified": True}
    return {"start": row[0], "end": row[1]}

def select_daily_qfq(
    conn, stock_code: str, start: str, end: str
) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, open, high, low, close, preclose, volume, amount,"
            " adjustflag, turnover_rate, tradestatus, change_percent, is_st,"
            " source, value_origin, qfq_anchor_date, adjustment_status"
            " FROM stock_daily_qfq"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date",
            (stock_code, start, end),
        )
        raw_rows = cur.fetchall()
    rows = []
    for values in raw_rows:
        row = dict(zip(
            (
                "trade_date", "open", "high", "low", "close", "preclose",
                "volume", "amount", "adjustflag", "turnover_rate", "tradestatus",
                "change_percent", "isST", "source", "value_origin",
                "qfq_anchor_date", "adjustment_status",
            ),
            values,
        ))
        for field in ("open", "high", "low", "close", "preclose"):
            row[field] = format(row[field], "f") if row[field] is not None else None
        row.update(
            amplitude=None,
            change_amount=None,
            price_basis="qfq",
        )
        rows.append(row)
    return rows

_AMOUNT_RANK_COLS = ("stock_code", "amount")

def select_amount_rank(conn, trade_date: str, limit: int) -> list[dict]:
    """按日全市场成交额降序前 N（issue #294 票 A）：纯读 `stock_daily_qfq` 单日截面。

    `amount` 为 NULL 的行（停牌/缺额）整行剔除；同额按 `stock_code` 升序决胜，
    使同日重排结果确定、可跨日复算（30 日上榜次数依赖同一排序）。只发 SELECT，
    名次由调用方按返回行序编号，`amount` 单位万元（ADR 0006）。
    """
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(_AMOUNT_RANK_COLS)} FROM stock_daily_qfq"
            " WHERE trade_date=%s AND amount IS NOT NULL"
            " ORDER BY amount DESC, stock_code ASC LIMIT %s",
            (trade_date, limit),
        )
        return [
            dict(zip(_AMOUNT_RANK_COLS, row)) for row in cur.fetchall()
        ]

# 全市场日线聚合口径（#433 / ADR 0035 §2）：`stock_daily_qfq` 当日全市场，排除北交所
# （4/8/9 开头，与 qfq 默认 Universe 及快照分市场口径一致）。
_NOT_BSE_SQL = (
    " stock_code NOT LIKE '4%%' AND stock_code NOT LIKE '8%%'"
    " AND stock_code NOT LIKE '9%%'"
)

_AMOUNT_RANK_DETAIL_COLS = (
    "stock_code", "stock_name", "amount", "close", "change_percent", "high", "low",
)

def select_amount_rank_detailed(
    conn, trade_date: str, limit: int
) -> list[dict]:
    """成交额前 N 的展示明细（issue #433）：保持 `select_amount_rank` 排序不变，
    通过 `stock_list` 左连接补名称，并带当日 `stock_daily_qfq` 的收盘/涨跌幅/极值。
    价格/涨跌幅仅作报告展示与 CLV 辅助，金额单位万元（ADR 0006）。"""
    with conn.cursor() as cur:
        # MCP 受限角色不授予 stock_list 读权（ADR 0022 只读白名单）；仅在有权限时
        # 连接补名称，无权限则返回 NULL 名称而不触发权限错误（价格/涨跌幅仍来自
        # stock_daily_qfq，不依赖 snapshot）。
        can_name = False
        cur.execute(
            "SELECT to_regclass('public.stock_list') IS NOT NULL"
        )
        stock_list_exists = bool(cur.fetchone()[0])
        if stock_list_exists:
            cur.execute(
                "SELECT has_table_privilege(current_user,"
                " 'public.stock_list', 'SELECT')"
            )
            can_name = bool(cur.fetchone()[0])
        name_expr = "s.stock_name" if can_name else "NULL::text"
        join_sql = (
            " LEFT JOIN stock_list s ON s.stock_code = d.stock_code"
            if can_name else ""
        )
        cur.execute(
            f"SELECT d.stock_code, {name_expr}, d.amount, d.close,"
            f" d.change_percent, d.high, d.low"
            f" FROM stock_daily_qfq d{join_sql}"
            f" WHERE d.trade_date=%s AND d.amount IS NOT NULL"
            f" ORDER BY d.amount DESC, d.stock_code ASC LIMIT %s",
            (trade_date, limit),
        )
        rows = []
        for row in cur.fetchall():
            item = dict(zip(_AMOUNT_RANK_DETAIL_COLS, row))
            for key in ("amount", "close", "change_percent", "high", "low"):
                value = item.get(key)
                item[key] = None if value is None else float(value)
            rows.append(item)
        return rows

_MARKET_SUMMARY_SQL = (
    "SELECT count(*),"
    " count(*) FILTER (WHERE change_percent > 0),"
    " count(*) FILTER (WHERE change_percent < 0),"
    " count(*) FILTER (WHERE change_percent = 0),"
    " count(*) FILTER (WHERE change_percent IS NULL),"
    " avg(change_percent) FILTER (WHERE change_percent IS NOT NULL),"
    " sum(amount) FILTER (WHERE amount IS NOT NULL)"
    " FROM stock_daily_qfq WHERE trade_date=%s AND" + _NOT_BSE_SQL
)

def _select_disclosure_codes(conn, trade_date: str, where: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT DISTINCT stock_code FROM stock_daily_qfq"
            f" WHERE trade_date=%s AND {where} AND" + _NOT_BSE_SQL +
            " ORDER BY stock_code",
            (trade_date,),
        )
        return [str(row[0]) for row in cur.fetchall()]

def select_market_daily_summary(conn, trade_date: str) -> dict:
    """`stock_daily_qfq` 当日全市场（排除北交所）聚合（#433 / ADR 0035 §2）。

    up/down/flat 按 `change_percent` 符号判定；`change_percent IS NULL`（停牌/缺值）
    单列 no_change，保证 total_rows = up+down+flat+no_change；等权收益 =
    `avg(change_percent)`（百分数值平均）；成交额合计为万元（ADR 0006）。同时披露
    同日同 Universe 的 pending（adjustment_status 非空）与混合隔离（adjustflag=3）
    代码清单，不绕过既有披露口径。
    """
    with conn.cursor() as cur:
        cur.execute(_MARKET_SUMMARY_SQL, (trade_date,))
        row = cur.fetchone()
    total, up, down, flat, no_change, avg_pct, amount_total = row
    pending_codes = _select_disclosure_codes(
        conn, trade_date, "adjustment_status IS NOT NULL"
    )
    quarantined_codes = _select_disclosure_codes(
        conn, trade_date, "adjustflag = 3"
    )
    return {
        "trade_date": trade_date,
        "basis": "stock_daily_qfq 当日全市场（排除北交所）change_percent/amount 聚合",
        "excludes_bse": True,
        "total_rows": int(total or 0),
        "up": int(up or 0),
        "down": int(down or 0),
        "flat": int(flat or 0),
        "no_change": int(no_change or 0),
        "equal_weight_return_pct": (
            None if avg_pct is None else round(float(avg_pct), 4)
        ),
        "amount_total": 0.0 if amount_total is None else float(amount_total),
        "amount_unit": "万元",
        "pending_count": len(pending_codes),
        "pending_codes": pending_codes,
        "quarantined_count": len(quarantined_codes),
        "quarantined_codes": quarantined_codes,
    }

def select_qfq_pending_rows(conn, stock_code: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, adjustment_status FROM stock_daily_qfq"
            " WHERE stock_code=%s AND adjustment_status IS NOT NULL"
            " ORDER BY trade_date",
            (stock_code,),
        )
        return [
            {"event_date": row[0], "reason": row[1]}
            for row in cur.fetchall()
        ]

def select_all_qfq_pending(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, trade_date, adjustment_status FROM stock_daily_qfq"
            " WHERE adjustment_status IS NOT NULL"
            " ORDER BY stock_code, trade_date"
        )
        return [
            {"stock_code": row[0], "event_date": row[1], "reason": row[2]}
            for row in cur.fetchall()
        ]

def select_daily_raw_fixed(
    conn, stock_code: str, start: str, end: str
) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, open, high, low, close, preclose, volume, amount,"
            " amplitude, change_percent, change_amount, turnover_rate, tradestatus, source"
            " FROM stock_daily_raw"
            " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date",
            (stock_code, start, end),
        )
        raw_rows = cur.fetchall()
    rows = []
    for values in raw_rows:
        row = dict(zip(
            (
                "trade_date", "open", "high", "low", "close", "preclose",
                "volume", "amount", "amplitude", "change_percent", "change_amount",
                "turnover_rate", "tradestatus", "source",
            ),
            values,
        ))
        row.update(
            adjustflag=3,
            isST=None,
            price_basis="raw",
        )
        rows.append(row)
    return rows

_SELECT_SNAPSHOT_SQL = """
SELECT trade_date, {cols}, source FROM market_snapshot
{{where}}
{{order}}
""".format(cols=", ".join(SNAPSHOT_FIELDS))

# 排序取前 N（issue #48）的 order_by 白名单：列名只来自内部常量，不接外部输入
SNAPSHOT_ORDER_COLUMNS = ("trade_date",) + SNAPSHOT_FIELDS

# 分市场口径（沪/深/北）按代码前缀判定，与 is_bse_code 同例：4/8/9 开头为北交所，
# 6 开头为沪市，其余（0/3）归深市；%% 为 psycopg2 占位符转义
_SNAPSHOT_MARKET_CASE = (
    "CASE WHEN stock_code LIKE '6%%' THEN 'sh'"
    " WHEN stock_code LIKE '4%%' OR stock_code LIKE '8%%' OR stock_code LIKE '9%%'"
    " THEN 'bj' ELSE 'sz' END"
)

def select_snapshot(
    conn,
    trade_date: str | None = None,
    stock_code: str | None = None,
    order_by: str | None = None,
    order: str = "desc",
    limit: int | None = None,
) -> list[dict]:
    """按日期/代码过滤查询快照；两者都为 None 时返回全表（慎用）。

    order_by（白名单列）+ limit 为排序取前 N（issue #48），排序与限量下推
    到数据库；order_by 缺省时按 stock_code 升序（原行为），此时 limit 单独
    生效（按代码序截断）。NULL 值恒排末尾。order_by 不配 limit 会退化为
    排序后全表（大结果通道），属调用方契约错误，直接 ValueError。
    """
    where: list[str] = []
    args: list = []
    if trade_date is not None:
        where.append("trade_date = %s")
        args.append(trade_date)
    if stock_code is not None:
        where.append("stock_code = %s")
        args.append(stock_code)
    if order_by is not None:
        if order_by not in SNAPSHOT_ORDER_COLUMNS:
            raise ValueError(f"未知快照排序列: {order_by}")
        if limit is None:
            raise ValueError(f"order_by 须配合 limit（排序取前 N）: {order_by}")
        direction = "ASC" if order == "asc" else "DESC"
        order_sql = f"ORDER BY {order_by} {direction} NULLS LAST, stock_code"
    else:
        order_sql = "ORDER BY stock_code"
    sql = _SELECT_SNAPSHOT_SQL.format(
        where="WHERE " + " AND ".join(where) if where else "",
        order=order_sql,
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [
            dict(zip(("trade_date",) + SNAPSHOT_FIELDS + ("source",), row))
            for row in cur.fetchall()
        ]

# 涨跌判定（issue #48；issue #116 zdf 回退）：有昨收按 最新价 vs 昨收；
# 昨收缺失（腾讯 rank 榜单行不带 pre_close）改由 change_percent（上游 zdf）
# 判定——>0 涨、<0 跌、=0 平；最新价缺失、或昨收与涨跌幅双双缺失（无法判定）
# 计入 no_price 桶。up + down + flat + no_price = 过滤后总行数不变。
_SNAPSHOT_AGGREGATE_SQL = """
SELECT {market} AS market,
    count(*) FILTER (WHERE latest_price > pre_close
        OR (pre_close IS NULL AND latest_price IS NOT NULL AND change_percent > 0)) AS up,
    count(*) FILTER (WHERE latest_price < pre_close
        OR (pre_close IS NULL AND latest_price IS NOT NULL AND change_percent < 0)) AS down,
    count(*) FILTER (WHERE latest_price = pre_close
        OR (pre_close IS NULL AND latest_price IS NOT NULL AND change_percent = 0)) AS flat,
    count(*) FILTER (WHERE latest_price IS NULL
        OR (pre_close IS NULL AND change_percent IS NULL)) AS no_price,
    sum(amount) AS total_amount
FROM market_snapshot
{{where}}
GROUP BY {market}
""".format(market=_SNAPSHOT_MARKET_CASE)

_MARKETS = ("sh", "sz", "bj")

def select_snapshot_aggregate(
    conn,
    trade_date: str | None = None,
    stock_code: str | None = None,
) -> dict:
    """快照聚合（issue #48）下推到数据库：涨跌家数与成交额合计，全市场 + 分市场。

    上涨/下跌/平盘按最新价 vs 昨收判定；昨收缺失（腾讯 rank 榜单行）改由
    change_percent（上游 zdf）判定（issue #116）；最新价缺失、或昨收与涨跌幅
    双双缺失的行（停牌等）计入 no_price 桶，
    up + down + flat + no_price = 过滤后总行数（total 与 by_market 同口径），
    调用方无需假设三桶之和即全部家数。成交额合计为库内万元口径
    （ADR 0006）。无行时各项为 0 / 0.0。
    返回 {"breadth": {"total", "by_market"}, "amount": {"total_amount", "by_market"}}，
    by_market 恒含 sh/sz/bj 三键。
    """
    where, args = [], []
    if trade_date is not None:
        where.append("trade_date = %s")
        args.append(trade_date)
    if stock_code is not None:
        where.append("stock_code = %s")
        args.append(stock_code)
    sql = _SNAPSHOT_AGGREGATE_SQL.format(
        where="WHERE " + " AND ".join(where) if where else ""
    )
    with conn.cursor() as cur:
        cur.execute(sql, args)
        grouped = {
            row[0]: {
                "up": row[1], "down": row[2], "flat": row[3],
                "no_price": row[4], "amount": row[5],
            }
            for row in cur.fetchall()
        }
    zero = {"up": 0, "down": 0, "flat": 0, "no_price": 0}
    breadth_by_market = {
        m: {k: grouped.get(m, {}).get(k, 0) for k in zero} for m in _MARKETS
    }
    amount_by_market = {
        m: float(grouped[m]["amount"]) if m in grouped else 0.0 for m in _MARKETS
    }
    return {
        "breadth": {
            "total": {k: sum(v[k] for v in breadth_by_market.values()) for k in zero},
            "by_market": breadth_by_market,
        },
        "amount": {
            "total_amount": sum(amount_by_market.values()),
            "by_market": amount_by_market,
        },
    }

def select_latest_snapshot_date(conn) -> str | None:
    """库内最新快照交易日；无数据返回 None。"""
    with conn.cursor() as cur:
        cur.execute("SELECT max(trade_date) FROM market_snapshot")
        return cur.fetchone()[0]

def select_stock_codes(conn) -> list[str]:
    """股票清单全部代码（按代码排序），全量回溯的标的来源。"""
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code FROM stock_list ORDER BY stock_code")
        return [row[0] for row in cur.fetchall()]

def select_stock_list_snapshot(conn) -> dict:
    """当前股票清单的行数与规范内容哈希，供派生工件和切读验收共同绑定。"""
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code, stock_name, source FROM stock_list ORDER BY stock_code")
        rows = [[code, name, source] for code, name, source in cur.fetchall()]
    digest = hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {"rows": len(rows), "sha256": digest}

_INDEX_DAILY_QUERY_COLS = ("index_code",) + BAR_FIELDS + ("source",)

def select_index_daily(
    conn,
    index_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """按指数代码 + 日期范围（yyyymmdd 闭区间）查询 index_daily，升序返回。

    limit 取区间内最近 N 行（先倒序限量再翻转回升序），None 不限；
    start/end 缺省不对该端限界。内部列（id/created_at/updated_at）不返回。
    """
    where = ["index_code = %s"]
    args: list[str | int] = [index_code]
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    sql = (
        f"SELECT {', '.join(_INDEX_DAILY_QUERY_COLS)} FROM index_daily"
        f" WHERE {' AND '.join(where)} ORDER BY trade_date DESC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        rows = [dict(zip(_INDEX_DAILY_QUERY_COLS, row)) for row in cur.fetchall()]
    rows.reverse()
    return rows


_INDEX_MINUTE60_QUERY_COLS = (
    "index_code", "trade_date", "bar_time", "open", "high", "low", "close",
    "volume", "amount", "source",
)


def select_index_minute60(
    conn,
    index_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """按指数代码 + 日期区间查询 index_minute60，升序返回最近 limit 根。

    行键为 `bar_time` 规范 17 位；limit 先倒序限量再翻转回升序；内部列不返回。
    `amount` 可为 NULL（Tencent 无 amount，ADR 0039）。
    """
    where = ["index_code = %s"]
    args: list[str | int] = [index_code]
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    sql = (
        f"SELECT {', '.join(_INDEX_MINUTE60_QUERY_COLS)} FROM index_minute60"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY trade_date DESC, bar_time DESC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        rows = [
            dict(zip(_INDEX_MINUTE60_QUERY_COLS, row)) for row in cur.fetchall()
        ]
    rows.reverse()
    return rows


def select_index_minute60_days(
    conn,
    index_code: str,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, list[dict]]:
    """按交易日分组返回 index_minute60 行（用于就绪元数据/校验；升序）。"""
    rows = select_index_minute60(conn, index_code, start, end)
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row["trade_date"]), []).append(row)
    return grouped

_STOCK_MINUTE60_QFQ_QUERY_COLS = (
    "stock_code", "trade_date", "bar_time", "open", "high", "low", "close",
    "preclose", "volume", "amount", "adjustflag", "turnover_rate",
    "change_percent", "tradestatus", "is_st", "source", "value_origin",
    "qfq_anchor_date", "adjustment_status",
)
_STOCK_MINUTE60_QFQ_PRICE_FIELDS = ("open", "high", "low", "close", "preclose")


def select_stock_minute60_qfq_rows(
    conn,
    stock_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """逐股查询 stock_minute60_qfq，升序返回最近 limit 行（价格 10 位串）。"""
    where = ["stock_code = %s"]
    args: list[str | int] = [stock_code]
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    sql = (
        f"SELECT {', '.join(_STOCK_MINUTE60_QFQ_QUERY_COLS)} FROM stock_minute60_qfq"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY trade_date DESC, bar_time DESC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        raw_rows = cur.fetchall()
    rows = []
    for values in raw_rows:
        row = dict(zip(_STOCK_MINUTE60_QFQ_QUERY_COLS, values))
        for field in _STOCK_MINUTE60_QFQ_PRICE_FIELDS:
            row[field] = format(row[field], "f") if row[field] is not None else None
        rows.append(row)
    rows.reverse()
    return rows


def select_lhb_statistic(conn, trade_date: str) -> list[dict]:
    """读某日 statistic 自算快照（`lhb --check` 对拍的库内侧；纯读）。"""
    cols = ("trade_date",) + LHB_STATISTIC_FIELDS
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(cols)} FROM lhb_stock_statistic"
            " WHERE trade_date = %s ORDER BY stock_code",
            (trade_date,),
        )
        return [dict(zip(cols, row)) for row in cur.fetchall()]

def select_complete_lhb_detail_parent_keys(conn, trade_date: str) -> set[tuple[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d.stock_code, b.lhb_reason"
            " FROM lhb_stock_detail AS d"
            " JOIN lhb_basic AS b ON b.id = d.lhb_basic_id"
            " WHERE d.trade_date = %s"
            " GROUP BY d.stock_code, b.lhb_reason"
            " HAVING COUNT(*) FILTER (WHERE d.seat_type = 'buy') > 0"
            " AND COUNT(*) FILTER (WHERE d.seat_type = 'sell') > 0",
            (trade_date,),
        )
        return set(cur.fetchall())

SW_CLASS_SOURCE_SYSTEM = "sw"

_INTERNAL_COLS = ("id", "created_at", "updated_at")

def select_latest_board_date(conn, table: str, date_col: str) -> str | None:
    """库内该表最新日期；无数据返回 None。"""
    with conn.cursor() as cur:
        cur.execute(f"SELECT max({date_col}) FROM {table}")
        return cur.fetchone()[0]

def select_board_rows(
    conn,
    table: str,
    date_col: str,
    code_col: str,
    date: str,
    code: str | None = None,
) -> list[dict]:
    """按日期/代码过滤查询盘面表；内部列（id/created_at/updated_at）不返回。"""
    where, args = [f"{date_col} = %s"], [date]
    if code is not None:
        where.append(f"{code_col} = %s")
        args.append(code)
    sql = f"SELECT * FROM {table} WHERE {' AND '.join(where)} ORDER BY {code_col}"
    with conn.cursor() as cur:
        cur.execute(sql, args)
        cols = [d.name for d in cur.description]
        return [
            {k: v for k, v in zip(cols, row) if k not in _INTERNAL_COLS}
            for row in cur.fetchall()
        ]

# 申万成分字典 point-in-time 归属（issue #256）：每股在 as_of 当日生效的最新一行
# （effective_date <= as_of 取最大），一级 = 行业码前 2 位 + '0000'、二级 = 前 4 位
# + '00'（与 derived_replay 自算聚合同一口径）；名称取自 sw_industry_meta，缺码为
# NULL 不伪造。只读 'sw' 体系，'em' 留档行不参与（概念维度已退役 #119）。
_SW_CLASS_AS_OF_SQL = """
WITH pit AS (
    SELECT DISTINCT ON (stock_code) stock_code, board_code, effective_date
    FROM sw_industry_class
    WHERE source_system = %s AND effective_date <= to_date(%s, 'YYYYMMDD')
    {code_filter}
    -- 同股同生效日多 board_code（业务键允许）时以 board_code 降序定序，保证结果确定
    ORDER BY stock_code, effective_date DESC, board_code DESC
)
SELECT p.stock_code,
       p.board_code,
       to_char(p.effective_date, 'YYYYMMDD') AS effective_date,
       substr(p.board_code, 1, 2) || '0000' AS level1_code,
       m1.name AS level1_name,
       substr(p.board_code, 1, 4) || '00' AS level2_code,
       m2.name AS level2_name
FROM pit p
LEFT JOIN sw_industry_meta m1
    ON m1.industry_code = substr(p.board_code, 1, 2) || '0000'
LEFT JOIN sw_industry_meta m2
    ON m2.industry_code = substr(p.board_code, 1, 4) || '00'
ORDER BY p.stock_code
"""

def select_sw_industry_class_as_of(
    conn, as_of: str, stock_code: str | None = None
) -> list[dict]:
    """按 as_of（yyyymmdd）取每股申万 point-in-time 归属；只读 'sw' 体系。"""
    code_filter, args = "", [SW_CLASS_SOURCE_SYSTEM, as_of]
    if stock_code is not None:
        code_filter = "AND stock_code = %s"
        args.append(stock_code)
    sql = _SW_CLASS_AS_OF_SQL.format(code_filter=code_filter)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

_CONCLUSION_COLS = ("subject_type", "subject_code", "trade_date", "conclusion_type", "payload")

def select_conclusions(
    conn,
    subject_type: str | None = None,
    subject_code: str | None = None,
    trade_date: str | None = None,
    conclusion_type: str | None = None,
) -> list[dict]:
    """按主体/日期/结论类型过滤查询；全为 None 时返回全表（慎用）。内部列不返回。"""
    filters = {
        "subject_type": subject_type,
        "subject_code": subject_code,
        "trade_date": trade_date,
        "conclusion_type": conclusion_type,
    }
    where = [f"{col} = %s" for col, val in filters.items() if val is not None]
    args = [val for val in filters.values() if val is not None]
    sql = (
        f"SELECT {', '.join(_CONCLUSION_COLS)} FROM conclusions"
        + (" WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY trade_date, subject_code, conclusion_type"
    )
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [dict(zip(_CONCLUSION_COLS, row)) for row in cur.fetchall()]

# 业务唯一键 (news_code, subject_type, subject_code) 在 schema 层钉死
# （sql/011_news_items.sql）。inserted/updated 判定用写入前预查业务键，
# 不用 xmax 内部列（conclusions 先例）。
NEWS_COLS = (
    "news_code", "subject_type", "subject_code", "information_type",
    "title", "content", "publish_time", "source", "url", "author",
    "ins_name", "rating", "raw",
)

# 查询不返回内部列（id/fetched_at）与 raw 原文（select_conclusions 不返回
# 内部列的同先例）；publish_time 序列化为 ISO 字符串，保证输出 JSON 安全
_NEWS_QUERY_COLS = tuple(c for c in NEWS_COLS if c != "raw")

def _day_start_plus8(yyyymmdd: str) -> str:
    """yyyymmdd → 东八区当日 00:00 的 timestamptz 字面量（与落库时区一致）。"""
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]} 00:00:00+08"

def select_news_items(
    conn,
    subject_type: str | None = None,
    subject_code: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """按 subject + 发布时间范围查资讯：发布时间倒序（news_code 决胜），可限量。

    start/end 为 yyyymmdd 闭区间（按东八区整日计：start 含当日 00:00 起，
    end 含当日 23:59 止）；subject 与时间范围全缺省返回全表（建议带 limit）。
    """
    where: list[str] = []
    args: list = []
    if subject_type is not None:
        where.append("subject_type = %s")
        args.append(subject_type)
    if subject_code is not None:
        where.append("subject_code = %s")
        args.append(subject_code)
    if start is not None:
        where.append("publish_time >= %s::timestamptz")
        args.append(_day_start_plus8(start))
    if end is not None:
        where.append("publish_time < %s::timestamptz")
        args.append(_day_start_plus8(add_days(end, 1)))
    sql = f"SELECT {', '.join(_NEWS_QUERY_COLS)} FROM news_items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY publish_time DESC, news_code"
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        rows = [dict(zip(_NEWS_QUERY_COLS, row)) for row in cur.fetchall()]
    for row in rows:
        row["publish_time"] = row["publish_time"].isoformat()
    return rows

def select_sw_dict_as_of(conn) -> str | None:
    """sw 成分字典 max effective_date（yyyymmdd）；无行返回 None。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(effective_date) FROM sw_industry_class"
            " WHERE source_system = 'sw'"
        )
        d = cur.fetchone()[0]
        return d.strftime("%Y%m%d") if d is not None else None


# 可查询的盘面表 → (日期列, 代码列)；表名/列名为内部常量。lhb_stock_detail 无业务
# 唯一键（忠于 appdb），仅随父表存在，供查询。sw_industry_class 为成分字典
# （issue #256）：日期列 effective_date 是生效日而非快照日，查询走 point-in-time
# 分支（effective_date <= trade_date 取每股最新），不走本表的等值日期查询。
SW_INDUSTRY_CLASS_TABLE = "sw_industry_class"


# auction_snapshot（issue #340）：日期列 trade_date、代码列 thscode（值带交易所后缀，
# 如 600519.SH）；只读面，写方仍是 `qstock-scheduler close` / `auction-snapshot`。
BOARD_QUERY_TABLES: dict[str, tuple[str, str]] = {
    "market_indices": ("trade_date", "index_code"),
    "market_boards": ("trade_date", "board_name"),
    "sw_board_valuation": ("trade_date", "board_code"),
    "zt_pool": ("trade_date", "stock_code"),
    "auction_snapshot": ("trade_date", "thscode"),
    # auction_opportunity（issue #341）：日期列 trade_date、代码列 thscode（值带交易所
    # 后缀）；只读面，写方仍是 `qstock-scheduler auction-opportunity` / `close`。
    "auction_opportunity": ("trade_date", "thscode"),
    "strong_stocks": ("trade_date", "stock_code"),
    "lhb_basic": ("trade_date", "stock_code"),
    "lhb_stock_detail": ("trade_date", "stock_code"),
    "lhb_stock_statistic": ("trade_date", "stock_code"),
    "lhb_yyb_capital": ("trade_date", "seat_name"),
    "lhb_yyb_most": ("trade_date", "seat_name"),
    SW_INDUSTRY_CLASS_TABLE: ("effective_date", "stock_code"),
}


def select_financial_statement_rows(
    conn, statement: str, thscode: str
) -> list[dict]:
    """三大报表按 `(thscode)` 读全部行（issue #434）：纯读，不补抓。

    `statement` 取 `FINANCIAL_STATEMENTS` 的键（income/balance/cash_flow）；
    返回该票的所有 `report_period` × `report_type` 行（按报告期、类型升序），
    字段集逐字照上游科目名（含元信息列），单季差分/去重/PIT 过滤由调用方做。
    """
    table, fields = FINANCIAL_STATEMENTS[statement]
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(fields)} FROM {table}"
            " WHERE thscode = %s ORDER BY report_period, report_type",
            (thscode,),
        )
        return [dict(zip(fields, row)) for row in cur.fetchall()]


# ------------------------------------------------------------------ 周线读面（#434）

_WEEKLY_QFQ_COLUMNS = (
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "preclose",
    "volume",
    "amount",
    "adjustflag",
    "turnover_rate",
    "change_percent",
    "tradestatus",
    "is_st",
    "source",
    "value_origin",
    "qfq_anchor_date",
    "adjustment_status",
)
_WEEKLY_PRICE_FIELDS = ("open", "high", "low", "close", "preclose")
# 规范周末日的最小当周行数（ADR 0035 §5）：ISO 周内行数 ≥ 1000 的最后一个交易日
WEEKLY_CANONICAL_MIN_ROWS = 1000


def select_weekly_qfq_rows(
    conn,
    stock_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """单票周线行（issue #434）：按日期闭区间过滤，升序返回最近 limit 行。

    价格列保持 10 位小数字符串（与 `select_daily_qfq` 同形），其余列原值。
    """
    where = ["stock_code = %s"]
    args: list = [stock_code]
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    sql = (
        f"SELECT {', '.join(_WEEKLY_QFQ_COLUMNS)} FROM stock_weekly_qfq"
        f" WHERE {' AND '.join(where)} ORDER BY trade_date DESC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        raw_rows = cur.fetchall()
    rows = []
    for values in raw_rows:
        row = dict(zip(_WEEKLY_QFQ_COLUMNS, values))
        for field in _WEEKLY_PRICE_FIELDS:
            row[field] = format(row[field], "f") if row[field] is not None else None
        rows.append(row)
    rows.reverse()
    return rows


_WEEKLY_ISO_YEAR_SQL = "extract(isoyear FROM to_date(trade_date, 'YYYYMMDD'))::int"
_WEEKLY_ISO_WEEK_SQL = "extract(week FROM to_date(trade_date, 'YYYYMMDD'))::int"

_WEEKLY_BREADTH_SQL = f"""
WITH week_groups AS (
    SELECT {_WEEKLY_ISO_YEAR_SQL} AS iso_year,
           {_WEEKLY_ISO_WEEK_SQL} AS iso_week,
           max(trade_date) AS last_trade_date,
           count(*)::bigint AS week_rows
    FROM stock_weekly_qfq
    GROUP BY 1, 2
),
canonical AS (
    SELECT iso_year, iso_week, last_trade_date
    FROM week_groups
    WHERE week_rows >= %s
),
week_metrics AS (
    SELECT c.iso_year, c.iso_week, c.last_trade_date,
           count(*)::bigint AS sample_count,
           count(*) FILTER (WHERE w.change_percent > 0)::bigint AS up,
           count(*) FILTER (WHERE w.change_percent < 0)::bigint AS down,
           count(*) FILTER (WHERE w.change_percent = 0)::bigint AS flat,
           count(*) FILTER (WHERE w.change_percent IS NULL)::bigint
               AS no_change_percent,
           avg(w.change_percent) AS equal_weight_change_percent
    FROM canonical c
    JOIN stock_weekly_qfq w ON w.trade_date = c.last_trade_date
    GROUP BY c.iso_year, c.iso_week, c.last_trade_date
),
ratios AS (
    SELECT *,
           CASE WHEN up + down + flat > 0
                THEN up::double precision / (up + down + flat)
                ELSE NULL END AS up_ratio
    FROM week_metrics
),
ranked AS (
    SELECT *,
           percent_rank() OVER (ORDER BY up_ratio) AS up_ratio_pct_rank,
           percent_rank() OVER (ORDER BY equal_weight_change_percent)
               AS equal_weight_change_pct_rank
    FROM ratios
)
SELECT iso_year, iso_week, last_trade_date, sample_count, up, down, flat,
       no_change_percent, up_ratio, equal_weight_change_percent,
       up_ratio_pct_rank, equal_weight_change_pct_rank
FROM ranked
WHERE (%s::text IS NULL OR last_trade_date >= %s::text)
  AND (%s::text IS NULL OR last_trade_date <= %s::text)
ORDER BY last_trade_date
"""

_WEEKLY_EXCLUDED_WEEKS_SQL = f"""
SELECT {_WEEKLY_ISO_YEAR_SQL} AS iso_year,
       {_WEEKLY_ISO_WEEK_SQL} AS iso_week,
       max(trade_date) AS last_trade_date,
       count(*)::bigint AS week_rows
FROM stock_weekly_qfq
GROUP BY 1, 2
HAVING count(*) < %s
   AND (%s::text IS NULL OR max(trade_date) >= %s::text)
   AND (%s::text IS NULL OR max(trade_date) <= %s::text)
ORDER BY max(trade_date)
"""

_WEEKLY_BREADTH_COLUMNS = (
    "iso_year",
    "iso_week",
    "last_trade_date",
    "sample_count",
    "up",
    "down",
    "flat",
    "no_change_percent",
    "up_ratio",
    "equal_weight_change_percent",
    "up_ratio_pct_rank",
    "equal_weight_change_pct_rank",
)
_WEEKLY_EXCLUDED_COLUMNS = (
    "iso_year", "iso_week", "last_trade_date", "week_rows",
)


def select_weekly_breadth(
    conn,
    start: str | None = None,
    end: str | None = None,
    min_rows: int = WEEKLY_CANONICAL_MIN_ROWS,
) -> dict:
    """全市场周线广度服务端聚合（issue #434，ADR 0035 §5/§7）：不返回原始行。

    规范周末日 = ISO 周分组、当周行数 ≥ `min_rows` 的最后一个交易日；
    仅该交易日的行参与当周广度。分位 `percent_rank` 在**全部**规范周上计算
    （不受 start/end 截断影响），缺周不插值。返回 {"weeks": [...],
    "excluded_weeks": [...]}；excluded_weeks 为当周行数不足门槛的伪周
    （按各自最后交易日过滤在 start/end 内），只含元数据与行数。
    全市场周线分位聚合性能未实测（ADR 0035 §8 待验证），不写成已验证结论。
    """
    with conn.cursor() as cur:
        cur.execute(
            _WEEKLY_BREADTH_SQL,
            (min_rows, start, start, end, end),
        )
        weeks = [
            dict(zip(_WEEKLY_BREADTH_COLUMNS, row)) for row in cur.fetchall()
        ]
        cur.execute(
            _WEEKLY_EXCLUDED_WEEKS_SQL,
            (min_rows, start, start, end, end),
        )
        excluded = [
            dict(zip(_WEEKLY_EXCLUDED_COLUMNS, row)) for row in cur.fetchall()
        ]
    return {"weeks": weeks, "excluded_weeks": excluded}


# ------------------------------------------------------------------ 海外收盘读面（#440）

_OVERSEAS_DAILY_QUERY_COLUMNS = OVERSEAS_DAILY_FIELDS + ("fetched_at",)


def select_overseas_daily_rows(
    conn,
    codes,
    start: str | None = None,
    end: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """只读 `overseas_daily` 原始行（issue #440，ADR 0038）：纯 SELECT。

    `codes` 为已校验的白名单代码序列；`start`/`end` 为闭区间（yyyymmdd）；
    `limit` 取最近 limit 行（按 `trade_date DESC, instrument_code ASC` 选窗），
    返回时按要求的 `instrument_code ASC, trade_date ASC` 升序排列。只发 SELECT，
    不写库、不执行 DDL、不触发上游。
    """
    columns = ", ".join(_OVERSEAS_DAILY_QUERY_COLUMNS)
    where = ["instrument_code = ANY(%s)"]
    args: list = [list(codes)]
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    where_sql = " AND ".join(where)
    if limit is not None:
        sql = (
            f"SELECT {columns} FROM ("
            f"SELECT {columns} FROM overseas_daily WHERE {where_sql} "
            "ORDER BY trade_date DESC, instrument_code ASC LIMIT %s"
            f") recent ORDER BY instrument_code ASC, trade_date ASC"
        )
        args.append(limit)
    else:
        sql = (
            f"SELECT {columns} FROM overseas_daily WHERE {where_sql} "
            "ORDER BY instrument_code ASC, trade_date ASC"
        )
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [
            dict(zip(_OVERSEAS_DAILY_QUERY_COLUMNS, row))
            for row in cur.fetchall()
        ]


def select_overseas_latest_trade_date(
    conn,
    codes=None,
    start: str | None = None,
    end: str | None = None,
) -> str | None:
    """`overseas_daily` 最新交易日（yyyymmdd）（issue #440）：纯 SELECT。

    `codes` 缺省不过滤（全表/全部白名单）；可叠加日期闭区间，用于响应元数据
    `latest_trade_date` 与库内最新交易日证据比较。
    """
    where: list[str] = []
    args: list = []
    if codes is not None:
        where.append("instrument_code = ANY(%s)")
        args.append(list(codes))
    if start is not None:
        where.append("trade_date >= %s")
        args.append(start)
    if end is not None:
        where.append("trade_date <= %s")
        args.append(end)
    sql = "SELECT max(trade_date) FROM overseas_daily"
    if where:
        sql += " WHERE " + " AND ".join(where)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        value = cur.fetchone()[0]
    return str(value) if value is not None else None



# ------------------------------------------------------------------ 妙想窄池读面（#443 / T9，ADR 0037）

_CONSENSUS_FORECAST_QUERY_COLUMNS = CONSENSUS_FORECAST_FIELDS + ("fetched_at",)
_STOCK_FUND_FLOW_QUERY_COLUMNS = STOCK_FUND_FLOW_FIELDS + ("fetched_at",)


def select_consensus_forecast_rows(
    conn,
    stock_code: str | None = None,
    as_of_date: str | None = None,
    target_fiscal_year: int | None = None,
    limit: int | None = None,
) -> list[dict]:
    """只读 `consensus_forecast` 行（issue #443 / T9，ADR 0037）：纯 SELECT。

    - `as_of_date` 为 None 时按「每只股票库内最大 `as_of_date`」取该日全部
      `target_fiscal_year` 行（相关子查询按 `stock_code` 分组，先定最新 as_of
      再叠加 `target_fiscal_year` 过滤，不退回更旧 as_of 补行）。
    - 传 `as_of_date` 时严格等于该日。
    - 行序固定 `stock_code ASC, as_of_date ASC, target_fiscal_year ASC`；
      `limit` 在该序上截断。
    不写库、不执行 DDL、不触发 MX/上游。
    """
    columns = ", ".join(_CONSENSUS_FORECAST_QUERY_COLUMNS)
    where: list[str] = []
    args: list = []
    if stock_code is not None:
        where.append("c.stock_code = %s")
        args.append(stock_code)
    if as_of_date is not None:
        where.append("c.as_of_date = %s")
        args.append(as_of_date)
    else:
        where.append(
            "c.as_of_date = (SELECT max(c2.as_of_date) FROM consensus_forecast c2"
            " WHERE c2.stock_code = c.stock_code)"
        )
    if target_fiscal_year is not None:
        where.append("c.target_fiscal_year = %s")
        args.append(target_fiscal_year)
    sql = (
        f"SELECT {columns} FROM consensus_forecast c"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY c.stock_code ASC, c.as_of_date ASC, c.target_fiscal_year ASC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [
            dict(zip(_CONSENSUS_FORECAST_QUERY_COLUMNS, row))
            for row in cur.fetchall()
        ]


def select_latest_stock_fund_flow_date(conn) -> str | None:
    """`stock_fund_flow` 库内最新交易日（issue #443 / T9）：纯 SELECT。"""
    with conn.cursor() as cur:
        cur.execute("SELECT max(trade_date) FROM stock_fund_flow")
        value = cur.fetchone()[0]
    return str(value) if value is not None else None


def select_stock_fund_flow_rows(
    conn,
    trade_date: str | None = None,
    stock_code: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """只读 `stock_fund_flow` 行（issue #443 / T9，ADR 0037）：纯 SELECT。

    `trade_date` 为 None 时取库内最新 `trade_date` 截面（单日，不混日期）；
    行序固定 `trade_date ASC, stock_code ASC`，`limit` 在该序上截断。
    不写库、不执行 DDL、不触发 MX/上游。
    """
    columns = ", ".join(_STOCK_FUND_FLOW_QUERY_COLUMNS)
    where: list[str] = []
    args: list = []
    if trade_date is not None:
        where.append("trade_date = %s")
        args.append(trade_date)
    else:
        where.append(
            "trade_date = (SELECT max(trade_date) FROM stock_fund_flow)"
        )
    if stock_code is not None:
        where.append("stock_code = %s")
        args.append(stock_code)
    sql = (
        f"SELECT {columns} FROM stock_fund_flow"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY trade_date ASC, stock_code ASC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [
            dict(zip(_STOCK_FUND_FLOW_QUERY_COLUMNS, row))
            for row in cur.fetchall()
        ]
