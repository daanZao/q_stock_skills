#!/usr/bin/env python3
"""fuyao 全市场 dump 时效与限流的最小只读观测探针（issue #301，Spec #300 V2/V3）。

纯 stdlib 黑盒工具：**不 import qstock 任何模块、不连数据库、不写库、不落 collection_log**，
也不实现任何适配器 / CLI 业务命令。只做一件事：按固定节奏串行调 3 个 dump 签名端点，
把**元数据**（请求时刻 / HTTP 状态 / `code` / `generated-at` / 最新数据日期 / 耗时 /
限流痕迹 / `request_id`）与可选的体积估算打到 stdout JSON，供人工抄进
`docs/research/2026-12-20-fuyao-dump-observation-301.md` 的观测表。

纪律（issue #301 评论 Q1–Q4）：

- 串行，请求间隔 ≥ `--min-interval`（默认 1.5 秒）；每天 ≤ 4 次上游请求
  （3 次 `download-url` + 最多 1 次 `Range: bytes=0-0` 估体积；全量下载只做 1 次，另计）。
- 凭据只从环境变量 `HITHINK_FINANCE_API_KEY` 或 `--env-file` 读，**绝不打印、绝不落盘**。
- 预签名下载 URL 只存在于进程内存：`--estimate-size` / `--download-out` 用它发请求，
  但记录与输出里任何含 `://` 的字符串与含 `url/sign/token/key` 的键一律脱敏为
  `<redacted-url>` / `<redacted>`。
- 错误分派（Q3）：`429`/`code=4001` + `message=rate_limited` → 按 (1,2,4) 秒有界重试；
  `daily_limited` → **立即停当日观测**；`1xxx`/`2xxx` → 立即致命不重试；
  `5xxx` / 网络错误 → (1,2,4) 秒有界退避。
- 不写库、不发 issue 评论、不改任何仓库文件；`--append-jsonl` 只追加到调用者指定的
  临时台账路径（仓库外），用于后 4 天复跑时逐日累积一行。

复跑示例（后 4 天照这条改日期即可，见研究报告「后 4 天怎么复跑」一节）::

    python scripts/fuyao_dump_probe.py \\
      --env-file /path/to/main-checkout/.env \\
      --append-jsonl "$PI_SCRATCH_DIR/probes/301/observation-ledger.jsonl"
"""

import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
ISSUE = 301
BASE_URL = "https://fuyao.aicubes.cn"

# 3 个 dump 签名端点（官方文档 https://fuyao.aicubes.cn/docs/api-reference/market-dumps/，
# 2026-12-20 复核；快照见当日观测目录 llms-full.txt §market-dumps）
DUMPS = {
    "daily-k": "/api/dump/market-dumps/daily-k/download-url",
    "daily-k-10d": "/api/dump/market-dumps/daily-k-10d/download-url",
    "adjustment-factors": "/api/dump/market-dumps/adjustment-factors/download-url",
}
DEFAULT_KINDS = ("daily-k", "daily-k-10d", "adjustment-factors")

API_KEY_ENV = "HITHINK_FINANCE_API_KEY"

# 观测期自己也要守保守纪律（issue #301 评论 Q1）：串行、固定时刻、间隔 ≥1.5 秒。
DEFAULT_MIN_INTERVAL_S = 1.5
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_TRANSFER_TIMEOUT_S = 240.0
# Q3 的有界退避：(1,2,4) 秒共 3 次重试（rate_limited 与 5xxx/网络各用同一份预算）。
BACKOFF_S = (1.0, 2.0, 4.0)
MAX_BODY_BYTES = 1 << 20  # download-url 响应体很小，1MB 上限防御

_CST = timezone(timedelta(hours=8))
_URL_RE = re.compile(r"://")
_SECRET_KEY_RE = re.compile(r"(url|uri|href|link|sign|token|auth|cookie|key|secret|credential|amz|s3|x-amz)", re.I)
_DENY_HEADER_RE = re.compile(r"^(set-cookie|cookie|authorization|location|x-api-key|x-amz-.*)$", re.I)


class NetworkError(RuntimeError):
    """传输层失败（DNS / 连接 / 超时 / 非法响应）——按 Q3 归入有界退避类。"""


def now_cst() -> datetime:
    return datetime.now(_CST)



