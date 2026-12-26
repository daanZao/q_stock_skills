"""CLI 市场采集适配层：真实适配器与测试 fake 共用同一协议（见 base.py）。

协议、字段元组、错误与代码工具不自持再导出（#242 收敛）：契约在
`qstock_core.domain`，可选依赖懒加载与 socket 超时守卫在
`qstock_core.runtime.upstream`，基本面透传链在
`qstock_core.runtime.fundamentals`。本包只管 CLI 市场采集各面的默认链。
"""

from qstock_core.runtime.upstream import SOCKET_TIMEOUT_S  # noqa: F401 - 导入即装配全局 socket 超时

from .base import (
    AStockDailyAdapter,
    BoardAdapter,
    DailyAdapter,
    DataAdapter,
    IndexDailyAdapter,
    IndexMinute60Adapter,
    IndexSpotAdapter,
    LhbAdapter,
    ListAdapter,
    MinuteWeeklyAdapter,
    QfqDailyAdapter,
    QfqEventAdapter,
    SnapshotAdapter,
    SwBoardsAdapter,
)

__all__ = [
    "AStockDailyAdapter",
    "BoardAdapter",
    "DailyAdapter",
    "DataAdapter",
    "IndexDailyAdapter",
    "IndexMinute60Adapter",
    "IndexSpotAdapter",
    "LhbAdapter",
    "ListAdapter",
    "MinuteWeeklyAdapter",
    "QfqDailyAdapter",
    "QfqEventAdapter",
    "SnapshotAdapter",
    "SwBoardsAdapter",
    "default_adapters",
    "default_daily_adapters",
    "default_qfq_adapters",
    "default_qfq_event_adapters",
    "default_snapshot_adapters",
    "default_index_daily_adapters",
    "default_index_minute60_adapters",
    "default_index_spot_adapters",
    "default_lhb_adapters",
    "default_boards_adapters",
]


def default_adapters() -> list[ListAdapter]:
    """股票清单 fallback 链（issue #311，Spec #300 D2）：fuyao → akshare → baostock。

    主源为同花顺官方 fuyao `meta/tickers/list`（`FuyaoAdapter.fetch_stock_list`，
    `X-api-key` 与串行 0.5 秒/限流/网络两份退避预算复用 ADR 0024 的未验证缺省；
    #302 单次快照样本 5,587 条 1 请求取尽，集合与库内 5,583 差 7 新增/3 仅库内）。
    旧两源保留作**显式 fallback**（issue #311 Q1）：akshare 交易所官网源
    （`stock_info_a_code_name`，含北交所腿但 bse.cn WAF 可致整函数失败）→
    baostock（`query_stock_basic`，无 920xxx）。落到旧源**不静默**：
    `fetch_chain.fetch_stock_list_with_fallback` 的 note 与
    `stock_list_refresh.run_stock_list_refresh` 把「本次清单来自旧源、北交所覆盖
    口径不同」写进响应与台账 detail（`source` 仍如实记具体源名）。

    efinance 随东财链路整体退役（issue #121，spec #111 收口）；清单以外勿挂本链，
    各面专用链见下。本链只服务股票清单（init 清单 part / `stock-list` /
    `stock-list --check` 多源互证）。
    """
    from .akshare_adapter import AkshareAdapter
    from .baostock_adapter import BaostockAdapter
    from .fuyao_adapter import FuyaoAdapter

    return [FuyaoAdapter(), AkshareAdapter(), BaostockAdapter()]


def default_snapshot_adapters() -> list[SnapshotAdapter]:
    """全市场快照 fallback 链（issue #116，spec #111）：腾讯批量报价 →
    腾讯 rank 榜单 → 新浪直连。

    主源 qt.gtimg.cn 批量报价 18 字段全覆盖、含北交所、时间戳含日期可过 #78
    日期防线，需股票清单驱动（默认 akshare 交易所官网清单 → 库内兜底）；
    rank 榜单免清单但缺 OHLC/pre_close（涨跌家数口径改由 zdf 判定）；新浪
    直连绕过 akshare 封装（其丢弃 7 字段）。东财链路（akshare spot_em）退出
    快照。详见 docs/research/2026-10-20-snapshot-alternatives.md。
    """
    from .sina_adapter import SinaSnapshotAdapter
    from .tencent_adapter import TencentRankAdapter, TencentSnapshotAdapter

    return [TencentSnapshotAdapter(), TencentRankAdapter(), SinaSnapshotAdapter()]


def default_daily_adapters() -> list[DailyAdapter]:
    """raw 对拍源顺序（ADR 0010）：腾讯 → 新浪 → baostock，逐源直取。

    腾讯/新浪提供单票 raw 对拍；baostock 保留 tradestatus 权威停牌列与 turn
    换手率。对拍不按首个成功源停止，东财链路退出个股日线。
    """
    from .baostock_adapter import BaostockAdapter
    from .sina_adapter import SinaAdapter
    from .tencent_adapter import TencentAdapter

    return [TencentAdapter(), SinaAdapter(), BaostockAdapter()]


def default_qfq_adapters() -> list[QfqDailyAdapter]:
    from .baostock_adapter import BaostockAdapter

    return [BaostockAdapter()]


def default_qfq_event_adapters() -> list[QfqEventAdapter]:
    from .baostock_adapter import BaostockAdapter

    return [BaostockAdapter()]


def default_index_spot_adapters() -> list[IndexSpotAdapter]:
    """指数快照 fallback 链（issue #117，spec #111）：腾讯 → 新浪。

    腾讯 qt.gtimg.cn 批量报价为唯一覆盖量比（volume_ratio）的源，单请求 7 大
    指数一次取齐（含科创50）；新浪 hq.sinajs.cn 批量报价为备选（无量比，沪深
    成交量单位不一致已在映射层处理）。东财链路（akshare 沪深重要指数）随 #117 退出指数快照面；
    baostock 无指数快照接口（unsupported，不入链）。
    """
    from .sina_adapter import SinaAdapter
    from .tencent_adapter import TencentAdapter

    return [TencentAdapter(), SinaAdapter()]


