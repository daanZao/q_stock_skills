"""Reusable full staging fetchers for #413 (run ONLY after explicit user scale-up approval).

Design:
- Single upstream instance serial per process; never concurrent baostock sessions.
- Per-shard (per trading day / per stock) Parquet files via StagingStore with SHA256
  manifest receipts. Resume skips only hash-verified completed shards (0 requests).
- Hard non-Holdout date guards before any disk write.
- Tushare: >=0.35s default start-to-start spacing (~171/min under user-provided 200/min sheet), shared per-local-day request
  budget file (conservative default 30,000/day vs official 100,000/day), permission/rate
  errors stop immediately, network/5xx bounded retry (<=1 retry, 1.5s backoff), 3 consecutive
  failures circuit breaker, never logs token.
- baostock: explicit lease per invocation (default runtime cap 3600s, max protocol actions
  per invocation), BaostockApi single session with ADR 0019 throttle/breaker semantics,
  finally close + non-force release; refuses to run inside configured cron-quiet windows
  (morning/close overlap protection).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from staging_common import (
    HOLDOUT_START_YMD,
    StagingStore,
    assert_non_holdout_ymd,
    assert_no_secret,
    atomic_write_json,
    load_env_token,
    now_iso,
)

CHINA_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

BS_BALANCESHEET_FIELDS = (
    "ts_code,end_date,ann_date,f_ann_date,report_type,comp_type,total_ncl,total_liab,"
    "total_assets,total_hldr_eqy_exc_min_int,oth_eqt_tools,total_share"
)


# ------------------------------------------------------------------ pure helpers
def calendar_windows(start_ymd: str, end_ymd: str, n: int) -> list[tuple[str, str]]:
    assert_non_holdout_ymd(start_ymd)
    assert_non_holdout_ymd(end_ymd)
    d0 = datetime.strptime(start_ymd, "%Y%m%d").date()
    d1 = datetime.strptime(end_ymd, "%Y%m%d").date()
    total_days = (d1 - d0).days + 1
    bounds = [d0 + timedelta(days=round(total_days * i / n)) for i in range(n)] + [d1 + timedelta(days=1)]
    out = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        b_last = b - timedelta(days=1)
        if a <= b_last:
            out.append((a.strftime("%Y%m%d"), b_last.strftime("%Y%m%d")))
    return out


def dedup_exact_dict_rows(rows: Iterable[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
    seen = set()
    out = []
    for r in rows:
        k = tuple(r.get(f) for f in fields)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def fetch_balancesheet_untruncated(
    client: Any,
    ts_code: str,
    start_ymd: str,
    end_ymd: str,
    fields_str: str = BS_BALANCESHEET_FIELDS,
    *,
    split_threshold: int = 95,
    max_depth: int = 6,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch balancesheet for ts_code filtered by announcement dates, never silently truncated.

    Tushare hard page is 100 rows (verified #450 & probe #413); if raw response has
    >= split_threshold rows, bisect announcement window recursively. Filter returned rows
    to f_ann_date (fallback ann_date) in [start_ymd, end_ymd] (< Holdout start) and dedup
    exact full rows (Tushare returns byte-identical duplicate rows per report).
    """
    stats = {"requests_made": 0, "leaves": 0, "leaf_max_raw": 0, "raw_rows_total": 0, "out_of_window_filtered": 0, "splits": 0}
    collected: list[dict[str, Any]] = []
    field_list = fields_str.split(",")

    def visit(sd: str, ed: str, depth: int) -> None:
        assert_non_holdout_ymd(ed, "bs_ann_window_end")
        stats["requests_made"] += 1
        rows = client.call("balancesheet", {"ts_code": ts_code, "start_date": sd, "end_date": ed}, fields_str)
        raw_n = len(rows)
        stats["raw_rows_total"] += raw_n
        if raw_n >= split_threshold and depth < max_depth and sd < ed:
            d0 = datetime.strptime(sd, "%Y%m%d").date()
            d1 = datetime.strptime(ed, "%Y%m%d").date()
            mid = d0 + (d1 - d0) / 2
            mid_s = mid.strftime("%Y%m%d")
            next_s = (mid + timedelta(days=1)).strftime("%Y%m%d")
            stats["splits"] += 1
            visit(sd, mid_s, depth + 1)
            if next_s <= ed:
                visit(next_s, ed, depth + 1)
            return
        if raw_n >= 100 and sd == ed:
            raise RuntimeError(f"single-day balancesheet response >=100 rows for {ts_code} {sd}; cannot bisect further")
        stats["leaves"] += 1
        stats["leaf_max_raw"] = max(stats["leaf_max_raw"], raw_n)
        for r in rows:
            fa_raw = str(r.get("f_ann_date") or r.get("ann_date") or "").strip()
            fa_d = "".join(ch for ch in fa_raw if ch.isdigit())[:8]
            # First drop rows outside [sd, ed] WITHOUT asserting them: Tushare start/end_date
            # can filter on ann_date and return restated rows whose f_ann_date (>=2022) is
            # outside the window. Those are PIT-ineligible anyway and never retained.
            if len(fa_d) != 8 or not (sd <= fa_d <= ed):
                stats["out_of_window_filtered"] += 1
                continue
            # Inside [sd, ed] (both < Holdout start) -> guaranteed non-Holdout; keep & assert.
            fa_d = assert_non_holdout_ymd(fa_d, "balancesheet.f_ann_date")
            collected.append(r)

    visit(start_ymd, end_ymd, 0)
    deduped = dedup_exact_dict_rows(collected, field_list)
    stats["dedup_rows"] = len(deduped)
    return deduped, stats


