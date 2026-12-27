"""CLI 市场数据落库：按业务键 upsert（issue #242，ADR 0022）。

market_snapshot 业务键 (trade_date, stock_code)；stock_list 主键 stock_code；
index_daily 业务键 (index_code, trade_date)；raw/qfq、盘面、lhb、申万、成分
字典等表见各段注释。每行记录实际来源 source；重复 upsert 幂等（不产生
重复行，更新为最新值）。

`conclusions` 与 `news_items` 的写入是 MCP 指定写例外，实现归
`qstock_mcp.repository`，不在本模块（两个入口包互不 import）。
"""

import logging
from decimal import Decimal

from psycopg2.extras import execute_values

from .adapters._num import _decimal
from qstock_core.domain.fields import (
    ABNORMAL_MONITOR_FIELDS,
    AUCTION_OPPORTUNITY_FIELDS,
    AUCTION_SNAPSHOT_FIELDS,
    BAR_FIELDS,
    BOARD_FIELDS,
    CONSENSUS_FORECAST_FIELDS,
    FINANCIAL_STATEMENTS,
    HOT_POOL_FIELDS,
    INDEX_FIELDS,
    IPO_CALENDAR_FIELDS,
    LHB_BASIC_FIELDS,
    LHB_DETAIL_FIELDS,
    LHB_YYB_CAPITAL_FIELDS,
    LHB_YYB_MOST_FIELDS,
    OVERSEAS_DAILY_FIELDS,
    SNAPSHOT_FIELDS,
    STOCK_FUND_FLOW_FIELDS,
    STOCK_NOTICE_FIELDS,
    STOCK_NOTICE_POOL_FIELDS,
    ZT_POOL_FIELDS,
)
from qstock_core.domain.fields import STRONG_FIELDS
from qstock_core.domain.overseas import OVERSEAS_ASSET_TYPES
from qstock_core.utils.dates import add_days

log = logging.getLogger(__name__)

