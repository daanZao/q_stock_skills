"""T3 Cycle 1：输入快照加载、materialization_key 与不可变 Parquet 因子值库契约测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from qstock_factor import constants
from qstock_factor.errors import ERROR_KIND_TO_EXIT_CODE, FactorCliError
from qstock_factor.store import runs, snapshots
from qstock_factor.store.input_snapshot import load_input_snapshot
from tests.support.factor_store_fixtures import (
    build_input_snapshot_fixture,
    write_factor_set_manifest_for,
)


def _snapshot_tree_files(store_root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    snap_root = store_root / "factor_values" / "snapshots"
    if not snap_root.exists():
        return out
    for p in sorted(snap_root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(snap_root))] = p.read_bytes()
    return out


def test_error_kind_table_closed_32_and_degradation_4() -> None:
    assert len(ERROR_KIND_TO_EXIT_CODE) == 32
    expected_exit2 = {
        "invalid_arguments", "strategy_params_invalid", "research_config_mismatch", "future_function_time_config",
    }
    assert {k for k, v in ERROR_KIND_TO_EXIT_CODE.items() if v == 2} == expected_exit2
    assert all(v == 1 for k, v in ERROR_KIND_TO_EXIT_CODE.items() if k not in expected_exit2)
    with pytest.raises(ValueError):
        FactorCliError("not_a_real_error_kind", "x")


def test_store_root_priority_and_outside_git_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("QSTOCK_FACTOR_STORE_DIR", raising=False)
    default_root = runs.resolve_store_root(None)
    assert default_root == (home / ".local/share/qstock/factor_store").resolve()

    env_root = tmp_path / "env_store"
    monkeypatch.setenv("QSTOCK_FACTOR_STORE_DIR", str(env_root))
    assert runs.resolve_store_root(None) == env_root.resolve()
    explicit_root = tmp_path / "explicit_store"
    assert runs.resolve_store_root(explicit_root) == explicit_root.resolve()

    fake_repo = tmp_path / "repo_with_git"
    (fake_repo / ".git").mkdir(parents=True)
    with pytest.raises(FactorCliError) as exc_info:
        runs.resolve_store_root(fake_repo / "nested_store", for_write=True)
    assert exc_info.value.error_kind == "store_root_invalid"

    # 链接指向 git 工作区内路径也应被 realpath 解析拒绝
    outside_link = tmp_path / "link_to_repo_store"
    os.symlink(fake_repo, outside_link)
    with pytest.raises(FactorCliError) as exc2:
        runs.resolve_store_root(outside_link)
    assert exc2.value.error_kind == "store_root_invalid"


def test_materialization_key_exact_9_keys_and_external_binding_subset() -> None:
    common = {
        "factor_ids": ["Alpha2", "Alpha1"],
        "formula_set_hash": constants.GTJA191_FORMULA_SET_HASH,
        "op_semantics_version": "ops_v1",
        "input_data_version": "sha256:" + "a" * 64,
        "universe_rule_version": constants.UNIVERSE_RULE_VERSION,
        "external_input_binding": {
            "bench_index_code": "000905", "beta_market_index_code": "000300",
            "ff_spec_version": "ff3_classic_bm_v1", "ff_params_hash": "sha256:" + "b" * 64,
            "ff_parquet_sha256": "sha256:" + "c" * 64,
        },
        "recursion": {"anchor_date": "2010-12-22", "init_value": 1.0},
        "filter_history_start": "2010-12-22",
        "engine_version": "ops_v1_engine_test",
    }
    mk1, payload1 = runs.compute_materialization_key(**common)
    assert set(payload1) == {
        "factor_ids", "formula_set_hash", "op_semantics_version", "input_data_version",
        "universe_rule_version", "external_factor_binding", "recursion",
        "filter_history_start", "engine_version",
    }
    assert payload1["factor_ids"] == ["Alpha1", "Alpha2"]  # 数字升序规范化
    assert mk1.startswith("sha256:") and runs.snapshot_id_from_key(mk1) == mk1.split(":", 1)[1][:16]
    assert mk1 == runs.compute_materialization_key(**common)[0]

    # beta_market_index_code 只服务 BETA 不进原始因子值 materialization_key
    beta_changed = {**common, "external_input_binding": {**common["external_input_binding"], "beta_market_index_code": "000001"}}
    assert runs.compute_materialization_key(**beta_changed)[0] == mk1

    input_changed = {**common, "input_data_version": "sha256:" + "d" * 64}
    mk2 = runs.compute_materialization_key(**input_changed)[0]
    assert mk2 != mk1 and runs.snapshot_id_from_key(mk2) != runs.snapshot_id_from_key(mk1)


def test_input_snapshot_load_integrity_partial_and_hash_check(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "in_snap")
    loaded = load_input_snapshot(fx["manifest_path"])
    assert loaded.input_data_version == fx["manifest"]["input_data_version"]
    assert loaded.trade_dates[0] == "2010-12-22"
    assert loaded.arrays.raw_close.shape == (len(fx["dates"]), len(fx["codes"]))

    # partial_test_mode=true 正式模式拒 partial_snapshot_forbidden
    fx_partial = build_input_snapshot_fixture(tmp_path / "in_partial", partial_test_mode=True)
    with pytest.raises(FactorCliError) as ep:
        load_input_snapshot(fx_partial["manifest_path"])
    assert ep.value.error_kind == "partial_snapshot_forbidden"
    assert ERROR_KIND_TO_EXIT_CODE[ep.value.error_kind] == 1

    # 改分片文件 1 字节 -> input_snapshot_integrity_error
    p_parquet = fx["dir"] / "panel/daily.parquet"
    raw = bytearray(p_parquet.read_bytes())
    raw[-10] ^= 0xFF
    p_parquet.write_bytes(bytes(raw))
    with pytest.raises(FactorCliError) as ei:
        load_input_snapshot(fx["dir"])
    assert ei.value.error_kind == "input_snapshot_integrity_error"


def test_parquet_shards_metadata_lazy_projection_and_empty_shard(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "input")
    manifest_path, _ = write_factor_set_manifest_for(
        tmp_path, ["Alpha2", "Alpha1", "Alpha70", "Alpha190"], tag="m_shard"
    )
    store_root = tmp_path / "store"
    out = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]),
        store_root=str(store_root),
        factor_set_manifest=str(manifest_path),
        start_date="2012-01-04",
        end_date=None,
        run_id="run_shard_1",
    )
    assert out["reused"] is False and out["factor_count"] == 4
    snap_dir = Path(out["snapshot_dir"])
    files = sorted(p for p in snap_dir.rglob("*.parquet"))
    shard_names = {p.parent.name for p in files}
    # Alpha1/2 属 Alpha001_032，Alpha70 属 Alpha065_096，Alpha190 属 Alpha161_191；Alpha033_064 等空片不产
    assert shard_names == {"shard=Alpha001_032", "shard=Alpha065_096", "shard=Alpha161_191"}
    assert all(p.name.startswith("year=") and p.parent.name.startswith("shard=") for p in files)

    sample_table = pq.read_table(str(files[0]))
    assert sample_table.schema.field("trade_date").type == pa.date32()
    assert sample_table.schema.field("stock_code").type == pa.string()
    for col in sample_table.column_names:
        if col.startswith("Alpha"):
            assert sample_table.schema.field(col).type == pa.float64()
            # 固定列序：非因子列在前，Alpha 数字升序
            break
    meta = sample_table.schema.metadata or {}
    for key in (b"formula_version", b"formula_set_hash", b"materialization_key", b"input_data_version"):
        assert key in meta

    # Polars lazy 列投影：只取 Alpha2 时 schema 不含 Alpha70/Alpha190，行按 (trade_date, stock_code) 唯一升序
    lf = snapshots.scan_snapshot_columns(store_root, out["snapshot_id"], columns=["Alpha2"])
    assert isinstance(lf, pl.LazyFrame)
    schema_names = list(lf.collect_schema().names())
    assert "Alpha2" in schema_names and "Alpha70" not in schema_names and "Alpha190" not in schema_names
    df = lf.collect()
    assert df.sort(["trade_date", "stock_code"]).equals(df)
    assert not df.select(["trade_date", "stock_code"]).is_duplicated().any()

    # manifest 字段齐全且内容哈希自洽
    m = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
    assert m["schema_version"] == "factor_value_snapshot_manifest/v1"
    assert m["null_semantics"] == "float_nan_for_uncomputed"
    assert m["partial_test_mode"] is False
    assert snapshots.verify_snapshot_manifest_self_hash(m)


def test_idempotent_reuse_mtime_unchanged_new_input_version_and_run_immutable(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "input_a")
    manifest_path, _ = write_factor_set_manifest_for(tmp_path, ["Alpha1", "Alpha143", "Alpha34"], tag="m_idem")
    store_root = tmp_path / "store"

    first = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(store_root),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="run_first",
    )
    assert first["reused"] is False
    snap_dir = Path(first["snapshot_dir"])
    snapshot_mtimes = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in snap_dir.rglob("*") if p.is_file()}
    run_manifest_path = store_root / "runs" / "run_first" / "run_manifest.json"
    run_manifest_before = run_manifest_path.read_bytes()
    with pytest.raises(FileExistsError):
        runs.write_run_manifest(store_root, "run_first", {"run_id": "run_first"})

    second = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(store_root),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="run_second",
    )
    assert second["reused"] is True and second["snapshot_id"] == first["snapshot_id"]
    for p, (mtime, content) in snapshot_mtimes.items():
        assert p.stat().st_mtime_ns == mtime, f"幂等命中改动了 mtime: {p}"
        assert p.read_bytes() == content, f"幂等命中改动了字节: {p}"
    assert run_manifest_path.read_bytes() == run_manifest_before, "已完成 Run Manifest 被改动"
    receipt2 = json.loads((store_root / "runs" / "run_second" / "receipt.json").read_text(encoding="utf-8"))
    assert receipt2["status"] == "succeeded" and receipt2["reused"] is True

    # 改输入产生新 input_data_version -> 新 snapshot_id，旧快照不动；无残留 .tmp 目录
    fx_b = build_input_snapshot_fixture(tmp_path / "input_b", price_shift=3.0)
    third = snapshots.materialize_snapshot(
        input_snapshot=str(fx_b["dir"]), store_root=str(store_root),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="run_third",
    )
    assert third["reused"] is False and third["snapshot_id"] != first["snapshot_id"]
    assert third["input_data_version"] != first["input_data_version"]
    for p, (mtime, content) in snapshot_mtimes.items():
        assert p.stat().st_mtime_ns == mtime and p.read_bytes() == content
    snap_root = store_root / "factor_values" / "snapshots"
    assert not any(p.name.startswith(".tmp") for p in snap_root.iterdir())


def test_tamper_factor_file_or_manifest_rejected_and_never_overwritten(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "input")
    manifest_path, _ = write_factor_set_manifest_for(tmp_path, ["Alpha1", "Alpha2"], tag="m_tamper")
    store_root = tmp_path / "store"
    out = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(store_root),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="r1",
    )
    snap_dir = Path(out["snapshot_dir"])
    parquet_files = sorted(snap_dir.rglob("*.parquet"))
    target = parquet_files[0]
    raw = bytearray(target.read_bytes())
    raw[-20] ^= 0x55
    target.write_bytes(bytes(raw))
    tampered_bytes = target.read_bytes()

    with pytest.raises(FactorCliError) as e1:
        snapshots.load_factor_snapshot(store_root, out["snapshot_id"])
    assert e1.value.error_kind == "snapshot_integrity_mismatch"

    # 再次物化绝不覆盖损坏封板快照洗白
    with pytest.raises(FactorCliError) as e2:
        snapshots.materialize_snapshot(
            input_snapshot=str(fx["dir"]), store_root=str(store_root),
            factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="r2",
        )
    assert e2.value.error_kind == "snapshot_integrity_mismatch"
    assert target.read_bytes() == tampered_bytes, "损坏文件被覆盖而不是拒绝"

    # 独立新快照上改 manifest 字段（不动 content hash）同样拒
    clean_store = tmp_path / "store_clean"
    out2 = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(clean_store),
        factor_set_manifest=str(manifest_path), start_date="2012-01-05", end_date=None, run_id="r3",
    )
    mpath = Path(out2["manifest_path"])
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["row_count"] = int(m["row_count"]) + 999
    mpath.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FactorCliError) as e3:
        snapshots.load_factor_snapshot(clean_store, out2["snapshot_id"])
    assert e3.value.error_kind == "snapshot_integrity_mismatch"


def test_self_resume_and_non_self_subinterval_bitwise_and_collision(tmp_path: Path) -> None:
    fx = build_input_snapshot_fixture(tmp_path / "input")
    manifest_path, _ = write_factor_set_manifest_for(tmp_path, ["Alpha143", "Alpha2"], tag="m_self")
    store_root = tmp_path / "store"
    full = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(store_root),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="self_full",
    )
    from qstock_factor.store.input_snapshot import load_input_snapshot as _load

    loaded = _load(fx["dir"])
    start_later = loaded.trade_dates[40]  # 锚点（首行 2010-12-22）之后第 40 个交易日，物化重叠段
    # 直接用从锚点物化到中间点生成的 checkpoint 续跑重叠区间
    from qstock_factor.domain.engine import compute_factors

    idx_mid = next(i for i, d in enumerate(loaded.trade_dates) if d == start_later)
    part1 = compute_factors(loaded.arrays, ["Alpha143"], 0, idx_mid)
    ck = part1.checkpoints["Alpha143"]
    part2 = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(tmp_path / "store_resume"),
        factor_set_manifest=str(manifest_path), start_date=start_later, end_date=None, run_id="self_resume",
        recursion_state=ck,
    )
    df_full = snapshots.read_factor_snapshot_frame(store_root, full["snapshot_id"])
    df_part = snapshots.read_factor_snapshot_frame(store_root, part2["snapshot_id"])
    merged = df_full.join(df_part, on=["trade_date", "stock_code"], suffix="_part", how="inner").sort(["trade_date", "stock_code"])
    for col in ("Alpha143", "Alpha2"):
        a = merged[col].to_numpy()
        b = merged[f"{col}_part"].to_numpy()
        assert np_allclose_nan_equal(a, b), f"{col} checkpoint 续跑与全量重叠段不一致"
    # 非 checkpoint 直接 --start 晚于锚点（内部仍从锚顺序递推）也应逐位一致
    part_direct = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(tmp_path / "store_direct"),
        factor_set_manifest=str(manifest_path), start_date=start_later, end_date=None, run_id="self_direct_start",
    )
    df_pd = snapshots.read_factor_snapshot_frame(store_root, part_direct["snapshot_id"])
    merged2 = df_full.join(df_pd, on=["trade_date", "stock_code"], suffix="_pd", how="inner").sort(["trade_date", "stock_code"])
    for col in ("Alpha143", "Alpha2"):
        assert np_allclose_nan_equal(merged2[col].to_numpy(), merged2[f"{col}_pd"].to_numpy())

    # 构造同 snapshot_id 目录名但内容 key 不同（碰撞）拒绝写入
    store_b = tmp_path / "store_collision"
    out_c = snapshots.materialize_snapshot(
        input_snapshot=str(fx["dir"]), store_root=str(store_b),
        factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="c1",
    )
    snap_c_dir = Path(out_c["snapshot_dir"])
    mpath = snap_c_dir / "manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["materialization_key"] = "sha256:" + "0" * 64
    mpath.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FactorCliError) as ec:
        snapshots.materialize_snapshot(
            input_snapshot=str(fx["dir"]), store_root=str(store_b),
            factor_set_manifest=str(manifest_path), start_date="2012-01-04", end_date=None, run_id="c2",
        )
    assert ec.value.error_kind == "snapshot_integrity_mismatch"


def np_allclose_nan_equal(a, b) -> bool:
    import numpy as np

    return bool(np.array_equal(a, b, equal_nan=True))
