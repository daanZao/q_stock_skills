"""Tushare Parquet staging 采集（#462 D0）。

节流纪律注释（AGENTS「数据源与性能纪律」）：
- 默认串行请求最小间隔 `min_interval_s=0.5s`（2 QPS），硬下限 `0.4s`，`<0.4s` 直接拒绝。
- 已验证参照（仅当次样本）：#413（2026-12，Tushare HTTP `income/balancesheet` 窄窗）在用户显式决策下
  采用 0.35s 间隔完成批次，未见配额封禁；该样本不证明长期全市场承载力，故本工具不沿用 0.35s。
- 本工具默认 0.5s 长期全市场稳定性标「待验证」；连续传输失败默认 5 次熔断（单段先重试 1 次），
  权限/积分/频率配额错误立即停止不重试。每日接口配额上限以账号权限页为准（「待验证」）。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qstock_core.runtime.env_file import load_env_file

from .bisect import bisect_windows, midpoint_split
from .common import (
    FINANCIAL_APIS,
    HOLDOUT_START_YMD,
    STAGING_MANIFEST_SCHEMA,
    TUSHARE_APIS,
    ContentValidationError,
    ContentValidationRefusalError,
    FactorStagingError,
    PermissionOrQuotaError,
    atomic_write_json,
    canonical_business_json,
    canonical_json,
    dedup_financial_rows,
    load_json_file,
    mask_secret,
    parquet_info,
    sha256_file,
    to_ymd,
    validate_throttle_interval,
    write_parquet_rows,
)

logger = logging.getLogger(__name__)

TUSHARE_HTTP_URL = "https://api.tushare.pro"
SEGMENT_ROW_LIMIT = 100  # C8 硬断言：每段行数 <100
INDEX_WEIGHT_ROW_LIMIT = 5000  # index_weight 上游单页上限保护，触发同样二分
DEFAULT_MAX_CONSECUTIVE_TRANSPORT_FAILURES = 5
_TRANSPORT_RETRY_BACKOFF_S = 1.5

TransportFn = Callable[[str, dict[str, Any], str | None, str | None], list[dict[str, Any]]]


class TransportFailedError(FactorStagingError):
    """网络/超时传输失败（可经收据恢复）。"""


def _is_permission_message(msg: str) -> bool:
    return any(k in msg for k in ("权限", "积分", "配额", "quota", "每分钟", "每天", "访问频率", "请修改"))


def http_tushare_transport(
    api: str,
    params: dict[str, Any],
    token: str | None,
    fields: str | None,
    *,
    timeout_s: float = 30.0,
) -> list[dict[str, Any]]:
    """stdlib HTTPS POST Tushare 接口（无第三方 tushare 依赖）。"""
    payload: dict[str, Any] = {"api_name": api, "token": token or "", "params": params}
    if fields:
        payload["fields"] = fields
    req = urllib.request.Request(
        TUSHARE_HTTP_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # 读取错误正文可能含 token，统一脱敏后抛出
        raise TransportFailedError(f"Tushare HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise TransportFailedError(f"Tushare 网络传输错误: {type(exc).__name__}: {exc}") from None

    code = body.get("code")
    msg = str(body.get("msg") or "")
    if code != 0:
        if _is_permission_message(msg):
            raise PermissionOrQuotaError(f"Tushare 权限/配额限制 ({api}): {msg}")
        raise ContentValidationError(f"Tushare 接口返回业务错误 ({api}, code={code}): {msg}")
    data = body.get("data") or {}
    names = list(data.get("fields") or [])
    items = data.get("items") or []
    rows: list[dict[str, Any]] = []
    for item in items:
        if len(item) != len(names):
            raise ContentValidationError(f"Tushare {api} 行字段数 {len(item)} 与 fields {len(names)} 不一致")
        rows.append(dict(zip(names, item)))
    return rows


def _receipt_id(api: str, scope: str, s: str, e: str, extra: str) -> str:
    import hashlib

    raw = f"{api}|{scope}|{s}|{e}|{extra}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def run_tushare_staging(
    *,
    out_dir: str | Path,
    apis: Sequence[str],
    start_date: str = "20050101",
    end_date: str = "20211231",
    window_years: int = 4,
    window_days: int | None = None,
    ts_codes: Sequence[str] | None = None,
    trade_dates: Sequence[str] | None = None,
    index_code: str = "000905.SH",
    list_statuses: Sequence[str] = ("L", "D"),
    report_type_priority: Sequence[str] = ("1",),
    min_interval_s: float = 0.5,
    max_consecutive_transport_failures: int = DEFAULT_MAX_CONSECUTIVE_TRANSPORT_FAILURES,
    token: str | None = None,
    transport: TransportFn | None = None,
    retry_content_validation_failed: bool = False,
    allow_holdout: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """执行 Tushare staging 采集（窄窗 + 二分 + canonical 去重 + 收据断点恢复）。"""
    interval = validate_throttle_interval(min_interval_s)
    api_list = list(dict.fromkeys(apis))
    unknown = [a for a in api_list if a not in TUSHARE_APIS]
    if unknown:
        raise ValueError(f"不支持的 Tushare API: {unknown}（支持 {list(TUSHARE_APIS)}）")
    if not api_list:
        raise ValueError("apis 不能为空")

    load_env_file()
    resolved_token = token if token is not None else os.environ.get("TUSHARE_TOKEN")
    if transport is None and not resolved_token:
        raise FactorStagingError("缺少 TUSHARE_TOKEN（仅从环境变量或 token 参数读取，不写入日志）")

    s_all, e_all = to_ymd(start_date), to_ymd(end_date)
    if not s_all or not e_all or s_all > e_all:
        raise ValueError(f"非法采集窗口: {start_date} ~ {end_date}")
    if not allow_holdout and e_all >= HOLDOUT_START_YMD:
        raise ValueError(f"非 Holdout 采集窗口上界须早于 {HOLDOUT_START_YMD}；如确需 Holdout 显式传 --allow-holdout")
    if any(a in FINANCIAL_APIS or a == "namechange" for a in api_list):
        if s_all < "20050101":
            raise ValueError(f"公告/财报窄窗下界须 ≥ 20050101（Spec C8 下界），收到 {s_all}")
        if window_years > 4 and not window_days:
            raise ValueError(f"公告/财报初始窄窗不得超过 4 年（window_years={window_years} > 4）")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    receipts_path = out / "receipts.json"
    if receipts_path.is_file():
        receipts_doc = load_json_file(receipts_path)
    else:
        receipts_doc = {"schema_version": STAGING_MANIFEST_SCHEMA, "segments": {}}
    segments: dict[str, dict[str, Any]] = receipts_doc.setdefault("segments", {})

    transport_fn: TransportFn = transport or http_tushare_transport
    priority = tuple(str(x) for x in report_type_priority) or ("1",)
    state: dict[str, Any] = {"last_call_ts": None, "calls": 0, "consecutive_transport_failures": 0}

    def _attempt(api: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        last_ts = state["last_call_ts"]
        if last_ts is not None:
            elapsed = clock() - last_ts
            if elapsed < interval:
                sleep(interval - elapsed)
        state["last_call_ts"] = clock()
        state["calls"] += 1
        rows = transport_fn(api, params, resolved_token, None)
        if not isinstance(rows, list) or any(not isinstance(r, Mapping) for r in rows):
            raise ContentValidationError(f"Tushare {api} 返回非字典行列表")
        return [dict(r) for r in rows]

    def _invoke_once(api: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            return _attempt(api, params)
        except PermissionOrQuotaError:
            raise
        except ContentValidationError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if _is_permission_message(msg):
                raise PermissionOrQuotaError(mask_secret(f"Tushare 权限/配额错误 ({api}): {msg}", resolved_token)) from None
            if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout, urllib.error.URLError, TransportFailedError)) or "timeout" in msg.lower() or "网络" in msg:
                raise TransportFailedError(mask_secret(f"Tushare 传输异常 ({api}): {type(exc).__name__}: {msg}", resolved_token)) from None
            raise ContentValidationError(mask_secret(f"Tushare 请求内容/业务异常 ({api}): {type(exc).__name__}: {msg}", resolved_token)) from None

    def call_once(api: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            rows = _invoke_once(api, params)
        except TransportFailedError:
            # 传输错误仅重试 1 次（固定退避 1.5s）；权限/配额/内容错误不重试
            sleep(_TRANSPORT_RETRY_BACKOFF_S)
            try:
                rows = _invoke_once(api, params)
            except TransportFailedError as exc2:
                raise TransportFailedError(mask_secret(f"Tushare 传输重试仍失败 ({api}): {exc2}", resolved_token)) from None

        if not isinstance(rows, list) or any(not isinstance(r, Mapping) for r in rows):
            raise ContentValidationError(f"Tushare {api} 返回非字典行列表")
        return [dict(r) for r in rows]

    def save_receipts() -> None:
        atomic_write_json(receipts_path, receipts_doc)

    def leaf_from_rec(rec: dict[str, Any]) -> dict[str, Any]:
        return {
            "receipt_id": rec["receipt_id"], "api": rec["api"], "scope": rec["scope"],
            "window_start": rec["window_start"], "window_end": rec["window_end"],
            "file": rec["file"], "sha256": rec["sha256"], "rows": rec["rows"],
            "raw_rows": rec.get("raw_rows", rec["rows"]),
            "in_window_rows": rec.get("in_window_rows", rec["rows"]),
            "kept_rows": rec["rows"],
            "out_of_window_filtered": rec.get("out_of_window_filtered", 0),
            "non_priority_report_type_rows": rec.get("non_priority_report_type_rows", 0),
            "duplicate_key_conflicts": rec.get("duplicate_key_conflicts", 0),
            "identical_duplicates": rec.get("identical_duplicates", 0),
        }

    def write_leaf_parquet(api: str, scope: str, s: str, e: str, rid: str, rows: list[dict[str, Any]]) -> tuple[str, int, list[str]]:
        safe_scope = scope.replace(".", "_").replace("*", "all").replace("/", "_")
        rel = f"{api}/{safe_scope}_{s}_{e}_{rid[:10]}.parquet"
        target = out / rel
        default_cols = ["ts_code", "end_date", "f_ann_date", "report_type"] if api in FINANCIAL_APIS else ["ts_code"]
        n, cols = write_parquet_rows(target, rows, columns=None if rows else default_cols)
        if n != len(rows):
            raise ContentValidationError(f"Parquet 写入行数 {n} != {len(rows)}")
        return rel, n, cols

    def fetch_segment(api: str, scope: str, s: str, e: str, params_base: dict[str, Any], row_threshold: int | None, is_fin: bool) -> list[dict[str, Any]]:
        extra = canonical_json({"params": params_base, "threshold": row_threshold, "prio": list(priority) if is_fin else None})
        rid = _receipt_id(api, scope, s, e, extra)
        rec = segments.get(rid)

        if rec and rec["status"] == "content_validation_failed" and not retry_content_validation_failed:
            raise ContentValidationRefusalError(
                mask_secret(
                    f"收据 {rid}（{api} {scope} {s}~{e}）处于 content_validation_failed，需人工核查；"
                    f"确认后显式传 retry_content_validation_failed=True / --retry-content-validation-failed",
                    resolved_token,
                )
            )
        if rec and rec["status"] == "bisected" and rec.get("children_windows"):
            # 父窗口已二分：直接沿已保存的子窗口树递归核验/恢复，绝不重复请求父窗口
            out_leaves: list[dict[str, Any]] = []
            for cs, ce in rec["children_windows"]:
                out_leaves.extend(fetch_segment(api, scope, cs, ce, params_base, row_threshold, is_fin))
            return out_leaves
        if rec and rec["status"] == "succeeded":
            fp = out / rec["file"]
            if fp.is_file() and sha256_file(fp) == rec["sha256"]:
                try:
                    n_rows, _ = parquet_info(fp)
                    if n_rows == rec["rows"]:
                        return [leaf_from_rec(rec)]
                except Exception:  # noqa: BLE001 - 损坏分片按未命中重抓
                    logger.debug("staging 分片读取异常，按缓存未命中重抓: %s", fp)

        params = dict(params_base)
        params.update({"start_date": s, "end_date": e})
        if scope != "*" and "ts_code" not in params_base:
            params["ts_code"] = scope

        base_rec = {
            "receipt_id": rid, "api": api, "scope": scope,
            "window_start": s, "window_end": e, "updated_at": datetime.now(UTC).isoformat(),
        }
        try:
            raw_rows = call_once(api, params)
        except PermissionOrQuotaError as exc:
            segments[rid] = {**base_rec, "status": "permission_denied", "error": mask_secret(str(exc), resolved_token)}
            save_receipts()
            raise
        except TransportFailedError as exc:
            segments[rid] = {**base_rec, "status": "transport_failed", "error": mask_secret(str(exc), resolved_token)}
            save_receipts()
            state["consecutive_transport_failures"] += 1
            if state["consecutive_transport_failures"] >= max_consecutive_transport_failures:
                raise FactorStagingError(f"Tushare 连续传输失败 {state['consecutive_transport_failures']} 次触发熔断: {mask_secret(str(exc), resolved_token)}") from None
            raise
        except ContentValidationError as exc:
            segments[rid] = {**base_rec, "status": "content_validation_failed", "error": mask_secret(str(exc), resolved_token)}
            save_receipts()
            raise

        state["consecutive_transport_failures"] = 0
        raw_count = len(raw_rows)
        if row_threshold is not None and raw_count >= row_threshold:
            if s == e:
                msg = f"单日窗口 {s} {api} {scope} 行数 {raw_count} >= {row_threshold}，无法继续二分"
                segments[rid] = {**base_rec, "status": "content_validation_failed", "raw_rows": raw_count, "error": msg}
                save_receipts()
                raise ContentValidationError(msg)
            (ls, le), (rs, re_) = midpoint_split(s, e)
            # 先把父窗口 bisected 落盘再递归子窗口：子窗口后续 content_validation_failed 时恢复不重抓祖先
            segments[rid] = {
                **base_rec, "status": "bisected", "raw_rows": raw_count,
                "children_windows": [[ls, le], [rs, re_]],
            }
            save_receipts()
            left = fetch_segment(api, scope, ls, le, params_base, row_threshold, is_fin)
            right = fetch_segment(api, scope, rs, re_, params_base, row_threshold, is_fin)
            return left + right

        # 叶子：先按公告/实施日期窗口过滤越界行（Tushare start/end 常按 ann_date 过滤带回 f_ann_date 越界重述行）
        in_window: list[dict[str, Any]] = []
        out_of_window = 0
        for r in raw_rows:
            fa_raw = r.get("f_ann_date") or r.get("ann_date")
            fa_ymd = to_ymd(fa_raw) if fa_raw not in (None, "") else ""
            if fa_ymd and not (s <= fa_ymd <= e):
                out_of_window += 1
                continue
            if fa_ymd and fa_ymd >= HOLDOUT_START_YMD and not allow_holdout:
                out_of_window += 1
                continue
            in_window.append(r)

        if is_fin:
            kept, dstats = dedup_financial_rows(in_window, report_type_priority=priority)
            if len(in_window) >= SEGMENT_ROW_LIMIT or len(kept) >= SEGMENT_ROW_LIMIT:
                raise ContentValidationError(f"叶子段 {s}~{e} 行数未满足 <{SEGMENT_ROW_LIMIT}: {len(kept)}")
            non_prio = dstats["non_priority_report_type_rows"]
        else:
            # 非财报按业务 canonical JSON 去完全相同重复行
            seen: set[str] = set()
            kept = []
            for r in in_window:
                cj = canonical_business_json(r)
                if cj not in seen:
                    seen.add(cj)
                    kept.append(r)
            dstats = {"duplicate_key_conflicts": 0, "identical_duplicates": len(in_window) - len(kept)}
            non_prio = 0

        rel, n_written, cols = write_leaf_parquet(api, scope, s, e, rid, kept)
        full_rec = {
            **base_rec, "status": "succeeded", "file": rel, "sha256": sha256_file(out / rel),
            "columns": cols, "rows": n_written, "raw_rows": raw_count,
            "in_window_rows": len(in_window), "kept_rows": n_written,
            "out_of_window_filtered": out_of_window,
            "non_priority_report_type_rows": non_prio,
            "duplicate_key_conflicts": dstats["duplicate_key_conflicts"],
            "identical_duplicates": dstats["identical_duplicates"],
        }
        segments[rid] = full_rec
        save_receipts()
        return [leaf_from_rec(full_rec)]

    all_leaves: list[dict[str, Any]] = []
    non_window_leaves: list[dict[str, Any]] = []
    interrupted: str | None = None

    try:
        for api in api_list:
            is_fin = api in FINANCIAL_APIS
            if api in ("daily_basic", "adj_factor"):
                if not trade_dates:
                    raise ValueError(f"{api} 需要显式 trade_dates（或 --trade-dates / --trade-dates-file）")
                for d_raw in trade_dates:
                    d = to_ymd(d_raw)
                    if not allow_holdout and d >= HOLDOUT_START_YMD:
                        raise ValueError(f"非 Holdout 模式拒绝采集 Holdout 交易日 {d}")
                    leaves = fetch_segment(api, "*", d, d, {"trade_date": d}, None, False)
                    non_window_leaves.extend(leaves)
                continue
            if api == "stock_basic":
                for st in list_statuses:
                    leaves = fetch_segment_simple_once(api, f"list_status={st}", f"{st}", {"list_status": st}, out, segments, call_once, save_receipts, resolved_token, retry_content_validation_failed, write_leaf_parquet, leaf_from_rec)
                    non_window_leaves.extend(leaves)
                continue

            scopes: list[str]
            params_for: dict[str, Any] = {}
            if api == "index_weight":
                params_for = {"index_code": index_code}
                scopes = [index_code]
            elif is_fin or api == "namechange":
                scopes = list(ts_codes) if ts_codes else ["*"]
            else:
                scopes = ["*"]
            threshold = SEGMENT_ROW_LIMIT if (is_fin or api == "namechange") else (INDEX_WEIGHT_ROW_LIMIT if api == "index_weight" else None)
            roots = bisect_windows(s_all, e_all, window_years=window_years, window_days=window_days)
            for scope in scopes:
                for rs, re_ in roots:
                    try:
                        leaves = fetch_segment(api, scope, rs, re_, params_for, threshold, is_fin)
                    except ContentValidationError:
                        raise
                    except FactorStagingError as exc:
                        if isinstance(exc, (ContentValidationRefusalError, PermissionOrQuotaError)):
                            raise
                        # transport_failed 已落收据；记录后继续其它独立窗口，最后统一汇报不完整
                        interrupted = f"{api}:{scope}:{rs}~{re_}: {exc}"
                        continue
                    if is_fin or api == "namechange":
                        all_leaves.extend(leaves)
                    else:
                        non_window_leaves.extend(leaves)
    except PermissionOrQuotaError:  # noqa: TRY203 - 权限/配额错误立即终止整批，不降级为普通失败
        raise

    leaf_by_path: dict[str, dict[str, Any]] = {}
    for leaf in all_leaves + non_window_leaves:
        leaf_by_path[leaf["file"]] = leaf

    files: list[dict[str, Any]] = []
    for rel in sorted(leaf_by_path):
        leaf = leaf_by_path[rel]
        api = leaf["api"]
        n_rows, cols = parquet_info(out / rel)
        files.append({
            "path": rel, "kind": api, "rows": n_rows,
            "sha256": sha256_file(out / rel), "columns": cols,
            "date_start": leaf["window_start"], "date_end": leaf["window_end"],
        })

    transport_failed_count = sum(1 for r in segments.values() if r.get("status") == "transport_failed")
    content_failed_count = sum(1 for r in segments.values() if r.get("status") == "content_validation_failed")
    permission_denied_count = sum(1 for r in segments.values() if r.get("status") == "permission_denied")
    ok = not transport_failed_count and not content_failed_count and not permission_denied_count and interrupted is None

    manifest: dict[str, Any] = {
        "schema_version": STAGING_MANIFEST_SCHEMA,
        "producer": "fetch-tushare-staging",
        "created_at": datetime.now(UTC).isoformat(),
        "ok": ok,
        "apis": api_list,
        "window_start": s_all, "window_end": e_all,
        "report_type_priority": list(priority),
        "min_interval_s": interval,
        "transport_requests_this_run": state["calls"],
        "files": files,
        "announcement_leaf_segments": [
            {
                "api": lf["api"], "scope": lf["scope"],
                "window_start": lf["window_start"], "window_end": lf["window_end"],
                "raw_rows": lf["raw_rows"], "in_window_rows": lf["in_window_rows"],
                "kept_rows": lf["kept_rows"], "out_of_window_filtered": lf["out_of_window_filtered"],
                "non_priority_report_type_rows": lf["non_priority_report_type_rows"],
                "duplicate_key_conflicts": lf["duplicate_key_conflicts"],
            }
            for lf in sorted(all_leaves, key=lambda x: (x["api"], x["scope"], x["window_start"], x["window_end"]))
        ],
        "summary": {
            "file_count": len(files), "total_rows": sum(f["rows"] for f in files),
            "transport_failed_segments": transport_failed_count,
            "content_validation_failed_segments": content_failed_count,
            "permission_denied_segments": permission_denied_count,
        },
    }
    atomic_write_json(out / "manifest.json", manifest)
    if not ok:
        raise FactorStagingError(
            mask_secret(
                f"Tushare staging 未完整完成（transport_failed={transport_failed_count}, content_failed={content_failed_count}），"
                f"收据已保存可重跑恢复: {interrupted or ''}",
                resolved_token,
            )
        )
    return {"ok": True, "out_dir": str(out), "files": len(files), "total_rows": manifest["summary"]["total_rows"], "upstream_requests": state["calls"]}


def fetch_segment_simple_once(
    api: str,
    scope: str,
    tag: str,
    params_base: dict[str, Any],
    out: Path,
    segments: dict[str, dict[str, Any]],
    call_once: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
    save_receipts: Callable[[], None],
    token: str | None,
    retry_content_validation_failed: bool,
    write_leaf_parquet: Callable[[str, str, str, str, str, list[dict[str, Any]]], tuple[str, int, list[str]]],
    leaf_from_rec: Callable[[dict[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """非窗口单次查询（如 Tushare stock_basic）收据缓存辅助。"""
    from .common import canonical_json as _cj

    rid = _receipt_id(api, scope, tag, tag, _cj(params_base))
    rec = segments.get(rid)
    if rec and rec["status"] == "content_validation_failed" and not retry_content_validation_failed:
        raise ContentValidationRefusalError(f"{api} {scope} 存在未核查 content_validation_failed 收据")
    if rec and rec["status"] == "succeeded":
        fp = out / rec["file"]
        if fp.is_file() and sha256_file(fp) == rec["sha256"]:
            return [leaf_from_rec(rec)]
    base_rec = {"receipt_id": rid, "api": api, "scope": scope, "window_start": tag, "window_end": tag, "updated_at": datetime.now(UTC).isoformat()}
    try:
        rows = call_once(api, dict(params_base))
    except (PermissionOrQuotaError, TransportFailedError) as exc:
        status = "permission_denied" if isinstance(exc, PermissionOrQuotaError) else "transport_failed"
        segments[rid] = {**base_rec, "status": status, "error": mask_secret(str(exc), token)}
        save_receipts()
        raise
    except ContentValidationError as exc:
        segments[rid] = {**base_rec, "status": "content_validation_failed", "error": mask_secret(str(exc), token)}
        save_receipts()
        raise
    rel, n, cols = write_leaf_parquet(api, scope, tag, tag, rid, rows)
    full = {
        **base_rec, "status": "succeeded", "file": rel, "sha256": sha256_file(out / rel),
        "columns": cols, "rows": n, "raw_rows": n, "in_window_rows": n, "kept_rows": n,
        "out_of_window_filtered": 0, "non_priority_report_type_rows": 0, "duplicate_key_conflicts": 0,
    }
    segments[rid] = full
    save_receipts()
    return [leaf_from_rec(full)]
