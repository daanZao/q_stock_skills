"""共享只读查询与纯计算：派生重放的输入快照、强势股固定口径计算与申万兜底自算。
"""

import hashlib
import random
import json
import math
from datetime import datetime
from decimal import Decimal
from qstock_core.utils.dates import normalize_date, trading_day_window, trading_days_between
from qstock_core.domain.fields import STRONG_FIELDS
from qstock_core.read_model.ledger import already_collected
from typing import Any


DERIVED_SECTION = "strong_stocks_derived"

HIGH_WINDOW_DAYS = 60

MULTI_ZT_WINDOW_DAYS = 10

MULTI_ZT_MIN_COUNT = 2

def canon(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value

def row_key(row: dict) -> str:
    return json.dumps(
        {k: canon(row.get(k)) for k in ("trade_date",) + STRONG_FIELDS},
        ensure_ascii=False, sort_keys=True,
    )

def rows_sha256(rows: list[dict]) -> str:
    digest = hashlib.sha256()
    for row in sorted(rows, key=lambda r: (r["trade_date"], r["stock_code"])):
        digest.update(row_key(row).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()

def _num_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=1e-5, abs_tol=1e-4)

def _input_snapshot(conn, columns, query, params, window) -> dict:
    digest = hashlib.sha256()
    rows = 0
    with conn.cursor() as cur:
        cur.execute(query, params)
        for values in cur:
            row = dict(zip(columns, values, strict=True))
            encoded = json.dumps(
                {key: canon(value) for key, value in row.items()},
                ensure_ascii=False, sort_keys=True, default=canon,
            )
            digest.update(encoded.encode("utf-8"))
            digest.update(b"\n")
            rows += 1
    return {
        "window": window,
        "columns": list(columns),
        "rows": rows,
        "content_sha256": digest.hexdigest(),
    }

def strong_input_snapshots(conn, start: str, end: str) -> dict:
    days = trading_days_between(start, end)
    if not days:
        raise ValueError("派生导出窗口没有交易日")
    first_day = days[0]
    high_start = trading_day_window(HIGH_WINDOW_DAYS, first_day)[0]
    zt_start = trading_day_window(MULTI_ZT_WINDOW_DAYS, first_day)[0]
    qfq_columns = (
        "stock_code", "trade_date", "close", "change_percent", "volume", "amount",
        "turnover_rate", "adjustflag", "adjustment_status",
    )
    zt_columns = (
        "trade_date", "pool_type", "stock_code", "stock_name", "consecutive_boards",
    )
    ledger_columns = (
        "id", "trade_date", "started_at", "finished_at", "section", "status", "source",
        "rows", "error_kind", "detail",
    )
    return {
        "qfq": _input_snapshot(
            conn, qfq_columns,
            f"SELECT {', '.join(qfq_columns)} FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, stock_code",
            (high_start, end), {"start": high_start, "end": end},
        ),
        "zt_pool": _input_snapshot(
            conn, zt_columns,
            f"SELECT {', '.join(zt_columns)} FROM zt_pool"
            " WHERE pool_type='zt' AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, stock_code, stock_name, consecutive_boards",
            (zt_start, end), {"start": zt_start, "end": end},
        ),
        "zt_pool_ledger": _input_snapshot(
            conn, ledger_columns,
            f"SELECT {', '.join(ledger_columns)} FROM collection_log"
            " WHERE section='zt_pool' AND status IN ('ok', 'empty')"
            " AND trade_date BETWEEN %s AND %s"
            " ORDER BY trade_date, id",
            (zt_start, end), {"start": zt_start, "end": end},
        ),
    }

def check_strong_input(conn, trade_date: str) -> dict:
    """目标日输入完整性核验：60 日 qfq 窗 + 10 日 zt_pool 窗 + 参考事实。

    隔离（含 adjustflag=3）与 pending 不判输入缺口，只作分支级披露；
    其余必需输入不完整则 complete=False，阻止该日判为完整交付。
    """
    trade_date = normalize_date(trade_date)
    high_start, _ = trading_day_window(HIGH_WINDOW_DAYS, trade_date)
    zt_start, _ = trading_day_window(MULTI_ZT_WINDOW_DAYS, trade_date)
    high_days = trading_days_between(high_start, trade_date)
    zt_days = trading_days_between(zt_start, trade_date)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s GROUP BY trade_date",
            (high_start, trade_date),
        )
        qfq_covered = {r[0] for r in cur.fetchall()}
        cur.execute(
            "SELECT DISTINCT trade_date FROM collection_log"
            " WHERE section = 'zt_pool' AND status IN ('ok', 'empty')"
            " AND trade_date BETWEEN %s AND %s",
            (zt_start, trade_date),
        )
        zt_covered = {r[0] for r in cur.fetchall()}
        cur.execute(
            "SELECT DISTINCT stock_code FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s AND adjustflag = 3",
            (high_start, trade_date),
        )
        quarantined = sorted(r[0] for r in cur.fetchall())
        cur.execute(
            "SELECT DISTINCT stock_code FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s AND adjustment_status IS NOT NULL",
            (high_start, trade_date),
        )
        pending = sorted(r[0] for r in cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM stock_list")
        stock_list_rows = cur.fetchone()[0]
    qfq_missing = [d for d in high_days if d not in qfq_covered]
    zt_missing = [d for d in zt_days if d not in zt_covered]
    complete = not qfq_missing and not zt_missing and stock_list_rows > 0
    return {
        "trade_date": trade_date,
        "complete": complete,
        "high_start": high_start,
        "zt_start": zt_start,
        "qfq_days_missing": qfq_missing,
        "zt_pool_days_missing": zt_missing,
        "stock_list_rows": stock_list_rows,
        "quarantined_codes": quarantined,
        "pending_codes": pending,
    }

def compute_strong_rows_frozen(conn, trade_date: str, check: dict | None = None) -> dict:
    """显式固定口径自算强势股。仅在输入完整时调用（check.complete 为真）。

    返回 rows（STRONG_FIELDS 键集）与分支级披露；60 日新高分支对隔离/pending
    股票整窗不可用，多次涨停分支只依赖 zt_pool。
    """
    check = check or check_strong_input(conn, trade_date)
    if not check["complete"]:
        raise ValueError(f"{trade_date} 输入不完整，禁止派生计算: {check}")
    trade_date = check["trade_date"]
    high_start, zt_start = check["high_start"], check["zt_start"]
    blocked = set(check["quarantined_codes"]) | set(check["pending_codes"])
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, close, change_percent, volume, amount, turnover_rate"
            " FROM stock_daily_qfq WHERE trade_date = %s AND adjustflag = 2",
            (trade_date,),
        )
        today = {
            r[0]: {
                "close": r[1], "change_percent": r[2], "volume": r[3],
                "amount": r[4], "turnover_rate": r[5],
            }
            for r in cur.fetchall()
        }
        cur.execute(
            "SELECT stock_code, MAX(close) FROM stock_daily_qfq"
            " WHERE trade_date BETWEEN %s AND %s AND adjustflag = 2"
            " GROUP BY stock_code",
            (high_start, trade_date),
        )
        max_close = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute(
            "SELECT stock_code, COUNT(*), MAX(stock_name), MAX(consecutive_boards)"
            " FROM zt_pool WHERE pool_type = 'zt' AND trade_date BETWEEN %s AND %s"
            " GROUP BY stock_code",
            (zt_start, trade_date),
        )
        zt_stats = {
            r[0]: {"count": r[1], "name": r[2], "boards": r[3]}
            for r in cur.fetchall()
        }
        cur.execute(
            "SELECT stock_code, MAX(consecutive_boards) FROM zt_pool"
            " WHERE pool_type = 'zt' AND trade_date = %s GROUP BY stock_code",
            (trade_date,),
        )
        today_boards = {r[0]: r[1] for r in cur.fetchall()}
    selected: dict[str, dict] = {}
    for code in sorted(set(today) | set(zt_stats)):
        row = today.get(code) or {}
        close = row.get("close")
        is_high = (
            code not in blocked
            and close is not None
            and max_close.get(code) is not None
            and close >= max_close[code]
        )
        stat = zt_stats.get(code)
        multi_zt = stat is not None and stat["count"] >= MULTI_ZT_MIN_COUNT
        if not (is_high or multi_zt):
            continue
        reasons = []
        if is_high:
            reasons.append("60日新高")
        if multi_zt and stat is not None:
            reasons.append(f"多次涨停（近{MULTI_ZT_WINDOW_DAYS}日 {stat['count']} 次）")
        selected[code] = {
            "stock_code": code,
            "stock_name": None,
            "latest_price": close,
            "change_percent": row.get("change_percent"),
            "volume": row.get("volume"),
            "amount": row.get("amount"),
            "turnover_rate": row.get("turnover_rate"),
            "market_cap": None,
            "consecutive_boards": today_boards.get(code),
            "industry": None,
            "reason": "+".join(reasons),
            "_zt_name": stat["name"] if stat else None,
        }
    names: dict[str, str] = {}
    if selected:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock_code, stock_name FROM stock_list"
                f" WHERE stock_code IN ({', '.join(['%s'] * len(selected))})",
                list(selected),
            )
            names = {r[0]: r[1] for r in cur.fetchall()}
    rows = []
    for code, row in selected.items():
        row["stock_name"] = names.get(code) or row.pop("_zt_name")
        row.pop("_zt_name", None)
        rows.append(row)
    rows.sort(key=lambda r: r["stock_code"])
    return {
        "trade_date": trade_date,
        "rows": rows,
        "quarantined_codes": check["quarantined_codes"],
        "pending_codes": check["pending_codes"],
        "high_start": high_start,
        "zt_start": zt_start,
    }

