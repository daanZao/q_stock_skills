"""#221 数据库备份、恢复与恢复保真检查。"""

from __future__ import annotations

import hashlib
import json
import os
import random
import select
import shlex
import subprocess
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg2 import sql

from qstock_core.runtime.db import connect, get_dsn

from qstock_core.read_model.catalog import list_tables
from qstock_core.runtime.pg_tools import pg_tool, validate_backup
from .qfq_backfill import _is_test_database, _write_json, database_name, db_identity
from qstock_core.runtime.runtime_policy import is_production_enabled

RESTORE_TABLE_KEYS: dict[str, tuple[tuple[str, ...], str]] = {
    "abnormal_monitor": (("thscode", "monitor_start_date", "monitor_type"), "business_key"),
    "auction_opportunity": (("trade_date", "thscode", "warn_type", "warn_timestamp"), "business_key"),
    "auction_snapshot": (("trade_date", "thscode"), "primary_key"),
    "balance_sheet": (("thscode", "report_period", "report_type"), "business_key"),
    "cash_flow_statement": (("thscode", "report_period", "report_type"), "business_key"),
    "collection_log": (("id",), "primary_key"),
    "conclusions": (("subject_type", "subject_code", "trade_date", "conclusion_type"), "business_key"),
    "consensus_forecast": (("stock_code", "as_of_date", "target_fiscal_year"), "business_key"),
    "hot_pool": (("snap_date", "list_type", "stock_code"), "business_key"),
    "income_statement": (("thscode", "report_period", "report_type"), "business_key"),
    "index_daily": (("index_code", "trade_date"), "business_key"),
    "index_minute60": (("index_code", "trade_date", "bar_time"), "business_key"),
    "ipo_calendar": (("market", "thscode", "subscription_date"), "business_key"),
    "lhb_basic": (("trade_date", "stock_code", "lhb_reason"), "business_key"),
    "lhb_stock_detail": (("id",), "primary_key"),
    "lhb_stock_statistic": (("trade_date", "stock_code"), "business_key"),
    "lhb_yyb_capital": (("trade_date", "seat_name"), "business_key"),
    "lhb_yyb_most": (("trade_date", "seat_name"), "business_key"),
    "market_boards": (("trade_date", "board_type", "board_name"), "business_key"),
    "market_indices": (("trade_date", "index_code"), "business_key"),
    "market_snapshot": (("trade_date", "stock_code"), "business_key"),
    "news_items": (("news_code", "subject_type", "subject_code"), "business_key"),
    "overseas_daily": (("instrument_code", "trade_date"), "business_key"),
    "qfq_backfill_commit": (("run_id", "stock_code", "frequency"), "business_key"),
    "stock_daily_qfq": (("stock_code", "trade_date"), "business_key"),
    "stock_fund_flow": (("trade_date", "stock_code"), "business_key"),
    "stock_daily_raw": (("stock_code", "trade_date"), "business_key"),
    "stock_list": (("stock_code",), "business_key"),
    "stock_minute60_qfq": (("stock_code", "trade_date", "bar_time"), "business_key"),
    "stock_minute60_raw": (("stock_code", "trade_date", "bar_time"), "business_key"),
    "stock_notice": (("thscode", "seq"), "business_key"),
    "stock_notice_cursor": (("thscode",), "primary_key"),
    "stock_notice_pool": (("pool_date", "stock_code"), "business_key"),
    "stock_qfq_event": (("stock_code", "ex_date"), "business_key"),
    "stock_weekly_qfq": (("stock_code", "trade_date"), "business_key"),
    "strong_stocks": (("trade_date", "stock_code"), "business_key"),
    "sw_board_valuation": (("trade_date", "board_code"), "business_key"),
    "sw_industry_class": (("source_system", "stock_code", "board_code", "effective_date"), "business_key"),
    "sw_industry_meta": (("industry_code",), "business_key"),
    "zt_pool": (("trade_date", "pool_type", "stock_code"), "business_key"),
}