def _iso(moment: datetime) -> str:
    return moment.astimezone(_CST).isoformat(timespec="seconds")


_DENY_HEADER_RE = re.compile(r"^(set-cookie|cookie|authorization|location|x-api-key|x-amz-server-side-.*)$", re.I)
_AMZ_META_RE = re.compile(r"^x-amz-meta-.*", re.I)


def redact(value, key=None):
    """把任何 URL / 疑似凭据字段脱敏；其余标量截断到 200 字符。"""
    if key is not None and _SECRET_KEY_RE.search(str(key)):
        return "<redacted>"
    if isinstance(value, str):
        if _URL_RE.search(value):
            return "<redacted-url>"
        return value[:200]
    if isinstance(value, dict):
        return {str(k): redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value[:50]]
    return value


def safe_headers(headers: dict) -> dict:
    """只保留非敏感响应头（`generated-at` / `row-count` / `last-modified` / `x-amz-meta-*` 等元数据）。"""
    out = {}
    for name, value in headers.items():
        if _DENY_HEADER_RE.match(name):
            continue
        # `x-amz-meta-*` 是对象用户元数据（可能是 generated-at 一类），白名单保留；
        # 其余含 url/sign/token/key 的头一律不记。
        if _SECRET_KEY_RE.search(name) and not _AMZ_META_RE.match(name):
            continue
        text = str(value)
        if _URL_RE.search(text):
            continue
        out[name.lower()] = text[:200]
    return out


def load_api_key(env_file: Path | None) -> str | None:
    """环境变量优先；缺失时只读解析 `--env-file` 的 `KEY=VALUE` 行。"""
    value = os.environ.get(API_KEY_ENV)
    if value and value.strip():
        return value.strip()
    if env_file is None or not env_file.is_file():
        return None
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("export "):
            line = line[len("export ") :].strip() if line.startswith("export ") else line
        if not line.startswith(API_KEY_ENV + "="):
            continue
        _, _, rest = line.partition("=")
        rest = rest.strip().strip('"').strip("'")
        return rest or None
    return None


class Pacer:
    """串行节拍器：每次真实请求前保证与上一次请求的间隔 ≥ min_interval。"""

    def __init__(self, min_interval_s: float) -> None:
        self.min_interval_s = max(0.0, min_interval_s)
        self.last_at: float | None = None
        self.count = 0

    def wait(self) -> None:
        if self.last_at is not None:
            elapsed = time.monotonic() - self.last_at
            if elapsed < self.min_interval_s:
                time.sleep(self.min_interval_s - elapsed)
        self.last_at = time.monotonic()
        self.count += 1


def http_get(url: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
    """单次 GET；返回 (status, headers, body)。HTTP 错误码照常返回，网络失败抛 NetworkError。"""
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_BODY_BYTES)
            return response.status, dict(response.headers.items()), body
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_BODY_BYTES)
        except Exception:  # noqa: BLE001 - 读错误体失败不影响状态记录
            body = b""
        return exc.code, dict(exc.headers.items()), body
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        raise NetworkError(f"{type(exc).__name__}: {exc}") from exc


def parse_envelope(body: bytes) -> dict:
    """官方统一信封 `{code, message, request_id, data}`；非 JSON 则 return {}。"""
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def classify(status: int, envelope: dict) -> tuple[str, str | None]:
    """Q3 分派：ok / rate_limited / daily_limited / retryable / fatal。"""
    code = envelope.get("code")
    message = envelope.get("message")
    message_text = message if isinstance(message, str) else ""
    if status == 429 or code == 4001:
        if "daily_limited" in message_text:
            return "daily_limited", message_text or None
        return "rate_limited", message_text or None
    if status >= 500:
        return "retryable", message_text or None
    if isinstance(code, int) and 1000 <= code <= 2999:
        return "fatal", message_text or None
    if status == 200 and code == 0:
        return "ok", message_text or None
    if status == 200 and code is None:
        return "fatal", "响应体非 JSON 信封（缺 code）"
    return "fatal", message_text or None


def extract_download_url(envelope: dict) -> str | None:
    """从 `data` 里取唯一的 http(s) 值（预签名下载链接）；只活在内存，不入记录。"""
    data = envelope.get("data")

    def walk(node):
        if isinstance(node, str):
            return node if node.startswith(("http://", "https://")) else None
        if isinstance(node, dict):
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        if isinstance(node, list):
            for value in node:
                found = walk(value)
                if found:
                    return found
        return None

    return walk(data)