def replace_daily_qfq(
    conn, stock_code: str, start: str, end: str, rows: list[dict], source: str
) -> int:
    anchor = max(row["trade_date"] for row in rows)
    try:
        with conn.cursor() as cur:
            count = replace_daily_qfq_rows(
                cur, stock_code, start, end, rows, source, anchor=anchor
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return count


def replace_daily_qfq_rows(
    cur,
    stock_code: str,
    start: str,
    end: str,
    rows: list[dict],
    source: str,
    *,
    anchor: str | None,
    value_origin: str = "upstream_qfq",
    adjustment_status: str | None = None,
) -> int:
    """在调用方事务内替换单票 [start,end] 的 qfq 初始化响应行；不提交。"""
    values = [
        [
            stock_code,
            row["trade_date"],
            _decimal(row.get("open")),
            _decimal(row.get("high")),
            _decimal(row.get("low")),
            _decimal(row.get("close")),
            _decimal(row.get("preclose")),
            row.get("volume"),
            row.get("amount"),
            row.get("adjustflag", 2),
            row.get("turnover_rate"),
            row.get("tradestatus"),
            row.get("change_percent"),
            row.get("isST"),
            source,
            value_origin,
            anchor,
            adjustment_status,
        ]
        for row in rows
    ]
    cur.execute(
        "DELETE FROM stock_daily_qfq"
        " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
        (stock_code, start, end),
    )
    execute_values(
        cur,
        "INSERT INTO stock_daily_qfq ("
        "stock_code, trade_date, open, high, low, close, preclose,"
        " volume, amount, adjustflag, turnover_rate, tradestatus,"
        " change_percent, is_st, source, value_origin, qfq_anchor_date,"
        " adjustment_status) VALUES %s",
        values,
    )
    return len(values)

def replace_minute60_raw_rows(
    cur,
    stock_code: str,
    start: str,
    end: str,
    rows: list[dict],
    source: str,
) -> int:
    """在调用方事务内替换单票 [start,end] 60 分钟 raw 事实行；不提交。

    落 `stock_minute60_raw`（业务键 stock_code/trade_date/bar_time，spec #354
    ADR 0030）：无 adjustflag/value_origin/qfq_anchor_date/adjustment_status
    列；停牌日上游存在 0 行或返回 bar（如 4 根全 0 行）双形态（#346 P8、#372 实测）：
    返回的 bar 原样落库、0 行无行，均不过滤；无来源列写 NULL（能力降级）。
    """
    values = [
        [
            stock_code,
            row["trade_date"],
            str(row["bar_time"]),
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("preclose"),
            row.get("volume"),
            row.get("amount"),
            row.get("turnover_rate"),
            row.get("change_percent"),
            row.get("tradestatus"),
            row.get("is_st", row.get("isST")),
            source,
        ]
        for row in rows
    ]
    cur.execute(
        "DELETE FROM stock_minute60_raw"
        " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
        (stock_code, start, end),
    )
    execute_values(
        cur,
        "INSERT INTO stock_minute60_raw ("
        "stock_code, trade_date, bar_time, open, high, low, close, preclose,"
        " volume, amount, turnover_rate, change_percent, tradestatus, is_st,"
        " source) VALUES %s",
        values,
    )
    return len(values)


def replace_minute60_qfq_rows(
    cur,
    stock_code: str,
    start: str,
    end: str,
    rows: list[dict],
    source: str,
    *,
    value_origin: str = "upstream_qfq",
    anchor: str | None = None,
) -> int:
    """在调用方事务内替换单票 [start,end] 60 分钟 qfq 读模型行；不提交。

    #451 口径：60 分钟 qfq 与日线同构，由上游 frequency=60、adjustflag=2 的完整
    响应初始化（value_origin='upstream_qfq'、逐行 adjustflag 原样——2026-12-27 起
    允许 2/3 混合、qfq_anchor_date=anchor、adjustment_status=NULL）；之后前向事件由
    minute60_qfq.sync_minute60_events 本地重锚（local_reanchor）。窗口整窗删除后重插，
    旧口径派生行随之替换。
    """
    values = [
        [
            stock_code,
            row["trade_date"],
            str(row["bar_time"]),
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("preclose"),
            row.get("volume"),
            row.get("amount"),
            int(row.get("adjustflag", 2)),
            row.get("turnover_rate"),
            row.get("change_percent"),
            row.get("tradestatus"),
            row.get("is_st", row.get("isST")),
            source,
            value_origin,
            anchor,
            row.get("adjustment_status"),
        ]
        for row in rows
    ]
    cur.execute(
        "DELETE FROM stock_minute60_qfq"
        " WHERE stock_code=%s AND trade_date BETWEEN %s AND %s",
        (stock_code, start, end),
    )
    if not values:
        return 0
    execute_values(
        cur,
        "INSERT INTO stock_minute60_qfq ("
        "stock_code, trade_date, bar_time, open, high, low, close, preclose,"
        " volume, amount, adjustflag, turnover_rate, change_percent,"
        " tradestatus, is_st, source, value_origin, qfq_anchor_date,"
        " adjustment_status) VALUES %s",
        values,
    )
    return len(values)


class QfqBackfillAfterProcessedEvent(ValueError):
    pass


def upsert_qfq_raw_identity(
    cur, stock_code: str, trade_date: str, *, allow_backfill: bool = False
) -> int:
    """在调用方事务内把当日 raw 恒等追加到 qfq 并继承当前统一锚；不提交。"""
    cur.execute(
        "SELECT max(trade_date) FROM stock_daily_qfq WHERE stock_code=%s",
        (stock_code,),
    )
    latest = cur.fetchone()[0]
    if latest is None:
        raise ValueError(f"{stock_code} 尚未完成 qfq 初始化")
    if trade_date < latest:
        cur.execute(
            "SELECT 1 FROM stock_daily_qfq WHERE stock_code=%s AND trade_date=%s",
            (stock_code, trade_date),
        )
        if cur.fetchone():
            return 0
        cur.execute(
            "SELECT min(ex_date) FROM stock_qfq_event"
            " WHERE stock_code=%s AND ex_date>%s",
            (stock_code, trade_date),
        )
        later_event = cur.fetchone()[0]
        if later_event is not None:
            raise QfqBackfillAfterProcessedEvent(
                f"qfq 历史缺行 {trade_date} 之后已处理事件 {later_event}，"
                "禁止直接补写 raw_identity"
            )
        if not allow_backfill:
            raise ValueError(f"qfq 追加日期 {trade_date} 早于已初始化尾日 {latest}")
    cur.execute(
        "SELECT max(qfq_anchor_date) FROM stock_daily_qfq WHERE stock_code=%s",
        (stock_code,),
    )
    anchor_row = cur.fetchone()
    anchor = anchor_row[0] if anchor_row else None
    cur.execute(
        "INSERT INTO stock_daily_qfq ("
        "stock_code, trade_date, open, high, low, close, preclose, volume, amount,"
        " adjustflag, turnover_rate, tradestatus, change_percent, is_st, source,"
        " value_origin, qfq_anchor_date, adjustment_status)"
        " SELECT stock_code, trade_date, open, high, low, close, preclose, volume,"
        " amount, 2, turnover_rate, tradestatus, change_percent, NULL, source,"
        " 'raw_identity', %s, NULL FROM stock_daily_raw"
        " WHERE stock_code=%s AND trade_date=%s"
        " ON CONFLICT (stock_code, trade_date) DO UPDATE SET"
        " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,"
        " close=EXCLUDED.close, preclose=EXCLUDED.preclose, volume=EXCLUDED.volume,"
        " amount=EXCLUDED.amount, adjustflag=2, turnover_rate=EXCLUDED.turnover_rate,"
        " tradestatus=EXCLUDED.tradestatus, change_percent=EXCLUDED.change_percent,"
        " is_st=NULL, source=EXCLUDED.source, value_origin='raw_identity',"
        " qfq_anchor_date=%s,"
        " adjustment_status=stock_daily_qfq.adjustment_status,"
        " updated_at=CURRENT_TIMESTAMP",
        (anchor, stock_code, trade_date, anchor),
    )
    return cur.rowcount


def set_qfq_adjustment_status(
    cur, stock_code: str, trade_date: str, status: str | None
) -> int:
    """在调用方事务内更新事件日复权状态；不提交。"""
    cur.execute(
        "UPDATE stock_daily_qfq SET"
        " adjustment_status=CASE"
        " WHEN adjustment_status='reanchor_pending' AND %s='factor_unverified'"
        " THEN adjustment_status ELSE %s END,"
        " updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s AND trade_date=%s",
        (status, status, stock_code, trade_date),
    )
    return cur.rowcount


def clear_qfq_pending(cur, stock_code: str) -> int:
    """在调用方事务内清除单票全部 qfq pending；不提交。"""
    cur.execute(
        "UPDATE stock_daily_qfq SET adjustment_status=NULL,"
        " updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s AND adjustment_status IS NOT NULL",
        (stock_code,),
    )
    return cur.rowcount


def reanchor_daily_qfq(
    cur,
    stock_code: str,
    ex_date: str,
    fore_latest: Decimal,
    event_factor: Decimal,
    source: str,
    apply_price: bool = True,
) -> tuple[bool, int]:
    """在调用方事务内登记一次 fore 事件并按需重锚，统一全股锚；不提交。"""
    cur.execute(
        "SELECT 1 FROM stock_qfq_event WHERE stock_code=%s AND ex_date=%s",
        (stock_code, ex_date),
    )
    if cur.fetchone() is not None:
        set_qfq_adjustment_status(cur, stock_code, ex_date, None)
        return False, 0
    reanchored = 0
    if apply_price and event_factor != 1:
        cur.execute(
            "UPDATE stock_daily_qfq SET"
            " open=round(open * %s, 10), high=round(high * %s, 10),"
            " low=round(low * %s, 10), close=round(close * %s, 10),"
            " preclose=round(preclose * %s, 10), value_origin='local_reanchor',"
            " qfq_anchor_date=%s, updated_at=CURRENT_TIMESTAMP"
            " WHERE stock_code=%s AND trade_date < %s",
            (
                event_factor, event_factor, event_factor, event_factor, event_factor,
                ex_date, stock_code, ex_date,
            ),
        )
        reanchored = cur.rowcount
    cur.execute(
        "INSERT INTO stock_qfq_event"
        " (stock_code, ex_date, fore_latest, event_factor, source)"
        " VALUES (%s, %s, %s, %s, %s)",
        (stock_code, ex_date, fore_latest, event_factor, source),
    )
    cur.execute(
        "UPDATE stock_daily_qfq SET qfq_anchor_date=%s, updated_at=CURRENT_TIMESTAMP"
        " WHERE stock_code=%s"
        " AND (qfq_anchor_date IS NULL OR qfq_anchor_date < %s)",
        (ex_date, stock_code, ex_date),
    )
    set_qfq_adjustment_status(cur, stock_code, ex_date, None)
    return True, reanchored


def insert_qfq_commit(
    cur,
    *,
    run_id: str,
    stock_code: str,
    frequency: str = "d",
    target_hash: str,
    pre_hash: str | None,
    rows: int,
    first_date: str,
    last_date: str,
    anchor_date: str | None,
    window_start: str,
    window_end: str,
) -> int:
    """同事务写 committing 台账；同 run/code/frequency 重复时保留首行。"""
    cur.execute(
        "INSERT INTO qfq_backfill_commit"
        " (run_id, stock_code, frequency, target_hash, pre_hash, rows,"
        "  first_date, last_date, anchor_date, window_start, window_end)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (run_id, stock_code, frequency) DO NOTHING",
        (
            run_id, stock_code, frequency, target_hash, pre_hash, rows,
            first_date, last_date, anchor_date, window_start, window_end,
        ),
    )
    return cur.rowcount


_UPSERT_SNAPSHOT_SQL = """
INSERT INTO market_snapshot (trade_date, {cols}, source, created_at)
VALUES %s
ON CONFLICT (trade_date, stock_code) DO UPDATE SET
    {updates},
    source = EXCLUDED.source
""".format(
    cols=", ".join(SNAPSHOT_FIELDS),
    updates=", ".join(
        f"{c} = EXCLUDED.{c}" for c in SNAPSHOT_FIELDS if c != "stock_code"
    ),
)


def upsert_snapshot(conn, trade_date: str, rows: list[dict], source: str) -> int:
    """按 (trade_date, stock_code) 业务键 upsert，返回写入行数。"""
    values = [
        [trade_date] + [row.get(f) for f in SNAPSHOT_FIELDS] + [source]
        for row in rows
    ]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            _UPSERT_SNAPSHOT_SQL,
            values,
            # 占位符数 = trade_date + 数据列 + source
            template="(" + ", ".join(["%s"] * (len(SNAPSHOT_FIELDS) + 2)) + ", CURRENT_TIMESTAMP)",
        )
    conn.commit()
    return len(values)


# ---------------------------------------------------------------- init 轻量初始化（issue #8）

_UPSERT_STOCK_LIST_SQL = """
INSERT INTO stock_list (stock_code, stock_name, source, updated_at)
VALUES %s
ON CONFLICT (stock_code) DO UPDATE SET
    stock_name = COALESCE(NULLIF(stock_list.stock_name, ''), EXCLUDED.stock_name),
    source = EXCLUDED.source,
    updated_at = CURRENT_TIMESTAMP
"""


def upsert_stock_list(conn, rows: list[dict], source: str) -> int:
    """按 stock_code upsert 股票清单（幂等），返回写入行数。

    - 缺代码/名称的行跳过（stock_name 为 NOT NULL 列，一行脏数据不拖垮整批）。
    - **不覆盖库内既有名称**（issue #311，`#302 §1.5`）：同花顺 fuyao 的 `name`
      是随交易日变化的展示名（`XD`/`N` 前缀、`-U/-W/-UW` 后缀、截断、全半角，
      单次快照 77/5,580 与库内不同），故 `stock_name` 用
      `COALESCE(NULLIF(旧名, ''), 新名)`：库内已有非空名称则保留，只有空名/缺失
      才用本次名称补；新代码照常插入。`source` 记本次实际承载源（归因最近一次
      刷新），`updated_at` 刷新。
    - **不删除**库内缺席行（issue #311 Q3）：只按键 upsert，本次清单没有的
      `stock_code` 保留旧行，缺席数量/样本由调用方（`stock_list_refresh`）披露。
    """
    values = [
        [row["stock_code"], row["stock_name"], source]
        for row in rows
        if row.get("stock_code") and row.get("stock_name")
    ]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur, _UPSERT_STOCK_LIST_SQL, values,
            template="(%s, %s, %s, CURRENT_TIMESTAMP)",
        )
    conn.commit()
    return len(values)


