#!/usr/bin/env python3
"""PROTOTYPE (#454) 只读 PG -> Parquet 输入快照导出（数据获取侧边界模拟）。

仅使用 default_transaction_read_only=on；只导出 dev_repro 窗口内的历史数据，绝不触碰 >=2022-01-04 Holdout。
本脚本属于外部数据准备侧，因子引擎自身不 import psycopg2、不连 PG。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

import polars as pl
import psycopg2

START = "20120104"
END = "20170428"  # dev_repro end; Holdout starts 2022-01-04


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def canonical_hash(obj) -> str:
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(s.encode("utf-8")).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store-dir", required=True)
    ap.add_argument("--db", default="qstock_prod")
    args = ap.parse_args()

    assert START >= "20120101" and END <= "20170428" and END < "20220104"
    store = Path(args.store_dir)
    tmp = store / ".tmp-input-export"
    tmp.mkdir(parents=True, exist_ok=True)

    conn = psycopg2.connect(
        dbname=args.db,
        host="localhost",
        options="-c default_transaction_read_only=on -c statement_timeout=120000",
    )
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("SHOW transaction_read_only")
        assert cur.fetchone()[0] == "on", "must be read-only transaction"

        cur.execute(
            """
            SELECT stock_code, trade_date, open, high, low, close, preclose,
                   volume, amount, turnover_rate, tradestatus, is_st,
                   adjustment_status, qfq_anchor_date
            FROM stock_daily_qfq
            WHERE trade_date BETWEEN %s AND %s
            ORDER BY trade_date, stock_code
            """,
            (START, END),
        )
        rows = cur.fetchall()
        cols = [d.name for d in cur.description]
        daily = pl.DataFrame(
            [
                tuple(float(x) if i in (2, 3, 4, 5, 6) and x is not None else x for i, x in enumerate(r))
                for r in rows
            ],
            schema=cols,
            orient="row",
        )
        daily = daily.with_columns(
            pl.col("volume").cast(pl.Int64),
            pl.col("tradestatus").cast(pl.Int64),
            pl.col("is_st").cast(pl.Int64),
        )
        daily_path = tmp / "daily.parquet"
        daily.write_parquet(daily_path, compression="zstd")

        cur.execute(
            """
            SELECT index_code, trade_date, open, high, low, close
            FROM index_daily
            WHERE index_code IN ('000905', '000300') AND trade_date BETWEEN %s AND %s
            ORDER BY index_code, trade_date
            """,
            (START, END),
        )
        irows = cur.fetchall()
        idx = pl.DataFrame(irows, schema=[d.name for d in cur.description], orient="row").with_columns(
            pl.col("open", "high", "low", "close").cast(pl.Float64)
        )
        idx_path = tmp / "index_daily.parquet"
        idx.write_parquet(idx_path, compression="zstd")

        cur.execute(
            """
            SELECT stock_code, btrim(board_code) AS board_code,
                   to_char(effective_date, 'YYYYMMDD') AS effective_date, source_system
            FROM sw_industry_class
            WHERE source_system = 'sw'
            ORDER BY stock_code, effective_date
            """
        )
        srows = cur.fetchall()
        ind = pl.DataFrame(srows, schema=[d.name for d in cur.description], orient="row")
        ind_path = tmp / "industry_history.parquet"
        ind.write_parquet(ind_path, compression="zstd")

        cur.execute(
            "SELECT btrim(industry_code) AS industry_code, name, level FROM sw_industry_meta ORDER BY industry_code"
        )
        mrows = cur.fetchall()
        meta = pl.DataFrame(mrows, schema=[d.name for d in cur.description], orient="row")
        meta_path = tmp / "industry_meta.parquet"
        meta.write_parquet(meta_path, compression="zstd")

    conn.rollback()
    conn.close()

    # Content-addressed immutable input bundle directory.
    files = {
        "daily": {"path": "daily.parquet", "sha256": sha256_file(daily_path), "rows": daily.height},
        "index_daily": {"path": "index_daily.parquet", "sha256": sha256_file(idx_path), "rows": idx.height},
        "industry_history": {"path": "industry_history.parquet", "sha256": sha256_file(ind_path), "rows": ind.height},
        "industry_meta": {"path": "industry_meta.parquet", "sha256": sha256_file(meta_path), "rows": meta.height},
    }
    content_payload = {
        "window": {"start": START, "end": END},
        "files": files,
        "source_table_contract": "stock_daily_qfq + index_daily(000905,000300) + sw_industry_class('sw') + sw_industry_meta",
        "staging_actual_start": START,
        "universe_rule_version": "prototype_hs_a_non_st_bj_excl_local_v1",
    }
    input_data_version = canonical_hash(content_payload)
    snap_id = input_data_version.split(":", 1)[1][:16]
    dst = store / "inputs" / snap_id
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        import shutil
        shutil.rmtree(tmp)
    else:
        tmp.rename(dst)

    manifest = {
        "schema_version": "prototype_factor_input/v1",
        "prototype": True,
        "input_data_version": input_data_version,
        "input_snapshot_id": snap_id,
        "window": content_payload["window"],
        "source_db": args.db,
        "read_only_export": True,
        "files": files,
        "universe_rule_version": content_payload["universe_rule_version"],
        "universe_rule": {
            "code_filter": "6-digit沪深A（前缀0或6，排除北交所4/8/9与B股等）",
            "is_st": "is_st == 1 剔除；NULL 单列披露计数",
            "suspended": "tradestatus == 0 剔除出截面（不进RANK分母），AP桥接网格另补null占位",
            "qfq_pending_mixed": "adjustment_status 非空（pending）或 qfq_anchor_date 为空（混合隔离嫌疑）行剔除并计数披露",
        },
        "staging_disclosure": "正式 #400 窗前 staging 起点为 2010-12-22；本机 stock_daily_qfq 最早为 2012-01-04，原型实际输入起点为 2012-01-04，预热与 SELF/FILTER 起算锚随此前移并在报告披露",
        "non_pit_disclosure": [
            "stock_daily_qfq 为随新除权事件重锚的非 PIT 可变视图导出快照（导出自带哈希已冻结）",
            "申万行业归属非文件 vintage，存在 as-known-at-T 偏差",
            "本地未含历史已退市股票全集补采（2012-2017 截面以库内 stock_daily_qfq 为准），存在幸存者偏差",
            "2012-2017 本机无精确历史 m_t，36 个 VWAP 因子全部显式置 NaN，绝不混用未复权 VWAP",
        ],
        "excluded_input_disclosure": {
            "vwap_factors_status": "blocked_on_missing_exact_m_t",
            "alpha30_status": "blocked_on_external_input_ff3",
        },
    }
    (dst / "input_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # Update store-level index pointer (inputs index only, never mutates bundle content).
    (store / "inputs" / "index.json").write_text(
        json.dumps({"input_snapshot_id": snap_id, "input_data_version": input_data_version, "path": str(dst)}, indent=2) + "\n",
        encoding="utf-8",
    )
    summary = {
        "snapshot_dir": str(dst),
        "input_data_version": input_data_version,
        "rows_daily": daily.height,
        "n_stocks_daily": daily["stock_code"].n_unique(),
        "min_date": daily["trade_date"].min(),
        "max_date": daily["trade_date"].max(),
        "null_is_st_rows": int(daily["is_st"].is_null().sum()),
        "pending_rows": int(daily["adjustment_status"].is_not_null().sum()),
        "null_anchor_rows": int(daily["qfq_anchor_date"].is_null().sum()),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
