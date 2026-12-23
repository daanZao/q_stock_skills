"""集合竞价快照的「采集池」构建（issue #340，Spec #309 簇 B 行 B1 续）。

池定义**只写一份**：`close` 的 `auction_snapshot` 段（每日批自动）与
`qstock-scheduler auction-snapshot --pool`（手工）共用本模块的
`compute_auction_pool`；`--codes` / `--all-market` 的既有语义不变。

**池 = 当日 `zt_pool` 三池（zt 涨停 / dt 跌停 / zb 炸板）∪ 当日成交额前 75**
（`qstock_core.read_model.repository.select_amount_rank`：`stock_daily_qfq` 当日
`amount` 降序、同额 `stock_code` 升序决胜、`amount IS NULL` 整行剔除；
**`stock_daily_raw` 未参与**，沿用 daily-review #294 §四「成交额前 75」口径）。
**不含指数**：2026-12-21 探针实测 `auction/snapshot` 对指数代码返回
`HTTP 200 code=3001 message='Target not found'`（`thscodes=000001.SH,399001.SZ,
000300.SH`）→ 按拍板降级不做（证据
`docs/research/2026-12-21-fuyao-interval-opportunity-probe.md`）。

**缺源策略（2026-12-21 grilling 拍板）**：按已有源建池照落，漏了哪些源记进
`missing_sources` 并在台账 `detail` / CLI 输出里披露；**只有全源无池**才由调用方
落 error——竞价快照不可回补，能落一点是一点。

**纯读**（两个源各一条 SELECT），不写库、不发上游请求；`codes` 按 `stock_code`
升序（确定性顺序 → 按 `thscodes ≤100` 分批可复现）。
"""

from qstock_core.domain.codes import market_of, normalize_stock_code
from qstock_core.domain.errors import FetchError
from qstock_core.read_model.repository import select_amount_rank

# 池来源标签（固定顺序；`composition` 与缺源披露均按此序）
AUCTION_POOL_SOURCES = ("zt_pool", "amount_top75")
# zt_pool 三池（涨停/跌停/炸板），Spec #309 D3
AUCTION_ZT_POOL_TYPES = ("zt", "dt", "zb")
# 最后一源「当日成交额前 75」——沿用 daily-review #294 §四口径
AUCTION_AMOUNT_TOP_N = 75

AUCTION_POOL_DISCLOSURE = (
    "竞价快照池 = 当日 zt_pool 三池（zt/dt/zb）∪ 当日成交额前 75"
    "（stock_daily_qfq amount 降序，select_amount_rank）；不含指数"
    "（auction/snapshot 对指数代码 3001 Target not found）；"
    "缺源按已有源建池照落并披露，全源无池才落 error"
)

# 缺源披露文案（source → 该源当日无行时给读者的解释）
_MISSING_SOURCE_NOTES = {
    "zt_pool": "当日 zt_pool 三池无行（当日未采集，或当日无涨停/跌停/炸板）",
    "amount_top75": (
        "当日 stock_daily_qfq 无 amount 非空行（当日未采集或未刷新）"
    ),
}


def code_to_thscode(stock_code: str) -> str:
    """6 位 `stock_code` → 上游 `thscode`（`600519.SH`）。

    北交所旧码先经 `normalize_stock_code` 归一到 920 新码；无法识别市场
    （如 900xxx 沪 B）→ `FetchError`（调用方跳过并计入 `unmapped`，不伪造后缀）。
    """
    code = normalize_stock_code(str(stock_code or "").strip())
    return f"{code}.{market_of(code).upper()}"


def compute_auction_pool(conn, pool_date: str) -> dict:
    """竞价快照采集池并集（**纯读**两个源）+ 组成与缺源披露。

    返回 `{"pool_date", "codes": [{stock_code, thscode, sources, amount_rank}],
    "composition": {来源: 该源唯一 code 数}, "union_size", "unmapped",
    "missing_sources": {来源: 缺源说明}, "disclosure"}`；`codes` 按
    `stock_code` 升序（确定性顺序）。映射不到 `thscode` 的 code 跳过并计入
    `unmapped`（不伪造）。两源口径见模块头注。
    """
    sources_by_code: dict[str, list[str]] = {}
    composition: dict[str, int] = {}
    unmapped: set[str] = set()

    def _collect(codes: list[str], label: str) -> None:
        unique = sorted({str(code) for code in codes if code})
        composition[label] = len(unique)
        for code in unique:
            try:
                code_to_thscode(code)
            except FetchError:
                unmapped.add(code)
                continue
            sources_by_code.setdefault(code, []).append(label)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT stock_code FROM zt_pool"
            " WHERE trade_date = %s AND pool_type = ANY(%s)",
            (pool_date, list(AUCTION_ZT_POOL_TYPES)),
        )
        _collect([row[0] for row in cur.fetchall()], "zt_pool")
    amount_rows = select_amount_rank(conn, pool_date, AUCTION_AMOUNT_TOP_N)
    amount_rank_by_code = {
        str(row["stock_code"]): index
        for index, row in enumerate(amount_rows, start=1)
    }
    _collect(list(amount_rank_by_code), "amount_top75")

    codes = [
        {
            "stock_code": code,
            "thscode": code_to_thscode(code),
            "sources": [label for label in AUCTION_POOL_SOURCES if label in sources_by_code[code]],
            "amount_rank": amount_rank_by_code.get(code),
        }
        for code in sorted(sources_by_code)
    ]
    missing_sources = {
        label: _MISSING_SOURCE_NOTES[label]
        for label in AUCTION_POOL_SOURCES
        if composition.get(label, 0) == 0
    }
    return {
        "pool_date": pool_date,
        "codes": codes,
        "composition": {label: composition.get(label, 0) for label in AUCTION_POOL_SOURCES},
        "union_size": len(codes),
        "unmapped": sorted(unmapped),
        "missing_sources": missing_sources,
        "disclosure": AUCTION_POOL_DISCLOSURE,
    }
