"""T5 #467 `store/holdout.py` 与运维脚本：账本完整性、全状态机、破封 5 条件、并发与共用门禁。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.store import holdout
from qstock_factor.store.runs import sha256_file
from tests.support.factor_fixtures import make_valid_manifest

TS = "2026-12-28T00:00:00Z"
MH1 = "sha256:" + "1" * 64
MH2 = "sha256:" + "2" * 64
RH1 = "sha256:" + "a" * 64
RH2 = "sha256:" + "b" * 64
TARGET = {"start": "2022-01-04", "end": "2024-12-31"}
REPO_ROOT = Path(__file__).resolve().parents[2]
ADMIN = REPO_ROOT / "scripts" / "qstock_holdout_admin.py"


def _store(tmp_path: Path) -> Path:
    root = tmp_path / "store"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _ctx(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "manifest_hash": MH1,
        "research_config_hash": RH1,
        "requested_unseal_id": None,
        "wants_holdout_metrics": False,
    }
    base.update(overrides)
    return base


def _grant(uid: str = "U1", *, mh: str = MH1, rh: str = RH1, start: str = "2022-01-04", end: str = "2024-12-31", run_id: str = "run-grant") -> dict[str, Any]:
    return {
        "event_type": "unseal_granted", "unseal_id": uid,
        "holdout_window": {"start": start, "end": end},
        "factor_set_manifest_hash": mh, "research_config_hash": rh,
        "created_at": TS, "run_id": run_id,
        "approved_by": "owner", "approved_at": TS, "approval_issue": "#459",
    }


def _completed(uid: str = "U1", *, path: str = "/tmp/holdout_metrics.json", sha: str = MH1, mh: str = MH1, rh: str = RH1, run_id: str = "run-orig") -> dict[str, Any]:
    return {
        "event_type": "unseal_completed", "unseal_id": uid,
        "holdout_window": dict(TARGET),
        "factor_set_manifest_hash": mh, "research_config_hash": rh,
        "created_at": TS, "run_id": run_id,
        "metrics_artifact_path": path, "metrics_artifact_sha256": sha,
        "metrics_file_sha256_list": [sha], "completed_at": TS,
    }


def _failed(uid: str = "U1", *, partial: bool = False, mh: str = MH1, rh: str = RH1, run_id: str = "run-fail") -> dict[str, Any]:
    return {
        "event_type": "unseal_failed", "unseal_id": uid,
        "holdout_window": dict(TARGET),
        "factor_set_manifest_hash": mh, "research_config_hash": rh,
        "created_at": TS, "run_id": run_id,
        "failed_at": TS, "failure_reason": "boom", "partial_metrics_written": partial,
    }


def _derive(events: list[dict[str, Any]], ctx: dict[str, Any] | None = None, products: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return holdout.derive_holdout_state(events, products or [], ctx or _ctx(), target_window=TARGET)


def _err_kind(fn, *args, **kwargs) -> str:
    with pytest.raises(FactorCliError) as exc:
        fn(*args, **kwargs)
    return exc.value.error_kind


# ---------------------------------------------------------------- 账本与 schema 完整性


def test_ledger_append_assigns_continuous_seq_fsync_and_sha(tmp_path: Path) -> None:
    root = _store(tmp_path)
    assert not (root / "ledgers" / "holdout_ledger.jsonl").exists()
    assert holdout.read_holdout_ledger(root) == []

    e1 = holdout.append_holdout_event(root, _grant())
    e2 = holdout.append_holdout_event(root, _failed(partial=False))
    assert (e1["event_seq"], e2["event_seq"]) == (1, 2)
    events = holdout.read_holdout_ledger(root)
    assert [e["event_seq"] for e in events] == [1, 2]
    sha = sha256_file(root / "ledgers" / "holdout_ledger.jsonl")
    assert sha.startswith("sha256:") and len(sha) == 71
    assert holdout.holdout_ledger_sha256(root) == sha


@pytest.mark.parametrize("seqs", [[1, 3], [1, 1], [2, 3], [1, 2, 4]])
def test_ledger_event_seq_gap_or_duplicate_rejected(tmp_path: Path, seqs: list[int]) -> None:
    root = _store(tmp_path)
    ldir = root / "ledgers"
    ldir.mkdir()
    lines = []
    for s in seqs:
        ev = _grant()
        ev["event_seq"] = s
        lines.append(json.dumps(ev))
    (ldir / "holdout_ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert _err_kind(holdout.read_holdout_ledger, root) == "ledger_integrity_error"
    before = (ldir / "holdout_ledger.jsonl").read_bytes()
    assert _err_kind(holdout.append_holdout_event, root, _failed()) == "ledger_integrity_error"
    assert (ldir / "holdout_ledger.jsonl").read_bytes() == before


def test_ledger_bad_json_or_non_closed_event_schema_rejected(tmp_path: Path) -> None:
    root = _store(tmp_path)
    assert _err_kind(holdout.append_holdout_event, root, {**_grant(), "rogue": 1}) == "unseal_grant_invalid"
    bad_failed = _failed()
    del bad_failed["partial_metrics_written"]
    assert _err_kind(holdout.append_holdout_event, root, bad_failed) == "unseal_grant_invalid"
    assert not (root / "ledgers" / "holdout_ledger.jsonl").exists()

    ldir = root / "ledgers"
    ldir.mkdir(exist_ok=True)
    (ldir / "holdout_ledger.jsonl").write_text('{"event_seq": 1, broken\n', encoding="utf-8")
    assert _err_kind(holdout.read_holdout_ledger, root) == "ledger_integrity_error"


# ---------------------------------------------------------------- 优先级 2 / 窗口交集


def test_priority2_sealed_blocks_holdout_metrics_but_allows_non_holdout() -> None:
    d = _derive([])
    assert set(d) == {"holdout_state", "allowed_action", "holdout_access_mode", "reference_artifact", "reason_code"}
    assert d["holdout_state"] == "sealed"
    assert d["holdout_access_mode"] == "sealed_blocked"
    assert d["reference_artifact"] is None
    # 非 Holdout 研究照常
    holdout.enforce_holdout_gate(d, _ctx(wants_holdout_metrics=False))
    # 请求 Holdout 指标 fail closed holdout_sealed
    assert _err_kind(
        holdout.enforce_holdout_gate, d, _ctx(wants_holdout_metrics=True)
    ) == "holdout_sealed"


def test_non_overlapping_window_events_do_not_pollute_target_domain() -> None:
    pre = _grant(start="2020-01-01", end="2020-12-31")
    d = _derive([pre])
    assert d["holdout_state"] == "sealed"
    assert d["reason_code"] == "sealed_no_grant"


def test_overlap_start_shift_window_cannot_whiten() -> None:
    # 把 Holdout 起点后移 1 天伪造另一个 Holdout 域：与目标 [2022-01-04,...] 有交集即同一域
    shifted = _grant(start="2022-01-05", end="2024-12-31")
    d = _derive([shifted], _ctx())
    assert d["holdout_state"] == "sealed"
    # 在偏移窗口上留下 partial=true 失败 -> 对原目标窗口同样判 broken
    g = _grant(start="2022-01-05")
    f = _failed(partial=True)
    f["holdout_window"] = {"start": "2022-01-05", "end": "2024-12-31"}
    d2 = _derive([g, f])
    assert d2["holdout_state"] == "broken"
    assert _err_kind(holdout.enforce_holdout_gate, d2, _ctx(wants_holdout_metrics=True)) == "holdout_broken"


# ---------------------------------------------------------------- 优先级 1 五种 broken + 优先级 5


def test_broken_1_multiple_overlapping_grants() -> None:
    d = _derive([_grant("U1"), _grant("U2", run_id="run-other")])
    assert d["holdout_state"] == "broken"
    assert _err_kind(holdout.enforce_holdout_gate, d, _ctx(wants_holdout_metrics=True)) == "holdout_broken"
    # 非 Holdout 普通研究可继续但 holdout 指标必须为 null
    holdout.enforce_holdout_gate(d, _ctx(wants_holdout_metrics=False))


def test_broken_2_hash_mismatch_or_multiple_completed() -> None:
    assert _derive([_grant(), _failed(mh=MH2)])["holdout_state"] == "broken"
    assert _derive([_grant(), _failed(rh=RH2)])["holdout_state"] == "broken"
    assert _derive([_grant(), _completed(mh=MH2)])["holdout_state"] == "broken"
    two_c = [_grant(), _completed(run_id="r1"), _completed(run_id="r1")]
    d = _derive(two_c)
    assert d["holdout_state"] == "broken"


def test_broken_3_partial_failed_then_completed_and_priority5_partial_without_completed() -> None:
    d = _derive([_grant(), _failed(partial=True), _completed()])
    assert d["holdout_state"] == "broken"
    # 优先级 5：partial=true 失败且无 completed 也直接 broken，后续 partial=false 失败不能洗白
    d5 = _derive([_grant(), _failed(partial=True), _failed(partial=False, run_id="r2")])
    assert d5["holdout_state"] == "broken"
    assert _err_kind(holdout.enforce_holdout_gate, d5, _ctx(wants_holdout_metrics=True)) == "holdout_broken"


def test_broken_4_completed_without_grant() -> None:
    d = _derive([_completed()])
    assert d["holdout_state"] == "broken"


def test_broken_5_out_of_ledger_products_and_store_scan(tmp_path: Path) -> None:
    # 纯函数层：无 unseal_id 链的外部 Holdout 产物
    prod_bad = [{"path": "reports/r1/metrics.json", "contains_holdout_metrics": True, "unseal_id": None}]
    d = _derive([], _ctx(), products=prod_bad)
    assert d["holdout_state"] == "broken"
    # 合法索引产物（匹配授权与 completed run_id）不触发 ⑤
    prod_ok = [{
        "path": "reports/orig/metrics.json", "contains_holdout_metrics": True,
        "unseal_id": "U1", "run_id": "run-orig", "in_output_index": True,
        "factor_set_manifest_hash": MH1, "research_config_hash": RH1,
    }]
    d_ok = _derive([_grant(), _completed()], _ctx(), products=prod_ok)
    assert d_ok["holdout_state"] == "unsealed_once"

    # 存储层对账扫描：output_index.jsonl + reports/.tmp-*/metrics.json
    root = _store(tmp_path)
    holdout.append_holdout_event(root, _grant())
    (root / "registry").mkdir(exist_ok=True)
    (root / "registry" / "output_index.jsonl").write_text(
        json.dumps({"path": "reports/sneak", "contains_holdout_metrics": True, "holdout_metrics_included": True, "unseal_id": None}) + "\n",
        encoding="utf-8",
    )
    tmp_dir = root / "reports" / ".tmp-sneak"
    tmp_dir.mkdir(parents=True)
    (tmp_dir / "metrics.json").write_text(json.dumps({"by_sample_split": {"holdout": {"metrics_included": True, "alpha": 0.05}}}), encoding="utf-8")

    store_d = holdout.derive_store_holdout_state(
        root, manifest_hash=MH1, research_config_hash=RH1, target_window=TARGET
    )
    assert store_d["holdout_state"] == "broken"


def test_store_scan_ignores_sealed_placeholder_metrics(tmp_path: Path) -> None:
    root = _store(tmp_path)
    tmp_dir = root / "runs" / "r1" / "staging"
    tmp_dir.mkdir(parents=True)
    (tmp_dir / "summary.json").write_text(
        json.dumps({"holdout": {"holdout_metrics_included": False, "metrics": None}}), encoding="utf-8"
    )
    items = holdout.collect_out_of_ledger_products(root, TARGET)
    assert all(not x.get("contains_holdout_metrics") for x in items)
    d = holdout.derive_store_holdout_state(
        root, manifest_hash=MH1, research_config_hash=RH1, target_window=TARGET
    )
    assert d["holdout_state"] == "sealed"


# ---------------------------------------------------------------- 优先级 4：授权未消费


def test_priority4_unconsumed_grant_requires_exact_unseal_id_and_hashes() -> None:
    events = [_grant("U1")]
    # 未带 unseal-id 的普通非 Holdout 请求：sealed_blocked，可继续非 Holdout
    d_plain = _derive(events, _ctx(wants_holdout_metrics=False))
    assert d_plain["holdout_state"] == "sealed" and d_plain["holdout_access_mode"] == "sealed_blocked"
    holdout.enforce_holdout_gate(d_plain, _ctx(wants_holdout_metrics=False))
    assert _err_kind(holdout.enforce_holdout_gate, d_plain, _ctx(wants_holdout_metrics=True)) == "holdout_sealed"

    # 错 unseal-id / 错哈希：均不放行
    for bad_ctx in (
        _ctx(requested_unseal_id="WRONG", wants_holdout_metrics=True),
        _ctx(requested_unseal_id="U1", manifest_hash=MH2, wants_holdout_metrics=True),
        _ctx(requested_unseal_id="U1", research_config_hash=RH2, wants_holdout_metrics=True),
    ):
        d_bad = _derive(events, bad_ctx)
        assert d_bad["holdout_state"] == "sealed" and d_bad["holdout_access_mode"] == "sealed_blocked"
        assert d_bad["allowed_action"] != "run_holdout_unseal_once"
        assert _err_kind(holdout.enforce_holdout_gate, d_bad, bad_ctx) == "holdout_sealed"

    # 正确 U + 双哈希匹配 + 请求 Holdout：允许本次唯一验收
    good_ctx = _ctx(requested_unseal_id="U1", wants_holdout_metrics=True)
    d_ok = _derive(events, good_ctx)
    assert d_ok["holdout_state"] == "sealed"
    assert d_ok["holdout_access_mode"] == "unseal_once_granted"
    assert d_ok["allowed_action"] == "run_holdout_unseal_once"
    holdout.enforce_holdout_gate(d_ok, good_ctx)

    # partial=false 失败后沿用同一 U 重试仍允许
    retry_ev = [_grant("U1"), _failed(partial=False)]
    d_retry = _derive(retry_ev, good_ctx)
    assert d_retry["allowed_action"] == "run_holdout_unseal_once"
    assert d_retry["holdout_state"] == "sealed"


# ---------------------------------------------------------------- 优先级 3：已破封一次


def test_priority3_unsealed_once_recompute_rejected_even_same_hash(tmp_path: Path) -> None:
    artifact = tmp_path / "metrics.json"
    artifact.write_text('{"holdout_value": 123}', encoding="utf-8")
    real_sha = sha256_file(artifact)
    events = [_grant("U1"), _completed("U1", path=str(artifact), sha=real_sha)]

    for ctx in (
        _ctx(wants_holdout_metrics=True),
        _ctx(requested_unseal_id="U1", wants_holdout_metrics=True),
        _ctx(manifest_hash=MH2, wants_holdout_metrics=True),
    ):
        d = _derive(events, ctx)
        assert d["holdout_state"] == "unsealed_once"
        assert d["reference_artifact"] is None
        assert _err_kind(holdout.enforce_holdout_gate, d, ctx) == "holdout_already_unsealed"

    # 其他 manifest 的非 Holdout 普通报告：允许跑非 Holdout 段，但 Holdout 引用置空
    other_rep = _ctx(manifest_hash=MH2, research_config_hash=RH2, wants_holdout_metrics=False)
    d_other = _derive(events, other_rep)
    assert d_other["holdout_state"] == "unsealed_once" and d_other["reference_artifact"] is None
    holdout.enforce_holdout_gate(d_other, other_rep)


def test_priority3_reference_display_copy_with_verified_sha(tmp_path: Path) -> None:
    artifact = tmp_path / "metrics.json"
    artifact.write_text('{"holdout_value": 123}', encoding="utf-8")
    real_sha = sha256_file(artifact)
    events = [_grant("U1"), _completed("U1", path=str(artifact), sha=real_sha, run_id="run-orig")]

    ref_ctx = _ctx(wants_holdout_metrics=True, reference_mode=True, reference_file_sha256=sha256_file(artifact))
    d = _derive(events, ref_ctx)
    assert d["holdout_state"] == "unsealed_once"
    assert d["holdout_access_mode"] == "unseal_once_granted"
    assert d["reference_artifact"] is not None
    assert d["reference_artifact"]["sha256"] == real_sha
    assert d["reference_artifact"]["path"] == str(artifact)
    assert d["reference_artifact"]["run_id"] == "run-orig"
    holdout.enforce_holdout_gate(d, ref_ctx)
    assert holdout.verify_reference_artifact_file(d["reference_artifact"]) is True

    # 文件内容改变后磁盘核验失败，引用不合法
    artifact.write_text('{"holdout_value": 999}', encoding="utf-8")
    assert holdout.verify_reference_artifact_file(d["reference_artifact"]) is False

    # reference_file_sha256 与 A 不符 -> reference_artifact 为空且拒绝纳入指标
    d_bad_sha = _derive(events, {**ref_ctx, "reference_file_sha256": MH2})
    assert d_bad_sha["reference_artifact"] is None
    assert _err_kind(holdout.enforce_holdout_gate, d_bad_sha, ref_ctx) == "holdout_already_unsealed"

    # 不同 manifest 哈希请求展示副本 -> 不得引用
    d_wrong_m = _derive(events, {**ref_ctx, "manifest_hash": MH2})
    assert d_wrong_m["reference_artifact"] is None


# ---------------------------------------------------------------- 共享上下文接口（研究 / 回测）


def test_research_and_apply_backtest_share_derive_context_and_gate(tmp_path: Path) -> None:
    root = _store(tmp_path)
    holdout.append_holdout_event(root, _grant("U-shared"))

    assert holdout.window_touches_holdout("2021-01-01", "2022-01-04") is True
    assert holdout.window_touches_holdout("2021-01-01", "2022-01-03") is False

    # 同一上下文构造接口用于 research 与 apply_backtest，未带 U 时给出完全相同判定
    for caller in ("research", "apply_backtest"):
        ctx = holdout.build_holdout_context(
            MH1, RH1, caller=caller, start="2021-01-01", end="2022-01-04",
            requested_unseal_id=None, wants_holdout_metrics=True,
        )
        d = holdout.derive_store_holdout_state(
            root, manifest_hash=ctx["manifest_hash"], research_config_hash=ctx["research_config_hash"],
            requested_unseal_id=ctx["requested_unseal_id"], wants_holdout_metrics=ctx["wants_holdout_metrics"],
            target_window=TARGET,
        )
        assert d["holdout_state"] == "sealed" and d["allowed_action"] == "block_holdout_metrics"
        assert _err_kind(holdout.enforce_holdout_gate, d, ctx) == "holdout_sealed"

    # 双方带合法 U 时都判允许执行唯一验收
    for caller in ("research", "apply_backtest"):
        ctx = holdout.build_holdout_context(
            MH1, RH1, caller=caller, start="2022-01-04", end="2023-01-01",
            requested_unseal_id="U-shared", wants_holdout_metrics=True,
        )
        d = holdout.derive_store_holdout_state(
            root, manifest_hash=ctx["manifest_hash"], research_config_hash=ctx["research_config_hash"],
            requested_unseal_id=ctx["requested_unseal_id"], wants_holdout_metrics=ctx["wants_holdout_metrics"],
            target_window=TARGET,
        )
        assert d["allowed_action"] == "run_holdout_unseal_once"
        holdout.enforce_holdout_gate(d, ctx)


# ---------------------------------------------------------------- 授权 API 并发与管理脚本


def test_grant_unseal_under_lock_allows_only_one_concurrent_grant(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m = make_valid_manifest(tmp_path)
    contracts.refresh_hashes(m)

    barrier = threading.Barrier(8)
    results: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=30)
        try:
            holdout.grant_unseal(
                root, approved_by="owner", factor_set_manifest=m,
                start="2022-01-04", end="2024-12-31", approval_issue="#459", timestamp=TS,
            )
            with lock:
                results.append("ok")
        except FactorCliError as exc:
            with lock:
                results.append(exc.error_kind)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results.count("ok") == 1, results
    assert results.count("unseal_grant_invalid") == 7, results
    events = holdout.read_holdout_ledger(root)
    assert len(events) == 1 and events[0]["event_type"] == "unseal_granted"
    assert events[0]["event_seq"] == 1
    assert events[0]["approved_by"] == "owner"


def test_grant_unseal_rejects_empty_approver_and_duplicate_window(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m = make_valid_manifest(tmp_path)
    assert _err_kind(holdout.grant_unseal, root, approved_by="  ", factor_set_manifest=m, timestamp=TS) == "unseal_grant_invalid"
    ev = holdout.grant_unseal(root, approved_by="owner", factor_set_manifest=m, approval_issue=None, timestamp=TS)
    assert len(ev["unseal_id"]) == 36 and ev["approval_issue"] is None
    assert _err_kind(holdout.grant_unseal, root, approved_by="owner", factor_set_manifest=m, timestamp=TS) == "unseal_grant_invalid"


def _run_admin(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(ADMIN), *args], capture_output=True, text=True, env=env, check=False)


def test_admin_script_grant_and_readonly_status(tmp_path: Path) -> None:
    import os

    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    store = tmp_path / "admin_store"
    p0 = _run_admin(["status", "--store-dir", str(store)], env)
    assert p0.returncode == 0, p0.stderr
    out0 = json.loads(p0.stdout)
    assert out0["status"] == "ok" and out0["holdout_state"] == "sealed" and out0["event_count"] == 0
    assert not store.exists(), "status 只读不得创建 store 目录"

    m = make_valid_manifest(tmp_path)
    mpath = tmp_path / "manifest.json"
    mpath.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")

    pg = _run_admin([
        "grant", "--store-dir", str(store), "--approved-by", "owner",
        "--approval-issue", "#459", "--factor-set-manifest", str(mpath),
        "--start", "2022-01-04", "--end", "2024-12-31",
    ], env)
    assert pg.returncode == 0, pg.stderr + pg.stdout
    og = json.loads(pg.stdout)
    assert og["status"] == "ok" and og["event"]["event_type"] == "unseal_granted"
    assert "approved_by" in og["event"]

    pg2 = _run_admin([
        "grant", "--store-dir", str(store), "--approved-by", "owner",
        "--approval-issue", "#459", "--factor-set-manifest", str(mpath),
    ], env)
    assert pg2.returncode == 1
    assert json.loads(pg2.stdout)["error_kind"] == "unseal_grant_invalid"

    ps = _run_admin(["status", "--store-dir", str(store)], env)
    assert ps.returncode == 0
    os_out = json.loads(ps.stdout)
    assert os_out["holdout_state"] == "sealed" and os_out["event_count"] == 1
    assert os_out["warning_notes"] == ["本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改"]


def test_unsealed_once_report_view_reference_vs_other_manifest_note(tmp_path: Path) -> None:
    art = tmp_path / "metrics.json"
    art.write_text(json.dumps({"holdout_alpha": 0.01}), encoding="utf-8")
    sha = sha256_file(art)
    comp = _completed()
    comp.update({
        "metrics_artifact_path": str(art), "metrics_artifact_sha256": sha,
        "metrics_file_sha256_list": [sha], "run_id": "run-orig",
    })
    events = [_grant(), comp]

    ctx_ok = _ctx()
    ctx_ok.update({
        "reference_mode": True, "reference_artifact_path": str(art), "reference_file_sha256": sha,
    })
    d_ok = holdout.derive_holdout_state(events, [], ctx_ok, target_window=TARGET)
    view_ok = holdout.build_holdout_report_view(d_ok, ctx_ok)
    assert view_ok["holdout_metrics_included"] is True
    assert view_ok["reference_artifact"]["path"] == str(art)
    assert view_ok["global_holdout_state_note"] is None

    ctx_other = dict(ctx_ok)
    ctx_other["manifest_hash"] = MH2
    d_other = holdout.derive_holdout_state(events, [], ctx_other, target_window=TARGET)
    view_other = holdout.build_holdout_report_view(d_other, ctx_other)
    assert view_other["holdout_metrics_included"] is False
    assert view_other["reference_artifact"] is None
    assert view_other["global_holdout_state_note"] == holdout.GLOBAL_HOLDOUT_NOTE

    ctx_plain = _ctx()
    d_plain = holdout.derive_holdout_state(events, [], ctx_plain, target_window=TARGET)
    view_plain = holdout.build_holdout_report_view(d_plain, ctx_plain)
    assert view_plain["holdout_metrics_included"] is False
    assert view_plain["global_holdout_state_note"] == holdout.GLOBAL_HOLDOUT_NOTE


def test_output_index_published_product_chain_reconciliation(tmp_path: Path) -> None:
    root = _store(tmp_path)
    holdout.append_holdout_event(root, _grant())
    # 账本外已发布（已写 output_index.jsonl）但无对应 unseal_completed 链的产物 -> broken
    entry = {
        "path": "reports/published_x/metrics.json", "run_id": "run-sneak",
        "factor_set_manifest_hash": MH1, "research_config_hash": RH1,
        "contains_holdout_metrics": True, "holdout_metrics_included": True, "unseal_id": "U-unknown",
        "created_at": TS,
    }
    holdout.append_output_index_entry(root, entry)
    d = holdout.derive_store_holdout_state(
        root, manifest_hash=MH1, research_config_hash=RH1, wants_holdout_metrics=False, target_window=TARGET,
    )
    assert d["holdout_state"] == "broken"
    assert d["reason_code"] == "broken_external_holdout_product"