def factor_value_on_dates(event_dates_iso: list[str], event_fore: list[float], query_dates_iso: list[str]) -> list[float | None]:
    """Step-function lookup of piecewise-constant foreAdjustFactor (exact #415 semantics).

    On a stock's ex-div date d, query_adjust_factor.foreAdjustFactor(d) is already the
    post-event factor level; between ex-div dates it is constant. For dates strictly before
    the first observed event, return None (caller supplies initial anchor).
    """
    import numpy as np

    ex = np.asarray(event_dates_iso, dtype="U10")
    vals = np.asarray(event_fore, dtype=np.float64)
    q = np.asarray(query_dates_iso, dtype="U10")
    idx = np.searchsorted(ex, q, side="right") - 1
    out: list[float | None] = []
    for i in idx:
        out.append(None if i < 0 else float(vals[i]))
    return out


def codes_missing_prior_factor_at_anchor(per_code_events: dict[str, list[str]], all_codes: list[str], anchor_iso: str) -> list[str]:
    out = []
    for c in sorted(set(all_codes)):
        evs = per_code_events.get(c, [])
        # any event on or before anchor_iso gives piecewise-constant value at anchor
        has_prior = any(ev <= anchor_iso for ev in evs)
        if not has_prior:
            out.append(c)
    return out


# ------------------------------------------------------------------ Tushare client
class TushareConfigError(RuntimeError):
    pass


class TushareRateOrDailyLimit(RuntimeError):
    pass