def probe_one(kind: str, api_key: str, pacer: Pacer, timeout: float) -> tuple[dict, str | None]:
    """一个签名端点的元数据探测（含 Q3 退避重试）。返回 (记录, 预签名URL或None)。"""
    path = DUMPS[kind]
    url = BASE_URL + path
    headers = {"X-api-key": api_key, "Accept": "application/json"}
    record: dict = {"kind": kind, "endpoint": path, "outcome": None}
    download_url: str | None = None
    for attempt in range(len(BACKOFF_S) + 1):
        pacer.wait()
        observed_at = now_cst()
        started = time.monotonic()
        try:
            status, response_headers, body = http_get(url, headers, timeout)
            duration_ms = int(round((time.monotonic() - started) * 1000))
            envelope = parse_envelope(body)
            outcome, message = classify(status, envelope)
        except NetworkError as exc:
            duration_ms = int(round((time.monotonic() - started) * 1000))
            status, response_headers, envelope, outcome, message = None, {}, {}, "retryable", str(exc)[:200]

        record.update(
            {
                "observed_at": _iso(observed_at),
                "http_status": status,
                "duration_ms": duration_ms,
                "attempts": attempt + 1,
                "outcome": outcome,
                "code": envelope.get("code"),
                "message": message,
                "request_id": envelope.get("request_id"),
                "headers": safe_headers(response_headers),
            }
        )
        data = envelope.get("data")
        if isinstance(data, dict):
            record["data_keys"] = sorted(str(k) for k in data)
            record["metadata"] = redact(data)
        else:
            record["data_keys"] = []
            record["metadata"] = {}
        if outcome == "ok":
            download_url = extract_download_url(envelope)
            record["download_url_found"] = download_url is not None
            return record, download_url
        if outcome in ("daily_limited", "fatal"):
            record["stopped_reason"] = outcome
            return record, None
        # rate_limited / retryable：有界退避
        if attempt < len(BACKOFF_S):
            delay = BACKOFF_S[attempt]
            record.setdefault("backoffs_s", []).append(delay)
            time.sleep(delay)
    record["stopped_reason"] = record["outcome"]
    return record, None


def estimate_size(download_url: str, pacer: Pacer, timeout: float) -> dict:
    """`Range: bytes=0-0` 探总长（预签名链接绑 GET，`HEAD` 403）。不记录任何 URL。"""
    pacer.wait()
    observed_at = now_cst()
    started = time.monotonic()
    record: dict = {"observed_at": _iso(observed_at), "request": "GET Range: bytes=0-0"}
    try:
        status, headers, body = http_get(download_url, {"Range": "bytes=0-0"}, timeout)
        record["http_status"] = status
        record["bytes_received"] = len(body)
        content_range = headers.get("Content-Range") or headers.get("content-range") or ""
        record["content_range"] = str(content_range)[:120]
        match = re.search(r"/(\d+)$", str(content_range))
        if match:
            record["total_bytes"] = int(match.group(1))
            record["total_mib"] = round(int(match.group(1)) / (1024 * 1024), 3)
        record["content_length"] = headers.get("Content-Length") or headers.get("content-length")
        record["headers"] = safe_headers(headers)
    except NetworkError as exc:
        record["http_status"] = None
        record["error"] = str(exc)[:200]
    record["duration_ms"] = int(round((time.monotonic() - started) * 1000))
    return record