_UPSERT_INDEX_DAILY_SQL = """
INSERT INTO index_daily (index_code, trade_date, {cols}, source, updated_at)
VALUES %s
ON CONFLICT (index_code, trade_date) DO UPDATE SET
    {updates},
    source = EXCLUDED.source,
    updated_at = CURRENT_TIMESTAMP
""".format(
    cols=", ".join(BAR_FIELDS[1:]),
    updates=", ".join(f"{c} = EXCLUDED.{c}" for c in BAR_FIELDS[1:]),
)


def upsert_index_daily(conn, index_code: str, rows: list[dict], source: str) -> int:
    """按 (index_code, trade_date) 业务键 upsert 指数日线（幂等），返回写入行数。"""
    values = [
        [index_code, row["trade_date"]]
        + [row.get(f) for f in BAR_FIELDS[1:]]
        + [source]
        for row in rows
    ]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            _UPSERT_INDEX_DAILY_SQL,
            values,
            # 占位符数 = index_code + trade_date + 数据列 + source
            template="(" + ", ".join(["%s"] * (len(BAR_FIELDS) + 2)) + ", CURRENT_TIMESTAMP)",
        )
    conn.commit()
    return len(values)


_INDEX_MINUTE60_COLS = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)
_UPSERT_INDEX_MINUTE60_SQL = """
INSERT INTO index_minute60
    (index_code, trade_date, bar_time, {cols}, source, updated_at)
VALUES %s
ON CONFLICT (index_code, trade_date, bar_time) DO UPDATE SET
    {updates},
    source = EXCLUDED.source,
    updated_at = CURRENT_TIMESTAMP
""".format(
    cols=", ".join(_INDEX_MINUTE60_COLS),
    updates=", ".join(f"{c} = EXCLUDED.{c}" for c in _INDEX_MINUTE60_COLS),
)


def upsert_index_minute60(
    conn, index_code: str, rows: list[dict], source: str
) -> int:
    """按 (index_code, trade_date, bar_time) 幂等 upsert 指数 60m，返回写入行数。

    `source` 由调用方按实际源显式传入（`sina`/`tencent`，ADR 0039）；
    `amount` 可为 None（Tencent 无 amount 时显式 NULL）。不在此处做校验/提交外事务。
    """
    values = [
        [
            index_code,
            row["trade_date"],
            row["bar_time"],
            *(row.get(field) for field in _INDEX_MINUTE60_COLS),
            source,
        ]
        for row in rows
    ]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            _UPSERT_INDEX_MINUTE60_SQL,
            values,
            template="("
            + ", ".join(["%s"] * (len(_INDEX_MINUTE60_COLS) + 4))
            + ", CURRENT_TIMESTAMP)",
        )
    conn.commit()
    return len(values)


# ---------------------------------------------------------------- 盘面快照（issue #5）

# section → [(表名, 日期列, 业务键(除日期列), 数据列)]；表结构见 sql/003-007。
# 盘面表基本无 source 列（盘面 section 为东财系单源，来源在工具结果中报告）；
# 例外：market_boards 有 source 列（issue #84，区分实时采集 NULL 与回补
# 'push2his'，sql/015）。
BOARD_SECTION_TABLES: dict[str, list[tuple[str, str, tuple, tuple]]] = {
    "indices": [("market_indices", "trade_date", ("index_code",), INDEX_FIELDS)],
    "boards": [
        ("market_boards", "trade_date", ("board_type", "board_name"), BOARD_FIELDS)
    ],
    "zt_pool": [("zt_pool", "trade_date", ("pool_type", "stock_code"), ZT_POOL_FIELDS)],
    "strong_stocks": [
        ("strong_stocks", "trade_date", ("stock_code",), STRONG_FIELDS)
    ],
    "lhb": [
        ("lhb_basic", "trade_date", ("stock_code", "lhb_reason"), LHB_BASIC_FIELDS),
        # lhb_stock_statistic 不在适配器承载（issue #114 定稿）：库内
        # lhb_basic 滚动自算，见 recompute_lhb_statistic（tools_board 落库后调用）
        # yyb 两表按交易日快照（ADR 0023）：trade_date=快照归属交易日（抓取时刻
        # 最近已收盘交易日），fetch_date=实际抓取日；写入走 replace_lhb_yyb_day
        # （整体替换，不进 upsert_board_rows 的按键累积语义）。
        ("lhb_yyb_capital", "trade_date", ("seat_name",), LHB_YYB_CAPITAL_FIELDS),
        ("lhb_yyb_most", "trade_date", ("seat_name",), LHB_YYB_MOST_FIELDS),
    ],
}


def upsert_board_rows(
    conn,
    table: str,
    date_col: str,
    key_cols: tuple,
    fields: tuple,
    default_date: str,
    rows: list[dict],
) -> int:
    """按业务键 (date_col, key_cols) upsert 盘面表，返回写入行数（幂等）。

    行 dict 自带 date_col 键时覆盖 default_date（如 lhb_basic 的"上榜日"）。
    表名/列名仅来自 BOARD_SECTION_TABLES 内部常量，不接受外部输入。
    同业务键重复行 last-wins 去重（上游脏数据防御），丢弃数记 log。
    """
    cols = (date_col,) + tuple(fields)
    key_idx = [cols.index(k) for k in key_cols]
    deduped: dict[tuple, list] = {}
    for row in rows:
        value = [row.get(date_col) or default_date] + [row.get(f) for f in fields]
        deduped[(value[0], *(value[i] for i in key_idx))] = value
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_board_rows: %s 丢弃 %d 行业务键重复行（last-wins）", table, dropped
        )
    values = list(deduped.values())
    if not values:
        return 0
    updates = [f for f in fields if f not in key_cols]
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s "
        f"ON CONFLICT ({', '.join((date_col,) + tuple(key_cols))}) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in updates)
    )
    with conn.cursor() as cur:
        execute_values(
            cur,
            sql,
            values,
            template="(" + ", ".join(["%s"] * len(cols)) + ")",
        )
    conn.commit()
    return len(values)