def default_index_daily_adapters() -> list[IndexDailyAdapter]:
    """指数日线 fallback 链（issue #117，spec #111）：腾讯 → baostock。

    腾讯 K 线薄封装收盘后当晚含当日行（T+0）且覆盖科创50（000688，baostock
    实测返回 0 行）；baostock 保留为次晨权威复核与历史回溯底座（全历史、
    tradestatus/turn 列；无 000688）。两源经 index_daily.source 列并存对账。
    东财指数日线（akshare index_zh_a_hist）随本 ticket 退出；新浪指数日线
    无成交额列，不入链（人工备选，见 sina_adapter）。
    """
    from .baostock_adapter import BaostockAdapter
    from .tencent_adapter import TencentAdapter

    return [TencentAdapter(), BaostockAdapter()]


def default_index_minute60_adapters() -> list[IndexMinute60Adapter]:
    """指数 60 分钟线源链（Spec #431 T11，ADR 0039）：新浪主源 → 腾讯次选。

    新浪 `stock_zh_a_hist_min_sina(period=60, adjust="")` 覆盖 9 指数与
    20260101 起窗口，8/9 量额与 index_daily 对拍通过（399001 量额异常）。
    腾讯 `mkline m60` 仅在 Sina 失败/空/校验不通过时显式回退；无 amount
    字段，回退行 `amount=NULL`（ADR 0039）；东财末选待探针，未启用。
    """
    from .sina_adapter import SinaIndexMinute60Adapter
    from .tencent_adapter import TencentIndexMinute60Adapter

    return [SinaIndexMinute60Adapter(), TencentIndexMinute60Adapter()]


def default_lhb_adapters() -> list[LhbAdapter]:
    """lhb section 专用链：**同花顺官方 fuyao 主源（窗口内）+ 交易所官方（窗口外/席位明细）**
    （issue #313，D4，ADR 0027）。

    链上唯一成员是组合适配器 `FuyaoLhbAdapter`：按目标交易日做一年窗口判定——
    窗口内 `lhb_basic` 取 fuyao `dragon-tiger-list`（只 `range_days == 1`）、
    席位明细取交易所官方（深交所 ShowReport JSON + 上交所定宽文本 + 北交所
    bseinfo.net JSONP，见 lhb_exchange_adapter），窗口外整日交回交易所官方
    （窗口外不发 fuyao 请求，不降级不伪造）。营业部两榜（yyb）仍由
    `ExchangeLhbAdapter` 内部承载、**未变**（ADR 0023）；lhb_stock_statistic 由
    库内 lhb_basic 滚动自算（repository.recompute_lhb_statistic），不在链上。
    新浪互补校验（含 ggtj 统计窗口）为对拍通道（`qstock-scheduler lhb --check`，
    不落库），不入 fallback 链。其余 section 不走本链。
    """
    from .lhb_exchange_adapter import ExchangeLhbAdapter
    from .lhb_fuyao_adapter import FuyaoLhbAdapter

    return [FuyaoLhbAdapter(exchange=ExchangeLhbAdapter())]


def default_lhb_history_adapters(ths=None) -> list[LhbAdapter]:
    """历史回溯专用：窗口内 fuyao 主源、窗口外深圳同花顺主采 + 沪深北官方补缺。

    链上同样是 `FuyaoLhbAdapter`，但两处不同（#313/ADR 0027）：
    - `exchange` 保留历史链既有配置（`szse_primary=ths`，ADR 0016：一年窗口外
      的深市历史 basic 仍由同花顺历史页主采、失败才由深交所官方补缺；沪市/北交所
      只在显式 `--fallback ths` 时补 basic）；
    - `detail_exchange` 是**纯交易所官方**实例：窗口内的 `lhb_stock_detail` 席位
      明细只由交易所官方承载（fuyao 无逐席金额），不为窗口内日期产生同花顺网页请求。

    两个营业部榜（`lhb_yyb_capital`/`lhb_yyb_most`）只有当前快照语义、上游无
    日期参数，历史回溯与统计前置 staging 都不写（docs/lhb-source-cli.md「链序」），
    故历史链显式 `include_yyb=False`：不做无效上游请求，也不让 yyb 瞬时失败把
    staging/历史日判成 partial_error（#266）。单日 close / lhb --date 仍由
    `default_lhb_adapters()` 默认开启。
    """
    from .lhb_exchange_adapter import ExchangeLhbAdapter
    from .lhb_fuyao_adapter import FuyaoLhbAdapter
    from .lhb_ths_adapter import ThsLhbAdapter

    return [
        FuyaoLhbAdapter(
            exchange=ExchangeLhbAdapter(
                szse_primary=ths or ThsLhbAdapter(), include_yyb=False
            ),
            detail_exchange=ExchangeLhbAdapter(include_yyb=False),
        )
    ]


def default_boards_adapters() -> list[BoardAdapter]:
    """boards 行业段 fallback 链（issue #118，spec #111）：申万官网单源。

    申万一级（31）+二级（124）双级实时快照（收盘后末次快照即当日收盘截面）；
    东财 industry/concept 口径随剔东财退役（概念维度退役定稿见 #119，行业
    口径断代不混排）。申万故障时 daily-review 降级用库内自算
    query_sw_board_daily（spec 决策），故本链无第二承载源。
    """
    from .sw_adapter import SwSResearchAdapter

    return [SwSResearchAdapter()]