def download_full(download_url: str, out_path: Path, pacer: Pacer, timeout: float) -> dict:
    """把预签名链接流式落盘到仓库外路径；只记录尺寸、耗时与安全响应头（不记录 URL）。

    2026-12-20 第 1 天实测：`daily-k`（183.9 MB）352 秒后只落 59.1 MiB（未下完）；当时脚本是草稿版没记
    `complete`/`error`，故「对端 EOF 还是我方读超时/中断」未定，本函数现记录 `complete`
    （bytes_written == content-length）、`error`（提前断流 / 异常类型）与 `parquet_magic`（首 4 字节，
    断流文件读不到 footer）以便下一次直接区分。
    """
    pacer.wait()
    observed_at = now_cst()
    started = time.monotonic()
    record: dict = {"observed_at": _iso(observed_at), "request": "GET full", "out_path": str(out_path)}
    digest = hashlib.sha256()
    total = 0
    chunk = 1 << 20
    expected: int | None = None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        request = urllib.request.Request(download_url, headers={}, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response, out_path.open("wb") as handle:
            record["http_status"] = response.status
            record["headers"] = safe_headers(dict(response.headers.items()))
            raw_length = response.headers.get("Content-Length")
            record["content_length"] = raw_length
            expected = int(raw_length) if raw_length and str(raw_length).isdigit() else None
            while True:
                block = response.read(chunk)
                if not block:
                    break
                handle.write(block)
                digest.update(block)
                total += len(block)
        record["bytes_written"] = total
        record["mib"] = round(total / (1024 * 1024), 3)
        record["sha256"] = digest.hexdigest()
        record["complete"] = None if expected is None else total == expected
        if expected is not None and total < expected:
            record["error"] = f"提前断流：写入 {total} / Content-Length {expected} 字节"
        with out_path.open("rb") as head:
            record["parquet_magic"] = head.read(4).hex()
    except (urllib.error.HTTPError, urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:200]
    record["duration_ms"] = int(round((time.monotonic() - started) * 1000))
    return record


def inspect_parquet(path: Path) -> dict:
    """下载完成后读 Parquet 统计（需要 pyarrow；缺失则如实记 note，不伪造）。

    只读 `date_ms` / `thscode` 两列 + footer 元数据，避免把全量列拉进内存。
    `date_ms` 是 Asia/Shanghai 零点的毫秒戳 → 日期必须按 +08:00 解释（按 UTC 会整体早一天）。
    """
    try:
        import pyarrow.compute as pc  # noqa: PLC0415 - 可选依赖，仅在下载完成后用
        import pyarrow.parquet as pq  # noqa: PLC0415
    except ImportError:
        return {"note": "pyarrow 不可用；请用带 pyarrow 的解释器（如 scratch venv）重跑本脚本以解析 Parquet"}
    try:
        file = pq.ParquetFile(str(path))
        metadata = file.metadata
        table = file.read(columns=["date_ms", "thscode"])
    except Exception as exc:  # noqa: BLE001 - 文件损坏/断流时如实记录
        return {"error": f"读取失败：{type(exc).__name__}: {exc}"[:200]}
    counts: dict[str, int] = {}
    for ms in table.column("date_ms").to_pylist():
        day = datetime.fromtimestamp(ms / 1000, _CST).strftime("%Y%m%d")
        counts[day] = counts.get(day, 0) + 1
    days = sorted(counts)
    kv = metadata.metadata or {}
    return {
        "rows": metadata.num_rows,
        "row_groups": metadata.num_row_groups,
        "columns": list(file.schema_arrow.names),
        "distinct_thscode": len(pc.unique(table.column("thscode"))),
        "distinct_dates": len(days),
        "min_date": days[0] if days else None,
        "max_date": days[-1] if days else None,
        "daily_counts": {day: counts[day] for day in days},
        "kv_metadata": {
            (k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k)): v.decode("utf-8", errors="replace")[:200]
            for k, v in kv.items()
        },
    }