def replace_zt_pool_day(
    conn, trade_date: str, pool_type: str, rows: list[dict] | None,
    *, commit: bool = True,
) -> int:
    """zt_pool 按 `(trade_date, pool_type)` 整日整池原子替换（ADR 0024 §3，issue #269）。

    换源同花顺官方 fuyao REST 后写入语义从「按键 upsert」改为「整日整池替换」：
    同一交易日同一池只保留本轮上游返回的那一份完整快照，消除换源后同一天两源
    并集留下的幽灵行。与 `upsert_board_rows` 的差异：

    - `upsert_board_rows` 按业务键累积（只增/改，不删本轮上游不再返回的旧行）；
      本函数先 `DELETE FROM zt_pool WHERE trade_date = %s AND pool_type = %s` 再
      整批 INSERT（复用 `replace_lhb_yyb_day` 的整日替换范式，事务内 DELETE +
      INSERT，异常 rollback）。
    - `rows is None` = 本次未取到/上游异常未确认当日内容 → **不删不写、保留旧行**，
      返回 0；空列表 `[]` = 上游确认当日该池为空 → **删空该日该池**，返回 0。
    - 同代码重复行 last-wins 去重（上游脏数据防御，与 upsert_board_rows 同口径）；
      落库 `pool_type` 列一律取入参 `pool_type`（整函数只替换这一池，行内不一致值
      不会把别的池写进已删的本池范围）。
    """
    if rows is None:
        return 0
    cols = ("trade_date",) + ZT_POOL_FIELDS
    deduped: dict[str, list] = {}
    for row in rows:
        code = str(row.get("stock_code") or "")
        deduped[code] = [trade_date] + [
            pool_type if field == "pool_type" else row.get(field)
            for field in ZT_POOL_FIELDS
        ]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "replace_zt_pool_day: %s/%s 丢弃 %d 行业务键重复行（last-wins）",
            trade_date, pool_type, dropped,
        )
    written = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM zt_pool WHERE trade_date = %s AND pool_type = %s",
                (trade_date, pool_type),
            )
            if deduped:
                execute_values(
                    cur,
                    f"INSERT INTO zt_pool ({', '.join(cols)}) VALUES %s",
                    list(deduped.values()),
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
                written = len(deduped)
        if commit:
            conn.commit()
    except Exception:
        if commit:
            conn.rollback()
        raise
    return written


def replace_hot_pool_day(
    conn, snap_date: str, list_type: str, rows: list[dict] | None
) -> int:
    """hot_pool 按 `(snap_date, list_type)` 整日整榜原子替换（issue #292，ADR 0025）。

    快照语义：同一自然日同一榜单只保留最近一次执行 CLI 取到的那一份完整快照——
    先 `DELETE FROM hot_pool WHERE snap_date = %s AND list_type = %s` 再整批
    INSERT（复用 `replace_zt_pool_day` 的整日替换范式：事务内 DELETE + INSERT，
    异常 rollback）。跨日互不覆盖（快照日期是自然日 `snap_date`，不是交易日）。

    - `rows is None` = 本次未取得上游响应（失败/异常未确认该榜内容）→ **不删不写、
      保留旧行**，返回 0；空列表 `[]` = 上游确认该榜为空 → **删空该日该榜**，返回 0。
    - 同代码重复行 last-wins 去重（上游脏数据防御）；落库 `list_type` 一律取入参
      `list_type`（整函数只替换这一榜，行内不一致值不会把别的榜写进已删的本榜范围）。
    - `heat` 原串直传（text，不转数值）；上游缺失列保持 None 不伪造。
    """
    if rows is None:
        return 0
    cols = ("snap_date",) + HOT_POOL_FIELDS
    deduped: dict[str, list] = {}
    for row in rows:
        code = str(row.get("stock_code") or "")
        deduped[code] = [snap_date] + [
            list_type if field == "list_type" else row.get(field)
            for field in HOT_POOL_FIELDS
        ]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "replace_hot_pool_day: %s/%s 丢弃 %d 行业务键重复行（last-wins）",
            snap_date, list_type, dropped,
        )
    written = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM hot_pool WHERE snap_date = %s AND list_type = %s",
                (snap_date, list_type),
            )
            if deduped:
                execute_values(
                    cur,
                    f"INSERT INTO hot_pool ({', '.join(cols)}) VALUES %s",
                    list(deduped.values()),
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
                written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def upsert_ipo_calendar(
    conn,
    market: str,
    status: str,
    rows: list[dict] | None,
    *,
    source: str = "fuyao",
) -> int:
    """ipo_calendar 幂等 upsert（issue #332，Spec #309 D7）：按业务键 upsert 一组行。

    业务键 `(market, thscode, subscription_date)`（`CONSTRAINT ipo_calendar_key`）。
    **同一只票在 `upcoming`/`subscribable`/`awaiting_listing` 三个阶段查询里会重复
    返回** → 一律 `ON CONFLICT DO UPDATE`：重复跑一轮不产生重复行，后采覆盖前采。

    - `rows is None` = 本次未取得上游响应（失败/异常，未确认该组内容）→ **不写任何行**，
      返回 0；空列表 `[]` = 上游确认该组当前无新股 → 同样不删不写、返回 0：本表是
      「按天采即积累」的日历，`subscription_date` 是事实键，**不做整日删除**
      （与 `replace_hot_pool_day` 的「整日整榜替换」不同，勿照抄删除语义）。
    - 同组内业务键重复行 last-wins 去重（`ON CONFLICT DO UPDATE` 不能在同一语句里两次
      命中同一行；上游脏数据防御）。
    - 落库 `market`/`status` 一律取入参（整函数只写这一组查询的结果，行内不一致值不会
      把别组的阶段写进本组）；`source` 取入参（缺省 `'fuyao'`）。
    - 事实列（`ticker`/`name`/`subscription_code`/`listing_date`/`issue_price`）按
      **最近一次观测到的上游原值**覆盖：`listing_date` 上游 `null`（未确定）→ 置 NULL
      不保留旧值、不补造；`issue_price` 单位**元**、不换算。
    - 单组单事务提交，异常 rollback；返回本次写入（含更新）的业务键行数。
    """
    if rows is None:
        return 0
    cols = list(IPO_CALENDAR_FIELDS) + ["source"]
    deduped: dict[tuple[str, str], list] = {}
    for row in rows:
        key = (str(row.get("thscode") or ""), str(row.get("subscription_date") or ""))
        deduped[key] = [
            market if field == "market" else status if field == "status" else row.get(field)
            for field in IPO_CALENDAR_FIELDS
        ] + [source]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_ipo_calendar: %s/%s 丢弃 %d 行业务键重复行（last-wins）",
            market, status, dropped,
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in cols
        if field not in ("market", "thscode", "subscription_date")
    )
    written = 0
    try:
        with conn.cursor() as cur:
            if deduped:
                execute_values(
                    cur,
                    f"INSERT INTO ipo_calendar ({', '.join(cols)}) VALUES %s "
                    f"ON CONFLICT (market, thscode, subscription_date) DO UPDATE SET "
                    f"{updates}",
                    list(deduped.values()),
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
                written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def upsert_abnormal_monitor_rows(conn, rows: list[dict]) -> int:
    """abnormal_monitor 按业务键 upsert（issue #330，Spec #309 D4）。

    与 `replace_hot_pool_day` 的「整日快照替换」不同：异动监控行是**在监记录**，同一业务键
    `(thscode, monitor_start_date, monitor_type)` 在多次执行间指同一条事实——所以走
    `INSERT ... ON CONFLICT (thscode, monitor_start_date, monitor_type) DO UPDATE`，只更新
    `stock_name`/`end_date`/`monitor_label`/`source`（监控区间结束日会从 NULL 变成具体日期、
    名称会变、平台标签可能改写），**不删除任何行**：上游撤下某条记录不等于它从未存在，库内
    保留「当时能取到的记录」。重复执行幂等（不产生重复行、不改 `created_at`）。

    - 同业务键重复行 last-wins 去重（上游脏数据防御，如 current 与 history 重叠抓取）；
    - `source` 取行内值，缺失补 `'fuyao'`（不写空串）；
    - 上游 `thscode`/`name` 为 NULL 原样落 NULL（不补造）：此时该行不受唯一约束保护
      （PostgreSQL 唯一约束把 NULL 视为互不相等），实测 770 行 0 例，如实披露；
    - 空 `rows` 直接返回 0（不删行、不写行）。
    """
    if not rows:
        return 0
    cols = ABNORMAL_MONITOR_FIELDS
    deduped: dict[tuple, list] = {}
    for row in rows:
        key = (
            row.get("thscode"),
            row.get("monitor_start_date"),
            row.get("monitor_type"),
        )
        deduped[key] = [
            "fuyao" if field == "source" and not row.get(field) else row.get(field)
            for field in cols
        ]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_abnormal_monitor_rows: 丢弃 %d 行业务键重复行（last-wins）", dropped,
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in cols
        if field not in ("thscode", "monitor_start_date", "monitor_type")
    )
    statement = (
        f"INSERT INTO abnormal_monitor ({', '.join(cols)}) VALUES %s "
        "ON CONFLICT (thscode, monitor_start_date, monitor_type) "
        f"DO UPDATE SET {updates}"
    )
    written = 0
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                statement,
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
            written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def upsert_auction_snapshot(
    conn, trade_date: str, rows: list[dict] | None, source: str = "fuyao"
) -> int:
    """集合竞价快照按业务键 `(trade_date, thscode)` UPSERT（issue #328）。

    不可回补语义（ADR 0025 同族）：**只覆盖同码行、绝不删行**——同一天重跑用最新
    一轮的结果覆盖同码行（同日同一只票的竞价只有一个真值，后跑者可校正），当日
    其它代码的行原样保留（竞价快照删了补不回来）；跨交易日互不覆盖。
    - `rows is None`（本轮未确认响应）→ 不写不动、返回 0；空列表 `[]`（上游确认该批
      无数据）→ 也**不删旧行**、返回 0。
    - 同 `thscode` 重复行 last-wins 去重（上游脏数据防御）；`source` 一律取入参
      （行内值不采信）。上游缺失列保持 None 不伪造。
    """
    if rows is None:
        return 0
    cols = ("trade_date",) + AUCTION_SNAPSHOT_FIELDS + ("source",)
    deduped: dict[str, list] = {}
    for row in rows:
        thscode = str(row.get("thscode") or "").strip().upper()
        if not thscode:
            raise ValueError("upsert_auction_snapshot: 行缺 thscode（业务键不可伪造）")
        deduped[thscode] = (
            [trade_date] + [row.get(field) for field in AUCTION_SNAPSHOT_FIELDS] + [source]
        )
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_auction_snapshot: %s 丢弃 %d 行业务键重复行（last-wins）",
            trade_date, dropped,
        )
    if not deduped:
        return 0
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in AUCTION_SNAPSHOT_FIELDS
        if field != "thscode"
    ) + ", source = EXCLUDED.source"
    written = 0
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"INSERT INTO auction_snapshot ({', '.join(cols)}) VALUES %s"
                f" ON CONFLICT (trade_date, thscode) DO UPDATE SET {updates}",
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
            written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def upsert_auction_opportunity_rows(conn, rows: list[dict] | None) -> tuple[int, int]:
    """auction_opportunity 按业务键 upsert（issue #341）→ `(written, duplicates)`。

    业务键 `(trade_date, thscode, warn_type, warn_timestamp)`（与表 UNIQUE 约束同名）：
    同一键在多次执行间指同一条事实 → `INSERT ... ON CONFLICT DO UPDATE` 覆盖上游最新值，
    **不删除任何行**（上游撤下不等于从未发生；竞价机会不只按当时取，但这张表不做整日
    替换——重跑幂等覆盖同键、旧键保留）。空 `rows` → 返回 `(0, 0)`，不写不删。
    - 同键重复行 last-wins 去重（上游脏数据防御），丢弃数如实返回 + log.warning
      （调用方把它写进台账 `detail`，不静默丢行）；
    - 业务键缺/非法（`trade_date`/`thscode`/`warn_type`/`warn_timestamp` 任一缺失）→
      `ValueError`（整批拒绝，不伪造键）；
    - `source` 取行内值，缺失补 `'fuyao'`（不写空串）；缺失列保持 None 不补造。
    """
    if not rows:
        return 0, 0
    cols = ("trade_date",) + AUCTION_OPPORTUNITY_FIELDS + ("source",)
    key_cols = ("trade_date", "thscode", "warn_type", "warn_timestamp")
    deduped: dict[tuple, list] = {}
    for row in rows:
        trade_date = str(row.get("trade_date") or "").strip()
        thscode = str(row.get("thscode") or "").strip().upper()
        warn_type = row.get("warn_type")
        warn_timestamp = row.get("warn_timestamp")
        if (
            not trade_date
            or not thscode
            or warn_type is None
            or str(warn_type).strip() == ""
            or warn_timestamp is None
        ):
            raise ValueError(
                "upsert_auction_opportunity_rows: 行缺业务键"
                "（trade_date/thscode/warn_type/warn_timestamp 不可伪造）→ 整批拒绝"
            )
        key = (trade_date, thscode, str(warn_type), int(warn_timestamp))
        deduped[key] = [
            ("fuyao" if field == "source" and not row.get(field) else row.get(field))
            for field in cols
        ]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_auction_opportunity_rows: 丢弃 %d 行业务键重复行（last-wins）",
            dropped,
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}" for field in cols if field not in key_cols
    )
    written = 0
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"INSERT INTO auction_opportunity ({', '.join(cols)}) VALUES %s"
                f" ON CONFLICT (trade_date, thscode, warn_type, warn_timestamp)"
                f" DO UPDATE SET {updates}",
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
            written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written, dropped