def _canonical(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else repr(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return str(value)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _row_hash(columns: list[str], row: tuple) -> str:
    payload = {column: _canonical(value) for column, value in zip(columns, row)}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _table_schema(conn, table: str) -> dict[str, Any]:
    relation = f"public.{table}"
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.attname, format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity
            FROM pg_attribute a
            LEFT JOIN pg_attrdef d
              ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (relation,),
        )
        columns = [{
            "name": name,
            "type": data_type,
            "not_null": not_null,
            "default": default,
            "identity": identity,
        } for name, data_type, not_null, default, identity in cur.fetchall()]
        cur.execute(
            """
            SELECT conname, pg_get_constraintdef(oid, true)
            FROM pg_constraint WHERE conrelid = %s::regclass ORDER BY conname
            """,
            (relation,),
        )
        constraints = [
            {"name": name, "definition": definition}
            for name, definition in cur.fetchall()
        ]
        cur.execute(
            """
            SELECT indexname, indexdef FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = %s ORDER BY indexname
            """,
            (table,),
        )
        indexes = [
            {"name": name, "definition": definition}
            for name, definition in cur.fetchall()
        ]
    return {"columns": columns, "constraints": constraints, "indexes": indexes}


def _sample_table(conn, table: str, seed: int, sample_size: int) -> dict[str, Any]:
    key_columns, key_kind = RESTORE_TABLE_KEYS[table]
    identifier = sql.Identifier(table)
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(*) FROM public.{}").format(identifier))
        row_count = cur.fetchone()[0]
        limit = min(row_count, sample_size)
        digest = hashlib.sha256(f"{seed}:{table}:{row_count}".encode()).hexdigest()
        rng = random.Random(int(digest, 16))
        offsets = sorted(rng.sample(range(row_count), limit)) if limit else []
        order = sql.SQL(", ").join(map(sql.Identifier, key_columns))
        query = sql.SQL("SELECT * FROM public.{} ORDER BY {} LIMIT 1 OFFSET %s").format(
            identifier, order,
        )
        samples = []
        for offset in offsets:
            cur.execute(query, (offset,))
            row = cur.fetchone()
            columns = [item.name for item in cur.description]
            values = dict(zip(columns, row))
            samples.append({
                "key": {key: _canonical(values[key]) for key in key_columns},
                "row_hash": _row_hash(columns, row),
            })
    return {
        "rows": row_count,
        "key_columns": list(key_columns),
        "key_kind": key_kind,
        "offsets": offsets,
        "samples": samples,
    }


def _snapshot_source(conn, seed: int, sample_size: int) -> dict[str, Any]:
    tables = {}
    for table in RESTORE_TABLE_KEYS:
        tables[table] = {
            **_sample_table(conn, table, seed, sample_size),
            "schema": _table_schema(conn, table),
        }
    return tables


def _run_logged(command: list[str], log_path: Path) -> None:
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    log_path.write_text(
        f"exit_code={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        encoding="utf-8",
    )
    if result.returncode:
        message = (result.stderr or result.stdout).replace(get_dsn(), "<PG_DSN>")
        raise RuntimeError(message.strip())


def run_restore_backup(
    *, report_dir: str, seed: int = 221, sample_size: int = 20,
) -> dict[str, Any]:
    path = Path(report_dir)
    if not 10 <= sample_size <= 20:
        return {"status": "error", "error_kind": "invalid_sample_size", "error": "抽样行数须为 10–20"}
    if path.exists():
        return {"status": "error", "error_kind": "report_dir_exists", "error": "报告目录已存在"}
    path.mkdir(parents=True)
    conn = None
    try:
        conn, err = connect()
        if err:
            raise RuntimeError(err)
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True, autocommit=False)
        with conn.cursor() as cur:
            cur.execute("SELECT pg_export_snapshot()")
            snapshot = cur.fetchone()[0]
        source_database = database_name(conn)
        source_identity = db_identity(conn)
        tables = _snapshot_source(conn, seed, sample_size)
        dump = path / "backup.dump"
        _run_logged([
            pg_tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges",
            f"--snapshot={snapshot}", "--file", str(dump), get_dsn(),
        ], path / "backup.log")
        validate_backup(str(dump))
        manifest = {
            "format_version": 1,
            "status": "ok",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_database": source_database,
            "source_db_identity": source_identity,
            "seed": seed,
            "sample_size": sample_size,
            "upstream_requests": 0,
            "backup": {
                "file": "backup.dump",
                "bytes": dump.stat().st_size,
                "sha256": _file_sha256(dump),
            },
            "tables": tables,
        }
        _write_json(path / "backup-manifest.json", manifest)
        return {
            "status": "ok",
            "report_dir": report_dir,
            "source_database": source_database,
            "tables": len(tables),
            "upstream_requests": 0,
        }
    except Exception as exc:  # noqa: BLE001 - CLI 结构化错误
        manifest = {
            "format_version": 1,
            "status": "error",
            "error": str(exc),
            "upstream_requests": 0,
        }
        _write_json(path / "backup-manifest.json", manifest)
        return {"status": "error", "error_kind": "backup_failed", "error": str(exc)}
    finally:
        if conn is not None:
            conn.close()


