"""妙想窄池与资金流触发子集选择（issue #442 / T8，ADR 0037）。

共用窄池 = 当日 `stock_daily_qfq` 成交额前 75（复用 `select_amount_rank`，不二次过滤
ST/北交所/科创板；池可复算不存快照表）。本模块只读数据库，不发上游请求。

- 一致预期：当日 qfq 不可得时回退最近一个有 qfq 非空成交额行的交易日并披露
  `pool_date`（回退由调用方披露）；无任何可用 qfq 行 → 零请求、台账
  `error`（`pool_unavailable`）。TTL 14 自然日、每日预算 25 只、最久未取优先
  （无行最先，并列 `stock_code` 升序）。
- 个股主力资金流：只认当日（不回退）。触发子集 = 今日新进前 75（`new_in`）∪
  昨日新入且今日仍在前 75（`new_in_streak`）∪ 放量（`vol_surge`）∪ 涨跌幅前 5
  / 后 5（`gain_top5`/`loss_top5`），并集去重、`stock_code` 升序、不截断。
  reason 固定顺序逗号连接：`new_in,new_in_streak,vol_surge,gain_top5,loss_top5`。
  历史样本不足时对应规则不触发，不用前一日数据冒充；前日/昨日榜由
  `stock_daily_qfq` 历史 `amount` 现算（不存快照表），历史交易日按本地交易日历
  (`prev_trading_day`) 推。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Sequence
from zoneinfo import ZoneInfo

from qstock_core.read_model.repository import select_amount_rank
from qstock_core.utils.dates import prev_trading_day

NARROW_POOL_TOP_N = 75
CONSENSUS_TTL_DAYS = 14
CONSENSUS_DAILY_BUDGET = 25
CONSENSUS_BATCH_SIZE = 5
FLOW_BATCH_SIZE = 5
FLOW_VOL_LOOKBACK_DAYS = 10
FLOW_TOP_N = 5
FLOW_VOL_SURGE_MULTIPLIER = 1.5
REASON_ORDER = ("new_in", "new_in_streak", "vol_surge", "gain_top5", "loss_top5")

TZ8 = ZoneInfo("Asia/Shanghai")


def _day(day: str) -> date:
    return datetime.strptime(day, "%Y%m%d").date()


def resolve_consensus_pool(conn, trade_date: str) -> dict:
    """解析一致预期窄池（允许回退最近有 qfq 非空成交额行的交易日）。"""
    rows = select_amount_rank(conn, trade_date, NARROW_POOL_TOP_N)
    if rows:
        return {
            "pool_date": trade_date,
            "pool_fallback": False,
            "codes": [row["stock_code"] for row in rows],
            "pool_unavailable": False,
        }
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(trade_date) FROM stock_daily_qfq"
            " WHERE trade_date <= %s AND amount IS NOT NULL",
            (trade_date,),
        )
        fallback = cur.fetchone()[0]
    if not fallback:
        return {
            "pool_date": None,
            "pool_fallback": False,
            "codes": [],
            "pool_unavailable": True,
        }
    rows = select_amount_rank(conn, fallback, NARROW_POOL_TOP_N)
    if not rows:
        return {
            "pool_date": None,
            "pool_fallback": False,
            "codes": [],
            "pool_unavailable": True,
        }
    return {
        "pool_date": fallback,
        "pool_fallback": fallback != trade_date,
        "codes": [row["stock_code"] for row in rows],
        "pool_unavailable": False,
    }


def load_consensus_last_fetched(conn) -> dict[str, datetime]:
    """每只股票最近一次成功落库的 `fetched_at`（TTL 只认成功落库时间）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, MAX(fetched_at) FROM consensus_forecast"
            " GROUP BY stock_code"
        )
        return {code: fetched_at for code, fetched_at in cur.fetchall()}


def _shanghai_date(value: datetime) -> date:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TZ8).date()


def select_consensus_candidates(
    pool_codes: Sequence[str],
    last_fetched: dict[str, datetime],
    collect_day: str,
    *,
    codes_filter: Sequence[str] | None = None,
    ttl_days: int = CONSENSUS_TTL_DAYS,
    budget: int = CONSENSUS_DAILY_BUDGET,
) -> dict:
    """按 TTL/最久未取优先选择当日待采代码并应用 25 只预算。"""
    collect_date = _day(collect_day)
    pool = list(dict.fromkeys(pool_codes))
    pool_set = set(pool)
    last_dates: dict[str, date | None] = {
        code: (_shanghai_date(last_fetched[code]) if code in last_fetched else None)
        for code in pool
    }

    def _priority_key(code: str):
        last = last_dates.get(code)
        return (0 if last is None else 1, last or date.min, code)

    ordered_pool = sorted(pool, key=_priority_key)
    ignored_codes: list[str] = []
    if codes_filter is not None:
        requested = list(dict.fromkeys(str(c).strip() for c in codes_filter if str(c).strip()))
        requested_set = set(requested)
        ignored_codes = sorted(requested_set - pool_set)
        candidates = [code for code in ordered_pool if code in requested_set]
        # `--codes` 子集补采强制刷新，不受 TTL 过滤（仍受每日预算约束）
    else:
        candidates = []
        for code in ordered_pool:
            last = last_dates.get(code)
            if last is None:
                candidates.append(code)
                continue
            age_days = (collect_date - last).days
            if age_days >= ttl_days:
                candidates.append(code)

    selected = candidates[:budget]
    deferred = candidates[budget:]
    return {
        "selected": selected,
        "deferred": deferred,
        "deferred_codes": deferred,
        "ignored_codes": ignored_codes,
        "candidate_count": len(candidates),
        "due_count": len(candidates),
        "ttl_days": ttl_days,
        "budget": budget,
    }