def _insert_lhb_details(
    cur, trade_date: str, detail_rows: list[dict], parents: dict[tuple[str, str], int]
) -> int:
    detail_cols = (
        "lhb_basic_id", "trade_date", "stock_code"
    ) + LHB_DETAIL_FIELDS
    values = []
    for row in detail_rows:
        if row.get("trade_date", trade_date) != trade_date:
            continue
        key = (row["stock_code"], row.get("lhb_reason") or "")
        if key not in parents:
            continue
        values.append(
            [parents[key], trade_date, row["stock_code"]]
            + [row.get(field) for field in LHB_DETAIL_FIELDS]
        )
    if values:
        execute_values(
            cur,
            f"INSERT INTO lhb_stock_detail ({', '.join(detail_cols)}) VALUES %s",
            values,
            template="(" + ", ".join(["%s"] * len(detail_cols)) + ")",
        )
    return len(values)


def upsert_lhb_day(
    conn, trade_date: str, rows: list[dict], detail_rows: list[dict]
) -> tuple[int, int]:
    """按业务键 upsert 当日 basic，并整体替换其父记录的席位详情。"""
    cols = ("trade_date",) + LHB_BASIC_FIELDS
    deduped = {}
    for row in rows:
        values = [trade_date] + [row.get(field) for field in LHB_BASIC_FIELDS]
        deduped[(row["stock_code"], row.get("lhb_reason") or "")] = values
    values = list(deduped.values())
    updates = [field for field in LHB_BASIC_FIELDS if field not in ("stock_code", "lhb_reason")]
    try:
        with conn.cursor() as cur:
            if values:
                execute_values(
                    cur,
                    f"INSERT INTO lhb_basic ({', '.join(cols)}) VALUES %s "
                    "ON CONFLICT (trade_date, stock_code, lhb_reason) DO UPDATE SET "
                    + ", ".join(f"{field} = EXCLUDED.{field}" for field in updates),
                    values,
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
            cur.execute(
                "SELECT id, stock_code, lhb_reason FROM lhb_basic WHERE trade_date = %s",
                (trade_date,),
            )
            parents = {
                (stock_code, reason): basic_id
                for basic_id, stock_code, reason in cur.fetchall()
                if (stock_code, reason) in deduped
            }
            if parents:
                cur.execute(
                    "DELETE FROM lhb_stock_detail WHERE lhb_basic_id = ANY(%s)",
                    (list(parents.values()),),
                )
            detail_written = _insert_lhb_details(
                cur, trade_date, detail_rows, parents
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(values), detail_written


def replace_lhb_yyb_day(
    conn,
    trade_date: str,
    fetch_date: str,
    capital_rows: list[dict] | None,
    most_rows: list[dict] | None,
) -> int:
    """营业部两榜按交易日整体替换（ADR 0023）：一天一份完整当前榜快照。

    `trade_date` 为快照归属交易日（抓取时刻最近已收盘交易日），`fetch_date` 为
    实际抓取日，两列含义互不重叠。行列表为 `None` 表示本次该榜未取到（子项失败）
    ——保留旧行不动；空列表表示上游明确返回空，按整体替换删空。同席位重复行
    last-wins 去重（上游脏数据防御，与 upsert_board_rows 同口径）。
    """
    written = 0
    try:
        with conn.cursor() as cur:
            for table, fields, rows in (
                ("lhb_yyb_capital", LHB_YYB_CAPITAL_FIELDS, capital_rows),
                ("lhb_yyb_most", LHB_YYB_MOST_FIELDS, most_rows),
            ):
                if rows is None:
                    continue
                cur.execute(
                    f"DELETE FROM {table} WHERE trade_date = %s", (trade_date,)
                )
                cols = (
                    ("trade_date", "fetch_date")
                    + tuple(f for f in fields if f != "fetch_date")
                )
                deduped: dict[str, list] = {}
                for row in rows:
                    deduped[str(row["seat_name"])] = [trade_date, fetch_date] + [
                        row.get(f) for f in cols[2:]
                    ]
                if deduped:
                    execute_values(
                        cur,
                        f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s",
                        list(deduped.values()),
                        template="(" + ", ".join(["%s"] * len(cols)) + ")",
                    )
                written += len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def replace_lhb_details_day(
    conn, trade_date: str, detail_rows: list[dict]
) -> int:
    """复用当日 basic，仅替换本次返回详情的父记录，保留其他父组。"""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, stock_code, lhb_reason FROM lhb_basic WHERE trade_date = %s",
                (trade_date,),
            )
            parents = {
                (stock_code, reason): basic_id
                for basic_id, stock_code, reason in cur.fetchall()
            }
            replaced_keys = {
                (row["stock_code"], row.get("lhb_reason") or "")
                for row in detail_rows
                if row.get("trade_date", trade_date) == trade_date
                and (row["stock_code"], row.get("lhb_reason") or "") in parents
            }
            replaced_ids = [parents[key] for key in replaced_keys]
            if replaced_ids:
                cur.execute(
                    "DELETE FROM lhb_stock_detail WHERE lhb_basic_id = ANY(%s)",
                    (replaced_ids,),
                )
            detail_written = _insert_lhb_details(
                cur, trade_date, detail_rows, parents
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return detail_written


LHB_STATISTIC_WINDOW_DAYS = 60

_LHB_STATISTIC_INSERT_TEMPLATE = """
INSERT INTO lhb_stock_statistic (
    trade_date, stock_code, stock_name,
    appear_count_3m, buy_amount_3m, sell_amount_3m, net_buy_3m,
    buy_seat_count, sell_seat_count, updated_at
)
SELECT %s, stock_code, MAX(stock_name), COUNT(*),
       SUM(buy_amount), SUM(sell_amount), SUM(net_buy_amount),
       NULL, NULL, CURRENT_TIMESTAMP
FROM {source}
WHERE trade_date >= %s AND trade_date <= %s
GROUP BY stock_code
"""

_LHB_STATISTIC_INSERT_SQL = _LHB_STATISTIC_INSERT_TEMPLATE.format(source="lhb_basic")
_LHB_STATISTIC_STAGING_INSERT_SQL = _LHB_STATISTIC_INSERT_TEMPLATE.format(
    source="""
    (
        SELECT trade_date, stock_code, stock_name, lhb_reason,
               buy_amount, sell_amount, net_buy_amount
        FROM lhb_basic
        UNION ALL
        SELECT s.trade_date, s.stock_code, s.stock_name, s.lhb_reason,
               s.buy_amount, s.sell_amount, s.net_buy_amount
        FROM lhb_stat_staging AS s
        WHERE NOT EXISTS (
            SELECT 1 FROM lhb_basic AS b
            WHERE b.trade_date = s.trade_date
              AND b.stock_code = s.stock_code
              AND b.lhb_reason = s.lhb_reason
        )
    ) AS statistic_input
    """
)


def replace_lhb_basic_day(
    conn, trade_date: str, rows: list[dict], staging_rows: list[dict] | None = None,
    detail_rows: list[dict] | None = None,
) -> tuple[int, int, int]:
    """原子替换当日 basic 与席位详情并重算 statistic；staging 只进临时表。"""
    cols = ("trade_date",) + LHB_BASIC_FIELDS
    values = [[trade_date] + [row.get(f) for f in LHB_BASIC_FIELDS] for row in rows]
    staging_values = [
        [row.get("trade_date"), row.get("stock_code"), row.get("stock_name"),
         row.get("lhb_reason") or "", row.get("buy_amount"),
         row.get("sell_amount"), row.get("net_buy_amount")]
        for row in (staging_rows or [])
    ]
    window_start = add_days(trade_date, -LHB_STATISTIC_WINDOW_DAYS)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TEMP TABLE IF NOT EXISTS lhb_stat_staging ("
                "trade_date text, stock_code text, stock_name text, lhb_reason text, "
                "buy_amount real, sell_amount real, net_buy_amount real"
                ") ON COMMIT DELETE ROWS"
            )
            cur.execute("DELETE FROM lhb_stat_staging")
            if staging_values:
                execute_values(
                    cur,
                    "INSERT INTO lhb_stat_staging VALUES %s",
                    staging_values,
                )
            cur.execute("DELETE FROM lhb_stock_statistic WHERE trade_date = %s",
                        (trade_date,))
            cur.execute("DELETE FROM lhb_basic WHERE trade_date = %s", (trade_date,))
            if values:
                execute_values(
                    cur,
                    f"INSERT INTO lhb_basic ({', '.join(cols)}) VALUES %s",
                    values,
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
            cur.execute(
                "SELECT id, stock_code, lhb_reason FROM lhb_basic WHERE trade_date = %s",
                (trade_date,),
            )
            parents = {
                (stock_code, reason): basic_id
                for basic_id, stock_code, reason in cur.fetchall()
            }
            detail_written = _insert_lhb_details(
                cur, trade_date, detail_rows or [], parents
            )
            cur.execute(
                _LHB_STATISTIC_STAGING_INSERT_SQL,
                (trade_date, window_start, trade_date),
            )
            statistic_rows = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(values), statistic_rows, detail_written


# ---------------------------------------------------------------- lhb 统计子表（库内自算）

def recompute_lhb_statistic(conn, trade_date: str) -> int:
    """lhb_stock_statistic 库内滚动自算（issue #114 定稿口径）：以 lhb_basic
    近 60 日历日窗口（含当日）按股聚合——appear=行数（业务键含 lhb_reason，
    同股当日多榜单各计一次）、buy/sell/net=窗口合计（万元，ADR 0006）。
    先删当日快照再插入：幂等可重跑，窗口滑出/上游修订自愈（旧快照股票不再
    入窗即删除，不残留）。buy/sell_seat_count 恒 NULL：官方汇总无席位计数
    来源、不伪造；详情接线不隐式改变本统计口径。返回写入行数。"""
    window_start = add_days(trade_date, -LHB_STATISTIC_WINDOW_DAYS)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM lhb_stock_statistic WHERE trade_date = %s",
                    (trade_date,))
        cur.execute(
            _LHB_STATISTIC_INSERT_SQL,
            (trade_date, window_start, trade_date),
        )
        n = cur.rowcount
    conn.commit()
    return n


_BOARD_HISTORY_COLS = ("trade_date",) + BOARD_FIELDS

_BOARD_HISTORY_UPSERT_SQL = """
INSERT INTO market_boards ({cols}, source)
VALUES %s
ON CONFLICT (trade_date, board_type, board_name) DO UPDATE SET
    {updates},
    source = EXCLUDED.source
""".format(
    cols=", ".join(_BOARD_HISTORY_COLS),
    updates=", ".join(
        f"{c} = EXCLUDED.{c}"
        for c in BOARD_FIELDS
        if c not in ("board_type", "board_name")
    ),
)


def upsert_board_history(conn, rows: list[dict], source: str) -> int:
    """板块历史回补落库（issue #84，issue #121 起仅申万 sw 源使用）：行自带
    trade_date/board_type/board_name，按业务键幂等 upsert 并写 source 标注
    （'swsresearch'，与实时采集行的 NULL 区分；存量 'push2his' 行为东财回补
    退役前产物，保留只读）。"""
    values = [[row.get(c) for c in _BOARD_HISTORY_COLS] + [source] for row in rows]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            _BOARD_HISTORY_UPSERT_SQL,
            values,
            template="(" + ", ".join(["%s"] * (len(_BOARD_HISTORY_COLS) + 1)) + ")",
        )
    conn.commit()
    return len(values)


_SW_BOARD_VALUATION_COLS = (
    "trade_date",
    "board_code",
    "board_name",
    "level",
    "close_index",
    "turnover_rate",
    "pe_ratio",
    "pb_ratio",
    "float_cap",
    "dividend_yield",
)


def upsert_sw_board_valuation(conn, rows: list[dict]) -> int:
    """申万板块分析报表（估值维度）落库（issue #118）：业务键
    (trade_date, board_code) 幂等 upsert，返回写入行数。"""
    values = [[row.get(c) for c in _SW_BOARD_VALUATION_COLS] for row in rows]
    if not values:
        return 0
    sql = (
        f"INSERT INTO sw_board_valuation ({', '.join(_SW_BOARD_VALUATION_COLS)})"
        " VALUES %s ON CONFLICT (trade_date, board_code) DO UPDATE SET "
        + ", ".join(
            f"{c} = EXCLUDED.{c}"
            for c in _SW_BOARD_VALUATION_COLS
            if c != "board_code"
        )
    )
    with conn.cursor() as cur:
        execute_values(
            cur,
            sql,
            values,
            template="(" + ", ".join(["%s"] * len(_SW_BOARD_VALUATION_COLS)) + ")",
        )
    conn.commit()
    return len(values)


# ---------------------------------------------------------------- 成分字典（issue #73）

# sw_industry_class 多体系同构形态（sql/012）：业务键
# (source_system, stock_code, board_code, effective_date)。
def replace_board_classification(conn, source_system: str, rows: list[dict]) -> dict:
    """以文件为准清空重载某 source_system 的成分行，返回 {"deleted", "inserted"}。

    事务由调用方管理（删除与重载须原子，本函数不 commit）；其他
    source_system 的行不受影响。写入前按业务键去重（last-wins，
    upsert_board_rows 同例）。
    """
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM sw_industry_class WHERE source_system = %s",
            (source_system,),
        )
        deleted = cur.rowcount
        deduped = {
            (r["stock_code"], r["board_code"], r["effective_date"]): r for r in rows
        }
        dropped = len(rows) - len(deduped)
        if dropped:
            log.warning(
                "replace_board_classification: %s 丢弃 %d 行业务键重复行（last-wins）",
                source_system,
                dropped,
            )
        if deduped:
            execute_values(
                cur,
                "INSERT INTO sw_industry_class"
                " (source_system, stock_code, board_code, effective_date, updated_at)"
                " VALUES %s",
                [
                    [
                        source_system,
                        r["stock_code"],
                        r["board_code"],
                        r["effective_date"],
                        r["updated_at"],
                    ]
                    for r in deduped.values()
                ],
            )
    return {"deleted": deleted, "inserted": len(deduped)}


