"""Shared immutable Parquet/CSV staging primitives for #413 (non-Holdout only).

Discipline:
- Holdout hard guard: any market/factor date >= 20220104 raises HoldoutViolation
  BEFORE the shard is written to disk.
- Manifest + per-shard receipt with SHA256; resume skips only shards whose
  recorded file still hashes identically and binds to identical window/params.
- Atomic writes (.tmp -> os.replace). Never writes to PostgreSQL.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable

HOLDOUT_START_YMD = "20220104"


class HoldoutViolation(RuntimeError):
    pass


class ManifestConflict(RuntimeError):
    pass


def ymd(value: str) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits[:8]


def iso_date(value: str) -> str:
    d = ymd(value)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else str(value or "")


def assert_non_holdout_ymd(value: str, label: str = "date") -> str:
    d = ymd(value)
    if len(d) != 8 or not (19000101 <= int(d) <= 21000101):
        raise ValueError(f"invalid {label} date: {value!r}")
    if int(d) >= int(HOLDOUT_START_YMD):
        raise HoldoutViolation(f"{label}={value!r} touches Holdout (>={HOLDOUT_START_YMD})")
    return d


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def now_iso() -> str:
    from datetime import datetime, timedelta, timezone

    tz = timezone(timedelta(hours=8), name="Asia/Shanghai")
    return datetime.now(tz).isoformat(timespec="milliseconds")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_write_json(path: Path, payload: Any) -> None:
    data = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(path, data)


def write_csv(path: Path, fields: list[str], rows: Iterable[Iterable[Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    n = 0
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(fields)
        for row in rows:
            w.writerow(row)
            n += 1
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return n


def load_env_token(env_path: Path, key: str = "TUSHARE_TOKEN") -> str:
    token = os.environ.get(key, "").strip()
    if token:
        return token
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("export "):
                s = s[7:].strip()
            if s.startswith(key + "="):
                val = s.split("=", 1)[1].strip()
                if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    val = val[1:-1]
                if val.strip():
                    return val.strip()
    raise RuntimeError(f"{key} is not configured in env or {env_path}")


def assert_no_secret(payload: Any, secrets_list: Iterable[str]) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for sec in secrets_list:
        if sec and len(sec) >= 8 and sec in text:
            raise RuntimeError("secret value detected in output payload; refusing to write")


class StagingStore:
    """Content-verified shard store with immutable manifest binding."""

    def __init__(
        self,
        root: Path,
        *,
        artifact_name: str,
        window_start: str,
        window_end: str,
        source_params: dict[str, Any],
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"
        self.window_start = assert_non_holdout_ymd(window_start, "window_start")
        self.window_end = assert_non_holdout_ymd(window_end, "window_end")
        if self.window_start > self.window_end:
            raise ValueError("window_start > window_end")
        self.source_params = source_params
        self.artifact_name = artifact_name
        if self.manifest_path.exists():
            self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if (
                self.manifest.get("artifact_name") != artifact_name
                or self.manifest.get("window_start") != self.window_start
                or self.manifest.get("window_end") != self.window_end
                or self.manifest.get("source_params") != source_params
            ):
                raise ManifestConflict(f"manifest mismatch in {self.manifest_path}; use a new staging dir")
        else:
            self.manifest = {
                "schema_version": 1,
                "artifact_name": artifact_name,
                "created_at": now_iso(),
                "window_start": self.window_start,
                "window_end": self.window_end,
                "holdout_excluded": True,
                "source_params": source_params,
                "shards": {},
            }
            self._save()

    def _save(self) -> None:
        atomic_write_json(self.manifest_path, self.manifest)

    def has_valid_shard(self, shard_key: str) -> bool:
        rec = self.manifest["shards"].get(shard_key)
        if not rec:
            return False
        p = self.root / rec["file"]
        if not p.exists():
            return False
        return sha256_file(p) == rec["sha256"]

    def put_csv_shard(
        self,
        shard_key: str,
        rel_file: str,
        fields: list[str],
        rows: list[list[Any]],
        *,
        date_columns: Iterable[str] = ("date", "trade_date"),
    ) -> dict[str, Any]:
        assert_non_holdout_ymd(self.window_start)
        assert_non_holdout_ymd(self.window_end)
        date_idx = [fields.index(c) for c in date_columns if c in fields]
        lo, hi = None, None
        for row in rows:
            for i in date_idx:
                val = str(row[i] or "").strip()
                if not val:
                    continue
                d = assert_non_holdout_ymd(val, fields[i])
                lo = d if lo is None or d < lo else lo
                hi = d if hi is None or d > hi else hi
        path = self.root / rel_file
        n = write_csv(path, fields, rows)
        rec = {
            "file": rel_file,
            "format": "csv",
            "fields": list(fields),
            "rows": n,
            "sha256": sha256_file(path),
            "min_date": lo,
            "max_date": hi,
            "completed_at": now_iso(),
        }
        self.manifest["shards"][shard_key] = rec
        self._save()
        return rec

    def put_parquet_shard(
        self,
        shard_key: str,
        rel_file: str,
        rows: list[dict[str, Any]],
        *,
        columns: list[str] | None = None,
        date_columns: Iterable[str] = ("trade_date", "date", "f_ann_date"),
    ) -> dict[str, Any]:
        import pyarrow as pa
        import pyarrow.parquet as pq

        date_cols = [c for c in date_columns if not rows or c in rows[0]]
        lo, hi = None, None
        for row in rows:
            for c in date_cols:
                val = str(row.get(c) or "").strip()
                if not val:
                    continue
                d = assert_non_holdout_ymd(val, c)
                lo = d if lo is None or d < lo else lo
                hi = d if hi is None or d > hi else hi
        path = self.root / rel_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        cols = columns or (list(rows[0].keys()) if rows else [])
        if rows:
            cols = [c for c in cols if any(c in r for r in rows)]
            ordered = [{k: r.get(k) for k in cols} for r in rows]
            table = pa.Table.from_pylist(ordered)
        else:
            table = pa.table({c: pa.array([], type=pa.string()) for c in (cols or ["_empty"])})
        pq.write_table(table, str(tmp), compression="zstd")
        os.replace(tmp, path)
        rec = {
            "file": rel_file,
            "format": "parquet",
            "fields": cols,
            "rows": len(rows),
            "sha256": sha256_file(path),
            "min_date": lo,
            "max_date": hi,
            "completed_at": now_iso(),
        }
        self.manifest["shards"][shard_key] = rec
        self._save()
        return rec
