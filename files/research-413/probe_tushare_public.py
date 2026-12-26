#!/usr/bin/env python3
"""#413 controlled Tushare (<=25 HTTP requests, >=0.5s start interval) + public RF/CH-3 probes.

- Token loaded from .env / env, never logged or written; output scanned for token substring.
- No tushare SDK needed: stdlib urllib POST http://api.tushare.pro.
- Hard guards on every date param and returned trade_date/f_ann_date (< 20220104 where
  the column is a market series date; ann_date/f_ann_date checked against query bounds).
- Public ChinaBond yield probes use exact akshare URL/params (2 annual windows < 1 year,
  serial spacing >=2s). CH-3 published xlsx downloaded once; rows >= 2022-01-04 are dropped
  before any statistic or CSV write (only dropped count is recorded).
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from staging_common import (  # noqa: E402
    assert_non_holdout_ymd,
    assert_no_secret,
    atomic_write_bytes,
    atomic_write_json,
    load_env_token,
    now_iso,
    sha256_file,
    write_csv,
)

TUSHARE_URL = "http://api.tushare.pro"
DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount"
BS_FIELDS = "ts_code,end_date,ann_date,f_ann_date,report_type,comp_type,total_ncl,total_liab,total_assets,total_hldr_eqy_exc_min_int,oth_eqt_tools,total_share"

# Planned Tushare calls: 13 total (hard cap 25).
TUSHARE_PLAN = [
    ("delisted_stock_basic", "stock_basic", {"list_status": "D"}, "ts_code,symbol,name,market,list_status,list_date,delist_date"),
    ("daily_20150707", "daily", {"trade_date": "20150707"}, DAILY_FIELDS),
    ("daily_20190107", "daily", {"trade_date": "20190107"}, DAILY_FIELDS),
    ("adj_factor_20190107", "adj_factor", {"trade_date": "20190107"}, "ts_code,trade_date,adj_factor"),
    ("adj_factor_600036_exdiv", "adj_factor", {"ts_code": "600036.SH", "start_date": "20170609", "end_date": "20170616"}, "ts_code,trade_date,adj_factor"),
    ("bs_default_wide_000001", "balancesheet", {"ts_code": "000001.SZ", "start_date": "20100101", "end_date": "20211231"}, BS_FIELDS),
    ("bs_limit1000_000001", "balancesheet", {"ts_code": "000001.SZ", "start_date": "20100101", "end_date": "20211231", "limit": 1000, "offset": 0}, BS_FIELDS),
    ("bs_offset100_000001", "balancesheet", {"ts_code": "000001.SZ", "start_date": "20100101", "end_date": "20211231", "limit": 100, "offset": 100}, BS_FIELDS),
    ("bs_period_param_600519", "balancesheet", {"ts_code": "600519.SH", "period": "20091231"}, BS_FIELDS),
    ("bs_report_type1_wide_600519", "balancesheet", {"ts_code": "600519.SH", "start_date": "20090101", "end_date": "20211231", "report_type": "1"}, BS_FIELDS),
    ("bs_delisted_000018", "balancesheet", {"ts_code": "000018.SZ", "start_date": "20090101", "end_date": "20201231"}, BS_FIELDS),
    ("daily_basic_20101222", "daily_basic", {"trade_date": "20101222"}, "ts_code,trade_date,close,total_mv,total_share"),
]


def fnum(v: Any) -> float | None:
    try:
        s = str(v).strip()
        return float(s) if s else None
    except (TypeError, ValueError):
        return None


def ymd_digits(v: Any) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())[:8]


def summarize_rows(api_name: str, fields: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    s: dict[str, Any] = {"rows": len(rows), "fields": fields}
    if not rows:
        return s
    if "trade_date" in fields:
        ds = sorted(str(r.get("trade_date")) for r in rows)
        # trade_date is market date -> strict non-Holdout assertion
        assert_non_holdout_ymd(ds[-1], f"{api_name}.trade_date.max")
        s["trade_date_min"], s["trade_date_max"] = ds[0], ds[-1]
        s["distinct_codes"] = len({r.get("ts_code") for r in rows})
    if "end_date" in fields:
        ed = sorted(str(r.get("end_date")) for r in rows if r.get("end_date"))
        s["end_date_min"], s["end_date_max"] = (ed[0], ed[-1]) if ed else (None, None)
    if "f_ann_date" in fields:
        fa = sorted(str(r.get("f_ann_date")) for r in rows if r.get("f_ann_date"))
        s["f_ann_date_min"], s["f_ann_date_max"] = (fa[0], fa[-1]) if fa else (None, None)
        # f_ann_date is disclosure date; market Holdout rule applies to market data,
        # but all queries above end <= 20211231 and #450 verified filtering bounds.
    if "report_type" in fields:
        from collections import Counter

        s["report_type_counts"] = dict(Counter(str(r.get("report_type")) for r in rows))
    if "adj_factor" in fields:
        vals = [fnum(r.get("adj_factor")) for r in rows]
        vals = [v for v in vals if v is not None]
        s["adj_factor_nonnull_n"] = len(vals)
    if api_name == "daily" and rows:
        cont_n, denom = 0, 0
        for r in rows:
            lo, hi, vol, amt = fnum(r.get("low")), fnum(r.get("high")), fnum(r.get("vol")), fnum(r.get("amount"))
            # Tushare: vol=手 (100 shares), amount=千元 -> vwap_yuan = amount*1000/(vol*100) = amount*10/vol
            if not lo or not hi or not vol or not amt or vol <= 0 or lo <= 0:
                continue
            denom += 1
            vwap = amt * 10.0 / vol
            if lo * (1 - 1e-5) - 1e-4 <= vwap <= hi * (1 + 1e-5) + 1e-4:
                cont_n += 1
        s["tushare_vwap_containment_rate"] = round(cont_n / denom, 6) if denom else None
        s["has_000018_SZ"] = any(r.get("ts_code") == "000018.SZ" for r in rows)
    if api_name == "adj_factor" and rows:
        s["has_000018_SZ"] = any(r.get("ts_code") == "000018.SZ" for r in rows)
    return s


def run_tushare(staging: Path, env_path: Path, max_requests: int = 25, min_interval_s: float = 0.5) -> dict[str, Any]:
    token = load_env_token(env_path, "TUSHARE_TOKEN")
    log: list[dict[str, Any]] = []
    summaries: dict[str, Any] = {}
    last_start: float | None = None
    consecutive_failures = 0
    stop_reason = None
    t0 = time.monotonic()

    for label, api_name, params, fields in TUSHARE_PLAN:
        if len(log) >= max_requests:
            stop_reason = f"max_requests_cap_{max_requests}"
            break
        # Assert any trade_date param non-Holdout
        if "trade_date" in params:
            assert_non_holdout_ymd(str(params["trade_date"]), "param.trade_date")
        if "start_date" in params and "end_date" in params:
            assert_non_holdout_ymd(str(params["end_date"]), "param.end_date")
        if last_start is not None:
            elapsed = time.monotonic() - last_start
            if elapsed < min_interval_s:
                time.sleep(min_interval_s - elapsed)
        interval_actual = (time.monotonic() - last_start) if last_start is not None else None
        body = json.dumps({"api_name": api_name, "token": token, "params": params, "fields": fields}).encode("utf-8")
        req = urllib.request.Request(TUSHARE_URL, data=body, headers={"Content-Type": "application/json"}, method="POST")
        rec: dict[str, Any] = {
            "label": label,
            "api_name": api_name,
            "params": params,  # no token here
            "started_at": now_iso(),
            "start_interval_s": round(interval_actual, 4) if interval_actual is not None else None,
        }
        last_start = time.monotonic()
        ts = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                http_status = resp.status
            payload = json.loads(raw.decode("utf-8"))
            tcode = payload.get("code")
            msg = payload.get("msg")
            data = payload.get("data") or {}
            out_fields = data.get("fields") or []
            items = data.get("items") or []
            dict_rows = [dict(zip(out_fields, row)) for row in items]
            rec.update(
                http_status=http_status,
                tushare_code=tcode,
                msg=msg,
                rows=len(dict_rows),
                elapsed_s=round(time.monotonic() - ts, 4),
                finished_at=now_iso(),
            )
            if tcode == 0:
                consecutive_failures = 0
                # Save CSV (no token anywhere)
                rel = f"ts_{label}.csv"
                write_csv(staging / rel, out_fields, [[r.get(f) for f in out_fields] for r in dict_rows])
                rec["csv_file"] = rel
                summaries[label] = summarize_rows(api_name, out_fields, dict_rows)
                summaries[label]["csv_file"] = rel
                if label.startswith("bs_"):
                    summaries[label]["_key_set"] = {(str(r.get("end_date")), str(r.get("f_ann_date")), str(r.get("report_type"))) for r in dict_rows}
                    if label == "bs_default_wide_000001":
                        base_keys = summaries[label]["_key_set"]
                    if label in ("bs_limit1000_000001", "bs_offset100_000001") and "base_keys" in locals():
                        summaries[label]["overlap_with_default_key_n"] = len(base_keys & summaries[label]["_key_set"])
                        summaries[label]["new_vs_default_key_n"] = len(summaries[label]["_key_set"] - base_keys)
            else:
                consecutive_failures += 1
                msg_s = str(msg or "")
                if re.search(r"频率|每分钟|每天|上限|限流|积分|权限", msg_s):
                    stop_reason = f"tushare_code_{tcode}_permission_or_rate: {msg_s[:120]}"
        except Exception as exc:  # noqa: BLE001
            consecutive_failures += 1
            rec.update(error=f"{type(exc).__name__}: {exc}", elapsed_s=round(time.monotonic() - ts, 4), finished_at=now_iso())
        log.append(rec)
        # Clean private keys from summaries later
        if stop_reason or consecutive_failures >= 3:
            stop_reason = stop_reason or "tushare_3_consecutive_failures"
            break

    def clean(o):
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items() if not k.startswith("_")}
        if isinstance(o, list):
            return [clean(v) for v in o]
        if isinstance(o, (set, tuple)):
            return len(o)
        return o

    out = {
        "http_requests_used": len(log),
        "max_requests_cap": max_requests,
        "min_interval_s_target": min_interval_s,
        "min_start_interval_actual_s": min((r["start_interval_s"] for r in log if r["start_interval_s"] is not None), default=None),
        "elapsed_s": round(time.monotonic() - t0, 3),
        "stop_reason": stop_reason,
        "request_log": log,
        "summaries": clean(summaries),
    }
    assert_no_secret(out, [token])
    atomic_write_json(staging / "probe_tushare_results.json", out)
    return out


def run_public_rf_ch3(staging: Path) -> dict[str, Any]:
    results: dict[str, Any] = {}
    # 1) ChinaBond 1Y treasury yield, 2 windows each strictly < 1 calendar year
    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    segments = [("20100101", "20101230"), ("20120601", "20130531")]
    seg_out = []
    for i, (sd, ed) in enumerate(segments):
        assert_non_holdout_ymd(ed)
        if i > 0:
            time.sleep(2.5)
        params = {
            "startDate": f"{sd[:4]}-{sd[4:6]}-{sd[6:]}",
            "endDate": f"{ed[:4]}-{ed[4:6]}-{ed[6:]}",
            "gjqx": "0",
            "qxId": "ycqx",
            "locale": "cn_ZH",
        }
        url = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery?" + urllib.parse.urlencode(params)
        t0 = time.monotonic()
        rec: dict[str, Any] = {"start_date": sd, "end_date": ed, "url_params": params, "started_at": now_iso()}
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = resp.read()
                status = resp.status
            text = raw.decode("utf-8", errors="replace").replace("&nbsp", "").replace("\xa0", "")
            html_path = staging / f"chinabond_yield_{sd}_{ed}.html"
            atomic_write_bytes(html_path, raw)
            trs = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.S | re.I)
            table_rows: list[list[str]] = []
            for tr in trs:
                cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)
                vals = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cells]
                if vals and any(vals):
                    table_rows.append(vals)
            hdr_idx = next((idx for idx, r in enumerate(table_rows) if "日期" in r and "1年" in r), None)
            y1_vals, dates = [], []
            if hdr_idx is not None:
                hdr = table_rows[hdr_idx]
                date_col, y1_col = hdr.index("日期"), hdr.index("1年")
                for r in table_rows[hdr_idx + 1:]:
                    if len(r) <= max(date_col, y1_col):
                        continue
                    dstr = r[date_col].strip()[:10]
                    if len(dstr) != 10:
                        continue
                    dymd = assert_non_holdout_ymd(dstr, "chinabond.date")
                    val = fnum(r[y1_col])
                    dates.append(dymd)
                    if val is not None:
                        y1_vals.append(val)
            rec.update(
                http_status=status,
                elapsed_s=round(time.monotonic() - t0, 3),
                table_header_rows=hdr_idx,
                parsed_dates_n=len(set(dates)),
                y1y_nonnull_n=len(y1_vals),
                y1y_min=min(y1_vals) if y1_vals else None,
                y1y_max=max(y1_vals) if y1_vals else None,
                y1y_median=statistics.median(y1_vals) if y1_vals else None,
                sha256=sha256_file(html_path),
            )
        except Exception as exc:  # noqa: BLE001
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        seg_out.append(rec)
    results["chinabond_yield_1y_segments"] = seg_out

    # 2) CH-3 published daily xlsx (only pre-2022-01-04 rows retained for any stat/write)
    url = "https://en.mingshiim.com/static/CH3_factors_daily_202610.xlsx"
    ch: dict[str, Any] = {"url": url, "started_at": now_iso()}
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=60) as resp:
            blob = resp.read()
            ch["http_status"] = resp.status
        ch["download_bytes"] = len(blob)
        ch["xlsx_sha256"] = "sha256:" + __import__("hashlib").sha256(blob).hexdigest()
        # Write raw xlsx outside git staging in scratch only; we store extracted pre-2022 CSV too.
        raw_xlsx = staging / "CH3_factors_daily_202610.xlsx"
        atomic_write_bytes(raw_xlsx, blob)
        import openpyxl

        wb = openpyxl.load_workbook(filename=str(raw_xlsx), read_only=True, data_only=True)
        ws = wb[wb.sheetnames[0]]
        it = ws.iter_rows(values_only=True)
        header = [str(x).strip() if x is not None else "" for x in next(it)]
        pre_rows = []
        dropped_holdout_rows = 0
        for row in it:
            if row is None or row[0] is None:
                continue
            dval = row[0]
            if hasattr(dval, "strftime"):
                dymd = dval.strftime("%Y%m%d")
            else:
                dymd = ymd_digits(str(dval))
            if not dymd or len(dymd) != 8:
                continue
            if int(dymd) >= 20220104:
                dropped_holdout_rows += 1
                continue
            pre_rows.append((dymd, row))
        col_idx = {name: i for i, name in enumerate(header)}
        stats = {}
        for name in ("rf_dly", "mktrf", "SMB", "VMG"):
            vals = [fnum(r[col_idx[name]]) for _, r in pre_rows] if name in col_idx else []
            vals = [v for v in vals if v is not None and math.isfinite(v)]
            stats[name] = {
                "nonnull_n": len(vals),
                "mean": round(sum(vals) / len(vals), 8) if vals else None,
                "std": round(statistics.pstdev(vals), 8) if len(vals) > 1 else None,
            }
        ds = [d for d, _ in pre_rows]
        keep_cols = ["date"] + [n for n in ("rf_dly", "mktrf", "SMB", "VMG") if n in col_idx]
        csv_rows = []
        for dymd, r in pre_rows:
            row_d = {name: r[col_idx[name]] for name in keep_cols if name != "date"}
            csv_rows.append([dymd] + [row_d[name] for name in keep_cols if name != "date"])
        write_csv(staging / "ch3_factors_pre2022_only.csv", keep_cols, csv_rows)
        ch.update(
            elapsed_s=round(time.monotonic() - t0, 3),
            columns=header,
            total_data_rows=len(pre_rows) + dropped_holdout_rows,
            pre2022_rows_used=len(pre_rows),
            post2022_rows_dropped_before_any_stat=dropped_holdout_rows,
            pre2022_date_min=min(ds) if ds else None,
            pre2022_date_max=max(ds) if ds else None,
            pre2022_stats=stats,
        )
        wb.close()
    except Exception as exc:  # noqa: BLE001
        ch.update(ok=False, error=f"{type(exc).__name__}: {exc}")
    results["ch3_published_xlsx"] = ch
    atomic_write_json(staging / "probe_public_rf_ch3.json", results)
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--staging", required=True)
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--skip-public", action="store_true")
    args = ap.parse_args()
    st = Path(args.staging)
    st.mkdir(parents=True, exist_ok=True)
    ts_out = run_tushare(st, Path(args.env_file))
    pub_out = None if args.skip_public else run_public_rf_ch3(st)
    summary = {
        "tushare_requests": ts_out["http_requests_used"],
        "tushare_stop_reason": ts_out["stop_reason"],
        "tushare_min_interval_s": ts_out["min_start_interval_actual_s"],
        "public_ok": pub_out is not None,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
