"""申万官网 swsresearch.com 薄封装适配器（issue #118，spec #111）。

自研 stdlib urllib 薄封装，直调申万宏源研究官网前端 JSON API（免鉴权），
不用 akshare 申万系封装——akshare 的 index_hist_sw 丢弃 hike/markup
（涨跌额/涨跌幅），index_realtime_sw 按位置取列（脆）；且本仓库源码 seam
惯例是真实响应解析为纯函数 + 薄封装（同 tencent_adapter，issue #112）。

接口（docs/research/2026-10-20-sw-boards-mapping.md 实测）：
- /institute-sw/api/index_publish/current/?indextype=一级行业|二级行业
  分页 50/页：实时快照（收盘后末次快照即当日收盘截面），31 一级 + 124 二级。
- /institute-sw/api/index_publish/trend/?swindexcode=<code>&period=DAY
  单指数历史日线，raw 含 hike/markup。实测口径（2026-12-18，样本 801770/801010，
  串行 0.4s 间隔）：3,096 条、首日 2014-02-21 —— 2026-12-09 的 #223 工件曾拿到
  1999-12-30 起全历史，深度已收缩（原因待验证）；缺日 2026-12-02、2026-12-07
  （801010 另缺 12-04）；发布晚于 D+1 深夜（12-11 23:41 取 12-10 全空，12-18 可得）。
  见 docs/research/2026-12-18-sw-trend-upstream-depth-261.md。
- /institute-sw/api/index_analysis/index_analysis_report/
  按日区间 × 指数类型（DAY），每日分析报表 T+1（换手率/PE/PB/流通市值/股息率）。
- /swindex/pdf/SwClass2021/StockClassifyUse_stock.xls 成分分类文件直链
  （成分字典在线刷新源，含北交所归属）。

WAF 纪律（2026-10-24 实测）：裸请求（无浏览器 UA）被 Tengine 508 拒绝，
必须带 User-Agent/Accept/Referer 头；verify=False（官网证书链问题，
akshare 申万系调用同款处理）。限速缺省 0.4s/请求（≤2 req/s，调研建议）。
"""

import json
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request
from time import monotonic, sleep

from ._sw_board import (
    SW_LEVEL_INDEX_TYPES,
    check_sw_envelope,
    map_sw_analysis_rows,
    map_sw_board_list,
    map_sw_current_rows,
    map_sw_trend_rows,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind

log = logging.getLogger(__name__)

BASE_URL = "https://www.swsresearch.com"
CURRENT_URL = f"{BASE_URL}/institute-sw/api/index_publish/current/"
TREND_URL = f"{BASE_URL}/institute-sw/api/index_publish/trend/"
ANALYSIS_URL = f"{BASE_URL}/institute-sw/api/index_analysis/index_analysis_report/"
CLASS_FILE_URL = f"{BASE_URL}/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.swsresearch.com/institute_sw/allIndex/releasedIndex",
}
_CLASS_FILE_HEADERS = {
    **_HEADERS,
    "Referer": "https://www.swsresearch.com/institute_sw/allIndex/downloadCenter",
}
_PAGE_SIZE = 50
_MAX_PAGES = 20  # 124 二级/50 = 3 页；20 页为异常防呆上限
DEFAULT_REQUEST_INTERVAL_S = 0.4  # ≤2 req/s（调研建议，无 SLA web 接口限速纪律）

# 有界区间回补（issue #499/#501）：接口 GET ANALYSIS_URL（index_analysis_report/）。
# 实测（2026-12-31，spec #499 引用的只读探针，串行单请求、无并发；样本：2024 年
# 二级行业与单季 7,502 行窗口）：page_size=20000 返回 20,000 行；page_size=50000
# 一次返回 2024 全年二级 31,680 行；page_size=5000 时 page=1+2 精确衔接
# 5,000+2,502=7,502=count。连续约 18 次大页请求（含多次 ~10MB 下载、间隔 ~2s）
# 后出现 15s 读超时保护。故回补按季度窗口 + page_size=2000 压请求数、默认 2.0s
# 间隔（硬下限 1.5s）、超时/5xx 指数退避 5s/15s/45s 最多 3 次重试。
# 待验证：上游 TPS/并发上限、长期稳定节奏、超时保护的精确触发阈值与恢复时间。
RANGE_PAGE_SIZE = 2000
RANGE_MAX_PAGES = 50  # 单季二级约 8,000 行 ≈ 4 页；50 页为防呆上限
RANGE_REQUEST_INTERVAL_S = 2.0
MIN_RANGE_REQUEST_INTERVAL_S = 1.5
RANGE_RETRY_BACKOFF_S = (5.0, 15.0, 45.0)


