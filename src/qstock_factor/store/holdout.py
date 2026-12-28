"""Holdout append-only 账本、状态推导纯函数与共用门禁上下文（Spec #459 §4.13 / ADR 0042 / T5 #467）。

设计边界：
- `derive_holdout_state` 是**纯函数**（无 IO、无时钟），输出固定 5 键；研究与回测共用同一实现与账本。
- 账本只 append + fsync，`event_seq` 从 1 严格连续；所有写操作在 `fcntl.flock(LOCK_EX)` 内先验连续性再追加。
- `status` / `inspect_store` 只读路径绝不建目录、绝不创建锁文件。
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from qstock_factor.domain.contracts import file_sha256
from qstock_factor.errors import FactorCliError
from qstock_factor.store.manifests import load_manifest
from qstock_factor.store.runs import resolve_store_root, sha256_file, utc_now_iso

HOLDOUT_START = "2022-01-04"
DEFAULT_HOLDOUT_END = "2026-12-31"
WARNING_NOTE = "本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改"
GLOBAL_HOLDOUT_NOTE = "全局 Holdout 已被其他清单破封一次/破封，本报告未获授权引用"

_COMMON_EVENT_KEYS = frozenset({
    "event_seq", "event_type", "unseal_id", "holdout_window",
    "factor_set_manifest_hash", "research_config_hash", "created_at", "run_id",
})
_EVENT_EXTRA_KEYS: dict[str, frozenset[str]] = {
    "unseal_granted": frozenset({"approved_by", "approved_at", "approval_issue"}),
    "unseal_completed": frozenset({
        "metrics_artifact_path", "metrics_artifact_sha256", "metrics_file_sha256_list", "completed_at",
    }),
    "unseal_failed": frozenset({"failed_at", "failure_reason", "partial_metrics_written"}),
}


def ledger_path(store_root: str | Path) -> Path:
    return Path(store_root) / "ledgers" / "holdout_ledger.jsonl"


def output_index_path(store_root: str | Path) -> Path:
    return Path(store_root) / "registry" / "output_index.jsonl"


def holdout_ledger_sha256(store_root: str | Path) -> str | None:
    p = ledger_path(store_root)
    return sha256_file(p) if p.is_file() else None


def _is_sha256_str(v: Any) -> bool:
    if not isinstance(v, str) or not v.startswith("sha256:"):
        return False
    hexpart = v[7:]
    return len(hexpart) == 64 and all(c in "0123456789abcdefABCDEF" for c in hexpart)


def _is_iso_date(s: Any) -> bool:
    if not isinstance(s, str) or len(s) != 10:
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def _validate_window(win: Any) -> list[str]:
    if not isinstance(win, dict) or set(win) != {"start", "end"}:
        return ["holdout_window 必须恰为 {start, end}"]
    if not (_is_iso_date(win.get("start")) and _is_iso_date(win.get("end"))):
        return ["holdout_window.start/end 必须是 YYYY-MM-DD 合法日期"]
    if str(win["start"]) > str(win["end"]):
        return ["holdout_window.start 不得晚于 end"]
    return []


def _validate_event_fields(ev: Any, *, allow_missing_seq: bool = False) -> list[str]:
    if not isinstance(ev, dict):
        return ["事件必须是 JSON 对象"]
    et = ev.get("event_type")
    if et not in _EVENT_EXTRA_KEYS:
        return [f"非法 event_type: {et!r}"]
    expected = _COMMON_EVENT_KEYS | _EVENT_EXTRA_KEYS[et]
    check_keys = set(ev.keys())
    if allow_missing_seq:
        check_keys.add("event_seq")
    if check_keys != expected:
        missing = sorted(expected - check_keys)
        extra = sorted(check_keys - expected)
        return [f"事件字段不闭合: missing={missing}, extra={extra}"]
    errs: list[str] = []
    seq = ev.get("event_seq")
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or seq < 1):
        errs.append("event_seq 必须是 >=1 整数")
    if not isinstance(ev.get("unseal_id"), str) or not ev.get("unseal_id"):
        errs.append("unseal_id 必须非空字符串")
    if not isinstance(ev.get("run_id"), str) or not ev.get("run_id"):
        errs.append("run_id 必须非空字符串")
    if not isinstance(ev.get("created_at"), str) or not ev.get("created_at"):
        errs.append("created_at 必须为非空 ISO 字符串")
    if not _is_sha256_str(ev.get("factor_set_manifest_hash")):
        errs.append("factor_set_manifest_hash 必须为 sha256:<64hex>")
    if not _is_sha256_str(ev.get("research_config_hash")):
        errs.append("research_config_hash 必须为 sha256:<64hex>")
    errs.extend(_validate_window(ev.get("holdout_window")))

    if et == "unseal_granted":
        if not isinstance(ev.get("approved_by"), str) or not str(ev.get("approved_by")).strip():
            errs.append("approved_by 必须为非空字符串（禁止运行器自行签发）")
        if not isinstance(ev.get("approved_at"), str) or not ev.get("approved_at"):
            errs.append("approved_at 必须为非空字符串")
        if ev.get("approval_issue") is not None and not isinstance(ev.get("approval_issue"), str):
            errs.append("approval_issue 必须为 string 或 null")
    elif et == "unseal_completed":
        if not isinstance(ev.get("metrics_artifact_path"), str) or not ev.get("metrics_artifact_path"):
            errs.append("metrics_artifact_path 必须非空")
        if not _is_sha256_str(ev.get("metrics_artifact_sha256")):
            errs.append("metrics_artifact_sha256 必须为 sha256:<64hex>")
        fl = ev.get("metrics_file_sha256_list")
        if not isinstance(fl, list) or not all(_is_sha256_str(x) for x in fl):
            errs.append("metrics_file_sha256_list 必须为 sha256 字符串数组")
        if not isinstance(ev.get("completed_at"), str) or not ev.get("completed_at"):
            errs.append("completed_at 必须非空")
    else:
        if not isinstance(ev.get("failed_at"), str) or not ev.get("failed_at"):
            errs.append("failed_at 必须非空")
        if not isinstance(ev.get("failure_reason"), str):
            errs.append("failure_reason 必须为字符串")
        if not isinstance(ev.get("partial_metrics_written"), bool):
            errs.append("partial_metrics_written 必须为 bool")
    return errs


@contextmanager
def _exclusive_ledger_lock(store_root: Path) -> Iterator[Path]:
    ldir = store_root / "ledgers"
    ldir.mkdir(parents=True, exist_ok=True)
    lock_file = ldir / ".holdout_ledger.lock"
    with lock_file.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield ldir / "holdout_ledger.jsonl"
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_ledger_unlocked(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FactorCliError("ledger_integrity_error", f"账本不可读: {exc}") from exc
    events: list[dict[str, Any]] = []
    for lineno, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FactorCliError("ledger_integrity_error", f"账本第 {lineno} 行 JSON 损坏: {exc}") from exc
        if not isinstance(obj, dict):
            raise FactorCliError("ledger_integrity_error", f"账本第 {lineno} 行不是对象")
        expected_seq = len(events) + 1
        seq = obj.get("event_seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq != expected_seq:
            raise FactorCliError(
                "ledger_integrity_error",
                f"账本 event_seq 不连续（第 {lineno} 行期望 {expected_seq}，实际 {seq!r}）",
            )
        errs = _validate_event_fields(obj)
        if errs:
            raise FactorCliError("ledger_integrity_error", f"账本第 {lineno} 行事件字段非法: {errs[:3]}")
        events.append(obj)
    return events


def read_holdout_ledger(store_root: str | Path) -> list[dict[str, Any]]:
    """只读加载账本（校验 `event_seq` 1..N 严格连续与闭合字段）；账本不存在返回 `[]`。"""
    return _read_ledger_unlocked(ledger_path(store_root))


def _append_event_unlocked(path: Path, ev: dict[str, Any]) -> dict[str, Any]:
    line = (json.dumps(ev, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    with path.open("ab") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    # 写后复读核验全文件连续性
    all_events = _read_ledger_unlocked(path)
    if not all_events or all_events[-1].get("event_seq") != ev["event_seq"]:
        raise FactorCliError("ledger_integrity_error", "追加后账本连续性复核失败")
    return ev


def append_holdout_event(store_root: str | Path, event: Mapping[str, Any]) -> dict[str, Any]:
    """受控追加一条事件（由持锁内分配的连续 `event_seq` 覆盖传入值）。"""
    root = resolve_store_root(store_root, for_write=True)
    with _exclusive_ledger_lock(root) as lp:
        existing = _read_ledger_unlocked(lp)
        ev = copy.deepcopy(dict(event))
        ev["event_seq"] = len(existing) + 1
        errs = _validate_event_fields(ev)
        if errs:
            raise FactorCliError("unseal_grant_invalid", "追加账本事件字段非法: " + "; ".join(errs[:4]))
        return _append_event_unlocked(lp, ev)


def append_output_index_entry(store_root: str | Path, entry: Mapping[str, Any]) -> dict[str, Any]:
    """向 `<store>/registry/output_index.jsonl` 追加一行（排他锁 + fsync）。"""
    root = resolve_store_root(store_root, for_write=True)
    idx = output_index_path(root)
    idx.parent.mkdir(parents=True, exist_ok=True)
    lock_file = root / "registry" / ".output_index.lock"
    row = dict(entry)
    with lock_file.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            with idx.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
                out.flush()
                os.fsync(out.fileno())
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return row


def windows_overlap(a: Mapping[str, str], b: Mapping[str, str]) -> bool:
    """闭区间日期相交判定（防起点后移洗白）。"""
    a_s, a_e = str(a.get("start", "")), str(a.get("end", ""))
    b_s, b_e = str(b.get("start", "")), str(b.get("end", ""))
    if not (a_s and a_e and b_s and b_e):
        return True
    return a_s <= b_e and b_s <= a_e


def window_touches_holdout(start: str, end: str, holdout_start: str = HOLDOUT_START) -> bool:
    return str(end) >= holdout_start


# ---------------------------------------------------------------- 纯状态推导（无 IO）


def _product_has_holdout_metrics(p: Mapping[str, Any]) -> bool:
    return p.get("contains_holdout_metrics") is True or p.get("holdout_metrics_included") is True


def _product_legitimate_chain(
    p: Mapping[str, Any],
    grant: Mapping[str, Any] | None,
    completed: Mapping[str, Any] | None,
) -> bool:
    """产物是否具备合法 `unseal_id` 链（已发布索引 + 匹配授权 + 匹配原验收 run 与哈希）。"""
    if not p.get("in_output_index", True):
        return False
    if grant is None:
        return False
    if p.get("unseal_id") != grant.get("unseal_id"):
        return False
    pmh = p.get("factor_set_manifest_hash", p.get("manifest_hash"))
    prh = p.get("research_config_hash")
    if pmh is not None and pmh != grant.get("factor_set_manifest_hash"):
        return False
    if prh is not None and prh != grant.get("research_config_hash"):
        return False
    return not (
        completed is not None and p.get("run_id") is not None and p.get("run_id") != completed.get("run_id")
    )


def derive_holdout_state(
    events: Sequence[Mapping[str, Any]],
    out_of_ledger_products: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any],
    *,
    target_window: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """纯函数按优先级 1→5 推导目标 Holdout 域状态与本次运行权限（精确返回 5 键）。

    `context` 键：`manifest_hash`、`research_config_hash`、`requested_unseal_id`、`wants_holdout_metrics`，
    以及展示副本引用可选键 `reference_mode`、`reference_artifact_path`、`reference_file_sha256`。
    """
    tw = dict(target_window or context.get("target_window") or {"start": HOLDOUT_START, "end": "9999-12-31"})
    ev = [e for e in events if windows_overlap(e.get("holdout_window", {}), tw)]
    ev = sorted(ev, key=lambda e: e.get("event_seq", 0) if isinstance(e.get("event_seq", 0), int) else 0)

    prods: list[Mapping[str, Any]] = []
    for p in out_of_ledger_products:
        pwin = p.get("holdout_window")
        if isinstance(pwin, dict) and "start" in pwin and "end" in pwin and not windows_overlap(pwin, tw):
            continue
        prods.append(p)

    def result(
        state: str, action: str, mode: str, ref: dict[str, Any] | None, reason: str,
    ) -> dict[str, Any]:
        return {
            "holdout_state": state,
            "allowed_action": action,
            "holdout_access_mode": mode,
            "reference_artifact": ref,
            "reason_code": reason,
        }

    def broken(reason: str) -> dict[str, Any]:
        return result("broken", "block_holdout_metrics", "sealed_blocked", None, reason)

    grants = [e for e in ev if e["event_type"] == "unseal_granted"]
    grant_by_uid: dict[str, Mapping[str, Any]] = {}
    for g in grants:
        grant_by_uid.setdefault(str(g["unseal_id"]), g)

    # 优先级 1 ①：相交授权 >=2
    if len(grants) >= 2:
        return broken("broken_multiple_grants")

    # 优先级 1 ②：同 unseal_id 事件哈希与授权不一致，或 completed >=2
    comp_count_by_uid: dict[str, int] = {}
    for e in ev:
        uid = str(e["unseal_id"])
        g_for_uid = grant_by_uid.get(uid)
        if g_for_uid is not None and (
            e.get("factor_set_manifest_hash") != g_for_uid.get("factor_set_manifest_hash")
            or e.get("research_config_hash") != g_for_uid.get("research_config_hash")
        ):
            return broken("broken_event_hash_mismatch")
        if e["event_type"] == "unseal_completed":
            comp_count_by_uid[uid] = comp_count_by_uid.get(uid, 0) + 1
            if comp_count_by_uid[uid] >= 2:
                return broken("broken_multiple_completed")

    # 优先级 1 ③：partial=true 失败之后又出现同 unseal_id completed
    seen_partial: set[str] = set()
    for e in ev:
        uid = str(e["unseal_id"])
        if e["event_type"] == "unseal_failed" and e.get("partial_metrics_written") is True:
            seen_partial.add(uid)
        elif e["event_type"] == "unseal_completed" and uid in seen_partial:
            return broken("broken_partial_then_completed")

    # 优先级 1 ④：completed 无对应 unseal_granted
    for e in ev:
        if e["event_type"] == "unseal_completed" and str(e["unseal_id"]) not in grant_by_uid:
            return broken("broken_completed_without_grant")

    # 优先级 1 ⑤：账本外含 Holdout 指标产物（无合法 unseal_id 链）
    single_grant = grants[0] if len(grants) == 1 else None
    all_comps = [e for e in ev if e["event_type"] == "unseal_completed"]
    single_comp = all_comps[0] if len(all_comps) == 1 else None
    for p in prods:
        if not _product_has_holdout_metrics(p):
            continue
        if not _product_legitimate_chain(p, single_grant, single_comp):
            return broken("broken_external_holdout_product")

    # 优先级 2：sealed 且无授权
    if not grants:
        return result("sealed", "block_holdout_metrics", "sealed_blocked", None, "sealed_no_grant")

    g = grants[0]
    uid = str(g["unseal_id"])
    comps = [e for e in ev if e["event_type"] == "unseal_completed" and str(e["unseal_id"]) == uid]

    # 优先级 3：已破封一次且已有 completed
    if comps:
        c = comps[0]
        if context.get("reference_mode") is True:
            mh_ok = context.get("manifest_hash") == g.get("factor_set_manifest_hash")
            rh_ok = context.get("research_config_hash") == g.get("research_config_hash")
            req_path = context.get("reference_artifact_path")
            path_ok = req_path is None or str(req_path) == str(c.get("metrics_artifact_path"))
            req_sha = context.get("reference_file_sha256")
            sha_ok = req_sha is None or req_sha == c.get("metrics_artifact_sha256")
            if mh_ok and rh_ok and path_ok and sha_ok:
                ref = {
                    "path": c["metrics_artifact_path"],
                    "sha256": c["metrics_artifact_sha256"],
                    "run_id": c["run_id"],
                    "unseal_id": uid,
                }
                return result(
                    "unsealed_once", "reference_completed_artifact", "unseal_once_granted",
                    ref, "unsealed_once_reference_verified",
                )
            return result(
                "unsealed_once", "block_holdout_metrics", "sealed_blocked",
                None, "unsealed_once_reference_not_verified",
            )
        return result("unsealed_once", "block_holdout_metrics", "sealed_blocked", None, "unsealed_once_consumed")

    # 优先级 5：无 completed 但有 partial=true 失败（保守判破封，绝不洗白）
    for e in ev:
        if (
            e["event_type"] == "unseal_failed" and str(e["unseal_id"]) == uid
            and e.get("partial_metrics_written") is True
        ):
            return broken("broken_partial_failed_uncompleted")

    # 优先级 4：sealed 授权未消费
    req_uid = context.get("requested_unseal_id")
    mh_ok = context.get("manifest_hash") == g.get("factor_set_manifest_hash")
    rh_ok = context.get("research_config_hash") == g.get("research_config_hash")
    if req_uid == uid and mh_ok and rh_ok:
        return result("sealed", "run_holdout_unseal_once", "unseal_once_granted", None, "unseal_grant_authorized")

    if req_uid is not None and req_uid != uid:
        reason = "unseal_id_mismatch"
    elif req_uid == uid and not (mh_ok and rh_ok):
        reason = "unseal_hash_mismatch"
    else:
        reason = "sealed_grant_unconsumed"
    return result("sealed", "block_holdout_metrics", "sealed_blocked", None, reason)


def enforce_holdout_gate(decision: Mapping[str, Any], context: Mapping[str, Any]) -> None:
    """将 `derive_holdout_state` 判定落成闭包 `error_kind` 门禁；放行时返回 `None`。

    非 Holdout 普通研究/回测（`wants_holdout_metrics=False`）在 `sealed`/`unsealed_once`/`broken` 下均可继续，
    但调用方必须保持 `by_sample_split.holdout` 指标全 null、`holdout_metrics_included=false`。
    """
    wants = bool(context.get("wants_holdout_metrics")) or bool(context.get("reference_mode"))
    action = decision.get("allowed_action")
    state = decision.get("holdout_state")

    if action == "run_holdout_unseal_once":
        if context.get("wants_holdout_metrics") is False and not context.get("requested_unseal_id"):
            raise FactorCliError("holdout_sealed", "未请求/未授权 Holdout 验收")
        return
    if action == "reference_completed_artifact":
        ref = decision.get("reference_artifact")
        if not isinstance(ref, Mapping):
            raise FactorCliError("holdout_already_unsealed", "已破封一次，引用产物缺失")
        req_sha = context.get("reference_file_sha256")
        if req_sha is not None and req_sha != ref.get("sha256"):
            raise FactorCliError("holdout_already_unsealed", "引用产物文件 SHA256 与登记哈希不符")
        return

    if state == "broken":
        if wants:
            raise FactorCliError("holdout_broken", "Holdout 账本已破封（broken），禁止读取/产出 Holdout 指标")
        return
    if state == "unsealed_once":
        if wants:
            raise FactorCliError("holdout_already_unsealed", "Holdout 已破封消费一次，禁止重新计算（仅允许核 SHA 展示副本）")
        return
    if wants:
        raise FactorCliError("holdout_sealed", "Holdout 仍处封存（sealed），未获合法 unseal_id 授权")


def build_holdout_report_view(
    decision: Mapping[str, Any],
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """为研究（T7）与回测（T9）生成报告头 `holdout` 引用视图与全局红字说明（纯函数，无 IO）。

    - 合法原封引用（`allowed_action == 'reference_completed_artifact'` 且调用方已通过
      `check_store_holdout_access` 核文件 SHA）：`holdout_metrics_included=True` 并给出 `reference_artifact`；
    - `unsealed_once` 但非原清单/哈希不符/未请求引用：`holdout_metrics_included=False`、`reference_artifact=None`
      并附 `global_holdout_state_note`；`broken` 同样置 null 并附红字说明；`sealed` 置 null。
    """
    del context
    state = str(decision.get("holdout_state"))
    if decision.get("allowed_action") == "reference_completed_artifact" and isinstance(
        decision.get("reference_artifact"), Mapping
    ):
        return {
            "holdout_state": state,
            "holdout_metrics_included": True,
            "reference_artifact": dict(decision["reference_artifact"]),
            "global_holdout_state_note": None,
            "reason_code": decision.get("reason_code"),
        }
    note: str | None = None
    if state == "unsealed_once":
        note = GLOBAL_HOLDOUT_NOTE
    elif state == "broken":
        note = f"{GLOBAL_HOLDOUT_NOTE}（账本已判 broken，禁止读取 Holdout 指标）"
    return {
        "holdout_state": state,
        "holdout_metrics_included": False,
        "reference_artifact": None,
        "global_holdout_state_note": note,
        "reason_code": decision.get("reason_code"),
    }


def verify_reference_artifact_file(reference_artifact: Mapping[str, Any] | None) -> bool:
    """读取原封产物文件并核对字节 SHA256 是否等于 `unseal_completed` 登记哈希 A。"""
    if not isinstance(reference_artifact, Mapping):
        return False
    path = reference_artifact.get("path")
    expected = reference_artifact.get("sha256")
    if not isinstance(path, str) or not isinstance(expected, str):
        return False
    p = Path(path)
    if not p.is_file():
        return False
    try:
        return file_sha256(p) == expected or sha256_file(p) == expected
    except OSError:
        return False


# ---------------------------------------------------------------- 存储层只读派生与对账扫描


def _json_has_holdout_metrics(doc: Any) -> bool:
    if not isinstance(doc, dict):
        return False
    if doc.get("holdout_metrics_included") is True:
        return True
    h = doc.get("holdout")
    if isinstance(h, dict) and (h.get("holdout_metrics_included") is True or h.get("metrics_included") is True):
        return True
    by = doc.get("by_sample_split")
    if isinstance(by, dict):
        bh = by.get("holdout")
        if isinstance(bh, dict) and bh.get("metrics_included") is True:
            return True
    return False


def _extract_unseal_id_from_doc(doc: dict[str, Any]) -> str | None:
    v = doc.get("unseal_id")
    if isinstance(v, str):
        return v
    for parent_key in ("holdout",):
        sub = doc.get(parent_key)
        if isinstance(sub, dict) and isinstance(sub.get("unseal_id"), str):
            return str(sub["unseal_id"])
    by = doc.get("by_sample_split")
    if isinstance(by, dict) and isinstance(by.get("holdout"), dict):
        uid = by["holdout"].get("unseal_id")
        if isinstance(uid, str):
            return uid
    return None


def collect_out_of_ledger_products(
    store_root: str | Path,
    target_window: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """对账 `output_index.jsonl` 与临时/暂存目录中的 `metrics.json`/`summary.json`（纯读）。"""
    root = Path(store_root)
    out: list[dict[str, Any]] = []

    idx = output_index_path(root)
    if idx.is_file():
        try:
            lines = idx.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # 索引行损坏不能假装合法链；作为无合法链外部产物触发 broken
                out.append({"contains_holdout_metrics": True, "unseal_id": None, "in_output_index": False})
                continue
            if not isinstance(row, dict):
                continue
            win = row.get("holdout_window")
            if not isinstance(win, dict) and row.get("window_start") and row.get("window_end"):
                win = {"start": row["window_start"], "end": row["window_end"]}
            item = {
                "path": row.get("path"),
                "run_id": row.get("run_id"),
                "unseal_id": row.get("unseal_id"),
                "factor_set_manifest_hash": row.get("factor_set_manifest_hash", row.get("manifest_hash")),
                "research_config_hash": row.get("research_config_hash"),
                "contains_holdout_metrics": bool(row.get("contains_holdout_metrics")) or bool(row.get("holdout_metrics_included")),
                "holdout_metrics_included": bool(row.get("holdout_metrics_included")),
                "in_output_index": True,
            }
            if isinstance(win, dict) and "start" in win and "end" in win:
                item["holdout_window"] = win
            out.append(item)

    scan_dirs: list[Path] = []
    for base_name in ("reports", "applications"):
        bdir = root / base_name
        if bdir.is_dir():
            scan_dirs.extend(sorted(p for p in bdir.glob(".tmp-*") if p.is_dir()))
    runs_dir = root / "runs"
    if runs_dir.is_dir():
        for rdir in sorted(runs_dir.iterdir()):
            if rdir.is_dir():
                st = rdir / "staging"
                if st.is_dir():
                    scan_dirs.append(st)

    for d in scan_dirs:
        for fp in sorted(d.rglob("*")):
            if not fp.is_file() or fp.name not in ("metrics.json", "summary.json"):
                continue
            try:
                doc = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict):
                continue
            has_hm = _json_has_holdout_metrics(doc)
            t_item: dict[str, Any] = {
                "path": str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp),
                "run_id": doc.get("run_id") if isinstance(doc.get("run_id"), str) else (
                    d.parent.name if d.parent.parent.name == "runs" and d.name == "staging" else None
                ),
                "unseal_id": _extract_unseal_id_from_doc(doc),
                "contains_holdout_metrics": has_hm,
                "holdout_metrics_included": has_hm,
                "in_output_index": False,
            }
            prov = doc.get("provenance_and_audit")
            if isinstance(prov, dict):
                if prov.get("factor_set_manifest_hash") or prov.get("manifest_hash"):
                    t_item["factor_set_manifest_hash"] = prov.get("factor_set_manifest_hash") or prov.get("manifest_hash")
                if prov.get("research_config_hash"):
                    t_item["research_config_hash"] = prov.get("research_config_hash")
            if doc.get("factor_set_manifest_hash") or doc.get("manifest_hash"):
                t_item["factor_set_manifest_hash"] = doc.get("factor_set_manifest_hash") or doc.get("manifest_hash")
            if doc.get("research_config_hash"):
                t_item["research_config_hash"] = doc["research_config_hash"]
            win = doc.get("holdout_window")
            if isinstance(win, dict) and "start" in win and "end" in win:
                t_item["holdout_window"] = win
            else:
                h_raw = doc.get("holdout")
                hblock: Mapping[str, Any] = h_raw if isinstance(h_raw, Mapping) else {}
                ws = hblock.get("window_start") or doc.get("window_start")
                we = hblock.get("window_end") or doc.get("window_end")
                if isinstance(ws, str) and isinstance(we, str):
                    t_item["holdout_window"] = {"start": ws, "end": we}
            out.append(t_item)
    return out


def derive_store_holdout_state(
    store_root: str | Path,
    *,
    manifest_hash: str | None = None,
    research_config_hash: str | None = None,
    requested_unseal_id: str | None = None,
    wants_holdout_metrics: bool = False,
    reference_mode: bool = False,
    reference_file_sha256: str | None = None,
    reference_artifact_path: str | None = None,
    target_window: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """从存储账本与对账产物实时推导当前 Holdout 状态（纯只读，不建目录/锁文件）。"""
    root = Path(store_root)
    tw = dict(target_window) if target_window is not None else {
        "start": HOLDOUT_START,
        "end": "9999-12-31",
    }
    events = read_holdout_ledger(root)
    products = collect_out_of_ledger_products(root, tw)
    ctx: dict[str, Any] = {
        "manifest_hash": manifest_hash,
        "research_config_hash": research_config_hash,
        "requested_unseal_id": requested_unseal_id,
        "wants_holdout_metrics": wants_holdout_metrics,
        "reference_mode": reference_mode,
    }
    if reference_file_sha256 is not None:
        ctx["reference_file_sha256"] = reference_file_sha256
    if reference_artifact_path is not None:
        ctx["reference_artifact_path"] = reference_artifact_path
    return derive_holdout_state(events, products, ctx, target_window=tw)


def build_holdout_context(
    manifest_hash: str,
    research_config_hash: str,
    *,
    caller: str,
    start: str | None = None,
    end: str | None = None,
    requested_unseal_id: str | None = None,
    wants_holdout_metrics: bool = False,
    reference_mode: bool = False,
    reference_file_sha256: str | None = None,
    reference_artifact_path: str | None = None,
    target_window: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """构造研究（`research`）与回测（`apply_backtest`）共用的 Holdout 门禁上下文。"""
    if caller not in ("research", "apply_backtest", "apply"):
        raise ValueError(f"未知 caller: {caller!r}")
    ctx: dict[str, Any] = {
        "caller": caller,
        "manifest_hash": manifest_hash,
        "research_config_hash": research_config_hash,
        "requested_unseal_id": requested_unseal_id,
        "wants_holdout_metrics": bool(wants_holdout_metrics),
        "reference_mode": bool(reference_mode),
        "holdout_window_touched": (
            window_touches_holdout(start, end) if (start is not None and end is not None) else False
        ),
    }
    if reference_file_sha256 is not None:
        ctx["reference_file_sha256"] = reference_file_sha256
    if reference_artifact_path is not None:
        ctx["reference_artifact_path"] = reference_artifact_path
    if target_window is not None:
        ctx["target_window"] = dict(target_window)
    return ctx


def check_store_holdout_access(
    store_root: str | Path,
    context: Mapping[str, Any],
    *,
    target_window: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """存储层统一门禁入口：推导 + 强制执行，放行时返回纯函数 5 键判定。"""
    decision = derive_store_holdout_state(
        store_root,
        manifest_hash=context.get("manifest_hash"),
        research_config_hash=context.get("research_config_hash"),
        requested_unseal_id=context.get("requested_unseal_id"),
        wants_holdout_metrics=bool(context.get("wants_holdout_metrics")),
        reference_mode=bool(context.get("reference_mode")),
        reference_file_sha256=context.get("reference_file_sha256"),
        reference_artifact_path=context.get("reference_artifact_path"),
        target_window=target_window or context.get("target_window"),
    )
    enforce_holdout_gate(decision, context)
    if decision["allowed_action"] == "reference_completed_artifact" and not verify_reference_artifact_file(
        decision["reference_artifact"]
    ):
        raise FactorCliError("holdout_already_unsealed", "引用原封产物文件读取或 SHA256 核验失败，禁止引用")
    return decision


# ---------------------------------------------------------------- 管理端授权入口（持锁纯函数预检）


def grant_unseal(
    store_root: str | Path,
    *,
    approved_by: str,
    factor_set_manifest: str | Path | Mapping[str, Any],
    start: str | None = None,
    end: str | None = None,
    approval_issue: str | None = None,
    unseal_id: str | None = None,
    run_id: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """用户显式批准后经运维入口签发 `unseal_granted`（排他锁内先跑纯函数检查当前域）。

    运行器自身绝不调用此入口（也不自动写 `unseal_granted`）。
    """
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise FactorCliError("unseal_grant_invalid", "approved_by 必须非空（授权须用户本人显式批准）")
    m = load_manifest(factor_set_manifest, check_files=False)
    win = {
        "start": start or HOLDOUT_START,
        "end": end or DEFAULT_HOLDOUT_END,
    }
    werrs = _validate_window(win)
    if werrs:
        raise FactorCliError("unseal_grant_invalid", "; ".join(werrs))

    root = resolve_store_root(store_root, for_write=True)
    with _exclusive_ledger_lock(root) as lp:
        existing = _read_ledger_unlocked(lp)
        overlap_ev = [e for e in existing if windows_overlap(e.get("holdout_window", {}), win)]
        overlap_dec = derive_holdout_state(overlap_ev, [], {}, target_window=win)
        grants_overlap = [e for e in overlap_ev if e["event_type"] == "unseal_granted"]
        if grants_overlap:
            raise FactorCliError(
                "unseal_grant_invalid",
                f"目标窗口已存在相交的 unseal_granted（防重复授权洗白），当前状态 {overlap_dec['holdout_state']}",
            )
        if overlap_dec["holdout_state"] == "broken" or any(
            e["event_type"] in ("unseal_completed", "unseal_failed") for e in overlap_ev
        ):
            raise FactorCliError("unseal_grant_invalid", f"当前域状态不允许签发新授权: {overlap_dec['reason_code']}")

        ts = timestamp or utc_now_iso()
        ev: dict[str, Any] = {
            "event_seq": len(existing) + 1,
            "event_type": "unseal_granted",
            "unseal_id": unseal_id or str(uuid.uuid4()),
            "holdout_window": win,
            "factor_set_manifest_hash": m["manifest_hash"],
            "research_config_hash": m["research_config_hash"],
            "created_at": ts,
            "run_id": run_id or f"admin-grant-{uuid.uuid4().hex[:12]}",
            "approved_by": approved_by.strip(),
            "approved_at": ts,
            "approval_issue": approval_issue,
        }
        errs = _validate_event_fields(ev)
        if errs:
            raise FactorCliError("unseal_grant_invalid", "签发授权字段非法: " + "; ".join(errs[:4]))
        return _append_event_unlocked(lp, ev)