def _restore_error(
    path: Path, error_kind: str, message: str, **details: Any,
) -> dict[str, Any]:
    report = {
        "format_version": 1,
        "status": "error",
        "error_kind": error_kind,
        "error": message,
        "upstream_requests": 0,
        **details,
    }
    _write_json(path / "restore-report.json", report)
    return {
        "status": "error", "error_kind": error_kind, "error": message,
        "report_dir": str(path), "upstream_requests": 0,
    }


class _McpStdioClient:
    def __init__(self, command: list[str], timeout: float = 120.0):
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._timeout = timeout
        self._next_id = 0
        self._buffer = b""

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait()

    def _send(self, message: dict[str, Any]) -> None:
        assert self._process.stdin is not None
        self._process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self._process.stdin.flush()

    def _readline(self) -> str:
        assert self._process.stdout is not None
        while b"\n" not in self._buffer:
            ready, _, _ = select.select([self._process.stdout], [], [], self._timeout)
            if not ready:
                raise TimeoutError(f"MCP 响应超时（{self._timeout}s）")
            chunk = os.read(self._process.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError(f"MCP server 异常退出（exit {self._process.poll()}）")
            self._buffer += chunk
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line.decode("utf-8")

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        self._send({
            "jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params,
        })
        while True:
            message = json.loads(self._readline())
            if message.get("id") != self._next_id:
                continue
            if "error" in message:
                raise RuntimeError(f"MCP JSON-RPC 错误: {message['error']}")
            return message.get("result", {})

    def handshake(self) -> None:
        self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "qstock-restore-acceptance", "version": "1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call_tool(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        result = self._request("tools/call", {"name": tool, "arguments": params})
        texts = [
            item.get("text", "") for item in result.get("content", [])
            if item.get("type") == "text"
        ]
        if result.get("isError") or not texts:
            raise RuntimeError(f"MCP 工具传输错误: {texts or result}")
        return json.loads(texts[0])


def _run_mcp_checks(conn, mcp_server: str, path: Path) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code, trade_date FROM stock_daily_qfq"
            " ORDER BY stock_code, trade_date DESC LIMIT 1"
        )
        row = cur.fetchone()
    stock_code = row[0] if row else "600519"
    trade_date = row[1] if row else None
    board_table = "market_indices"
    with conn.cursor() as cur:
        for candidate in ("market_indices", "market_boards", "zt_pool", "strong_stocks", "lhb_basic"):
            cur.execute(
                sql.SQL("SELECT EXISTS (SELECT 1 FROM public.{} LIMIT 1)").format(
                    sql.Identifier(candidate),
                )
            )
            if cur.fetchone()[0]:
                board_table = candidate
                break
    daily_params: dict[str, Any] = {"stock_code": stock_code}
    if trade_date is not None:
        daily_params.update({"start": trade_date, "end": trade_date})
    else:
        daily_params["days"] = 1
    specifications: list[tuple[str, dict[str, Any]]] = [
        ("query_daily_qfq", daily_params),
        ("query_index_daily", {"index_code": "000001", "limit": 1}),
        ("query_sw_board_daily", {"level": 1}),
        ("query_snapshot", {"limit": 1}),
        ("query_board_data", {"table": board_table}),
        ("query_collection_log", {"limit": 1}),
        ("query_news", {"limit": 1}),
        ("query_conclusions", {"subject_type": "market", "subject_code": "_market"}),
    ]
    calls: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    client = None
    try:
        client = _McpStdioClient(shlex.split(mcp_server))
        client.handshake()
        for tool, params in specifications:
            try:
                response = client.call_tool(tool, params)
            except Exception as exc:  # noqa: BLE001 - 验收报告汇总传输失败
                failures.append({"tool": tool, "error_kind": "mcp_transport", "error": str(exc)})
                break
            calls.append({"tool": tool, "params": params, "response": response})
            if response.get("status") != "ok":
                failures.append({
                    "tool": tool, "error_kind": "tool_error", "response": response,
                })
    except Exception as exc:  # noqa: BLE001 - 验收报告汇总启动失败
        failures.append({"error_kind": "mcp_startup", "error": str(exc)})
    finally:
        if client is not None:
            client.close()
    check = {
        "status": "error" if failures else "ok",
        "tools": len(specifications),
        "failures": failures,
        "results": "mcp-queries.json",
        "upstream_requests": 0,
    }
    _write_json(path / "mcp-queries.json", {
        "status": check["status"], "calls": calls, "failures": failures,
        "upstream_requests": 0,
    })
    return check