class TushareHttpClient:
    def __init__(
        self,
        *,
        env_path: Path,
        state_dir: Path,
        # 频次依据（2026-12-26 用户拍板提供官方积分频次表）：
        # Tushare 2000 积分档 200 次/分钟，来源 https://docs.qq.com/sheet/DT0FIYUxYakJ5c1FF?tab=BB08J2
        # （用户提供链接，官方配额上限口径；上游承载 TPS 与长期安全性标「待验证」）。
        # 工程默认 0.35s 启动间隔（约 171 次/分，低于 200 次/分上限留 ~14% 余量）；
        # 日配额按官方 100,000 次/接口/日之下设保守本地 daily_cap=30,000（默认，可调）。
        min_interval_s: float = 0.35,
        timeout_s: float = 45.0,
        max_requests_per_run: int = 5000,
        daily_cap: int = 30000,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = load_env_token(env_path, "TUSHARE_TOKEN")
        self.min_interval_s = float(min_interval_s)
        if self.min_interval_s < 0.3:
            raise ValueError("min_interval_s must be >= 0.30s (200/min hard ceiling from user-provided quota sheet)")
        self.timeout_s = float(timeout_s)
        self.max_requests_per_run = int(max_requests_per_run)
        self.daily_cap = int(daily_cap)
        self.sleeper = sleeper
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.budget_path = self.state_dir / "tushare_staging_budget.json"
        self._last_start: float | None = None
        self.requests_this_run = 0
        self.consecutive_failures = 0
        self.log: list[dict[str, Any]] = []

    def _budget_today(self) -> tuple[str, dict[str, int]]:
        today = datetime.now(CHINA_TZ).strftime("%Y%m%d")
        data = json.loads(self.budget_path.read_text(encoding="utf-8")) if self.budget_path.exists() else {}
        per_day = data.get("per_day", {})
        return today, per_day

    def _record_budget(self) -> dict[str, int]:
        today, per_day = self._budget_today()
        day_rec = per_day.get(today, {"requests": 0})
        day_rec["requests"] = int(day_rec.get("requests", 0)) + 1
        per_day[today] = day_rec
        atomic_write_json(self.budget_path, {"per_day": per_day})
        return day_rec

    def call(self, api_name: str, params: dict[str, Any], fields: str) -> list[dict[str, Any]]:
        import re

        for k in ("trade_date",):
            if k in params:
                assert_non_holdout_ymd(str(params[k]), f"{api_name}.{k}")
        if "end_date" in params and "start_date" in params and api_name in ("daily", "daily_basic", "adj_factor"):
            assert_non_holdout_ymd(str(params["end_date"]), f"{api_name}.end_date")

        last_exc: Exception | None = None
        for attempt in range(2):  # at most 1 retry on transport/timeout
            if self.requests_this_run >= self.max_requests_per_run:
                raise TushareRateOrDailyLimit(f"max_requests_per_run={self.max_requests_per_run} reached")
            today, per_day = self._budget_today()
            if int(per_day.get(today, {}).get("requests", 0)) >= self.daily_cap:
                raise TushareRateOrDailyLimit(f"local conservative daily cap {self.daily_cap} reached")
            if self._last_start is not None:
                wait = self.min_interval_s - (time.monotonic() - self._last_start)
                if wait > 0:
                    self.sleeper(wait)
            interval = (time.monotonic() - self._last_start) if self._last_start is not None else None
            self._last_start = time.monotonic()
            self._record_budget()
            self.requests_this_run += 1
            body = json.dumps({"api_name": api_name, "token": self._token, "params": params, "fields": fields}).encode("utf-8")
            req = urllib.request.Request(TUSHARE_URL, data=body, headers={"Content-Type": "application/json"}, method="POST")
            t0 = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    raw = resp.read()
                payload = json.loads(raw.decode("utf-8"))
                code = payload.get("code")
                msg = str(payload.get("msg") or "")
                if code != 0:
                    if re.search(r"频率|每分钟|每天|daily|quota|积分|权限", msg, flags=re.I):
                        raise TushareRateOrDailyLimit(f"{api_name} code={code}: {msg[:120]}")
                    raise TushareConfigError(f"{api_name} code={code}: {msg[:120]}")
                data = payload.get("data") or {}
                ofields = data.get("fields") or []
                rows = [dict(zip(ofields, r)) for r in (data.get("items") or [])]
                # Non-Holdout market series check on trade_date column
                if "trade_date" in ofields and rows:
                    assert_non_holdout_ymd(max(str(r.get("trade_date")) for r in rows), f"{api_name}.row.trade_date")
                self.consecutive_failures = 0
                self.log.append({"api_name": api_name, "params": params, "rows": len(rows), "ok": True, "elapsed_s": round(time.monotonic() - t0, 4), "start_interval_s": round(interval, 4) if interval else None})
                return rows
            except (TushareRateOrDailyLimit, TushareConfigError) as exc:
                self.log.append({"api_name": api_name, "params": params, "ok": False, "fatal": type(exc).__name__, "elapsed_s": round(time.monotonic() - t0, 4)})
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt == 0:
                    self.sleeper(1.5)
                    continue
                self.consecutive_failures += 1
                self.log.append({"api_name": api_name, "params": params, "ok": False, "error": f"{type(exc).__name__}: {exc}", "elapsed_s": round(time.monotonic() - t0, 4)})
                if self.consecutive_failures >= 3:
                    raise TushareRateOrDailyLimit("3 consecutive transport failures (circuit breaker)") from exc
                raise
        raise RuntimeError(f"unreachable: {last_exc}")


TUSHARE_URL = "http://api.tushare.pro"


# ------------------------------------------------------------- staging orchestrators
def in_cron_quiet_window(now: datetime | None = None) -> bool:
    """Avoid overlapping morning (~07:30-08:30) and close (~15:05-16:30) CST batches.

    AGENTS.md forbids concurrent large backfill with morning/close/daily. Default guard
    excludes 07:00-09:30 and 14:45-17:00 Asia/Shanghai unless explicitly disabled by user.
    """
    now = (now or datetime.now(CHINA_TZ)).astimezone(CHINA_TZ)
    hm = now.hour * 100 + now.minute
    return (700 <= hm < 930) or (1445 <= hm < 1700)


def run_baostock_daily_shards(
    *,
    store: StagingStore,
    worktree_src: Path,
    days: list[str],
    kind: str,  # "raw_daily" or "factor_events"
    max_runtime_s: float = 3600.0,
    max_protocol_actions: int = 8000,
    quiet_window_guard: bool = True,
    hard_stop_epoch: float | None = None,
) -> dict[str, Any]:
    import sys

    sys.path.insert(0, str(worktree_src))
    from qstock_core.runtime.baostock_api import BaostockApi
    from qstock_core.runtime.baostock_breaker import ConnectionFailureBreaker
    from qstock_core.runtime.baostock_errors import (
        BaostockBlacklisted,
        BaostockBudgetExhausted,
        BaostockError,
        BaostockLoginLimit,
        BaostockLocked,
    )
    from qstock_core.runtime.baostock_lease import BaostockBudget, BaostockLease, LeaseContext, use_lease_context

    if quiet_window_guard and in_cron_quiet_window():
        return {"ok": False, "error_kind": "cron_quiet_window", "now": now_iso(), "requests_made": 0}

    lease = BaostockLease()
    pre = lease.status()
    if pre["lock_present"] or pre["leased"]:
        return {"ok": False, "error_kind": "baostock_locked", "requests_made": 0, "note": "no retry, no force, no fallback"}
    budget = BaostockBudget()
    start_actions = int(budget.snapshot()["total"])
    t0 = time.monotonic()
    context = LeaseContext.create("cli", f"research-413 staging {kind} resumable")
    lease_own = BaostockLease(identity=context.identity)
    breaker = ConnectionFailureBreaker(threshold=3)
    completed, skipped, failed = 0, 0, 0
    stop_reason = None
    acquired = False
    release_err = None

    try:
        lease_own.acquire(owner="research-413-staging", reason=f"#413 approved staging {kind}", command=context.command)
        acquired = True
        context.auto_acquired = True
        with use_lease_context(context):
            api = BaostockApi.get()
            for d in days:
                assert_non_holdout_ymd(d)
                key = f"{kind}_{d}"
                if store.has_valid_shard(key):
                    skipped += 1
                    continue
                used_actions = int(budget.snapshot()["total"]) - start_actions
                if time.monotonic() - t0 >= max_runtime_s:
                    stop_reason = "runtime_cap_reached"
                    break
                if hard_stop_epoch is not None and time.time() >= hard_stop_epoch:
                    stop_reason = "hard_stop_epoch_reached"
                    break
                if used_actions >= max_protocol_actions - 20:
                    stop_reason = "run_protocol_action_cap_reached"
                    break
                try:
                    if kind == "raw_daily":
                        res = api.fetch_astock_daily(d)
                        date_cols = ("date",)
                    elif kind == "factor_events":
                        res = api.fetch_daily_adjust_factor(d)
                        date_cols = ("dividOperateDate",)
                    else:
                        raise ValueError(f"unknown kind {kind}")
                    rows_dict = [dict(zip(res.fields, r)) for r in res.rows]
                    store.put_parquet_shard(key, f"{kind}/{d}.parquet", rows_dict, columns=list(res.fields), date_columns=date_cols)
                    if "day_failures" in store.manifest and d in store.manifest["day_failures"]:
                        del store.manifest["day_failures"][d]
                        store._save()
                    completed += 1
                    breaker.response()
                except (BaostockBlacklisted, BaostockLoginLimit):
                    stop_reason = "fatal_baostock_blacklist_or_login_limit"
                    raise
                except BaostockBudgetExhausted:
                    stop_reason = "global_budget_exhausted"
                    break
                except BaostockError as exc:
                    failed += 1
                    if getattr(exc, "retryable", False) or exc.__class__.__name__ == "BaostockTimeout":
                        breaker.fail()
                        if breaker.tripped:
                            stop_reason = "circuit_breaker_3_consecutive_connection_failures"
                            break
                    else:
                        # Record per-day non-connection failure and continue (surfaced in receipt)
                        store.manifest.setdefault("day_failures", {})[d] = f"{type(exc).__name__}: {exc}"
                        store._save()
    except BaostockError as exc:
        stop_reason = stop_reason or f"baostock_error:{type(exc).__name__}"
    finally:
        if acquired:
            try:
                BaostockApi.reset_instance()
            except Exception:  # noqa: BLE001
                pass
            try:
                lease_own.release(force=False)
            except Exception as exc:  # noqa: BLE001
                release_err = f"{type(exc).__name__}: {exc}"

    post_status = BaostockLease().status()
    return {
        "ok": stop_reason is None and release_err is None and not post_status.get("lock_present"),
        "kind": kind,
        "completed_this_run": completed,
        "skipped_resumed": skipped,
        "failed_this_run": failed,
        "total_shards_in_manifest": len(store.manifest["shards"]),
        "target_days": len(days),
        "protocol_actions_this_run": int(budget.snapshot()["total"]) - start_actions,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "stop_reason": stop_reason,
        "hard_stop_epoch": hard_stop_epoch,
        "lease_released": not post_status.get("lock_present") and release_err is None,
        "release_error": release_err,
        "finished_at": now_iso(),
    }


def run_tushare_daily_basic_shards(
    *,
    client: TushareHttpClient,
    store: StagingStore,
    days: list[str],
    fields: str = "ts_code,trade_date,close,total_mv,total_share",
    max_runtime_s: float = 3600.0,
) -> dict[str, Any]:
    t0 = time.monotonic()
    completed = skipped = failed = 0
    stop_reason = None
    for d in days:
        assert_non_holdout_ymd(d)
        key = f"daily_basic_{d}"
        if store.has_valid_shard(key):
            skipped += 1
            continue
        if time.monotonic() - t0 >= max_runtime_s:
            stop_reason = "runtime_cap_reached"
            break
        try:
            rows = client.call("daily_basic", {"trade_date": d}, fields)
            cols = fields.split(",")
            store.put_parquet_shard(key, f"daily_basic/{d}.parquet", rows, columns=cols, date_columns=("trade_date",))
            completed += 1
        except (TushareRateOrDailyLimit, TushareConfigError) as exc:
            stop_reason = f"{type(exc).__name__}: {exc}"
            break
        except Exception as exc:  # noqa: BLE001
            failed += 1
            store.manifest.setdefault("day_failures", {})[d] = f"{type(exc).__name__}: {exc}"
            store._save()
    return {
        "completed_this_run": completed,
        "skipped_resumed": skipped,
        "failed_this_run": failed,
        "target_days": len(days),
        "requests_this_run": client.requests_this_run,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "stop_reason": stop_reason,
    }


def run_tushare_balancesheet_shards(
    *,
    client: TushareHttpClient,
    store: StagingStore,
    ts_codes: list[str],
    start_ymd: str = "20090101",
    end_ymd: str = "20210630",
    max_runtime_s: float = 7200.0,
) -> dict[str, Any]:
    assert_non_holdout_ymd(end_ymd, "bs window end")
    t0 = time.monotonic()
    completed = skipped = failed = 0
    total_requests = 0
    stop_reason = None
    for code in sorted(set(ts_codes)):
        key = f"bs_{code.replace('.', '_')}"
        if store.has_valid_shard(key):
            skipped += 1
            continue
        if time.monotonic() - t0 >= max_runtime_s:
            stop_reason = "runtime_cap_reached"
            break
        try:
            rows, stats = fetch_balancesheet_untruncated(client, code, start_ymd, end_ymd, BS_BALANCESHEET_FIELDS)
            total_requests += int(stats["requests_made"])
            store.put_parquet_shard(
                key,
                f"balancesheet/{code.replace('.', '_')}.parquet",
                rows,
                columns=BS_BALANCESHEET_FIELDS.split(","),
                date_columns=("f_ann_date",),
            )
            store.manifest["shards"][key]["fetch_stats"] = stats
            store._save()
            completed += 1
        except (TushareRateOrDailyLimit, TushareConfigError) as exc:
            stop_reason = f"{type(exc).__name__}: {exc}"
            break
        except Exception as exc:  # noqa: BLE001
            failed += 1
            store.manifest.setdefault("stock_failures", {})[code] = f"{type(exc).__name__}: {exc}"
            store._save()
    return {
        "completed_this_run": completed,
        "skipped_resumed": skipped,
        "failed_this_run": failed,
        "target_codes": len(set(ts_codes)),
        "requests_this_run": client.requests_this_run,
        "total_requests_counted_for_completed_codes": total_requests,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "stop_reason": stop_reason,
    }


def run_tushare_adj_factor_shards(
    *,
    client: TushareHttpClient,
    store: StagingStore,
    days: list[str],
    fields: str = "ts_code,trade_date,adj_factor",
    max_runtime_s: float = 3600.0,
    row_cap_warn: int = 5900,
) -> dict[str, Any]:
    t0 = time.monotonic()
    completed = skipped = failed = 0
    stop_reason = None
    row_cap_warnings = []
    for d in days:
        assert_non_holdout_ymd(d)
        key = f"adj_factor_{d}"
        if store.has_valid_shard(key):
            skipped += 1
            continue
        if time.monotonic() - t0 >= max_runtime_s:
            stop_reason = "runtime_cap_reached"
            break
        try:
            rows = client.call("adj_factor", {"trade_date": d}, fields)
            # Note: ts_code set can include .BJ codes (Tushare adj_factor includes BJ too).
            # Persist raw unfiltered response (immutable upstream fact); filter at compute time.
            if len(rows) >= row_cap_warn:
                row_cap_warnings.append({"date": d, "rows": len(rows)})
            cols = fields.split(",")
            store.put_parquet_shard(key, f"adj_factor/{d}.parquet", rows, columns=cols, date_columns=("trade_date",))
            store.manifest["shards"][key]["row_cap_warning"] = len(rows) >= row_cap_warn
            store._save()
            completed += 1
        except (TushareRateOrDailyLimit, TushareConfigError) as exc:
            stop_reason = f"{type(exc).__name__}: {exc}"
            break
        except Exception as exc:  # noqa: BLE001
            failed += 1
            store.manifest.setdefault("day_failures", {})[d] = f"{type(exc).__name__}: {exc}"
            store._save()
    return {
        "completed_this_run": completed,
        "skipped_resumed": skipped,
        "failed_this_run": failed,
        "target_days": len(days),
        "requests_this_run": client.requests_this_run,
        "row_cap_warnings": row_cap_warnings,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "stop_reason": stop_reason,
    }


def run_chinabond_rf_segments(
    *,
    store: StagingStore,
    segments: list[tuple[str, str]],
    reuse_html: dict[str, Path] | None = None,
    timeout_s: float = 90.0,
    min_interval_s: float = 2.5,
    max_retries_per_segment: int = 1,
) -> dict[str, Any]:
    """Fetch ChinaBond treasury yield curve 1Y column for <1-year segments (serial, >=2.5s)."""
    import html as html_mod
    import re
    import signal
    import urllib.parse

    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    reuse_html = reuse_html or {}
    results = []
    last_req_at: float | None = None

    class _HardTimeout(Exception):
        pass

    def _alarm_handler(signum, frame):
        raise _HardTimeout(f"chinabond hard wall timeout {timeout_s}s")

    for sd, ed in segments:
        assert_non_holdout_ymd(sd, "rf.segment_start")
        assert_non_holdout_ymd(ed, "rf.segment_end")
        key = f"rf_{sd}_{ed}"
        if store.has_valid_shard(key):
            results.append({"start": sd, "end": ed, "ok": True, "reused_from_manifest": True})
            continue
        # Convert date difference check < 1 year (365 days max diff)
        d0 = datetime.strptime(sd, "%Y%m%d").date()
        d1 = datetime.strptime(ed, "%Y%m%d").date()
        if (d1 - d0).days >= 365:
            raise ValueError(f"RF segment {sd}-{ed} is not strictly < 1 year")

        attempts = []
        html_path = None
        if f"{sd}_{ed}" in reuse_html and Path(reuse_html[f"{sd}_{ed}"]).exists():
            html_path = Path(reuse_html[f"{sd}_{ed}"])
            attempts.append({"ok": True, "reused_local_html": True, "elapsed_s": 0.0})

        for attempt in range(max_retries_per_segment + 1):
            if html_path is not None:
                break
            if last_req_at is not None:
                wait = min_interval_s - (time.monotonic() - last_req_at)
                if wait > 0:
                    time.sleep(wait)
            params = {
                "startDate": f"{sd[:4]}-{sd[4:6]}-{sd[6:]}",
                "endDate": f"{ed[:4]}-{ed[4:6]}-{ed[6:]}",
                "gjqx": "0",
                "qxId": "ycqx",
                "locale": "cn_ZH",
            }
            url = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery?" + urllib.parse.urlencode(params)
            t0 = time.monotonic()
            last_req_at = time.monotonic()
            prev_handler = signal.signal(signal.SIGALRM, _alarm_handler)
            signal.setitimer(signal.ITIMER_REAL, timeout_s)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": ua})
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    blob = resp.read()
                    status = resp.status
                attempts.append({"ok": True, "http_status": status, "elapsed_s": round(time.monotonic() - t0, 3), "bytes": len(blob)})
                cand = store.root / "raw_html" / f"chinabond_{sd}_{ed}.html"
                from staging_common import atomic_write_bytes, sha256_file

                atomic_write_bytes(cand, blob)
                html_path = cand
            except Exception as exc:  # noqa: BLE001
                attempts.append({"ok": False, "error": f"{type(exc).__name__}: {exc}", "elapsed_s": round(time.monotonic() - t0, 3)})
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, prev_handler)

        if html_path is None:
            results.append({"start": sd, "end": ed, "ok": False, "attempts": attempts})
            store.manifest.setdefault("rf_failed_segments", []).append({"start": sd, "end": ed, "attempts": attempts})
            store._save()
            continue

        from staging_common import sha256_file

        text = html_path.read_text(encoding="utf-8", errors="replace").replace("&nbsp", "").replace("\xa0", "")
        trs = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.S | re.I)
        by_date: dict[str, float] = {}
        for tr in trs:
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
            vals = [html_mod.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cells]
            if len(vals) >= 5 and vals[0].strip() == "中债国债收益率曲线" and re.match(r"^\d{4}-\d{2}-\d{2}$", vals[1].strip()):
                dymd = assert_non_holdout_ymd(vals[1].strip(), "rf.curve_date")
                yval = vals[4].strip()
                try:
                    fv = float(yval)
                except ValueError:
                    continue
                by_date[dymd] = fv
        tidy_rows = [{"date": d, "y_1y_pct": by_date[d]} for d in sorted(by_date)]
        rec = store.put_parquet_shard(key, f"rf/segments/{key}.parquet", tidy_rows, columns=["date", "y_1y_pct"], date_columns=("date",))
        rec["html_sha256"] = sha256_file(html_path)
        rec["attempts"] = attempts
        store.manifest["shards"][key] = rec
        store._save()
        results.append({"start": sd, "end": ed, "ok": True, "rows": len(tidy_rows), "min_date": rec["min_date"], "max_date": rec["max_date"], "attempts": attempts})

    ok_n = sum(1 for r in results if r.get("ok"))
    return {"segments_total": len(segments), "segments_ok": ok_n, "segments_failed": len(segments) - ok_n, "results": results, "finished_at": now_iso()}