def select_day_rows(conn, trade_date: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT trade_date, {', '.join(STRONG_FIELDS)} FROM strong_stocks"
            " WHERE trade_date = %s ORDER BY stock_code",
            (trade_date,),
        )
        cols = ("trade_date",) + STRONG_FIELDS
        return [dict(zip(cols, r)) for r in cur.fetchall()]

def verify_strong_delivery(conn, start: str, end: str) -> dict:
    """全量机检：逐日重算输入完整性与派生结果，与库内行逐字段比对。

    证明日期/覆盖/输入完整性/原子替换（修订落选不残留）与输出哈希；
    窗口外不得存在派生台账（前置输入未被误写为目标结果）。
    """
    start, end = normalize_date(start), normalize_date(end)
    days = trading_days_between(start, end)
    reports = []
    all_rows: list[dict] = []
    for day in days:
        check = check_strong_input(conn, day)
        actual = select_day_rows(conn, day)
        all_rows.extend(actual)
        expected = compute_strong_rows_frozen(conn, day, check)["rows"] if check["complete"] else None
        mismatches = []
        if expected is not None:
            exp_by_code = {r["stock_code"]: r for r in expected}
            act_by_code = {r["stock_code"]: r for r in actual}
            for code in sorted(set(exp_by_code) | set(act_by_code)):
                exp, act = exp_by_code.get(code), act_by_code.get(code)
                if exp is None or act is None:
                    mismatches.append({"stock_code": code, "kind": "missing_or_stale_row"})
                    continue
                for field in STRONG_FIELDS:
                    a, b = exp.get(field), act.get(field)
                    same = _num_eq(a, b) if field in (
                        "latest_price", "change_percent", "amount", "turnover_rate", "market_cap",
                    ) else a == b
                    if not same:
                        mismatches.append({"stock_code": code, "field": field, "expected": canon(a), "actual": canon(b)})
        ledger_ok = already_collected(conn, day, DERIVED_SECTION)
        passed = check["complete"] and ledger_ok and not mismatches
        reports.append({
            "trade_date": day, "passed": passed, "rows": len(actual),
            "input_complete": check["complete"], "ledger_ok": ledger_ok,
            "mismatches": mismatches,
        })
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT trade_date FROM collection_log"
            " WHERE section = %s AND status IN ('ok', 'empty')"
            " AND (trade_date < %s OR trade_date > %s) ORDER BY trade_date",
            (DERIVED_SECTION, start, end),
        )
        outside_days = [r[0] for r in cur.fetchall()]
    return {
        "all_passed": all(r["passed"] for r in reports) and not outside_days,
        "window": {"start": start, "end": end},
        "days": reports,
        "outside_window_derived_days": outside_days,
        "rows": len(all_rows),
        "content_sha256": rows_sha256(all_rows),
    }