def _retryable_error(exc: BaseException) -> bool:
    """超时/连接级故障与 HTTP 5xx 可重试；业务码/解析/4xx 不重试。"""
    if isinstance(exc, urllib.error.HTTPError):
        return 500 <= exc.code < 600
    return fetch_failure_kind(exc) == "connection"

# 官网证书链问题（akshare 申万系同款），verify=False 显式关闭校验
_SSL_CONTEXT = ssl.create_default_context()
_SSL_CONTEXT.check_hostname = False
_SSL_CONTEXT.verify_mode = ssl.CERT_NONE


class SwSResearchAdapter:
    """申万官网板块数据源：boards section 主承载（issue #118）。

    fetch_boards 为 BoardAdapter 协议方法（盘面 boards 段直接注入 fallback
    链）；申万专属方法（板块清单/历史/分析报表/分类文件）供调度 CLI
    （backfill --source sw / sw-boards / sw-dict / morning 估值 part）调用。
    """

    name = "swsresearch"

    def __init__(self, request_interval_s: float = DEFAULT_REQUEST_INTERVAL_S):
        self._interval = request_interval_s
        self._last_request_at = 0.0

    # ---------------------------------------------------------------- HTTP 薄层

    def _throttle(self) -> None:
        if self._interval <= 0:
            return
        wait = self._interval - (monotonic() - self._last_request_at)
        if wait > 0:
            sleep(wait)

    def _get_json(
        self,
        url: str,
        params: dict,
        context: str,
        *,
        retry_backoff_s: tuple[float, ...] = (),
    ) -> dict:
        qs = urllib.parse.urlencode(params)
        attempts = len(retry_backoff_s) + 1
        for attempt in range(attempts):
            req = urllib.request.Request(
                f"{url}?{qs}", headers=_HEADERS
            )
            self._throttle()
            try:
                with urllib.request.urlopen(
                    req, timeout=60, context=_SSL_CONTEXT
                ) as resp:
                    self._last_request_at = monotonic()
                    text = resp.read().decode("utf-8")
                break
            except Exception as e:
                self._last_request_at = monotonic()
                if attempt + 1 < attempts and _retryable_error(e):
                    sleep(retry_backoff_s[attempt])
                    continue
                raise FetchError(f"swsresearch {context} 抓取失败: {e}") from e
        try:
            payload = json.loads(text)
        except ValueError as e:
            raise FetchError(f"swsresearch {context} 响应非 JSON: {e}") from e
        try:
            check_sw_envelope(payload, context)
        except ValueError as e:
            raise FetchError(f"swsresearch {e}") from e
        return payload

    def _get_paged_results(
        self,
        url: str,
        params: dict,
        context: str,
        *,
        page_size: int = _PAGE_SIZE,
        max_pages: int = _MAX_PAGES,
        retry_backoff_s: tuple[float, ...] = (),
        require_complete: bool = False,
    ) -> list[dict]:
        """分页收集 current/analysis 结果（缺省 page_size=50，按 count 提前止）。

        require_complete=True（区间回补用）时，若分页结束仍未拿满响应 count
        （max_pages 护栏截断或中途空页）抛 FetchError，绝不静默落部分行。
        """
        results: list[dict] = []
        count = 0
        for page in range(1, max_pages + 1):
            payload = self._get_json(
                url,
                {**params, "page": page, "page_size": page_size},
                context,
                retry_backoff_s=retry_backoff_s,
            )
            data = payload["data"]
            if isinstance(data, list):  # 兼容个别端点直出列表
                results.extend(data)
                return results
            batch = data.get("results") or []
            results.extend(batch)
            count = data.get("count") or 0
            if len(results) >= count or not batch:
                break
        if require_complete and len(results) < count:
            raise FetchError(
                f"swsresearch {context} 分页不完整: 取得 {len(results)}/{count}"
                f"（page_size={page_size}, max_pages={max_pages}）"
            )
        return results

    # ---------------------------------------------------------------- BoardAdapter 协议（boards 段）

    def fetch_boards(self, trade_date: str) -> list[dict]:
        """申万一级+二级实时快照（收盘后调用即当日收盘截面）→ market_boards 行。"""
        return self._current_rows_by_level()

    # BoardAdapter 其余 section 申万不承载：显式拒绝（by-design unsupported，
    # 误用时单次即弃不重试）；本适配器只入 boards 段链（default_boards_adapters）
    def fetch_indices(self, trade_date: str) -> list[dict]:
        raise FetchError("swsresearch 不承载 indices section", kind="unsupported")

    def fetch_index_spot(self, index_code: str) -> list[dict]:
        raise FetchError("swsresearch 不承载指数补漏", kind="unsupported")

    def fetch_zt_pool(self, trade_date: str) -> list[dict]:
        raise FetchError("swsresearch 不承载 zt_pool section", kind="unsupported")

    def fetch_strong_stocks(self, trade_date: str) -> list[dict]:
        raise FetchError("swsresearch 不承载 strong_stocks section", kind="unsupported")

    def fetch_lhb(self, trade_date: str) -> dict:
        raise FetchError("swsresearch 不承载 lhb section", kind="unsupported")

    # ---------------------------------------------------------------- 申万专属能力（调度 CLI 用）

    def fetch_sw_board_list(self) -> list[dict]:
        """申万双级板块清单（回补/对拍目标集）：board_code/name/level。"""
        return map_sw_board_list(self._current_raw_by_level())

    def _current_raw_by_level(self) -> dict[int, list[dict]]:
        raw: dict[int, list[dict]] = {}
        for level, index_type in SW_LEVEL_INDEX_TYPES.items():
            raw[level] = self._get_paged_results(
                CURRENT_URL, {"indextype": index_type}, f"current(L{level})"
            )
        return raw

    def _current_rows_by_level(self) -> list[dict]:
        raw = self._current_raw_by_level()
        rows = []
        for level, records in raw.items():
            rows += map_sw_current_rows(records, level)
        return rows

    def fetch_sw_board_trend_rows(self, board: dict) -> list[dict]:
        """trend 未按日期过滤的全历史映射行（保留 bargaindate 无法解析为 trade_date=None 的行）。

        供 close 历史 boards 先对完整 trend 序列做 bargaindate 映射完整性证明，
        再筛取目标日行，避免客户端预过滤吞掉缺失日期行。节流/HTTP/信封校验复用 `_get_json`。
        """
        records = self._get_json(
            TREND_URL,
            {"swindexcode": board["board_code"], "period": "DAY"},
            f"trend({board['board_code']})",
        )["data"]
        return map_sw_trend_rows(
            records, board["level"], board["board_code"], board["board_name"]
        )

    def fetch_sw_board_history(
        self, board: dict, start: str, end: str
    ) -> list[dict]:
        """trend 指数全历史（1999 起，T+1），客户端过滤 [start, end] 闭区间。

        board: {"board_code", "board_name", "level"}。空区间返回 []（非错误）。
        """
        rows = self.fetch_sw_board_trend_rows(board)
        return [r for r in rows if r["trade_date"] and start <= r["trade_date"] <= end]

    def fetch_sw_board_analysis(
        self,
        start: str,
        end: str,
        *,
        page_size: int = _PAGE_SIZE,
        max_pages: int = _MAX_PAGES,
        retry_backoff_s: tuple[float, ...] = (),
        require_complete: bool = False,
    ) -> list[dict]:
        """每日分析报表（T+1）双级一把抓：start/end 为 yyyymmdd 闭区间。

        分页/重试参数缺省保持单日护栏（50×20、无重试）；区间回补由调用方
        传入 page_size=2000、max_pages=50、退避序列与 require_complete=True
        （issue #501）。
        """
        rows = []
        for level, index_type in SW_LEVEL_INDEX_TYPES.items():
            records = self._get_paged_results(
                ANALYSIS_URL,
                {
                    "index_type": index_type,
                    "start_date": f"{start[:4]}-{start[4:6]}-{start[6:]}",
                    "end_date": f"{end[:4]}-{end[4:6]}-{end[6:]}",
                    "type": "DAY",
                    "swindexcode": "all",
                },
                f"analysis(L{level})",
                page_size=page_size,
                max_pages=max_pages,
                retry_backoff_s=retry_backoff_s,
                require_complete=require_complete,
            )
            rows += map_sw_analysis_rows(records, level)
        return rows

    def fetch_sw_class_file(self, url: str = CLASS_FILE_URL) -> bytes:
        """申万分类 xls 直链下载（成分字典在线刷新源，含北交所归属）。"""
        req = urllib.request.Request(url, headers=_CLASS_FILE_HEADERS)
        self._throttle()
        try:
            with urllib.request.urlopen(
                req, timeout=60, context=_SSL_CONTEXT
            ) as resp:
                self._last_request_at = monotonic()
                return resp.read()
        except Exception as e:
            self._last_request_at = monotonic()
            raise FetchError(f"swsresearch 分类文件下载失败: {e}") from e