def export_local_pg_nonholdout_snapshot(store: StagingStore, pg_dsn: str) -> dict[str, Any]:
    """Freeze small local PG reference inputs (index OHLC + SW L1 industry history) read-only.

    Never selects rows with trade_date >= 20220104 or effective_date > 2021-12-31.
    """
    import psycopg2
    from staging_common import assert_non_holdout_ymd

    conn = psycopg2.connect(pg_dsn)
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cur = conn.cursor()
        cur.execute("SET LOCAL statement_timeout = 120000")
        cur.execute(
            "SELECT index_code, trade_date, open, close FROM index_daily "
            "WHERE index_code IN ('000905','000001','000300') AND trade_date BETWEEN '20050101' AND '20211231' "
            "AND trade_date < '20220104' ORDER BY index_code, trade_date"
        )
        cols = ["index_code", "trade_date", "open", "close"]
        idx_rows = [
            {"index_code": r[0], "trade_date": r[1], "open": float(r[2]) if r[2] is not None else None, "close": float(r[3]) if r[3] is not None else None}
            for r in cur.fetchall()
        ]
        store.put_parquet_shard("pg_index_daily_nonholdout", "local_pg/index_daily_nonholdout.parquet", idx_rows, columns=cols, date_columns=("trade_date",))

        cur.execute("SELECT * FROM sw_industry_class WHERE effective_date <= '2021-12-31'")
        desc = [d[0] for d in cur.description]
        sw_rows = []
        max_eff = None
        for r in cur.fetchall():
            d = {}
            for k, v in zip(desc, r):
                if k == "id":
                    continue
                sv = str(v) if v is not None else None
                d[k] = sv
            eff = str(d.get("effective_date") or "")
            if eff:
                ed = assert_non_holdout_ymd(eff, "sw.effective_date")
                if eff[:10].count("-") == 2:
                    assert ed <= "20211231"
                max_eff = ed if max_eff is None or ed > max_eff else max_eff
            sw_rows.append(d)
        keep_cols = [c for c in desc if c != "id"]
        store.put_parquet_shard("pg_sw_industry_class_eff_le_20211231", "local_pg/sw_industry_class_nonholdout.parquet", sw_rows, columns=keep_cols, date_columns=())
        conn.close()
        return {"index_rows": len(idx_rows), "sw_rows": len(sw_rows), "sw_columns": keep_cols, "sw_max_effective_date_ymd": max_eff}
    except Exception:
        conn.close()
        raise