def _verify_schema(conn, source_tables: dict[str, Any]) -> dict[str, Any]:
    mismatches = []
    for table in RESTORE_TABLE_KEYS:
        expected = source_tables[table]["schema"]
        actual = _table_schema(conn, table)
        if actual != expected:
            mismatches.append({"table": table, "expected": expected, "actual": actual})
    return {
        "status": "error" if mismatches else "ok",
        "tables": len(RESTORE_TABLE_KEYS),
        "mismatches": mismatches,
    }


def _verify_samples(conn, source_tables: dict[str, Any]) -> dict[str, Any]:
    mismatches = []
    table_results = {}
    sampled_rows = 0
    for table, (key_columns, _) in RESTORE_TABLE_KEYS.items():
        source = source_tables[table]
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table)))
            actual_count = cur.fetchone()[0]
        table_result = {
            "status": "ok", "rows": actual_count, "expected_rows": source["rows"],
            "samples": len(source["samples"]),
        }
        if actual_count != source["rows"]:
            table_result["status"] = "error"
            mismatches.append({
                "table": table, "error_kind": "row_count_mismatch",
                "expected": source["rows"], "actual": actual_count,
            })
        where = sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(column)) for column in key_columns
        )
        query = sql.SQL("SELECT * FROM public.{} WHERE {}").format(
            sql.Identifier(table), where,
        )
        for sample in source["samples"]:
            sampled_rows += 1
            key = sample["key"]
            with conn.cursor() as cur:
                cur.execute(query, tuple(key[column] for column in key_columns))
                row = cur.fetchone()
                columns = [item.name for item in cur.description] if cur.description else []
            if row is None:
                table_result["status"] = "error"
                mismatches.append({
                    "table": table, "error_kind": "sample_key_missing", "key": key,
                })
                continue
            actual_hash = _row_hash(columns, row)
            if actual_hash != sample["row_hash"]:
                table_result["status"] = "error"
                mismatches.append({
                    "table": table, "error_kind": "sample_hash_mismatch", "key": key,
                    "expected": sample["row_hash"], "actual": actual_hash,
                })
        table_results[table] = table_result
    return {
        "status": "error" if mismatches else "ok",
        "tables": len(RESTORE_TABLE_KEYS),
        "sampled_rows": sampled_rows,
        "table_results": table_results,
        "mismatches": mismatches,
    }


