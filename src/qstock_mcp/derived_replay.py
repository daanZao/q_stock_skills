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

from qstock_core.domain.fields import STRONG_FIELDS
from qstock_core.utils.dates import normalize_date, trading_day_window, trading_days_between
from qstock_core.runtime.db import get_dsn
from qstock_core.read_model.ledger import already_collected
from qstock_mcp.ledger import record_collection
from qstock_core.utils.pg_tools import validate_backup
from .qfq_backfill import database_name
from qstock_core.read_model.repository import select_stock_list_snapshot
from qstock_core.read_model.derived import (
    DERIVED_SECTION,
    MULTI_ZT_MIN_COUNT,
    MULTI_ZT_WINDOW_DAYS,
    _canon,
    _row_key,
    _rows_sha256,
    _select_day_rows,
    check_strong_input,
    compute_strong_rows_frozen,
    strong_input_snapshots,
    verify_strong_delivery,
)
from qstock_core.runtime.runtime_policy import is_production_enabled

log = logging.getLogger(__name__)

RULE_VERSION = "strong-frozen-v1"
IMPLEMENTATION_VERSION = 1
DERIVED_SOURCE = "derived_replay"

DEFAULT_SAMPLE_SEED = 20261209

_UTC = timezone.utc


# ------------------------------------------------------------------ 通用辅助










def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=_canon) + "\n",
        encoding="utf-8",
    )


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()






# ------------------------------------------------------------------ 输入完整性




# ------------------------------------------------------------------ 派生计算核心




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






