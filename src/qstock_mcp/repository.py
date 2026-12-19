"""业务数据落库与读取：按业务键 upsert。

market_snapshot 业务键 (trade_date, stock_code)；stock_list 主键 stock_code；
index_daily 业务键 (index_code, trade_date)；raw/qfq、盘面、资讯等表见各段
注释。每行记录实际来源 source；重复 upsert 幂等（不产生重复行，更新为最新值）。
"""

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from psycopg2.extras import Json, execute_values

from .adapters._num import _decimal
from .adapters.base import (
    BAR_FIELDS,
    BOARD_FIELDS,
    INDEX_FIELDS,
    LHB_BASIC_FIELDS,
    LHB_DETAIL_FIELDS,
    LHB_STATISTIC_FIELDS,
    LHB_YYB_CAPITAL_FIELDS,
    LHB_YYB_MOST_FIELDS,
    SNAPSHOT_FIELDS,
    STRONG_FIELDS,
    ZT_POOL_FIELDS,
)
from qstock_core.utils.dates import add_days
from qstock_core.read_model.repository import _NEWS_COLS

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
    target_hash: str,
    pre_hash: str | None,
    rows: int,
    first_date: str,
    last_date: str,
    anchor_date: str | None,
    window_start: str,
    window_end: str,
) -> int:
    """同事务写 committing 台账；同 run/code 重复时保留首行。"""
    cur.execute(
        "INSERT INTO qfq_backfill_commit"
        " (run_id, stock_code, target_hash, pre_hash, rows, first_date,"
        "  last_date, anchor_date, window_start, window_end)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (run_id, stock_code) DO NOTHING",
        (
            run_id, stock_code, target_hash, pre_hash, rows,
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
    stock_name = EXCLUDED.stock_name,
    source = EXCLUDED.source,
    updated_at = CURRENT_TIMESTAMP
"""


def upsert_stock_list(conn, rows: list[dict], source: str) -> int:
    """按 stock_code upsert 股票清单（幂等），返回写入行数。

    缺代码/名称的行跳过（stock_name 为 NOT NULL 列，一行脏数据不拖垮整批）。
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











# ---------------------------------------------------------------- 结论存储（issue #7）

# 业务唯一键 (subject_type, subject_code, trade_date, conclusion_type) 在 schema 层
# 钉死（sql/008_conclusions.sql，docs/adr/0003）；payload 结构 server 不校验。
# inserted/updated 判定用 CTE 预查业务键（语句级快照），不用 xmax 内部列。
_UPSERT_CONCLUSION_SQL = """
WITH prior AS (
    SELECT 1 FROM conclusions
    WHERE subject_type = %s AND subject_code = %s
      AND trade_date = %s AND conclusion_type = %s
), write AS (
    INSERT INTO conclusions (subject_type, subject_code, trade_date, conclusion_type, payload)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (subject_type, subject_code, trade_date, conclusion_type) DO UPDATE SET
        payload = EXCLUDED.payload,
        updated_at = CURRENT_TIMESTAMP
)
SELECT EXISTS (SELECT 1 FROM prior)
"""



def upsert_conclusion(
    conn,
    subject_type: str,
    subject_code: str,
    trade_date: str,
    conclusion_type: str,
    payload: Any,
) -> str:
    """按业务键 upsert 一条结论；返回 "inserted" 或 "updated"。"""
    key = (subject_type, subject_code, trade_date, conclusion_type)
    with conn.cursor() as cur:
        cur.execute(_UPSERT_CONCLUSION_SQL, key + key + (Json(payload),))
        existed = cur.fetchone()[0]
    conn.commit()
    return "updated" if existed else "inserted"




# ---------------------------------------------------------------- 资讯条目（issue #24/T2）


_UPSERT_NEWS_SQL = """
INSERT INTO news_items ({cols}, fetched_at)
VALUES %s
ON CONFLICT (news_code, subject_type, subject_code) DO UPDATE SET
    information_type = EXCLUDED.information_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    publish_time = EXCLUDED.publish_time,
    source = EXCLUDED.source,
    url = EXCLUDED.url,
    author = EXCLUDED.author,
    ins_name = EXCLUDED.ins_name,
    rating = EXCLUDED.rating,
    raw = EXCLUDED.raw,
    fetched_at = now()
""".format(cols=", ".join(_NEWS_COLS))

# 上游 date 字段实测为 "2026-08-28 19:22:00"；容忍常见变体，解析失败跳过该条
_NEWS_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")
# 上游时间为东八区（A 股资讯语境，无夏令时）；naive 写 timestamptz 会按会话时区解释
_NEWS_TZ = timezone(timedelta(hours=8))


def _parse_publish_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    for fmt in _NEWS_DATE_FORMATS:
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=_NEWS_TZ)
        except ValueError:
            continue
    return None


def _fallback_news_code(title: Any, date: Any) -> str | None:
    """上游缺条目 id 时的业务键兜底：标题 + 发布时间复合（ticket #24）。"""
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(date, str) or not date.strip():
        return None
    return f"fb:{title.strip()}|{date.strip()}"


def upsert_news_items(
    conn, subject_type: str, subject_code: str, items: list[dict]
) -> dict:
    """按业务键 upsert 一批资讯条目，返回 {"inserted", "updated", "skipped"} 计数。

    items 为上游 news-search 条目 dict（字段名为上游 camelCase）。可选字段
    缺失映射为 None；业务键取上游条目 id，缺失时用标题+发布时间复合兜底；
    date 解析失败、业务键兜底也凑不出、批内键重复的条目跳过并计入
    skipped（一行脏数据不拖垮整批）。
    """
    values = []
    seen: set = set()
    skipped = 0
    for item in items:
        publish_time = _parse_publish_time(item.get("date"))
        code = item.get("code") or _fallback_news_code(
            item.get("title"), item.get("date")
        )
        if not code or publish_time is None or code in seen:
            skipped += 1
            continue
        seen.add(code)
        values.append(
            [
                code,
                subject_type,
                subject_code,
                item.get("informationType"),
                item.get("title"),
                item.get("content"),
                publish_time,
                item.get("source"),
                item.get("jumpUrl"),
                item.get("author"),
                item.get("insName"),
                item.get("rating"),
                Json(item),
            ]
        )
    if not values:
        return {"inserted": 0, "updated": 0, "skipped": skipped}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT news_code FROM news_items"
            " WHERE subject_type = %s AND subject_code = %s AND news_code = ANY(%s)",
            (subject_type, subject_code, [v[0] for v in values]),
        )
        existing = {row[0] for row in cur.fetchall()}
        execute_values(
            cur,
            _UPSERT_NEWS_SQL,
            values,
            template="(" + ", ".join(["%s"] * len(_NEWS_COLS)) + ", now())",
        )
    conn.commit()
    inserted = sum(1 for v in values if v[0] not in existing)
    return {"inserted": inserted, "updated": len(values) - inserted, "skipped": skipped}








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


# ---------------------------------------------------------------- 申万成分字典