def upsert_sw_industry_meta(conn, rows: list[dict]) -> int:
    """按 industry_code 幂等 upsert 行业名称表（issue #74），返回写入行数。

    只动 sw_industry_meta，不碰成分变更史；名称修正即改后重导。
    """
    values = [[r["industry_code"], r["name"], r["level"]] for r in rows]
    if not values:
        return 0
    with conn.cursor() as cur:
        execute_values(
            cur,
            "INSERT INTO sw_industry_meta (industry_code, name, level) VALUES %s"
            " ON CONFLICT (industry_code) DO UPDATE SET"
            " name = EXCLUDED.name, level = EXCLUDED.level",
            values,
        )
    conn.commit()
    return len(values)


# ---------------------------------------------------------------- 个股公告（#329）

def upsert_stock_notice_rows(
    conn, rows: list[dict], *, source: str = "fuyao"
) -> int:
    """`stock_notice` 幂等 upsert，返回**本次新插入**行数（已存在行只更新不计数）。

    业务键 `(thscode, seq)`：`ON CONFLICT (thscode, seq) DO UPDATE` 刷新元数据并靠
    `RETURNING (xmax = 0)` 区分「新插入 / 已存在更新」——「同一票连续两轮第二轮只增量、
    不重复行」的准确数字由它给出。批内 `(thscode, seq)` 重复 last-wins 去重（同一条
    语句不能两次更新同一行）；批内 `guid` 撞键也 last-wins 去重（`guid` 是辅助唯一键
    `stock_notice_guid_key`，缺 `guid` 时 NULL 不撞）。`source` 唯一承载源 `fuyao`。
    异常 rollback。
    """
    if not rows:
        return 0
    deduped: dict[tuple[str, str], list] = {}
    by_guid: dict[str, tuple[str, str]] = {}
    dropped = 0
    for row in rows:
        key = (str(row.get("thscode") or ""), str(row.get("seq") or ""))
        guid = row.get("guid")
        if guid:
            previous = by_guid.get(str(guid))
            if previous is not None and previous != key and previous in deduped:
                deduped.pop(previous, None)
                dropped += 1
            by_guid[str(guid)] = key
        deduped[key] = [row.get(field) for field in STOCK_NOTICE_FIELDS] + [source]
    if dropped:
        log.warning(
            "upsert_stock_notice_rows: 丢弃 %d 行 guid 撞键（last-wins）", dropped
        )
    cols = list(STOCK_NOTICE_FIELDS) + ["source"]
    updates = [
        field for field in STOCK_NOTICE_FIELDS if field not in ("thscode", "seq")
    ]
    try:
        with conn.cursor() as cur:
            returned = execute_values(
                cur,
                f"INSERT INTO stock_notice ({', '.join(cols)}) VALUES %s"
                " ON CONFLICT (thscode, seq) DO UPDATE SET "
                + ", ".join(f"{field} = EXCLUDED.{field}" for field in updates)
                + ", source = EXCLUDED.source RETURNING (xmax = 0)",
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
                fetch=True,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return sum(1 for (inserted,) in returned if inserted)


def replace_stock_notice_pool_day(
    conn, pool_date: str, rows: list[dict] | None
) -> int:
    """`stock_notice_pool` 按 `pool_date` 整日原子替换（复用 hot_pool 的整日替换范式）。

    重点池每次运行落一份**完整定义**的 code 列表（`--limit` 只截断实际请求的票、
    不改池定义）：先 `DELETE FROM stock_notice_pool WHERE pool_date = %s` 再整批
    INSERT，跨日互不覆盖。`rows is None`（本次未算出池，防御）→ 不删不写保留旧行
    返回 0；空列表 → 删空该日。同 `stock_code` last-wins 去重。`sources` 接受
    list/tuple（逗号连接）或字符串。
    """
    if rows is None:
        return 0
    cols = ("pool_date",) + STOCK_NOTICE_POOL_FIELDS
    deduped: dict[str, list] = {}
    for row in rows:
        sources = row.get("sources")
        if isinstance(sources, (list, tuple)):
            sources = ",".join(str(part) for part in sources)
        deduped[str(row.get("stock_code") or "")] = [
            pool_date,
            row.get("stock_code"),
            row.get("thscode"),
            sources,
            row.get("amount_rank"),
        ]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "replace_stock_notice_pool_day: %s 丢弃 %d 行重复 code（last-wins）",
            pool_date, dropped,
        )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM stock_notice_pool WHERE pool_date = %s", (pool_date,)
            )
            if deduped:
                execute_values(
                    cur,
                    f"INSERT INTO stock_notice_pool ({', '.join(cols)}) VALUES %s",
                    list(deduped.values()),
                    template="(" + ", ".join(["%s"] * len(cols)) + ")",
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(deduped)


def load_stock_notice_cursors(conn, thscodes: list[str]) -> dict[str, dict]:
    """按 thscode 批量取每票游标（只读；CLI 写路径内部状态，不叫 `select_*`——共享
    SELECT 只在 `qstock_core.read_model.repository`，门禁
    `tests/infra/test_core_import_boundaries.py`）；无游标的票不出现在返回 dict 里。

    返回 `{thscode: {thscode, watermark_ts, last_ctime, last_status, last_rows,
    last_fetched_at}}`。`watermark_ts` 为 NULL 即「从未成功采过」→ 调用方只取最新一页。
    """
    codes = [code for code in thscodes if code]
    if not codes:
        return {}
    cols = (
        "thscode", "watermark_ts", "last_ctime", "last_status", "last_rows",
        "last_fetched_at",
    )
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(cols)} FROM stock_notice_cursor"
            " WHERE thscode = ANY(%s) ORDER BY thscode",
            (codes,),
        )
        return {row[0]: dict(zip(cols, row)) for row in cur.fetchall()}


