"""海外收盘锚点固定白名单（issue #436，Spec #431 / ADR 0038）。

固定 23 只：4 指数 + 1 ETF + 18 个股。业务代码（`instrument_code`）恒为规范大写
代码；上游特定符号（新浪 `.sox`/`gb_$hxc`/`gb_sox` 等）只在
`qstock_cli.adapters.sina_overseas_adapter` 映射，不入业务键。

不纳入 `NDX`（与 `IXIC` 重叠），不用 ETF 替代 `SOX`；各标的历史深度以上游实际
返回为准（如 `ANT` 2026-11-19 起），不宣称自上市日起全量。
"""

# (instrument_code, asset_type)：顺序为规范顺序（CLI 缺省与输出沿用）。
OVERSEAS_INSTRUMENTS = (
    ("SOX", "index"),
    ("IXIC", "index"),
    ("SPX", "index"),
    ("HXC", "index"),
    ("IWM", "etf"),
    ("NVDA", "stock"),
    ("TSM", "stock"),
    ("ANT", "stock"),
    ("MU", "stock"),
    ("SPCX", "stock"),
    ("AAPL", "stock"),
    ("TSLA", "stock"),
    ("AMD", "stock"),
    ("AVGO", "stock"),
    ("AMZN", "stock"),
    ("META", "stock"),
    ("SNDK", "stock"),
    ("GOOGL", "stock"),
    ("MSFT", "stock"),
    ("WMT", "stock"),
    ("NFLX", "stock"),
    ("CRWV", "stock"),
    ("PLTR", "stock"),
)

OVERSEAS_ASSET_TYPES = dict(OVERSEAS_INSTRUMENTS)
OVERSEAS_CODES = tuple(code for code, _asset_type in OVERSEAS_INSTRUMENTS)

# 正文固定展示的 4 个锚点（MCP/报告消费口径；本票只定义白名单，读面归 T6/T7）。
OVERSEAS_ANCHOR_CODES = ("SOX", "IXIC", "NVDA", "HXC")
