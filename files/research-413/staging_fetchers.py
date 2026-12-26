"""Reusable full staging fetchers for #413 (run ONLY after explicit user scale-up approval).

Design:
- Single upstream instance serial per process; never concurrent baostock sessions.
- Per-shard (per trading day / per stock) Parquet files via StagingStore with SHA256
  manifest receipts. Resume skips only hash-verified completed shards (0 requests).
- Hard non-Holdout date guards before any disk write.
- Tushare: >=0.4s (default >=0.5s) start-to-start spacing, shared per-local-day request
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
            fa = str(r.get("f_ann_date") or r.get("ann_date") or "").strip()
            if not fa:
                stats["out_of_window_filtered"] += 1
                continue
            fa_d = assert_non_holdout_ymd(fa, "balancesheet.f_ann_date")
            if not (sd <= fa_d <= ed):
                stats["out_of_window_filtered"] += 1
                continue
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
        min_interval_s: float = 0.5,
        timeout_s: float = 45.0,
        max_requests_per_run: int = 5000,
        daily_cap: int = 30000,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = load_env_token(env_path, "TUSHARE_TOKEN")
        self.min_interval_s = float(min_interval_s)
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