def upsert_stock_notice_cursor(
    conn,
    thscode: str,
    *,
    watermark_ts: float | None = None,
    last_ctime: str | None = None,
    last_status: str | None = None,
    last_rows: int | None = None,
) -> None:
    """按票 upsert 游标（每票一行）：水位取 `GREATEST(旧, 新)`（不回退，NULL 忽略），
    其余列取本次值。失败票不调用本函数（水位原样保留）。异常 rollback。"""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO stock_notice_cursor (thscode, watermark_ts, last_ctime,"
                " last_status, last_rows, last_fetched_at)"
                " VALUES (%s, %s, %s, %s, %s, now())"
                " ON CONFLICT (thscode) DO UPDATE SET"
                " watermark_ts = GREATEST("
                "stock_notice_cursor.watermark_ts, EXCLUDED.watermark_ts),"
                " last_ctime = EXCLUDED.last_ctime,"
                " last_status = EXCLUDED.last_status,"
                " last_rows = EXCLUDED.last_rows,"
                " last_fetched_at = now()",
                (thscode, watermark_ts, last_ctime, last_status, last_rows),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 申万成分字典



# ---------------------------------------------------------------- 三大报表（#331）


def upsert_financial_statement_rows(conn, statement: str, rows: list[dict]) -> int:
    """三大报表按业务键 `(thscode, report_period, report_type)` 幂等 upsert（issue #331）。

    `statement` ∈ `income`/`balance`/`cash_flow` → 分别写 `income_statement` /
    `balance_sheet` / `cash_flow_statement`（映射与列集取 `FINANCIAL_STATEMENTS`，
    与适配器、字段契约共用一份定义）。同键重跑覆盖上游最新值（不新增行），
    `created_at` 保持首次落库时间不动；不删除本次响应里没出现的旧键（增量 upsert，
    不是整块替换）——分页/窗口变化时旧期行仍在库内。

    同批内业务键重复 last-wins 去重并告警（上游脏数据防御）：PostgreSQL 的
    `ON CONFLICT DO UPDATE` 不允许一条语句二次命中同一行，故先在本地去重。
    空行列表不写库返回 0。异常 rollback 并上抛（调用方统一按工作单元收口）。
    """
    if statement not in FINANCIAL_STATEMENTS:
        raise ValueError(f"未知报表标识: {statement!r}")
    table, fields = FINANCIAL_STATEMENTS[statement]
    if not rows:
        return 0
    cols = list(fields)
    deduped: dict[tuple[str, str, str], list] = {}
    for row in rows:
        key = (
            str(row.get("thscode") or ""),
            str(row.get("report_period") or ""),
            str(row.get("report_type") or ""),
        )
        deduped[key] = [row.get(field) for field in cols]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_financial_statement_rows: %s 丢弃 %d 行业务键重复行（last-wins）",
            table, dropped,
        )
    updates = [field for field in cols if field not in ("thscode", "report_period", "report_type")]
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s"
                " ON CONFLICT (thscode, report_period, report_type) DO UPDATE SET "
                + ", ".join(f"{field} = EXCLUDED.{field}" for field in updates),
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(deduped)


