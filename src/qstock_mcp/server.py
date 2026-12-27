"""MCP server 入口：MCPServer（mcp 2.x 高层 API）+ stdio。

工具层只做薄包装：核心逻辑在 tools_* 模块，测试直接打核心层（接缝见 tests/）。
数据库连接在工具调用时按需建立，server 启动本身不依赖 PG 可达。
"""

from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

from qstock_core.runtime.baostock_lease import LeaseContext, use_lease_context
from qstock_core.runtime.db import MissingDsnError, get_dsn, use_dsn_env
from qstock_core.domain.output import error as _error

from qstock_core.runtime.baostock_lock import (
    baostock_lock as _core_baostock_lock,
    require_mcp_data_lease,
)

# MCP 专属租约标识（#242 从 core.runtime.baostock_lock 回迁入口侧）：锁文件里
# command/owner 记录的是本入口的调用方，不进共享核心的契约面。
MCP_COMMAND = "mcp:baostock_lock"
MCP_DEFAULT_OWNER = "qstock-mcp"


from qstock_core.runtime import fundamentals as _fundamentals
from qstock_core.read_model.amount_rank import query_amount_rank as _read_amount_rank
from qstock_core.read_model.financials import query_financials as _read_financials
from qstock_core.read_model.board import query_board_data as _read_board_data
from qstock_core.read_model.daily import query_daily_qfq as _read_daily_qfq
from qstock_core.read_model.indices import query_index_daily as _read_index_daily
from qstock_core.read_model.minute60 import (
    query_index_minute60 as _read_index_minute60,
    query_minute60_qfq as _read_minute60_qfq,
)
from qstock_core.read_model.mx_slots import (
    query_consensus_forecast as _read_consensus_forecast,
    query_stock_fund_flow as _read_stock_fund_flow,
)
from qstock_core.read_model.overseas import query_overseas_daily as _read_overseas_daily
from qstock_core.read_model.snapshot import query_snapshot as _read_snapshot
from qstock_core.read_model.sw_board import query_sw_board_daily as _read_sw_board_daily
from qstock_core.read_model.weekly import query_weekly_qfq as _read_weekly_qfq
from . import (
    tools_conclusions,
    tools_ledger,
    tools_mx,
)

SERVER_INSTRUCTIONS = (
    "baostock 使用进程实例租约：相关数据工具无当前 MCP 实例租约时返回 baostock_locked。"
    "agent 必须先询问用户是否尝试申请，得到确认后才调用 baostock_lock(action='acquire')；"
    "不得自动申请。成功后仅当前实例可用，完成后由当前实例 baostock_lock(action='release')。"
    "其他实例持锁时查看真实持有者并等待其 release；确认持有进程终止后才可 force。"
    "query_daily_qfq 仅纯读库内固定 qfq 口径，不触发上游、不需要租约；"
    "其他非 baostock 工具不受影响。"
)

mcp = MCPServer("qstock-mcp", instructions=SERVER_INSTRUCTIONS)
MCP_LEASE_CONTEXT = LeaseContext.create("mcp", "mcp:server")


def _run_baostock_tool(
    tool: str, params: dict, operation: Callable[[], dict]
) -> dict:
    with use_lease_context(MCP_LEASE_CONTEXT):
        locked = require_mcp_data_lease(tool, params)
        if locked is not None:
            return locked
        return operation()


MCP_DSN_ENV = "MCP_PG_DSN"


def _run_db_tool(
    tool: str, params: dict, operation: Callable[[], dict]
) -> dict:
    with use_dsn_env(MCP_DSN_ENV):
        try:
            get_dsn(MCP_DSN_ENV)
        except MissingDsnError as exc:
            return _error(tool, params, str(exc))
        return operation()