def check_sw_window(conn, start: str, end: str) -> dict:
    """窗口内申万只读官网 trend/current 落库行；缺日披露缺口，不转自算。"""
    start, end = normalize_date(start), normalize_date(end)
    days = []
    for day in trading_days_between(start, end):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FILTER (WHERE source IS NULL) AS current_rows,"
                " COUNT(*) FILTER (WHERE source = 'swsresearch') AS trend_rows"
                " FROM market_boards WHERE trade_date = %s",
                (day,),
            )
            current_rows, trend_rows = cur.fetchone()
        basis = "current" if current_rows else ("trend" if trend_rows else None)
        days.append({
            "trade_date": day, "basis": basis,
            "current_rows": current_rows, "trend_rows": trend_rows,
            "covered": basis is not None,
        })
    return {
        "window": {"start": start, "end": end},
        "days": days,
        "missing_days": [d["trade_date"] for d in days if not d["covered"]],
        "selfcalc_history_rows": 0,
        "note": "历史缺失只披露，不转自算；不引入当前成分历史回看",
    }

_SW_FALLBACK_AGG_SQL = """
WITH pit AS (
    SELECT DISTINCT ON (stock_code) stock_code, board_code
    FROM sw_industry_class
    WHERE source_system = 'sw' AND effective_date <= to_date(%s, 'YYYYMMDD')
    ORDER BY stock_code, effective_date DESC
),
agg AS (
    SELECT CASE WHEN %s = 1 THEN substr(p.board_code, 1, 2) || '0000'
                ELSE substr(p.board_code, 1, 4) || '00' END AS industry_code,
           SUM(d.change_percent * d.amount)
               FILTER (WHERE d.change_percent IS NOT NULL AND d.amount IS NOT NULL)
           / NULLIF(SUM(d.amount)
               FILTER (WHERE d.change_percent IS NOT NULL AND d.amount IS NOT NULL), 0)
               AS change_pct,
           COUNT(*) FILTER (WHERE d.change_percent > 0 AND d.amount IS NOT NULL) AS up_count,
           COUNT(*) FILTER (WHERE d.change_percent < 0 AND d.amount IS NOT NULL) AS down_count,
           COUNT(*) FILTER (WHERE d.change_percent = 0 AND d.amount IS NOT NULL) AS flat_count,
           SUM(d.amount) AS amount,
           COUNT(*) AS stock_count,
           COUNT(*) FILTER (WHERE d.change_percent IS NOT NULL AND d.amount IS NOT NULL)
               AS counted_count
    FROM pit p
    LEFT JOIN stock_daily_qfq d ON d.stock_code = p.stock_code
        AND d.trade_date = %s
    {where}
    GROUP BY 1
    HAVING COUNT(d.stock_code) > 0
)
SELECT a.industry_code, m.name AS industry_name, a.change_pct,
       a.up_count, a.down_count, a.flat_count,
       a.amount, a.stock_count, a.counted_count
FROM agg a
LEFT JOIN sw_industry_meta m ON m.industry_code = a.industry_code
ORDER BY a.industry_code
"""