def append_ledger(path: Path, payload: dict, observed_date: str, force: bool) -> str:
    """把当日一行观测追加到临时台账（JSONL，仓库外）。同日重复追加须显式 --force-append。"""
    if path.exists() and not force:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                existing = json.loads(line)
            except ValueError:
                continue
            if existing.get("observed_date") == observed_date:
                return f"skipped: {path} 已有 {observed_date} 的记录（需要重记请加 --force-append）"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return f"appended: {path}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="fuyao dump 时效与限流的最小只读观测探针（issue #301）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--kinds",
        default=",".join(DEFAULT_KINDS),
        help=f"逗号分隔的 dump 种类，默认 {','.join(DEFAULT_KINDS)}（全部 3 个签名端点）",
    )
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_S, help="串行请求最小间隔秒，默认 1.5")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="元数据请求超时秒，默认 30")
    parser.add_argument(
        "--transfer-timeout", type=float, default=DEFAULT_TRANSFER_TIMEOUT_S, help="S3 GET 读超时秒，默认 240"
    )
    parser.add_argument("--env-file", default=None, help="提供 HITHINK_FINANCE_API_KEY 的 .env 路径（只读，不记录内容）")
    parser.add_argument(
        "--estimate-size",
        default="daily-k",
        help="对哪种 dump 的预签名链接做 1 次 Range: bytes=0-0 估体积；none 关闭。默认 daily-k",
    )
    parser.add_argument(
        "--download-kind",
        default=None,
        help="配合 --download-out：全量下载哪种 dump 的预签名链接（只应做 1 次）",
    )
    parser.add_argument("--download-out", default=None, help="全量下载落盘路径（仓库外，如 $PI_SCRATCH_DIR/probes/301/…）")
    parser.add_argument("--append-jsonl", default=None, help="把当日一行观测追加到此 JSONL 台账（仓库外路径）")
    parser.add_argument("--force-append", action="store_true", help="允许对同一 observed-date 重复追加台账")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    unknown = [k for k in kinds if k not in DUMPS]
    if unknown:
        print(f"未知 dump 种类：{unknown}；可选 {sorted(DUMPS)}", file=sys.stderr)
        return 2
    if args.download_out and args.download_kind not in DUMPS:
        print("--download-out 需要同时给 --download-kind（daily-k|daily-k-10d|adjustment-factors）", file=sys.stderr)
        return 2
    env_file = Path(args.env_file).expanduser() if args.env_file else None
    api_key = load_api_key(env_file)
    if not api_key:
        print(
            f"缺少凭据：请设置环境变量 {API_KEY_ENV} 或用 --env-file 指向主检出的 .env（凭据不会被打印）",
            file=sys.stderr,
        )
        return 2

    started_at = now_cst()
    pacer = Pacer(args.min_interval)
    requests: list[dict] = []
    download_urls: dict[str, str] = {}
    stopped_reason: str | None = None
    for kind in kinds:
        record, download_url = probe_one(kind, api_key, pacer, args.timeout)
        requests.append(record)
        if download_url:
            download_urls[kind] = download_url
        if record.get("outcome") != "ok":
            stopped_reason = record.get("stopped_reason") or record.get("outcome")
            break  # Q3：daily_limited / 致命错误立即停当日观测；退避耗尽也停

    size_record: dict | None = None
    download_record: dict | None = None
    if stopped_reason is None:
        estimate_kind = None if args.estimate_size in (None, "", "none") else args.estimate_size
        if estimate_kind and estimate_kind in download_urls:
            size_record = estimate_size(download_urls[estimate_kind], pacer, args.timeout)
            size_record["kind"] = estimate_kind
        if args.download_out:
            target = download_urls.get(args.download_kind)
            if target:
                download_record = download_full(
                    target, Path(args.download_out).expanduser(), pacer, args.transfer_timeout
                )
                download_record["kind"] = args.download_kind
                if download_record.get("complete"):
                    download_record["parquet"] = inspect_parquet(Path(args.download_out).expanduser())
            else:
                download_record = {"kind": args.download_kind, "error": "未取得预签名链接，跳过下载"}

    finished_at = now_cst()
    payload = {
        "schema": SCHEMA_VERSION,
        "issue": ISSUE,
        "observed_date": started_at.strftime("%Y%m%d"),
        "observed_weekday": started_at.strftime("%A"),
        "started_at": _iso(started_at),
        "finished_at": _iso(finished_at),
        "request_conditions": {
            "serial": True,
            "min_interval_s": args.min_interval,
            "api_requests": len(requests),
            "s3_requests": (1 if size_record else 0) + (1 if download_record and "error" not in download_record else 0),
            "credential_source": f"env:{API_KEY_ENV} 或 --env-file（值不记录）",
            "write_scope": "只读：无数据库、无 collection_log、无仓库文件改动",
            "presigned_host": urlsplit(download_urls.get(next(iter(download_urls)), BASE_URL)).netloc
            if download_urls
            else None,
        },
        "stopped_reason": stopped_reason,
        "requests": requests,
        "size_estimate": size_record,
        "download": download_record,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    assert api_key not in text, "凭据不得出现在输出中"
    print(text)
    if args.append_jsonl:
        print(append_ledger(Path(args.append_jsonl).expanduser(), payload, payload["observed_date"], args.force_append), file=sys.stderr)
    return 0 if stopped_reason is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