@mcp.tool()
def baostock_lock(
    action: str = "status",
    owner: str | None = None,
    reason: str | None = None,
    force: bool = False,
) -> dict:
    """管理当前 MCP 进程实例的 baostock 显式租约。

    agent 不得自动 acquire：无锁时先询问用户，得到确认后才可 action=acquire。
    acquire 成功后仅当前实例的数据工具可用；完成后由当前实例 action=release。
    其他实例仍活跃时不得 force；确认持有进程终止、锁已 stale 后才可 force=True。
    status 只读查看 entry/PID/instance_id/持有者/预算。正常 release 校验实例归属，
    并关闭当前进程已有的 BaostockApi 会话；锁操作不自动发起数据查询。
    """
    with use_lease_context(MCP_LEASE_CONTEXT):
        return _core_baostock_lock(
            action,
            owner=owner,
            reason=reason,
            force=force,
            command=MCP_COMMAND,
            default_owner=MCP_DEFAULT_OWNER,
        )


@mcp.tool()
def query_daily_qfq(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """纯读 stock_daily_qfq 固定前复权日线；无 adj/自愈。

    价格字符串保留 10 位，返回行级来源/锚日期和股票级全部 pending，即使 pending
    不在返回窗口内也不会丢失。factor_unverified 表示事件集尚未核验；
    reanchor_pending 表示事件日前历史尚未完成重锚；两种情况的当日及之后新行仍然有效。
    北交所、沪深 B 股等默认 Universe 外代码在无 opt-in qfq 行时返回
    empty_kind=outside_qfq_universe 和具体排除原因，不表示普通空数据或全市场失败；
    已有 opt-in qfq 行时正常查询。
    """
    return _run_db_tool(
        "query_daily_qfq",
        {"stock_code": stock_code, "days": days, "start": start, "end": end},
        lambda: _read_daily_qfq(
            stock_code, days=days, start=start, end=end
        ),
    )


@mcp.tool()
def query_amount_rank(trade_date: str, limit: int = 75) -> dict:
    """全市场按日成交额排行（纯读 stock_daily_qfq，不触发上游、不需要 baostock 租约）。

    trade_date 为单个交易日（yyyymmdd 或 yyyy-mm-dd），取该日 stock_daily_qfq 全市场
    截面的 amount 降序前 limit 行（limit 缺省 75、上限 500）；amount 为 NULL 的
    停牌/缺额行整行剔除，同额按 stock_code 升序决胜，使同日重排结果确定。
    每行返回 rank（1 起连续名次）/ stock_code / amount（万元，ADR 0006），
    响应回显 amount_unit、trade_date 与 count；#433 起另带 `details`（与 rows 同序的
    名称/收盘/涨跌幅/极值）与 `market_summary`（当日 stock_daily_qfq 全市场排除北交所的
    涨跌平/无涨跌幅家数、等权收益、成交额合计聚合，附 pending/混合隔离披露，供复盘
    广度/量能主口径）。并列名次不展开：第 limit 名并列时按 limit 截断（需要展开并列由
    调用方放大 limit 完成）。空结果 count:0 非错误。
    """
    return _run_db_tool(
        "query_amount_rank",
        {"trade_date": trade_date, "limit": limit},
        lambda: _read_amount_rank(trade_date, limit),
    )


@mcp.tool()
def query_financials(
    stock_code: str,
    statement: str = "all",
    as_of_date: str | None = None,
    limit: int = 8,
) -> dict:
    """三大财务报表只读查询（纯读，不触发上游、不需要 baostock 租约）。

    只读 `income_statement` / `balance_sheet` / `cash_flow_statement`；stock_code 为
    6 位 A 股代码（映射同花顺 thscode，如 600519→600519.SH）；statement 可选
    income / balance / cash_flow / all（缺省 all）；as_of_date（yyyymmdd 或
    yyyy-mm-dd，可选）按法定披露截止日保守 PIT 过滤并显式声明 report_date_ms 不可信、
    不作时点判据；limit 为每个序列返回的最近期数（缺省 8、上限 40）。
    quarterly 为年累计差分出的 Q1–Q3 单季（Q1 取原值、Q2=H1−Q1、Q3=Q3累计−H1；
    资产负债表为时点值不做差分）；annual 取 FY 并去重（20251231 两类型同值并存时
    保留 annual 行）。金额列为万元（ADR 0006），basic_eps 为元/股不套万元；上游 null
    保持 null 不补零（银行缺失科目不补零）。缺行/缺季返回空字段并在 data_gaps 披露，
    不伪造。空结果 count:0 非错误。数据库连接只经 MCP_PG_DSN（缺失返回统一配置错误）。
    """
    return _run_db_tool(
        "query_financials",
        {
            "stock_code": stock_code,
            "statement": statement,
            "as_of_date": as_of_date,
            "limit": limit,
        },
        lambda: _read_financials(
            stock_code,
            statement=statement,
            as_of_date=as_of_date,
            limit=limit,
        ),
    )


@mcp.tool()
def query_overseas_daily(
    codes: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 200,
) -> dict:
    """海外收盘锚点 `overseas_daily` 只读查询（纯读库内，不触发上游、不需要 baostock 租约）。

    只读固定 23 只美股白名单（4 指数 `SOX`/`IXIC`/`SPX`/`HXC` + 1 ETF `IWM` +
    18 个股）的正式收盘原始事实：`codes` 缺省全部 23 只；传非白名单代码或空列表
    返回统一参数错误（不静默过滤）；大小写不敏感规范为大写。`start_date`/`end_date`
    为闭区间（yyyymmdd 或 yyyy-mm-dd，可选）；`limit` 缺省 200、上限 1000，取最近
    limit 行后按 `instrument_code, trade_date` 升序返回原始行：`instrument_code`/
    `asset_type`/`trade_date`（美股交易日 `yyyymmdd`）/`open`/`high`/`low`/`close`
    （不复权原始价：美元或点位）/`pre_close`/`change_percent`（百分点）/`volume`
    （股）/`amount`（**万美元**：上游美元成交额 ÷10000，不换算人民币）/
    `quote_time`（报价行实际收盘时间 UTC ISO；日 K 回补行 null）/`source`/
    `fetch_method`（`quote`/`daily_k`）/`fetched_at`。指数行 `volume`/`amount`
    恒 null；`daily_k` 行 `pre_close`/`change_percent`/`quote_time` 恒 null
    （不以相邻不复权收盘硬算）。

    日期元信息（保守披露）：`latest_trade_date` 为本次范围内库内最新美股交易日
    （无行 null）；`is_latest_expected` 为三态（true=按周末/工作日 16:00 ET 常规
    收盘或库内当日行确认；false=库内存在更晚交易日行的正证据；null=待确认）；
    `lag_note` 说明时点/滞后/是否可能与休市或提前收盘有关。官方美股节假日与
    提前收盘日历未完整接入（待验证），不硬编码猜测日期；`null`/旧行绝不当作
    已确认的「昨夜新收盘」；`date_basis` 回显判定依据。空结果 `count:0` 非错误。
    只读：数据库连接只经 `MCP_PG_DSN`（缺失返回统一配置错误，不回退 `PG_DSN`），
    不执行 `ensure_schema`/任何 DDL 或写入，不提供写入口，不触发上游采集。
    """
    return _run_db_tool(
        "query_overseas_daily",
        {
            "codes": codes,
            "start_date": start_date,
            "end_date": end_date,
            "limit": limit,
        },
        lambda: _read_overseas_daily(
            codes,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        ),
    )


@mcp.tool()
def query_consensus_forecast(
    stock_code: str | None = None,
    as_of_date: str | None = None,
    target_fiscal_year: int | None = None,
    limit: int = 200,
) -> dict:
    """妙想窄池机构一致预期 `consensus_forecast` 只读查询（纯读库内，不触发 MX/上游、不需要 baostock 租约）。

    只读 `consensus_forecast` 表（妙想 mx-data 窄池规格化落库事实；非预测因子/非核心，
    缺失只披露不阻断复盘就绪）。参数：`stock_code` 可选 6 位 A 股代码（规范化/校验同
    `query_financials`，非法错误不连库）；`as_of_date` 可选 `yyyymmdd`/`yyyy-mm-dd`
    （严格该日过滤）。**缺省（不传 `as_of_date`）每只股票只返回库内最新 `as_of_date`
    的行**（同一 as_of 的各 `target_fiscal_year` 行全部返回，不退回更旧 as_of 补行）；
    `target_fiscal_year` 可选正整数过滤预测年度；`limit` 缺省 200、上限 1000，行序固定
    `stock_code, as_of_date, target_fiscal_year` 升序后截断。行含 `stock_code`/
    `as_of_date`/`target_fiscal_year`/`net_profit_forecast_wan`（**万元**，ADR 0006）/
    `yoy_pct`（百分数值原值，不除以 100）/`fetched_at`（UTC ISO）/`query_version`。
    空结果 `count:0` 非错误。历史 as-of 序列仅上线后自造，非 PIT、不回填。只读：
    数据库连接只经 `MCP_PG_DSN`（缺失返回统一配置错误，不回退 `PG_DSN`），不写库、
    不执行 `ensure_schema`/DDL、不提供写入口、不触发 MX/上游采集。
    """
    return _run_db_tool(
        "query_consensus_forecast",
        {
            "stock_code": stock_code,
            "as_of_date": as_of_date,
            "target_fiscal_year": target_fiscal_year,
            "limit": limit,
        },
        lambda: _read_consensus_forecast(
            stock_code,
            as_of_date=as_of_date,
            target_fiscal_year=target_fiscal_year,
            limit=limit,
        ),
    )


@mcp.tool()
def query_stock_fund_flow(
    trade_date: str | None = None,
    stock_code: str | None = None,
    limit: int = 200,
) -> dict:
    """妙想窄池个股主力资金流 `stock_fund_flow` 只读查询（纯读库内，不触发 MX/上游、不需要 baostock 租约）。

    只读 `stock_fund_flow` 表（妙想 mx-data 窄池规格化落库的当日截面事实；非预测因子/
    非核心，缺失只披露不阻断复盘就绪）。参数：`trade_date` 可选 `yyyymmdd`/
    `yyyy-mm-dd`，**缺省取库内最新交易日截面**（只返回该单日行，绝不混日期）；缺日或
    空结果 `count:0` 非错误；`stock_code` 可选 6 位 A 股代码（规范化/校验同
    `query_financials`，非法错误不连库）；`limit` 缺省 200、上限 1000，行序固定
    `trade_date, stock_code` 升序后截断。行含 `trade_date`/`stock_code`/
    `main_net_inflow_wan`/`super_large_net_inflow_wan`（**万元**，ADR 0006）/
    `as_of_ts`（上游实时块分钟戳 UTC ISO）/`reason`（固定顺序逗号连接词表
    `new_in,new_in_streak,vol_surge,gain_top5,loss_top5`）/`fetched_at`（UTC ISO）。
    只读：数据库连接只经 `MCP_PG_DSN`（缺失返回统一配置错误，不回退 `PG_DSN`），
    不写库、不执行 `ensure_schema`/DDL、不提供写入口、不触发 MX/上游采集。
    """
    return _run_db_tool(
        "query_stock_fund_flow",
        {
            "trade_date": trade_date,
            "stock_code": stock_code,
            "limit": limit,
        },
        lambda: _read_stock_fund_flow(
            trade_date,
            stock_code=stock_code,
            limit=limit,
        ),
    )


@mcp.tool()
def query_sw_board_daily(
    trade_date: str | None = None,
    level: int = 1,
    industry_code: str | None = None,
) -> dict:
    """申万板块研究/诊断查询（纯读不补抓）：当日以 point-in-time 成分 × stock_daily_qfq 非价格字段自算。

    sw_amount_weighted 与官网指数的对齐尚未证明，不作为 current 缺失降级或正式报告数据源；
    恢复正式消费须 #228 对齐研究和新的明确决策。输出成交额加权涨跌幅、涨/跌/平家数、
    成交额（万元）、成分覆盖和 pending/混合隔离披露，每行携带 basis="sw_amount_weighted"。
    历史只披露 market_boards 官网 trend 覆盖，不生成或拼接本地自算历史序列。
    trade_date 缺省取 qfq 最新交易日；level 1=一级 / 2=二级；industry_code 支持
    2/4 位前缀或 6 位完整码。空结果 count:0 非错误。
    """
    return _run_db_tool(
        "query_sw_board_daily",
        {"trade_date": trade_date, "level": level, "industry_code": industry_code},
        lambda: _read_sw_board_daily(
            trade_date, level, industry_code
        ),
    )


@mcp.tool()
def query_index_daily(
    index_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int = 120,
) -> dict:
    """库内主要指数历史日线查询（纯读，不触发补抓）：按日期范围过滤，按 trade_date 升序返回最近 limit 行（缺省 120）。

    index_code 限 9 个主要指数：000001(上证指数)/399001(深证成指)/399006(创业板指)/
    000300(沪深300)/000016(上证50)/000905(中证500)/000688(科创50)/
    000852(中证1000)/000680(科创综指)，数据由
    qstock-scheduler init 轻量初始化写入全历史。start/end 为闭区间（yyyymmdd 或
    yyyy-mm-dd），缺省不限；空结果返回 count:0（非错误）。
    """
    return _run_db_tool(
        "query_index_daily",
        {
            "index_code": index_code,
            "start": start,
            "end": end,
            "limit": limit,
        },
        lambda: _read_index_daily(
            index_code, start=start, end=end, limit=limit
        ),
    )


@mcp.tool()
def query_index_minute60(
    index_code: str,
    trade_date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 200,
) -> dict:
    """指数 60 分钟线只读查询（纯读 index_minute60；不触发上游/不占 baostock 租约）。

    9 大指数白名单 index_code（000001/399001/399006/000300/000016/000905/000688/
    000852/000680）；trade_date 可选单日（yyyymmdd/yyyy-mm-dd），start/end 可选闭区间；
    limit 缺省 200、上限 1000，按 trade_date/bar_time 升序返回最近 limit 根。
    行含 index_code/trade_date/bar_time（规范 17 位 YYYYMMDDHHMMSSsss，bar 收盘时刻）/
    open/high/low/close/volume（股）/amount（万元；Tencent 回退行可为 null）/source。
    响应含 readiness（与 metadata 同内容）：ready/applicable/in_window/window_start
    （20260101 起，窗口外 applicable=false）、target_days、逐日 bar_count/expected_bars=4/
    bar_times/missing_bar_times/issues、missing_days/incomplete_days/amount_missing_days。
    指数每交易日恒 4 根标准时刻 10:30/11:30/14:00/15:00（无停牌豁免）；
    Tencent 回退行 amount=null 显式披露；空结果 count:0 非错误。
    只读：数据库连接只经 MCP_PG_DSN（缺失返回统一配置错误），不写库、不执行
    ensure_schema/DDL、不触发上游采集。60m 指标仅描述性/探索性，不作预测或买点。
    """
    return _run_db_tool(
        "query_index_minute60",
        {
            "index_code": index_code,
            "trade_date": trade_date,
            "start": start,
            "end": end,
            "limit": limit,
        },
        lambda: _read_index_minute60(
            index_code,
            trade_date=trade_date,
            start=start,
            end=end,
            limit=limit,
        ),
    )


@mcp.tool()
def query_minute60_qfq(
    stock_code: str | None = None,
    aggregate: str | None = None,
    trade_date: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 200,
) -> dict:
    """个股 60 分钟前复权线只读查询（纯读 stock_minute60_qfq；不触发上游/租约）。

    两种互斥模式须二选一：
    - 逐股行模式：传 stock_code（6 位 A 股代码），可选 trade_date/start/end，limit 缺省
      200/上限 1000；返回 stock_minute60_qfq 行（价格为 10 位小数字符串，amount 万元）
      与 readiness/metadata（逐日 bar 数/期望 4 根/缺时刻/缺日、pending 标记、
      suspended_no_row_days 停牌豁免）。有 bar 交易日须恰 4 根标准时刻且 Σ4 volume
      对日线 qfq 在 0.1%+1 手容差内；存在 adjustment_status pending 不判就绪。
    - `aggregate="market"` 服务端全市场聚合模式（不传 stock_code）：按 trade_date
      （缺省库内最新）对全市场 stock_minute60_qfq（剔北交所）计算覆盖/就绪与六项指标
      聚合口径（first_hour_return / return_1030_1130 / return_1130_1400 /
      return_1400_1500 / tail_volume_ratio 含对比自身前 20 日均值 / close_clv 取自
      日线），**不返回全市场分钟原始行**；核心门槛 95% 为工程阈值、待验证。
      60m 指标为描述性/探索性（口径未验证），不得用于预测次日涨跌或排序/买点。
    只读：数据库连接只经 MCP_PG_DSN（缺失返回统一配置错误），不写库、不执行 DDL、
    不触发上游采集；空结果 count:0 非错误。
    """
    return _run_db_tool(
        "query_minute60_qfq",
        {
            "stock_code": stock_code,
            "aggregate": aggregate,
            "trade_date": trade_date,
            "start": start,
            "end": end,
            "limit": limit,
        },
        lambda: _read_minute60_qfq(
            stock_code,
            aggregate=aggregate,
            trade_date=trade_date,
            start=start,
            end=end,
            limit=limit,
        ),
    )


@mcp.tool()
def query_weekly_qfq(
    stock_code: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 260,
    aggregate: str | None = None,
) -> dict:
    """周线只读查询（纯读 stock_weekly_qfq，不触发上游、不需要 baostock 租约）。

    两种互斥模式（须二选一）：
    - 逐股行模式：传 stock_code（6 位 A 股代码），按 start/end 闭区间（yyyymmdd 或
      yyyy-mm-dd，可选）返回该股周线行，trade_date 升序、最近 limit 行（缺省 260、
      上限 1000），价格 10 位小数字符串，amount 万元（ADR 0006）；缺周不插值、不生成
      占位行。
    - `aggregate="breadth"` 服务端聚合模式（不传 stock_code）：按规范周末日（ISO 周
      内行数 ≥ 1000 的最后一个交易日）过滤后返回全市场周线广度（涨/跌/平/缺失家数、
      up_ratio、等权平均周涨跌幅）与全历史分位（percent_rank 在全部规范周上计算）、
      样本数、覆盖与排除周信息，**不返回原始行**（避免拉全市场数百万行）。缺周不插值。
    空结果 count:0 非错误。数据库连接只经 MCP_PG_DSN（缺失返回统一配置错误）。
    """
    return _run_db_tool(
        "query_weekly_qfq",
        {
            "stock_code": stock_code,
            "start": start,
            "end": end,
            "limit": limit,
            "aggregate": aggregate,
        },
        lambda: _read_weekly_qfq(
            stock_code,
            start=start,
            end=end,
            limit=limit,
            aggregate=aggregate,
        ),
    )


@mcp.tool()
def query_snapshot(
    trade_date: str | None = None,
    stock_code: str | None = None,
    aggregate: str | None = None,
    order_by: str | None = None,
    order: str = "desc",
    limit: int | None = None,
) -> dict:
    """库内快照查询：按日期/代码过滤；日期缺省取库内最新交易日。日期格式 yyyymmdd 或 yyyy-mm-dd。

    aggregate（逗号分隔，可选 breadth,amount）为服务端聚合模式：返回上涨/下跌/平盘
    家数（最新价 vs 昨收判定，含沪/深/北分市场口径；最新价或昨收为 NULL 的停牌行
    计入 no_price 桶，up+down+flat+no_price = 过滤后总行数）与两市成交额合计（万元，
    ADR 0006 口径），不返回行；环比由调用方对当日/前一日各调一次完成。order_by
    （快照列名，如 amount）+ limit=N 为服务端排序取前 N（order asc/desc，缺省 desc），
    行字段与整表查询一致（不裁剪列）；order_by 必须配 limit，单独 limit 按 stock_code
    升序截断。不提供通用 offset 分页。不传新参数时行为与整表查询一致。
    """
    params: dict = {"trade_date": trade_date, "stock_code": stock_code}
    if aggregate is not None:
        params["aggregate"] = aggregate
    if order_by is not None:
        params["order_by"] = order_by
        params["order"] = order
    if limit is not None:
        params["limit"] = limit
    return _run_db_tool(
        "query_snapshot",
        params,
        lambda: _read_snapshot(
            trade_date, stock_code, aggregate, order_by, order, limit
        ),
    )


@mcp.tool()
def query_board_data(
    table: str, trade_date: str | None = None, code: str | None = None
) -> dict:
    """库内盘面/成分数据查询：按表/日期/代码过滤；日期缺省取该表库内最新日期。

    table 可选：market_indices/market_boards/sw_board_valuation/zt_pool/auction_snapshot/
    auction_opportunity/strong_stocks/lhb_basic/lhb_stock_detail/lhb_stock_statistic/
    lhb_yyb_capital/lhb_yyb_most/sw_industry_class。code 为各表业务代码（指数代码/
    板块名称/股票代码/营业部名称）；auction_snapshot 与 auction_opportunity 的 code 是
    带交易所后缀的 thscode（如 600519.SH），auction_opportunity 为集合竞价个股机会
    （warn_type/warn_name/grade/explain 逐字落库、不二次分类；与严重异动 abnormal_monitor
    不是同一件事，该表不在本查询面）。auction_snapshot 返回集合竞价快照列（竞价价格/
    量/额、未匹配量、竞价换手率、量比、昨收/今开/最新价、流通市值），写方是
    `qstock-scheduler close` / `auction-snapshot`（只读面，不改工具数）。
    sw_industry_class 为申万成分字典（只读 'sw' 体系）：trade_date 为
    point-in-time 生效日上限（effective_date <= trade_date 取每股最新归属，缺省取字典
    最新生效日），code 为 stock_code；返回 stock_code/board_code/effective_date 与一级
    （行业码前 2 位）二级（前 4 位）行业代码/名称，名称取自 sw_industry_meta，缺码为
    null；字典无该股归属时不出行（归属未确认，非错误）。返回体量超 50KB 从末尾截断并
    带 truncated 标记。
    """
    return _run_db_tool(
        "query_board_data",
        {"table": table, "trade_date": trade_date, "code": code},
        lambda: _read_board_data(table, trade_date, code),
    )


@mcp.tool()
def query_collection_log(
    trade_date: str | None = None,
    section: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> dict:
    """采集台账查询（统一查询能力面）：按日期/section/状态过滤采集历史，按完成时间倒序返回。

    一切写库路径（fetch/init/调度/手动补抓）每次执行落一条台账（issue #77，
    spec #71/W4）：status 三态 ok/empty/error 与 error_kind 同 ADR 0007 词汇；
    无台账行 = 未采集，empty = 上游确认无数据，error = 采集失败（detail 含逐源
    明细摘要）。trade_date: yyyymmdd 或 yyyy-mm-dd；section 如 boards/zt_pool/
    stock_daily_raw/market_snapshot；limit 缺省 100、上限 500。空结果 count:0 非错误。
    """
    return _run_db_tool(
        "query_collection_log",
        {
            "trade_date": trade_date,
            "section": section,
            "status": status,
            "limit": limit,
        },
        lambda: tools_ledger.query_collection_log(
            trade_date, section, status, limit
        ),
    )


@mcp.tool()
def get_fundamentals(stock_code: str) -> dict:
    """基本面数据透传（proxy 能力面）：按个股代码返回上游原始数据（财务指标、估值等），不规格化、不落库。

    输出自描述 JSON：data 为 {section: 原始记录}（字段名保留上游），source 为实际
    数据源（akshare → baostock fallback，issue #115）；全失败返回 status:"error"
    与各源错误，绝不伪造数据。stock_code: 6 位 A 股代码（如 600519）。
    无当前 MCP 实例租约时返回 baostock_locked；agent 须先获得用户确认再 acquire，完成后由持有实例显式 release。
    """
    return _run_baostock_tool(
        "get_fundamentals",
        {"stock_code": stock_code},
        lambda: _fundamentals.get_fundamentals(stock_code),
    )


@mcp.tool()
def mx_query(tool_query: str) -> dict:
    """妙想 mx-data 透传（proxy 能力面）：把自然语言问句原样发给 mx-data，返回上游原始 JSON（data 为完整响应 body），不规格化、不落库、不进 fallback 链。

    需要环境变量 MX_APIKEY（妙想开放平台 apikey），未配置返回 status:"error" 与
    明确原因。本地每日配额：默认上限 500 次/日（MX_DAILY_LIMIT 通用覆盖，
    MX_DAILY_LIMIT_MX_DATA 单 skill 覆盖），按日自动重置，持久化于
    ~/.qstock-mcp/quota.json（MX_QUOTA_FILE 覆盖）；触顶时不调上游直接报错。
    每次响应回显 quota:{skill,used,limit}；上游业务码非 0（100 参数错误 /
    113 配额上限 / 114 密钥无效）走统一 error 契约，绝不伪造数据。
    """
    return tools_mx.mx_query(tool_query)


@mcp.tool()
def mx_search(
    query: str, subject_type: str = "market", subject_code: str = "_market"
) -> dict:
    """妙想 mx-search 资讯搜索并落库（proxy 能力面）：搜索新闻/公告/研报等资讯，按 news_code 去重后写入 news_items 表（业务键 (news_code, subject_type, subject_code)，重复调用幂等 upsert，报告 inserted/updated/skipped 计数）。

    需要环境变量 MX_APIKEY 与 MCP_PG_DSN，未配置返回 status:"error" 与明确原因。
    subject 缺省大盘级（market/_market）；个股资讯传 subject_type="stock" +
    subject_code=6 位代码，同一资讯可挂多个 subject。本地每日配额独立于
    mx_query：默认上限 500 次/日（MX_DAILY_LIMIT 通用覆盖，
    MX_DAILY_LIMIT_MX_SEARCH 单 skill 覆盖），触顶不调上游；每次响应回显
    quota:{skill,used,limit}；上游业务码非 0 走统一 error 契约，绝不伪造数据。
    """
    return _run_db_tool(
        "mx_search",
        {
            "query": query,
            "subject_type": subject_type,
            "subject_code": subject_code,
        },
        lambda: tools_mx.mx_search(
            query, subject_type=subject_type, subject_code=subject_code
        ),
    )


@mcp.tool()
def query_news(
    subject_type: str | None = None,
    subject_code: str | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 20,
) -> dict:
    """库内资讯查询（统一查询能力面）：按 subject + 发布时间范围读 news_items 已沉淀资讯，按资讯发布时间倒序返回，limit 限量（默认 20）。

    纯读：不调上游、不计配额。subject_type/subject_code 缺省不过滤（全 subject）；
    个股传 subject_type="stock" + subject_code=6 位代码，大盘级为 market/_market。
    start/end 为闭区间（yyyymmdd 或 yyyy-mm-dd，按东八区整日计），缺省不限。
    空结果返回 count:0（非错误）。
    """
    return _run_db_tool(
        "query_news",
        {
            "subject_type": subject_type,
            "subject_code": subject_code,
            "start": start,
            "end": end,
            "limit": limit,
        },
        lambda: tools_mx.query_news(
            subject_type=subject_type,
            subject_code=subject_code,
            start=start,
            end=end,
            limit=limit,
        ),
    )


@mcp.tool()
def save_conclusion(
    subject_type: str,
    subject_code: str,
    trade_date: str,
    conclusion_type: str,
    payload: Any,
) -> dict:
    """写入一条分析结论：业务唯一键 (subject_type, subject_code, trade_date, conclusion_type)，同键重复写入为 upsert（outcome 报告 inserted/updated）。

    payload 为任意 JSON，结构由写入方 skill 自行约定，server 不校验。
    subject_type: market | stock；market 级结论 subject_code 用 '_market'。
    trade_date: yyyymmdd 或 yyyy-mm-dd；conclusion_type 如 daily_review.close / sepa.stage。
    """
    return _run_db_tool(
        "save_conclusion",
        {
            "subject_type": subject_type,
            "subject_code": subject_code,
            "trade_date": trade_date,
            "conclusion_type": conclusion_type,
        },
        lambda: tools_conclusions.save_conclusion(
            subject_type, subject_code, trade_date, conclusion_type, payload
        ),
    )


@mcp.tool()
def query_conclusions(
    subject_type: str | None = None,
    subject_code: str | None = None,
    trade_date: str | None = None,
    conclusion_type: str | None = None,
) -> dict:
    """库内结论查询：按 subject_type / subject_code / trade_date / conclusion_type 任意组合过滤，全部缺省返回全表。日期格式 yyyymmdd 或 yyyy-mm-dd。"""
    return _run_db_tool(
        "query_conclusions",
        {
            "subject_type": subject_type,
            "subject_code": subject_code,
            "trade_date": trade_date,
            "conclusion_type": conclusion_type,
        },
        lambda: tools_conclusions.query_conclusions(
            subject_type, subject_code, trade_date, conclusion_type
        ),
    )


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