def upsert_overseas_daily_rows(conn, rows: list[dict]) -> int:
    """`overseas_daily` 按业务键 `(instrument_code, trade_date)` upsert（issue #436）。

    防降级：已有 `fetch_method='quote'` 的行，后续 `daily_k` 重跑**不得覆盖**（SQL
    `DO UPDATE ... WHERE NOT (existing.fetch_method='quote' AND excluded.fetch_method='daily_k')`，
    整行保持原值含 `fetched_at`）；反向 `daily_k → quote` 允许补齐 4 位小数 OHLC 与官方
    `pre_close`/`change_percent`/`quote_time` 并把 `fetch_method` 升级为 `'quote'`。
    `quote → quote` 同日重跑覆盖为最新报价。

    校验与口径防御：`instrument_code` 必须在固定 23 只白名单且 `asset_type` 取自白名单；
    `trade_date` 须为合法 `yyyymmdd`；`fetch_method` 只允许 `quote`/`daily_k`；
    `daily_k` 行 `pre_close`/`change_percent`/`quote_time` 必须 NULL（否则 ValueError，
    不落库）；指数行 `volume`/`amount` 强制 NULL；个股/ETF `volume <= 0` / `amount <= 0`
    或缺失 → NULL（不落 0 冒充）；`source` 缺省 `'sina'`。
    返回实际插入/更新行数（被防降级跳过的 quote 行不计）。
    """
    if not rows:
        return 0
    cols = OVERSEAS_DAILY_FIELDS
    deduped: dict[tuple[str, str], list] = {}
    for row in rows:
        code = str(row.get("instrument_code") or "").strip().upper()
        asset_type = OVERSEAS_ASSET_TYPES.get(code)
        if asset_type is None:
            raise ValueError(f"upsert_overseas_daily_rows: 未知海外代码 {code!r}")
        trade_date = str(row.get("trade_date") or "").strip()
        if len(trade_date) != 8 or not trade_date.isdigit():
            raise ValueError(
                f"upsert_overseas_daily_rows: 非法 trade_date {trade_date!r}"
            )
        fetch_method = str(row.get("fetch_method") or "").strip()
        if fetch_method not in ("quote", "daily_k"):
            raise ValueError(
                f"upsert_overseas_daily_rows: 非法 fetch_method {fetch_method!r}"
            )
        pre_close = row.get("pre_close")
        change_percent = row.get("change_percent")
        quote_time = row.get("quote_time")
        if fetch_method == "daily_k" and (
            pre_close is not None
            or change_percent is not None
            or quote_time is not None
        ):
            raise ValueError(
                "upsert_overseas_daily_rows: daily_k 行 pre_close/change_percent/"
                "quote_time 必须为 NULL（禁止相邻收盘硬算）"
            )
        if asset_type == "index":
            volume = None
            amount = None
        else:
            raw_volume = row.get("volume")
            volume = (
                int(raw_volume)
                if raw_volume is not None and raw_volume > 0
                else None
            )
            raw_amount = row.get("amount")
            amount = (
                raw_amount
                if raw_amount is not None and raw_amount > 0
                else None
            )
        source = str(row.get("source") or "sina").strip() or "sina"
        values = {
            "instrument_code": code,
            "asset_type": asset_type,
            "trade_date": trade_date,
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "pre_close": pre_close,
            "change_percent": change_percent,
            "volume": volume,
            "amount": amount,
            "quote_time": quote_time,
            "source": source,
            "fetch_method": fetch_method,
        }
        deduped[(code, trade_date)] = [values[field] for field in cols]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_overseas_daily_rows: 丢弃 %d 行业务键重复行（last-wins）", dropped
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in cols
        if field not in ("instrument_code", "trade_date")
    ) + ", fetched_at = CURRENT_TIMESTAMP"
    statement = (
        f"INSERT INTO overseas_daily ({', '.join(cols)}) VALUES %s "
        "ON CONFLICT (instrument_code, trade_date) DO UPDATE SET "
        f"{updates} "
        "WHERE NOT ("
        "overseas_daily.fetch_method = 'quote' "
        "AND EXCLUDED.fetch_method = 'daily_k'"
        ") RETURNING 1"
    )
    try:
        with conn.cursor() as cur:
            returned = execute_values(
                cur,
                statement,
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
                fetch=True,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(returned)


def upsert_consensus_forecast_rows(conn, rows: list[dict]) -> int:
    """机构一致预期按业务键 `(stock_code, as_of_date, target_fiscal_year)` 幂等 upsert（#442）。

    - 同一 `as_of_date` 重采 upsert 覆盖预测值/`query_version` 并刷新 `fetched_at`
      （`CURRENT_TIMESTAMP`）；不同 `as_of_date` 作为新业务键逐日向前积累，不删旧行
      （历史 as-of 序列不当 PIT、不回填）。
    - 同批内业务键重复 last-wins 去重（上游脏数据防御）。
    - 空行列表不写库返回 0；异常 rollback 并上抛。
    """
    if not rows:
        return 0
    cols = CONSENSUS_FORECAST_FIELDS
    deduped: dict[tuple, list] = {}
    for row in rows:
        key = (
            row.get("stock_code"),
            row.get("as_of_date"),
            row.get("target_fiscal_year"),
        )
        deduped[key] = [row.get(field) for field in cols]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_consensus_forecast_rows: 丢弃 %d 行业务键重复行（last-wins）",
            dropped,
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in cols
        if field not in ("stock_code", "as_of_date", "target_fiscal_year")
    )
    statement = (
        f"INSERT INTO consensus_forecast ({', '.join(cols)}) VALUES %s "
        "ON CONFLICT (stock_code, as_of_date, target_fiscal_year) "
        f"DO UPDATE SET {updates}, fetched_at = CURRENT_TIMESTAMP"
    )
    written = 0
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                statement,
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
            written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written


def upsert_stock_fund_flow_rows(conn, rows: list[dict]) -> int:
    """个股主力资金流当日截面按业务键 `(trade_date, stock_code)` 幂等 upsert（#442）。

    - 同日重跑覆盖数值/`as_of_ts`/`reason` 并刷新 `fetched_at`；跨日互不覆盖。
    - 同批内业务键重复 last-wins 去重；空行列表返回 0；异常 rollback 并上抛。
    """
    if not rows:
        return 0
    cols = STOCK_FUND_FLOW_FIELDS
    deduped: dict[tuple, list] = {}
    for row in rows:
        key = (row.get("trade_date"), row.get("stock_code"))
        deduped[key] = [row.get(field) for field in cols]
    dropped = len(rows) - len(deduped)
    if dropped:
        log.warning(
            "upsert_stock_fund_flow_rows: 丢弃 %d 行业务键重复行（last-wins）",
            dropped,
        )
    updates = ", ".join(
        f"{field} = EXCLUDED.{field}"
        for field in cols
        if field not in ("trade_date", "stock_code")
    )
    statement = (
        f"INSERT INTO stock_fund_flow ({', '.join(cols)}) VALUES %s "
        "ON CONFLICT (trade_date, stock_code) "
        f"DO UPDATE SET {updates}, fetched_at = CURRENT_TIMESTAMP"
    )
    written = 0
    try:
        with conn.cursor() as cur:
            execute_values(
                cur,
                statement,
                list(deduped.values()),
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
            written = len(deduped)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return written