def run_restore_verify(*, report_dir: str, mcp_server: str = "qstock-mcp") -> dict[str, Any]:
    path = Path(report_dir)
    manifest_path = path / "backup-manifest.json"
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
    except (OSError, ValueError) as exc:
        return {"status": "error", "error_kind": "backup_manifest_required", "error": str(exc)}
    conn = None
    try:
        if manifest.get("status") != "ok":
            raise ValueError("备份清单 status 必须为 ok")
        dump = path / manifest["backup"]["file"]
        if _file_sha256(dump) != manifest["backup"]["sha256"]:
            raise ValueError("备份文件 SHA256 与清单不符")
        validate_backup(str(dump))
        conn, err = connect()
        if err:
            raise RuntimeError(err)
        target_database = database_name(conn)
        target_identity = db_identity(conn)
        details = {
            "source_database": manifest["source_database"],
            "target_database": target_database,
            "source_db_identity": manifest["source_db_identity"],
            "target_db_identity": target_identity,
            "backup_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "backup_sha256": manifest["backup"]["sha256"],
        }
        if target_identity == manifest["source_db_identity"]:
            return _restore_error(
                path, "restore_source_target_same", "恢复目标不能与备份源库相同", **details,
            )
        if not _is_test_database(target_database) and not is_production_enabled():
            return _restore_error(
                path, "production_restore_disabled", "非测试库恢复须显式启用生产写开关", **details,
            )
        existing_tables = list_tables(conn)
        if existing_tables:
            return _restore_error(
                path, "restore_target_not_empty", "恢复目标必须是没有 public 表的空库",
                existing_tables=existing_tables, **details,
            )
        conn.commit()
        _run_logged([
            pg_tool("pg_restore"), "--exit-on-error", "--single-transaction",
            "--no-owner", "--no-privileges", "--dbname", get_dsn(), str(dump),
        ], path / "restore.log")
        schema_check = _verify_schema(conn, manifest["tables"])
        sample_check = _verify_samples(conn, manifest["tables"])
        mcp_check = _run_mcp_checks(conn, mcp_server, path)
        checks_ok = all(check["status"] == "ok" for check in (
            schema_check, sample_check, mcp_check,
        ))
        report = {
            "format_version": 1,
            "status": "ok" if checks_ok else "error",
            "created_at": datetime.now(timezone.utc).isoformat(),
            **details,
            "schema_check": schema_check,
            "sample_check": sample_check,
            "mcp_check": mcp_check,
            "upstream_requests": 0,
        }
        _write_json(path / "restore-report.json", report)
        if not checks_ok:
            mcp_failed = mcp_check["status"] != "ok"
            return {
                "status": "error",
                "error_kind": "mcp_check_failed" if mcp_failed else "restore_fidelity_mismatch",
                "error": "MCP 典型查询失败" if mcp_failed else "恢复后的表定义或抽样哈希不一致",
                "report_dir": report_dir, "upstream_requests": 0,
            }
        return {
            "status": "ok", "report_dir": report_dir,
            "target_database": target_database, "tables": len(RESTORE_TABLE_KEYS),
            "sampled_rows": sample_check["sampled_rows"],
            "mcp_tools": mcp_check["tools"], "upstream_requests": 0,
        }
    except Exception as exc:  # noqa: BLE001 - CLI 结构化错误
        return _restore_error(path, "restore_failed", str(exc))
    finally:
        if conn is not None:
            conn.close()
