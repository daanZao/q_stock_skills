"""T5 #467 `store/registry.py`：不可变注册、版本冲突、审批迁移审计、默认指针原子锁与并发。"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from qstock_factor.domain import contracts
from qstock_factor.errors import FactorCliError
from qstock_factor.store import inspection, registry
from qstock_factor.store.snapshots import _load_factor_set_manifest
from tests.support.factor_fixtures import make_valid_manifest

TS = "2026-12-28T00:00:00Z"


def _store(tmp_path: Path) -> Path:
    root = tmp_path / "store"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _candidate(tmp_path: Path, fs_id: str, version: str = "1.0.0") -> dict[str, Any]:
    m = make_valid_manifest(tmp_path)
    m["factor_set_id"] = fs_id
    m["factor_set_version"] = version
    # 注册进 store 后清单目录会变，引用统一改为绝对 URI（SHA256 不变）
    for k in ("style_snapshot_ref", "gate_metrics_snapshot_ref", "delisted_staging_ref"):
        ref = m.get(k)
        if isinstance(ref, dict) and isinstance(ref.get("uri"), str):
            ref["uri"] = str((tmp_path / ref["uri"]).resolve())
    contracts.refresh_hashes(m)
    return m


def _err_kind(fn, *args, **kwargs) -> str:
    with pytest.raises(FactorCliError) as exc:
        fn(*args, **kwargs)
    return exc.value.error_kind


def _audit_rows(root: Path) -> list[dict[str, Any]]:
    p = root / "registry" / "approval_audit.jsonl"
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _make_external_spec_style_candidate(tmp_path: Path, root: Path) -> dict[str, Any]:
    m = _candidate(tmp_path, "spec_style_candidate")
    # 把 style 引用改成规格占位引用并落到 store 内（不可变测试目录）
    spec_doc = {"schema": "x_style_snapshot_spec_reference/v1", "note": "not materialized payload"}
    spec_path = root / "spec_style.json"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(json.dumps(spec_doc), encoding="utf-8")
    m["style_snapshot_ref"] = {"uri": str(spec_path.resolve()), "sha256": contracts.file_sha256(spec_path)}
    contracts.refresh_hashes(m)
    return m


def test_register_immutable_and_version_conflict(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m = _candidate(tmp_path, "demo_fs", "1.0.0")
    r1 = registry.register_factor_set(root, m)
    assert r1["created"] is True and r1["reused"] is False
    reg_path = root / "factor_sets" / "demo_fs" / "1.0.0.json"
    assert reg_path.is_file()
    on_disk = json.loads(reg_path.read_text(encoding="utf-8"))
    assert on_disk["manifest_hash"] == m["manifest_hash"]
    original_bytes = reg_path.read_bytes()

    # 同 recipe 不同 approval 也视为同一配方（幂等返回，不改写文件）
    m_appr = copy.deepcopy(m)
    m_appr["approval"].update({"status": "candidate", "approved_by": "other", "approval_note": "note2"})
    r2 = registry.register_factor_set(root, m_appr)
    assert r2["created"] is False and r2["reused"] is True
    assert reg_path.read_bytes() == original_bytes

    # 同 id+version 不同 recipe -> factor_set_version_conflict，原文件不变
    bad = copy.deepcopy(m)
    bad["min_cross_section_n"] = 280
    contracts.refresh_hashes(bad)
    assert bad["manifest_hash"] != m["manifest_hash"]
    assert _err_kind(registry.register_factor_set, root, bad) == "factor_set_version_conflict"
    assert reg_path.read_bytes() == original_bytes

    # draft/candidate 允许 x_style_snapshot_spec_reference/v1 占位引用
    m_spec = _make_external_spec_style_candidate(tmp_path, root)
    r_spec = registry.register_factor_set(root, m_spec)
    assert r_spec["created"] is True


def test_transition_approval_audit_and_no_pointer_autoswitch(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m = _candidate(tmp_path, "demo_fs", "1.0.0")
    registry.register_factor_set(root, m)
    ptr = root / "registry" / "approved_default.json"
    assert not ptr.exists()

    out = registry.transition_approval(
        root, "demo_fs", "1.0.0", "approved_default",
        approved_by="owner", approval_note="user approved #459", reason="promote", issue_ref="#467", timestamp=TS,
    )
    assert out["manifest"]["approval"]["status"] == "approved_default"
    assert out["manifest"]["manifest_hash"] == m["manifest_hash"]
    assert out["manifest"]["research_config_hash"] == m["research_config_hash"]
    assert not ptr.exists(), "审批状态迁移不得自动切换默认指针"

    rows = _audit_rows(root)
    assert len(rows) == 1
    row = rows[0]
    assert row["event_seq"] == 1
    assert row["event_type"] == "approval_status_changed"
    assert row["before"]["status"] == "candidate"
    assert row["after"]["status"] == "approved_default"
    assert row["actor"] == "owner"
    assert row["issue_ref"] == "#467"
    assert row["factor_set_manifest_hash"] == m["manifest_hash"]

    # 加载已迁移 manifest 与检查文件（x_style index + 分段 SHA）均通过
    disk_m = registry.load_registered_manifest(root, "demo_fs", "1.0.0")
    assert disk_m["approval"]["status"] == "approved_default"


def test_transition_approved_default_rejects_spec_style_placeholder(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m_spec = _make_external_spec_style_candidate(tmp_path, root)
    registry.register_factor_set(root, m_spec)
    assert _err_kind(
        registry.transition_approval,
        root, m_spec["factor_set_id"], m_spec["factor_set_version"], "approved_default",
        approved_by="owner", approval_note="n", reason="r", timestamp=TS,
    ) == "approved_default_gate_failed"
    rows = _audit_rows(root)
    assert rows == []


def test_set_approved_default_pointer_uri_t3_compat_and_audit(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m1 = _candidate(tmp_path, "fs_one", "1.0.0")
    m2 = _candidate(tmp_path, "fs_two", "2.0.0")
    registry.register_factor_set(root, m1)
    registry.register_factor_set(root, m2)

    p1 = registry.set_approved_default(
        root, factor_set_id="fs_one", factor_set_version="1.0.0",
        approved_by="owner", approval_note="switch to one", reason="initial", issue_ref="#467", timestamp=TS,
    )["pointer"]
    ptr_path = root / "registry" / "approved_default.json"
    assert ptr_path.is_file()
    assert "uri" in p1 and isinstance(p1["uri"], str)
    assert p1["manifest_path"] == "factor_sets/fs_one/1.0.0.json"
    assert p1["factor_set_manifest_hash"] == m1["manifest_hash"]

    # T3 _load_factor_set_manifest 默认指针读取链路兼容
    t3_path, t3_m = _load_factor_set_manifest(root, None)
    assert t3_path == (root / "factor_sets" / "fs_one" / "1.0.0.json").resolve()
    assert t3_m["manifest_hash"] == m1["manifest_hash"]
    assert t3_m["approval"]["status"] == "approved_default"

    # 再注册新 manifest 或改其 approval 都不会自动改默认指针
    m3 = _candidate(tmp_path, "fs_three", "3.0.0")
    registry.register_factor_set(root, m3)
    assert json.loads(ptr_path.read_text(encoding="utf-8"))["factor_set_id"] == "fs_one"

    p2 = registry.set_approved_default(
        root, factor_set_id="fs_two", factor_set_version="2.0.0",
        approved_by="owner", approval_note="switch to two", reason="explicit switch", timestamp=TS,
    )["pointer"]
    assert p2["factor_set_id"] == "fs_two"
    before_ptr_bytes = ptr_path.read_bytes()

    # 设默认失败（目标不存在 / 门禁失败）不改变现有指针
    assert _err_kind(
        registry.set_approved_default, root,
        factor_set_id="nonexistent", factor_set_version="9.9.9", approved_by="owner", timestamp=TS,
    ) in ("approved_default_gate_failed", "manifest_schema_invalid")
    assert ptr_path.read_bytes() == before_ptr_bytes

    m_types = [r["event_type"] for r in _audit_rows(root)]
    assert "default_pointer_updated" in m_types
    seqs = [r["event_seq"] for r in _audit_rows(root)]
    assert seqs == list(range(1, len(seqs) + 1))


def test_concurrent_pointer_switches_never_partial_or_mixed_pointer(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m1 = _candidate(tmp_path, "fs_a", "1.0.0")
    m2 = _candidate(tmp_path, "fs_b", "1.0.0")
    registry.register_factor_set(root, m1)
    registry.register_factor_set(root, m2)
    registry.set_approved_default(
        root, factor_set_id="fs_a", factor_set_version="1.0.0",
        approved_by="owner", approval_note="seed", timestamp=TS,
    )

    import threading

    barrier = threading.Barrier(13)
    errors: list[str] = []
    ptr_path = root / "registry" / "approved_default.json"
    known_hashes = {m1["manifest_hash"], m2["manifest_hash"]}

    def writer(idx: int) -> None:
        try:
            barrier.wait(timeout=30)
            target = ("fs_a", "1.0.0") if idx % 2 == 0 else ("fs_b", "1.0.0")
            for it in range(15):
                registry.set_approved_default(
                    root, factor_set_id=target[0], factor_set_version=target[1],
                    approved_by=f"thread-{idx}", approval_note=f"iter {it}", timestamp=TS,
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"writer {idx}: {type(exc).__name__}: {exc}")

    def reader() -> None:
        try:
            barrier.wait(timeout=30)
            for _ in range(800):
                text = ptr_path.read_text(encoding="utf-8")
                p = json.loads(text)
                tpath = Path(p["uri"])
                target_doc = json.loads(tpath.read_text(encoding="utf-8"))
                assert target_doc["manifest_hash"] == p["factor_set_manifest_hash"]
                assert p["factor_set_manifest_hash"] in known_hashes
        except Exception as exc:  # noqa: BLE001
            errors.append(f"reader: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(12)] + [threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, f"并发读写出现错误: {errors[:5]}"

    rows = _audit_rows(root)
    seqs = [r["event_seq"] for r in rows]
    assert seqs == list(range(1, len(rows) + 1)), "并发审计 event_seq 必须连续无重号"
    # 指针目标文件 JSON 完整可读且哈希匹配
    _, final_m = _load_factor_set_manifest(root, None)
    assert final_m["manifest_hash"] in known_hashes


def test_inspect_store_registry_views_and_holdout_state_readonly(tmp_path: Path) -> None:
    root = _store(tmp_path)
    m = _candidate(tmp_path, "fs_inspect", "1.0.0")
    registry.register_factor_set(root, m)
    registry.set_approved_default(
        root, factor_set_id="fs_inspect", factor_set_version="1.0.0",
        approved_by="owner", approval_note="inspect test", timestamp=TS,
    )
    (root / "ledgers").mkdir(parents=True, exist_ok=True)
    ledger = root / "ledgers" / "holdout_ledger.jsonl"
    grant = {
        "event_seq": 1, "event_type": "unseal_granted", "unseal_id": "U1",
        "holdout_window": {"start": "2022-01-04", "end": "2024-12-31"},
        "factor_set_manifest_hash": m["manifest_hash"], "research_config_hash": m["research_config_hash"],
        "created_at": TS, "run_id": "run-x", "approved_by": "owner", "approved_at": TS, "approval_issue": "#1",
    }
    failed_partial = {
        "event_seq": 2, "event_type": "unseal_failed", "unseal_id": "U1",
        "holdout_window": {"start": "2022-01-04", "end": "2024-12-31"},
        "factor_set_manifest_hash": m["manifest_hash"], "research_config_hash": m["research_config_hash"],
        "created_at": TS, "run_id": "run-y", "failed_at": TS, "failure_reason": "crash", "partial_metrics_written": True,
    }
    ledger.write_text(json.dumps(grant) + "\n" + json.dumps(failed_partial) + "\n", encoding="utf-8")

    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
    view = inspection.inspect_store(root)
    after = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
    assert before == after, "inspect_store 必须纯只读（不改文件、不建文件）"

    assert view["approved_default"]["content"]["factor_set_id"] == "fs_inspect"
    fs_row = next(x for x in view["factor_sets"] if x["factor_set_id"] == "fs_inspect")
    assert fs_row["approval_status"] == "approved_default"
    assert fs_row["is_approved_default"] is True
    assert fs_row["ref_count"] >= 1
    assert view["holdout"]["holdout_state"] == "broken"
    assert view["warning_notes"] == ["本地文件账本只防并发/误改，不防有磁盘权限者恶意篡改"]


def _mp_set_default_worker(store_root: str, manifest_file: str, barrier: Any, out_q: Any) -> None:
    try:
        barrier.wait(30)
        res = registry.set_approved_default(
            store_root, manifest_path=manifest_file, approved_by="owner", timestamp=TS,
        )
        out_q.put(("ok", res["manifest"]["factor_set_id"]))
    except Exception as exc:  # noqa: BLE001 - 测试子进程回传异常
        out_q.put(("err", repr(exc)))


def test_two_processes_compete_default_pointer_single_atomic_winner(tmp_path: Path) -> None:
    import multiprocessing as mp

    store_root = tmp_path / "store"
    paths = []
    ids = []
    for i, fid in enumerate(("Alpha1", "Alpha5")):
        m = _candidate(tmp_path, f"fs_mp_{i}", "1.0.0")
        m["factor_ids"] = [fid]
        m["approval"]["status"] = "candidate"
        m["approval"]["approved_by"] = "owner"
        m["approval"]["approved_at"] = TS
        contracts.refresh_hashes(m)
        fp = tmp_path / f"cand_{i}_{fid}.json"
        fp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        paths.append(fp)
        ids.append(m["factor_set_id"])

    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    out_q = ctx.Queue()
    procs = [
        ctx.Process(
            target=_mp_set_default_worker,
            args=(str(store_root), str(paths[i]), barrier, out_q),
        )
        for i in range(2)
    ]
    for p in procs:
        p.start()
    results = [out_q.get(timeout=30) for _ in range(2)]
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0

    assert all(r[0] == "ok" for r in results), results
    ptr = json.loads((store_root / "registry" / "approved_default.json").read_text(encoding="utf-8"))
    winner_fs = ptr["factor_set_id"]
    assert winner_fs in ids
    m_on_disk = json.loads((store_root / ptr["manifest_path"]).read_text(encoding="utf-8"))
    assert ptr["factor_set_manifest_hash"] == m_on_disk["manifest_hash"]
    assert m_on_disk["approval"]["status"] == "approved_default"

    audit = [
        json.loads(line)
        for line in (store_root / "registry" / "approval_audit.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [a["event_seq"] for a in audit] == list(range(1, len(audit) + 1))
    default_updates = [a for a in audit if a["event_type"] == "default_pointer_updated"]
    assert len(default_updates) == 2
    assert default_updates[-1]["factor_set_id"] == winner_fs