def compute_sw_fallback_rows(
    conn, trade_date: str, *, today: str, level: int = 1, prefix: str | None = None,
) -> dict:
    """当日成交额加权自算；today 强制当日边界，供 current 降级或交叉验证。

    历史日调用直接 ValueError——历史只读官网 trend，缺失不转自算。
    输入为当日 qfq 表的非价格字段（change_percent/amount，与复权无关）；
    可计算但保留 pending/混合隔离披露。只返回行，不落库。
    """
    trade_date, today = normalize_date(trade_date), normalize_date(today)
    if trade_date != today:
        raise ValueError("申万自算仅限当日研究/诊断；历史缺失不转自算")
    if level not in (1, 2):
        raise ValueError(f"非法 level: {level!r}")
    where = "WHERE p.board_code LIKE %s" if prefix is not None else ""
    args = [trade_date, level, trade_date]
    if prefix is not None:
        args.append(prefix + "%")
    with conn.cursor() as cur:
        cur.execute(_SW_FALLBACK_AGG_SQL.format(where=where), args)
        rows = [
            {
                "industry_code": code, "industry_name": name,
                "change_pct": round(float(pct), 4) if pct is not None else None,
                "up_count": up, "down_count": down, "flat_count": flat,
                "amount": round(float(amt), 2) if amt is not None else None,
                "stock_count": stocks, "counted_count": counted,
                "basis": "sw_amount_weighted_fallback",
            }
            for code, name, pct, up, down, flat, amt, stocks, counted in cur.fetchall()
        ]
        cur.execute(
            "SELECT DISTINCT stock_code FROM stock_daily_qfq"
            " WHERE trade_date = %s AND adjustment_status IS NOT NULL ORDER BY stock_code",
            (trade_date,),
        )
        pending_codes = [row[0] for row in cur.fetchall()]
        cur.execute(
            "SELECT DISTINCT stock_code FROM stock_daily_qfq"
            " WHERE trade_date = %s AND adjustflag = 3 ORDER BY stock_code",
            (trade_date,),
        )
        quarantined_codes = [row[0] for row in cur.fetchall()]
    return {
        "trade_date": trade_date,
        "level": level,
        "rows": rows,
        "pending_disclosure": {
            "stocks": len(pending_codes),
            "codes": pending_codes,
            "note": "非价格字段可计算，pending 仅披露",
        },
        "quarantined_codes": quarantined_codes,
        "upstream_requests": 0,
    }


