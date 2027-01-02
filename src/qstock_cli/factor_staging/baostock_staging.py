"""Baostock 退市股/全量代码 raw 日线与复权因子 staging 采集（#462 D0）。

节流与租约纪律注释（AGENTS「数据源与性能纪律」、ADR 0019）：
- 复用 `qstock_core.runtime.baostock_api.BaostockApi` 单会话节流（默认随机 50–888ms，#225；
  新默认值长期安全性「待验证」），单请求 60s 超时，`10001001` 重登一次重试，`10001011` 致命零重试；
  连续 3 个逻辑查询连接失败熔断。本工具不绕过 `BaostockApi` 自建裸会话。
- 实例租约：只有显式 `approve_lease=True`（CLI `--approve-lease`）后才 acquire；租约归属 `cli + PID + instance_id`，
  冲突抛 `baostock_locked`，不重试、不静默换源；仅释放本进程自己 acquire 的租约（`force=False`），
  先关闭 API 会话（logout）再 release。
- 日预算：`BaostockBudget` 协议动作计入本地自然日额度（官方 50,000/日且禁止并发；login/logout 计入额度为保守假设
  「待官方确认」），45,000 警告、50,000 停止。大回填不得与 morning/close/daily 并发——默认拒绝在
  Asia/Shanghai 07:00–09:30、14:45–17:00 批窗口运行（可用 `--ignore-quiet-window` 显式覆盖）。
- 生产 `map_stock_basic_rows` 只保留 status='1' 且在 `qfq-backfill` 使用，严禁改动；本模块提供独立
  `map_baostock_stock_basic` 保留 `status='0'` 退市代码，不写入 PG `stock_list`，不推送 `qfq-backfill`。
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from qstock_core.runtime.baostock_errors import (
    BaostockBlacklisted,
    BaostockBudgetExhausted,
    BaostockError,
    BaostockLocked,
    BaostockLoginLimit,
)

from .common import (
    ADJUST_FACTOR_5_FIELDS,
    HOLDOUT_START_YMD,
    RAW_14_FIELDS,
    STAGING_MANIFEST_SCHEMA,
    ContentValidationError,
    ContentValidationRefusalError,
    FactorStagingError,
    atomic_write_json,
    load_json_file,
    mask_secret,
    sha256_file,
    to_iso_date,
    to_ymd,
    write_parquet_rows,
)

STOCK_BASIC_RAW_FIELDS: tuple[str, ...] = ("code", "code_name", "ipoDate", "outDate", "type", "status")
A_SHARE_PREFIXES: tuple[str, ...] = ("sh.6", "sz.0", "sz.3")
INDEX_PREFIX_EXCLUSIONS: tuple[str, ...] = ("sz.399",)
FATAL_BAOSTOCK_ERRORS = (BaostockLocked, BaostockBudgetExhausted, BaostockBlacklisted, BaostockLoginLimit)

BAOSTOCK_TASKS = ("stock_basic", "raw_daily", "adjust_factor")


def map_baostock_stock_basic(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """独立 stock_basic 映射：保留 A 股 `status='0'` 退市代码，过滤指数与非股票类型。

    不改动 `qstock_cli.adapters.baostock_adapter.map_stock_basic_rows`。
    """
    out: list[dict[str, Any]] = []
    for r in rows:
        code = str(r.get("code") or "").strip()
        rtype = str(r.get("type") if r.get("type") is not None else "1").strip()
        if not code.startswith(A_SHARE_PREFIXES) or code.startswith(INDEX_PREFIX_EXCLUSIONS):
            continue
        if rtype != "1":
            continue
        out.append({
            "code": code,
            "code_name": str(r.get("code_name") or ""),
            "ipoDate": str(r.get("ipoDate") or ""),
            "outDate": str(r.get("outDate") or ""),
            "type": rtype,
            "status": str(r.get("status") if r.get("status") is not None else ""),
            "stock_code": code.split(".")[-1],
            "list_date": to_iso_date(r.get("ipoDate")) if r.get("ipoDate") else "",
            "delist_date": to_iso_date(r.get("outDate")) if r.get("outDate") else "",
        })
    out.sort(key=lambda x: x["code"])
    return out


def _in_quiet_window(now: datetime) -> bool:
    t = now.timetz().replace(tzinfo=None) if now.tzinfo else now.time()
    return (dtime(7, 0) <= t < dtime(9, 30)) or (dtime(14, 45) <= t < dtime(17, 0))


def normalize_bs_code(raw: str) -> str:
    s = str(raw).strip()
    if s.startswith(("sh.", "sz.")):
        return s
    if s.endswith((".SH", ".SZ")):
        num, ex = s.split(".")
        return f"{ex.lower()}.{num}"
    if len(s) == 6 and s.isdigit():
        return ("sh." if s.startswith("6") else "sz.") + s
    raise ValueError(f"无法识别 Baostock 代码: {raw}")


def _qr_to_dicts(res: Any, expected_fields: Sequence[str]) -> list[dict[str, Any]]:
    if isinstance(res, list):
        dicts = [dict(r) for r in res]
        fields_present = set(expected_fields)
        for r in dicts:
            if not fields_present.issubset(r.keys()):
                raise ContentValidationError(f"返回字典行缺字段 {sorted(fields_present - set(r.keys()))}")
        return dicts
    fields = list(getattr(res, "fields", []) or [])
    raw_rows = getattr(res, "rows", None)
    if raw_rows is None:
        raise ContentValidationError("上游返回对象缺少 rows")
    for f in expected_fields:
        if f not in fields:
            raise ContentValidationError(f"上游 fields 缺少必需字段 {f}（实际 {fields}）")
    out: list[dict[str, Any]] = []
    for row in raw_rows:
        if len(row) != len(fields):
            raise ContentValidationError(f"上游行长度 {len(row)} 与 fields 长度 {len(fields)} 不一致")
        m = dict(zip(fields, row))
        out.append({f: ("" if m.get(f) is None else str(m.get(f))) for f in expected_fields})
    return out


def run_baostock_raw_staging(
    *,
    out_dir: str | Path,
    tasks: Sequence[str] = BAOSTOCK_TASKS,
    codes: Sequence[str] | None = None,
    start_date: str = "20090105",
    end_date: str = "20211231",
    adjust_start_date: str = "20090105",
    approve_lease: bool = False,
    lock_dir: str | Path | None = None,
    manage_lease: bool = True,
    api_factory: Callable[[], Any] | None = None,
    ignore_quiet_window: bool = False,
    include_delisted_codes: bool = True,
    retry_content_validation_failed: bool = False,
    allow_holdout: bool = False,
) -> dict[str, Any]:
    """在显式批准的 Baostock 实例租约内串行采集 stock_basic / 不复权日线 / 复权因子。"""
    task_list = [t for t in BAOSTOCK_TASKS if t in set(tasks)]
    unknown = [t for t in tasks if t not in BAOSTOCK_TASKS]
    if unknown:
        raise ValueError(f"不支持的 Baostock 任务: {unknown}（支持 {list(BAOSTOCK_TASKS)}）")
    if not task_list:
        raise ValueError("tasks 不能为空")
    if manage_lease and not approve_lease:
        raise FactorStagingError("未显式批准租约（--approve-lease）：拒绝 acquire 实例租约与上游抓取")

    s_ymd, e_ymd = to_ymd(start_date), to_ymd(end_date)
    adj_s_ymd = to_ymd(adjust_start_date)
    if not s_ymd or not e_ymd or s_ymd > e_ymd:
        raise ValueError(f"非法 Baostock 采集窗口: {start_date} ~ {end_date}")
    if not allow_holdout and e_ymd >= HOLDOUT_START_YMD:
        raise ValueError(f"非 Holdout 模式拒绝 end_date >= {HOLDOUT_START_YMD}")

    now_local = datetime.now(ZoneInfo("Asia/Shanghai"))
    if not ignore_quiet_window and _in_quiet_window(now_local):
        raise FactorStagingError("当前处于 Baostock 早晚批窗口（07:00–09:30 / 14:45–17:00 CST），拒绝并发采集；确认批空闲后显式 --ignore-quiet-window")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    receipts_path = out / "receipts.json"
    receipts_doc: dict[str, Any] = load_json_file(receipts_path) if receipts_path.is_file() else {"schema_version": STAGING_MANIFEST_SCHEMA, "units": {}}
    units: dict[str, dict[str, Any]] = receipts_doc.setdefault("units", {})

    def save_receipts() -> None:
        atomic_write_json(receipts_path, receipts_doc)

    def unit_spec(task: str, code: str | None) -> tuple[str, Path, Sequence[str]]:
        if task == "stock_basic":
            rel = "stock_basic/stock_basic.parquet"
            return ("stock_basic|all", out / rel, list(STOCK_BASIC_RAW_FIELDS) + ["stock_code", "list_date", "delist_date"])
        assert code is not None
        bcode = normalize_bs_code(code)
        tag = f"{bcode.replace('.', '_')}"
        if task == "raw_daily":
            rel = f"raw_daily/{tag}_{s_ymd}_{e_ymd}.parquet"
            uid = f"raw_daily|{bcode}|{s_ymd}|{e_ymd}"
            return uid, out / rel, list(RAW_14_FIELDS)
        rel = f"adjust_factor/{tag}_{adj_s_ymd}_{e_ymd}.parquet"
        uid = f"adjust_factor|{bcode}|{adj_s_ymd}|{e_ymd}"
        return uid, out / rel, list(ADJUST_FACTOR_5_FIELDS)

    # 内容校验失败阻断：在 acquire / 任何上游请求前检查显式计划单元的失败收据
    pre_codes = [normalize_bs_code(c) for c in codes] if codes else []
    pre_keys: list[str] = []
    for task in task_list:
        if task == "stock_basic":
            pre_keys.append("stock_basic|all")
        else:
            for bc in pre_codes:
                pre_keys.append(unit_spec(task, bc)[0])
    for uid in pre_keys:
        rec = units.get(uid)
        if rec and rec.get("status") == "content_validation_failed" and not retry_content_validation_failed:
            raise ContentValidationRefusalError(
                f"收据 {uid} 处于 content_validation_failed（{rec.get('error', '')}），需人工核查；确认后显式 --retry-content-validation-failed"
            )

    from qstock_core.runtime.baostock_lease import (
        BaostockLease,
        LeaseContext,
        use_lease_context,
    )

    context = LeaseContext.create("cli", "factor-staging:fetch-baostock-raw-staging")
    lease: BaostockLease | None = None
    acquired = False
    api: Any = None
    created_api_via_get = False
    budget_warned = False
    failed_units: list[str] = []

    def _fetch_one(task: str, bcode: str | None) -> dict[str, Any]:
        nonlocal budget_warned
        uid, target, columns = unit_spec(task, bcode)
        rec = units.get(uid)
        if rec and rec.get("status") == "content_validation_failed" and not retry_content_validation_failed:
            raise ContentValidationRefusalError(f"收据 {uid} 为 content_validation_failed，拒绝自动重抓")
        if rec and rec.get("status") == "succeeded" and target.is_file() and sha256_file(target) == rec.get("sha256"):
            return rec

        # 日预算门禁（45k 警告、50k 停止）
        budget = getattr(api, "budget", None)
        if budget is not None:
            snap = budget.snapshot()
            if snap.get("total", 0) >= snap.get("stop_at", 50000):
                raise FactorStagingError(f"baostock_budget_exhausted: 本地日预算 {snap['total']} 已达停止线 {snap['stop_at']}")
            if snap.get("total", 0) >= snap.get("warn_at", 45000) and not budget_warned:
                budget_warned = True

        try:
            if task == "stock_basic":
                res = api.fetch_stock_list()
                rows = map_baostock_stock_basic(_qr_to_dicts(res, STOCK_BASIC_RAW_FIELDS))
                rel = target.relative_to(out).as_posix()
                n, cols = write_parquet_rows(target, rows, columns=columns)
            elif task == "raw_daily":
                assert bcode is not None
                res = api.fetch_history(bcode, s_ymd, e_ymd, fields=",".join(RAW_14_FIELDS), frequency="d", adjustflag="3")
                raw = _qr_to_dicts(res, RAW_14_FIELDS)
                seen_dates: set[str] = set()
                for r in raw:
                    d_ymd = to_ymd(r["date"])
                    if not d_ymd or not (s_ymd <= d_ymd <= e_ymd):
                        raise ContentValidationError(f"{bcode} raw_daily 返回越界日期 {r['date']}（窗口 {s_ymd}~{e_ymd}）")
                    if d_ymd in seen_dates:
                        raise ContentValidationError(f"{bcode} raw_daily 日期重复 {d_ymd}")
                    seen_dates.add(d_ymd)
                    rc = r.get("code") or ""
                    if rc and normalize_bs_code(rc) != bcode:
                        raise ContentValidationError(f"{bcode} raw_daily 混入其它代码 {rc}")
                    if r.get("adjustflag") and r["adjustflag"] != "3":
                        raise ContentValidationError(f"{bcode} raw_daily adjustflag 非 '3': {r['adjustflag']}")
                # 只保留 14 个原始字段，不派生、不写 PG
                clean_rows = [{k: r[k] for k in RAW_14_FIELDS} for r in raw]
                rel = target.relative_to(out).as_posix()
                n, cols = write_parquet_rows(target, clean_rows, columns=RAW_14_FIELDS)
            else:
                assert bcode is not None
                # 显式传 start_date（上游 query_adjust_factor 默认起点为 2015-01-01，不能省略）
                res = api.fetch_qfq_factor_history(bcode, adj_s_ymd, e_ymd)
                raw = _qr_to_dicts(res, ADJUST_FACTOR_5_FIELDS)
                clean_rows = []
                for r in raw:
                    rc = r.get("code") or ""
                    if rc and normalize_bs_code(rc) != bcode:
                        raise ContentValidationError(f"{bcode} adjust_factor 混入其它代码 {rc}")
                    if r.get("dividOperateDate") and not to_ymd(r["dividOperateDate"]):
                        raise ContentValidationError(f"{bcode} dividOperateDate 非法: {r['dividOperateDate']}")
                    clean_rows.append({k: r.get(k, "") for k in ADJUST_FACTOR_5_FIELDS})
                rel = target.relative_to(out).as_posix()
                n, cols = write_parquet_rows(target, clean_rows, columns=ADJUST_FACTOR_5_FIELDS)
        except FATAL_BAOSTOCK_ERRORS:
            raise
        except ContentValidationError as exc:
            units[uid] = {
                "unit_id": uid, "task": task, "code": bcode, "status": "content_validation_failed",
                "error": mask_secret(str(exc), None), "updated_at": datetime.now().isoformat(),
            }
            save_receipts()
            raise
        except BaostockError as exc:
            failed_units.append(f"{uid}: {getattr(exc, 'kind', 'baostock_error')}")
            units[uid] = {
                "unit_id": uid, "task": task, "code": bcode, "status": "transport_failed",
                "error": mask_secret(str(getattr(exc, "message", None) or exc), None), "updated_at": datetime.now().isoformat(),
            }
            save_receipts()
            return units[uid]

        full_rec = {
            "unit_id": uid, "task": task, "code": bcode, "status": "succeeded",
            "file": rel, "sha256": sha256_file(target), "rows": n, "columns": cols,
            "updated_at": datetime.now().isoformat(),
        }
        units[uid] = full_rec
        save_receipts()
        return full_rec

    try:
        with use_lease_context(context):
            if manage_lease:
                lease = BaostockLease(root=lock_dir, identity=context.identity)
                lease.acquire(owner="factor-staging-d0", reason="外部数据侧退市股 raw/adjust_factor staging", command=context.command)
                acquired = True
            if api_factory is not None:
                api = api_factory()
            else:
                from qstock_core.runtime.baostock_api import BaostockApi

                api = BaostockApi.get()
                created_api_via_get = True

            resolved_codes: list[str] = list(pre_codes)
            succeeded_units: dict[str, dict[str, Any]] = {}

            for task in task_list:
                if task == "stock_basic":
                    u = _fetch_one(task, None)
                    succeeded_units[u["unit_id"]] = u
                    if not resolved_codes and ("raw_daily" in task_list or "adjust_factor" in task_list):
                        # 未显式给 codes 时，从本次或已缓存 stock_basic 提取股票代码（含 status='0' 视参数而定）
                        sb_path = out / u["file"]
                        import pyarrow.parquet as pq  # type: ignore[import-untyped]

                        sb_rows = pq.read_table(str(sb_path)).to_pylist()
                        for r in sb_rows:
                            if include_delisted_codes or str(r.get("status")) == "1":
                                resolved_codes.append(f"{str(r['code']).split('.')[0]}.{r['stock_code']!s}")
                        resolved_codes = sorted(dict.fromkeys(resolved_codes))
                else:
                    if not resolved_codes:
                        raise ValueError(f"{task} 需要 --codes 或先采集 stock_basic 以派生代码池")
                    for bc in resolved_codes:
                        u = _fetch_one(task, bc)
                        succeeded_units[u["unit_id"]] = u

            files: list[dict[str, Any]] = []
            for uid, u in sorted(succeeded_units.items()):
                if u.get("status") == "succeeded":
                    fp = out / u["file"]
                    if fp.is_file() and sha256_file(fp) == u["sha256"]:
                        files.append({"path": u["file"], "kind": u["task"], "rows": u["rows"], "sha256": u["sha256"], "columns": u["columns"]})

            sb_status_counts: dict[str, int] = {}
            sb_fp = out / "stock_basic" / "stock_basic.parquet"
            if sb_fp.is_file():
                import pyarrow.parquet as pq  # type: ignore[import-untyped]

                for st in pq.read_table(str(sb_fp), columns=["status"])["status"].to_pylist():
                    k = str(st or "")
                    sb_status_counts[k] = sb_status_counts.get(k, 0) + 1

            ok = not failed_units and all(units[k].get("status") == "succeeded" for k in pre_keys)
            manifest = {
                "schema_version": STAGING_MANIFEST_SCHEMA,
                "producer": "fetch-baostock-raw-staging",
                "created_at": datetime.now().isoformat(),
                "ok": ok,
                "window_start": s_ymd, "window_end": e_ymd, "adjust_start_date": adj_s_ymd,
                "adjustflag": "3", "raw_fields": list(RAW_14_FIELDS),
                "files": files,
                "stock_basic_status_counts": sb_status_counts,
                "failed_units": list(failed_units),
            }
            atomic_write_json(out / "manifest.json", manifest)
            if failed_units:
                raise FactorStagingError(f"Baostock 部分单元因上游错误未完成（可重跑凭收据恢复）: {len(failed_units)} 个")
            return {
                "ok": True, "out_dir": str(out), "files": len(files),
                "total_rows": sum(f["rows"] for f in files), "stock_basic_status_counts": sb_status_counts,
                "budget_warned": budget_warned,
            }
    finally:
        # 先关闭 API 会话（logout 计本进程租约内动作），再释放本进程自己 acquire 的租约
        if api is not None:
            with contextlib.suppress(Exception):
                api.close()
        if created_api_via_get:
            with contextlib.suppress(Exception):
                from qstock_core.runtime.baostock_api import BaostockApi

                BaostockApi.reset_instance()
        if lease is not None and acquired:
            with contextlib.suppress(Exception):
                lease.release(force=False)