def _top_codes(conn, trade_date: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code FROM stock_daily_qfq"
            " WHERE trade_date = %s AND amount IS NOT NULL"
            " ORDER BY amount DESC, stock_code ASC LIMIT %s",
            (trade_date, NARROW_POOL_TOP_N),
        )
        return [row[0] for row in cur.fetchall()]


def _previous_trading_days(trade_date: str, count: int) -> list[str]:
    days: list[str] = []
    cur = trade_date
    for _ in range(count):
        cur = prev_trading_day(cur)
        days.append(cur)
    return days


def select_flow_triggers(conn, trade_date: str) -> dict:
    """计算当日主力资金流触发子集与 reason（只认当日，不回退）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM stock_daily_qfq WHERE trade_date = %s LIMIT 1",
            (trade_date,),
        )
        has_rows = cur.fetchone() is not None
    if not has_rows:
        return {
            "pool_unavailable": True,
            "pool_date": trade_date,
            "pool_size": 0,
            "reasons": {},
            "codes": [],
        }
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, amount, change_percent FROM stock_daily_qfq"
            " WHERE trade_date = %s AND amount IS NOT NULL"
            " ORDER BY amount DESC, stock_code ASC LIMIT %s",
            (trade_date, NARROW_POOL_TOP_N),
        )
        pool_rows = [
            {"stock_code": code, "amount": amount, "change_percent": pct}
            for code, amount, pct in cur.fetchall()
        ]
    today_codes = [row["stock_code"] for row in pool_rows]
    today_set = set(today_codes)
    reason_map: dict[str, set[str]] = defaultdict(set)

    prev1, prev2 = _previous_trading_days(trade_date, 2)
    prev1_codes = _top_codes(conn, prev1)
    prev2_codes = _top_codes(conn, prev2)
    prev1_available = bool(prev1_codes)
    prev2_available = bool(prev2_codes)
    if prev1_available:
        prev1_set = set(prev1_codes)
        for code in today_set - prev1_set:
            reason_map[code].add("new_in")
        if prev2_available:
            prev2_set = set(prev2_codes)
            for code in (prev1_set - prev2_set) & today_set:
                reason_map[code].add("new_in_streak")

    # 放量：当日额严格 > 前 10 个交易日（不含当日）均额 × 1.5；不足 10 日不触发
    lookback_days = _previous_trading_days(trade_date, FLOW_VOL_LOOKBACK_DAYS)
    if len(lookback_days) == FLOW_VOL_LOOKBACK_DAYS and today_codes:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date, stock_code, amount FROM stock_daily_qfq"
                " WHERE trade_date = ANY(%s) AND stock_code = ANY(%s)",
                (lookback_days, today_codes),
            )
            hist: dict[tuple[str, str], float | None] = {
                (stock_code, day): amount
                for day, stock_code, amount in cur.fetchall()
            }
        for row in pool_rows:
            code = row["stock_code"]
            values: list[float] = []
            missing = False
            for day in lookback_days:
                value = hist.get((code, day))
                if value is None:
                    missing = True
                    break
                values.append(value)
            if missing:
                continue
            avg = sum(values) / FLOW_VOL_LOOKBACK_DAYS
            if avg > 0 and row["amount"] > avg * FLOW_VOL_SURGE_MULTIPLIER:
                reason_map[code].add("vol_surge")

    ranked = [row for row in pool_rows if row["change_percent"] is not None]
    top_gain = sorted(
        ranked,
        key=lambda r: (-r["change_percent"], r["stock_code"]),
    )[:FLOW_TOP_N]
    top_loss = sorted(
        ranked,
        key=lambda r: (r["change_percent"], r["stock_code"]),
    )[:FLOW_TOP_N]
    for row in top_gain:
        reason_map[row["stock_code"]].add("gain_top5")
    for row in top_loss:
        reason_map[row["stock_code"]].add("loss_top5")

    reasons = {
        code: ",".join(reason for reason in REASON_ORDER if reason in rule_set)
        for code, rule_set in reason_map.items()
        if rule_set
    }
    return {
        "pool_unavailable": False,
        "pool_date": trade_date,
        "pool_size": len(pool_rows),
        "reasons": reasons,
        "codes": sorted(reasons),
    }


__all__ = [
    "NARROW_POOL_TOP_N",
    "CONSENSUS_TTL_DAYS",
    "CONSENSUS_DAILY_BUDGET",
    "CONSENSUS_BATCH_SIZE",
    "FLOW_BATCH_SIZE",
    "REASON_ORDER",
    "resolve_consensus_pool",
    "load_consensus_last_fetched",
    "select_consensus_candidates",
    "select_flow_triggers",
]