DEFAULT_SAMPLE_SEED = 20261209

def sample_strong_delivery(conn, start: str, end: str, *, seed: int = DEFAULT_SAMPLE_SEED) -> dict:
    """独立抽样：Python 侧重算规则（不经 SQL 聚合路径），复核入选理由与负例。"""
    start, end = normalize_date(start), normalize_date(end)
    rng = random.Random(seed)
    findings = []
    for day in trading_days_between(start, end):
        actual = {r["stock_code"]: r for r in select_day_rows(conn, day)}
        if not actual:
            continue
        check = check_strong_input(conn, day)
        blocked = set(check["quarantined_codes"]) | set(check["pending_codes"])
        picked = rng.sample(sorted(actual), min(5, len(actual)))
        negatives = [c for c in ("600519", "000001") if c not in actual]
        for code in picked + negatives:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT trade_date, close FROM stock_daily_qfq"
                    " WHERE stock_code = %s AND trade_date BETWEEN %s AND %s"
                    " AND adjustflag = 2 ORDER BY trade_date",
                    (code, check["high_start"], day),
                )
                closes = cur.fetchall()
                cur.execute(
                    "SELECT COUNT(*) FROM zt_pool WHERE stock_code = %s"
                    " AND pool_type = 'zt' AND trade_date BETWEEN %s AND %s",
                    (code, check["zt_start"], day),
                )
                zt_count = cur.fetchone()[0]
            today_close = next((c for d, c in closes if d == day), None)
            is_high = (
                code not in blocked and today_close is not None and closes
                and today_close >= max(c for _, c in closes if c is not None)
            )
            multi_zt = zt_count >= MULTI_ZT_MIN_COUNT
            expected_selected = bool(is_high or multi_zt)
            ok = (code in actual) == expected_selected
            if ok and code in actual:
                reasons = []
                if is_high:
                    reasons.append("60日新高")
                if multi_zt:
                    reasons.append(f"多次涨停（近{MULTI_ZT_WINDOW_DAYS}日 {zt_count} 次）")
                ok = actual[code]["reason"] == "+".join(reasons)
            findings.append({
                "trade_date": day, "stock_code": code, "passed": ok,
                "expected_selected": expected_selected, "in_delivery": code in actual,
            })
    failed = [f for f in findings if not f["passed"]]
    return {
        "all_passed": not failed,
        "seed": seed,
        "window": {"start": start, "end": end},
        "sampled": len(findings),
        "failures": failed,
        "note": "抽样只复核规则与结果，不替代全量覆盖证明",
    }
