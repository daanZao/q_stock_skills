"""固定口径输入的派生计算、连续窗口重放与交付核验（issue #224，spec #203，ADR 0021）。

本模块显式读取 #223 冻结并恢复的直接接口事实（stock_daily_qfq / zt_pool /
stock_list / sw_industry_class / sw_industry_meta / market_boards）；纯本地重放，
上游请求数为 0，缺事实只报告缺口，
不自动转为重新采集。#215 的 tools_strong 公共入口复用同一核心，并只在公共适配层
补充混合窗口的价格屏蔽与有效非价格字段，不改变本模块已交付的选股结果。

- 强势股规则（ADR 0012 口径不变）：60 交易日 qfq 收盘新高 ∪ 近 10 交易日
  zt_pool 涨停（pool_type='zt'）≥ 2 次；reason 规则文本与旧自算一致。
- 输入完整性：每个目标日先核验 60 日 qfq 窗口（窗口内每个交易日全市场有行）
  与 10 日 zt_pool 窗口（窗口内每个交易日有 ok/empty 采集台账）。zt_pool 缺失
  是输入缺口，不是"零涨停"；不完整日不判完整交付、不写派生行。
- 含 adjustflag=3 的窗口对 qfq 依赖分支（60 日新高）整窗不可用（#226）：相关
  股票不取其中的 2 行拼凑，只作隔离披露；多次涨停分支仅依赖 zt_pool 不受影响。
  adjustment_status 非空为 pending 披露，同样只影响 60 日新高分支。
- 成功日事务内整日替换 strong_stocks（空结果日清除旧行、修订落选行不残留）；
  失败日保留旧版本并可断点重试；台账区分完整重放(ok)/空结果(empty)/
  输入不足(error/input_incomplete)/失败(error/derived_failed)。
- 申万：历史只读官网 trend/current 落库行，缺日只披露不转自算；成交额加权
  自算仅供研究/诊断（compute_sw_fallback_rows 以 today 参数强制当日边界），
  与官网指数未证明对齐，不进入正式报告。非价格字段 change_percent/amount 与
  复权口径无关，pending/混合隔离仅披露不阻断非价格计算。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import random
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from subprocess import CalledProcessError
from typing import Any

import psycopg2  # type: ignore[import-untyped]
from psycopg2.extras import execute_values  # type: ignore[import-untyped]

from .adapters.base import STRONG_FIELDS
from qstock_core.utils.dates import normalize_date, trading_day_window, trading_days_between
from qstock_core.runtime.db import get_dsn
from .ledger import already_collected, record_collection
from qstock_core.utils.pg_tools import validate_backup
from .qfq_backfill import database_name
from qstock_core.read_model.repository import select_stock_list_snapshot
from qstock_core.runtime.runtime_policy import is_production_enabled

log = logging.getLogger(__name__)

RULE_VERSION = "strong-frozen-v1"
IMPLEMENTATION_VERSION = 1
DERIVED_SECTION = "strong_stocks_derived"
DERIVED_SOURCE = "derived_replay"

HIGH_WINDOW_DAYS = 60
MULTI_ZT_WINDOW_DAYS = 10
MULTI_ZT_MIN_COUNT = 2
DEFAULT_SAMPLE_SEED = 20261209

_UTC = timezone.utc


# ------------------------------------------------------------------ 通用辅助


def _canon(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _row_key(row: dict) -> str:
    return json.dumps(
        {k: _canon(row.get(k)) for k in ("trade_date",) + STRONG_FIELDS},
        ensure_ascii=False, sort_keys=True,
    )


def _rows_sha256(rows: list[dict]) -> str:
    digest = hashlib.sha256()
    for row in sorted(rows, key=lambda r: (r["trade_date"], r["stock_code"])):
        digest.update(_row_key(row).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _num_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=1e-5, abs_tol=1e-4)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=_canon) + "\n",
        encoding="utf-8",
    )


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _input_snapshot(conn, columns, query, params, window) -> dict:
    digest = hashlib.sha256()
    rows = 0
    with conn.cursor() as cur:
        cur.execute(query, params)
        for values in cur:
            row = dict(zip(columns, values, strict=True))
            encoded = json.dumps(
                {key: _canon(value) for key, value in row.items()},
                ensure_ascii=False, sort_keys=True, default=_canon,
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


# ------------------------------------------------------------------ 输入完整性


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


# ------------------------------------------------------------------ 派生计算核心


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


# ------------------------------------------------------------------ 连续窗口重放


def replace_strong_day_rows(conn, trade_date: str, rows: list[dict]) -> int:
    """事务内整日替换：DELETE 当日旧行 + INSERT 新行，同一 commit（原子）。"""
    cols = ("trade_date",) + STRONG_FIELDS
    with conn.cursor() as cur:
        cur.execute("DELETE FROM strong_stocks WHERE trade_date = %s", (trade_date,))
        if rows:
            execute_values(
                cur,
                f"INSERT INTO strong_stocks ({', '.join(cols)}) VALUES %s",
                [[trade_date] + [row.get(f) for f in STRONG_FIELDS] for row in rows],
                template="(" + ", ".join(["%s"] * len(cols)) + ")",
            )
    conn.commit()
    return len(rows)


def replay_strong_window(conn, start: str, end: str, *, force: bool = False) -> dict:
    """在连续窗口内逐日完整重放强势股；纯本地，上游请求数为 0。

    断点：非 force 时已有 ok/empty 派生台账的日期跳过；输入不足/失败日保留
    旧行，修复后重跑即可续跑。delivery_complete 仅当窗口内每个交易日都取得
    ok/empty 派生台账（含本次跳过）时为真。
    """
    start, end = normalize_date(start), normalize_date(end)
    days = trading_days_between(start, end)
    results: list[dict] = []
    for day in days:
        if not force and already_collected(conn, day, DERIVED_SECTION):
            results.append({"trade_date": day, "status": "skipped"})
            continue
        check = check_strong_input(conn, day)
        if not check["complete"]:
            gaps = {
                "qfq_days_missing": check["qfq_days_missing"],
                "zt_pool_days_missing": check["zt_pool_days_missing"],
                "stock_list_rows": check["stock_list_rows"],
            }
            record_collection(
                conn, trade_date=day, section=DERIVED_SECTION, status="error",
                source=DERIVED_SOURCE, rows=0, error_kind="input_incomplete",
                detail=f"输入缺口: {json.dumps(gaps, ensure_ascii=False)}",
            )
            results.append({"trade_date": day, "status": "input_incomplete", **gaps})
            continue
        try:
            computed = compute_strong_rows_frozen(conn, day, check)
            n = replace_strong_day_rows(conn, day, computed["rows"])
        except Exception as exc:  # noqa: BLE001 - 失败日保留旧版本，可断点重试
            conn.rollback()
            log.exception("derived 重放失败: %s", day)
            record_collection(
                conn, trade_date=day, section=DERIVED_SECTION, status="error",
                source=DERIVED_SOURCE, rows=0, error_kind="derived_failed",
                detail=f"{type(exc).__name__}: {exc}",
            )
            results.append({"trade_date": day, "status": "failed", "error": str(exc)})
            continue
        empty = n == 0
        record_collection(
            conn, trade_date=day, section=DERIVED_SECTION,
            status="empty" if empty else "ok", source=DERIVED_SOURCE, rows=n,
            detail=(
                f"{RULE_VERSION}: 60日新高 ∪ zt_pool 近10日≥2次；"
                f"隔离 {len(computed['quarantined_codes'])} 只 / "
                f"pending {len(computed['pending_codes'])} 只（仅影响新高分支）"
            ),
        )
        results.append({
            "trade_date": day, "status": "empty" if empty else "ok", "rows": n,
            "quarantined_codes": computed["quarantined_codes"],
            "pending_codes": computed["pending_codes"],
        })
    summary = {
        key: sum(1 for r in results if r["status"] == key)
        for key in ("ok", "empty", "input_incomplete", "failed", "skipped")
    }
    delivery_complete = all(
        already_collected(conn, day, DERIVED_SECTION) for day in days
    ) if days else False
    return {
        "status": "error" if summary["failed"] else "ok",
        "tool": "derived-replay",
        "rule_version": RULE_VERSION,
        "window": {"start": start, "end": end},
        "days": results,
        "summary": summary,
        "delivery_complete": delivery_complete,
        "upstream_requests": 0,
    }


# ------------------------------------------------------------------ 全量机检与独立抽样


def _select_day_rows(conn, trade_date: str) -> list[dict]:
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
        actual = _select_day_rows(conn, day)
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
                        mismatches.append({"stock_code": code, "field": field, "expected": _canon(a), "actual": _canon(b)})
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
        "content_sha256": _rows_sha256(all_rows),
    }


def sample_strong_delivery(conn, start: str, end: str, *, seed: int = DEFAULT_SAMPLE_SEED) -> dict:
    """独立抽样：Python 侧重算规则（不经 SQL 聚合路径），复核入选理由与负例。"""
    start, end = normalize_date(start), normalize_date(end)
    rng = random.Random(seed)
    findings = []
    for day in trading_days_between(start, end):
        actual = {r["stock_code"]: r for r in _select_day_rows(conn, day)}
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


# ------------------------------------------------------------------ 派生工件导出


def export_derived_delivery(
    conn, start: str, end: str, report_dir: str, *, input_manifest: str,
    seed: int = DEFAULT_SAMPLE_SEED, production_imported: bool = False,
) -> dict:
    """机检 + 抽样全过后导出派生工件，绑定直接输入哈希与规则/实现版本。"""
    start, end = normalize_date(start), normalize_date(end)
    out = Path(report_dir)
    verify = verify_strong_delivery(conn, start, end)
    _write_json(out / "verify.json", verify)
    if not verify["all_passed"]:
        return {"status": "error", "stage": "verify", "verify": verify}
    sample = sample_strong_delivery(conn, start, end, seed=seed)
    _write_json(out / "sample.json", sample)
    if not sample["all_passed"]:
        return {"status": "error", "stage": "sample", "sample": sample}
    input_path = Path(input_manifest)
    input_doc = json.loads(input_path.read_text(encoding="utf-8"))
    rows: list[dict] = []
    for day in trading_days_between(start, end):
        rows.extend(_select_day_rows(conn, day))
    data_path = out / "data" / "strong_stocks.jsonl.gz"
    data_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(data_path, "wt", encoding="utf-8") as fh:
        for row in rows:
            fh.write(_row_key(row) + "\n")
    manifest = {
        "schema_version": 2,
        "issue": 224,
        "rule_version": RULE_VERSION,
        "implementation_version": IMPLEMENTATION_VERSION,
        "created_at": datetime.now(_UTC).isoformat(timespec="seconds"),
        "window": {"start": start, "end": end},
        "input": {
            "role": "frozen_baseline",
            "manifest_path": str(input_path),
            "manifest_file_sha256": _file_sha256(input_path),
            "run_id": input_doc.get("run_id"),
            "families": {
                name: fam.get("manifest_sha256")
                for name, fam in (input_doc.get("families") or {}).items()
            },
        },
        "effective_inputs": {
            **strong_input_snapshots(conn, start, end),
            "stock_list": select_stock_list_snapshot(conn),
        },
        "output": {
            "rows": len(rows),
            "content_sha256": _rows_sha256(rows),
            "data": {"relative_path": "data/strong_stocks.jsonl.gz", "file_sha256": _file_sha256(data_path)},
        },
        "verify": {"all_passed": True, "content_sha256": verify["content_sha256"]},
        "sample": {"all_passed": True, "seed": seed, "sampled": sample["sampled"]},
        "delivery_complete": True,
        "consumer_migration_allowed": True,
        "production_imported": production_imported,
        "consumer_migrated": False,
        "cutover": False,
        "note": "派生交付不等于 #215/#216 消费者迁移或 #219 生产切读完成",
    }
    _write_json(out / "manifest.json", manifest)
    return {"status": "ok", "stage": "exported", "manifest": manifest}


# ------------------------------------------------------------------ 固定 CLI 核心入口


def run_derived_replay(
    *, start: str, end: str, force: bool = False, report_dir: str | None = None,
    input_manifest: str | None = None, export: bool = False,
    seed: int = DEFAULT_SAMPLE_SEED, source_dsn: str | None = None,
    allow_production: bool = False, backup_path: str | None = None,
) -> dict:
    """qstock-scheduler derived-replay 的核心入口（issue #224/#218）。

    测试库可直接运行；生产必须显式 allow_production=True 且开启生产写开关，
    并满足导出与备份约束。--export 必须显式绑定 #223 输入 manifest。
    """
    tool = "derived-replay"

    def _error(message: str, kind: str) -> dict:
        return {"status": "error", "tool": tool, "error": message, "error_kind": kind}

    if export and not input_manifest:
        return _error("--export 必须提供 --input-manifest 绑定直接输入哈希", "invalid_args")
    try:
        start_n, end_n = normalize_date(start), normalize_date(end)
    except ValueError as exc:
        return _error(str(exc), "invalid_args")
    try:
        conn = psycopg2.connect(source_dsn or get_dsn())
    except Exception as exc:  # noqa: BLE001
        return _error(f"数据库连接失败: {exc}", "db_unavailable")
    try:
        production = not database_name(conn).startswith("qstock_test")
        if production:
            if not allow_production:
                return _error(
                    "derived-replay 生产调用必须经固定 CLI 并显式授权",
                    "test_db_required",
                )
            if not is_production_enabled():
                return _error(
                    "生产派生重放需要 QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true",
                    "production_write_disabled",
                )
            if not export:
                return _error(
                    "生产派生重放必须 --export 执行全量机检与独立抽样",
                    "production_export_required",
                )
            if not backup_path:
                return _error("生产派生重放必须提供 --backup", "backup_required")
            try:
                validate_backup(backup_path)
            except (OSError, CalledProcessError) as exc:
                return _error(f"派生回滚备份无法列出内容: {exc}", "backup_invalid")
        result = replay_strong_window(conn, start_n, end_n, force=force)
        if export and result["status"] == "ok":
            assert input_manifest is not None  # 入口已校验 --export 必填
            out_dir = report_dir or f"files/derived-delivery-224_{start_n}_{end_n}"
            exported = export_derived_delivery(
                conn, start_n, end_n, out_dir, input_manifest=input_manifest, seed=seed,
                production_imported=production,
            )
            result["export"] = exported
            if exported["status"] != "ok":
                result["status"] = "error"
        return result
    except ValueError as exc:
        return _error(str(exc), "invalid_args")
    except Exception as exc:  # noqa: BLE001
        log.exception("derived-replay 失败")
        return _error(f"derived-replay 失败: {exc}", "derived_failed")
    finally:
        conn.close()


# ------------------------------------------------------------------ 申万：历史只读 + 当日降级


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
