"""MCP server 入口：MCPServer（mcp 2.x 高层 API）+ stdio。

工具层只做薄包装：核心逻辑在 tools_* 模块，测试直接打核心层（接缝见 tests/）。
数据库连接在工具调用时按需建立，server 启动本身不依赖 PG 可达。
"""

from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

from .baostock_lease import LeaseContext, use_lease_context

from . import (
    tools_baostock,
    tools_board,
    tools_conclusions,
    tools_daily,
    tools_fundamentals,
    tools_init,
    tools_ledger,
    tools_mx,
    tools_snapshot,
    tools_sw_board,
)

SERVER_INSTRUCTIONS = (
    "baostock 使用进程实例租约：相关数据工具无当前 MCP 实例租约时返回 baostock_locked。"
    "agent 必须先询问用户是否尝试申请，得到确认后才调用 baostock_lock(action='acquire')；"
    "不得自动申请。成功后仅当前实例可用，完成后由当前实例 baostock_lock(action='release')。"
    "其他实例持锁时查看真实持有者并等待其 release；确认持有进程终止后才可 force。"
    "query_daily 可触发自愈，不豁免租约；query_daily_qfq/query_daily_raw 仅纯读库内固定口径，"
    "不触发上游、不需要租约；其他非 baostock 工具不受影响。"
)

mcp = MCPServer("qstock-mcp", instructions=SERVER_INSTRUCTIONS)
MCP_LEASE_CONTEXT = LeaseContext.create("mcp", "mcp:server")


def _run_baostock_tool(
    tool: str, params: dict, operation: Callable[[], dict]
) -> dict:
    with use_lease_context(MCP_LEASE_CONTEXT):
        locked = tools_baostock.require_mcp_data_lease(tool, params)
        if locked is not None:
            return locked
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
        return tools_baostock.baostock_lock(
            action,
            owner=owner,
            reason=reason,
            force=force,
            command=tools_baostock.MCP_COMMAND,
            default_owner=tools_baostock.MCP_DEFAULT_OWNER,
        )


@mcp.tool()
def init_database(backfill_history: bool = False) -> dict:
    """初始化数据库：幂等建表 + 轻量初始化数据（股票清单、全市场快照、主要指数日线），各部分独立成败报告；重复调用幂等（无重复行）。

    backfill_history=True 追加全市场 raw + 累计 B 回溯与派生重建（重操作，显式开启，
    绝非默认；从 QSTOCK_ADJ_WINDOW_START 起按日采集，断点、失败与产物在 parts.backfill 报告）。
    无当前 MCP 实例租约时返回 baostock_locked；agent 须先获得用户确认再 acquire，完成后由持有实例显式 release。
    """
    return _run_baostock_tool(
        "init_database",
        {"backfill_history": backfill_history},
        lambda: tools_init.init_database(backfill_history),
    )


@mcp.tool()
def fetch_daily(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    adj: str = "qfq",
) -> dict:
    """采集单票 raw + 累计 B 并重建 hfq/state：baostock 优先，默认只补头尾缺口与缺失因子证据。

    stock_code 为 6 位 A 股代码；days 与 start/end 二选一；日期格式 yyyymmdd 或 yyyy-mm-dd。
    adj 仅为兼容保留并回显，写库口径恒为 raw+B，不直接写 qfq；替代源 raw 保持 partial。
    无当前 MCP 实例租约时返回 baostock_locked；agent 须先获得用户确认再 acquire，完成后由持有实例显式 release。
    """
    return _run_baostock_tool(
        "fetch_daily",
        {"stock_code": stock_code, "days": days, "start": start, "end": end, "adj": adj},
        lambda: tools_daily.fetch_daily(
            stock_code, days=days, start=start, end=end, adj=adj
        ),
    )


@mcp.tool()
def query_daily(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
    adj: str = "qfq",
) -> dict:
    """查询个股日线，参数同 fetch_daily；行含 price_basis，顶层含 adjust 覆盖状态。

    缺省 legacy 路径保留头尾自愈；QSTOCK_PRICE_SOURCE=new 时在新窗口内盘后自愈写
    raw+B，缓存命中零上游。无当前 MCP 实例租约时返回 baostock_locked；agent 须先获得
    用户确认再 acquire，完成后由持有实例显式 release。盘中当日行禁写。
    """
    operation = lambda: tools_daily.query_daily(
        stock_code, days=days, start=start, end=end, adj=adj
    )
    return _run_baostock_tool(
        "query_daily",
        {"stock_code": stock_code, "days": days, "start": start, "end": end, "adj": adj},
        operation,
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
    return tools_daily.query_daily_qfq(stock_code, days=days, start=start, end=end)


@mcp.tool()
def query_daily_raw(
    stock_code: str,
    days: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """纯读 stock_daily_raw 固定不复权日线；无 adj、无上游自愈，raw 历史范围不变。"""
    return tools_daily.query_daily_raw(stock_code, days=days, start=start, end=end)


@mcp.tool()
def import_board_classification(source_system: str, file_path: str) -> dict:
    """以文件为准清空重载成分字典（init 能力面）：事务内删除该 source_system 全部成分行后按文件重载（文件含全历史变更，陈旧行不残留），重复调用幂等。

    source_system 本期仅支持 'sw'（申万行业；多体系化为东财概念预留）。
    file_path 为申万分类 .xls 文件路径（表头：股票代码/计入日期/行业代码/更新日期；
    股票代码自动补零至 6 位）。文件缺失或格式错误走统一 error 契约。
    """
    return tools_init.import_board_classification(source_system, file_path)


@mcp.tool()
def import_sw_industry_meta() -> dict:
    """申万行业名称表种子导入（init 能力面）：仓库内置 CSV 种子按 industry_code 幂等 upsert 到 sw_industry_meta，重复调用行数不变。

    只动行业名称表，不碰成分变更史（sw_industry_class）；名称修正即改种子
    后重新调用。返回 {"status": "ok", "rows": 写入行数}。
    """
    return tools_init.import_sw_industry_meta()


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
    return tools_sw_board.query_sw_board_daily(trade_date, level, industry_code)


@mcp.tool()
def query_index_daily(
    index_code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int = 120,
) -> dict:
    """库内主要指数历史日线查询（纯读，不触发补抓）：按日期范围过滤，按 trade_date 升序返回最近 limit 行（缺省 120）。

    index_code 限 7 个主要指数：000001(上证指数)/399001(深证成指)/399006(创业板指)/
    000300(沪深300)/000016(上证50)/000905(中证500)/000688(科创50)，数据由
    init_database 轻量初始化写入全历史。start/end 为闭区间（yyyymmdd 或
    yyyy-mm-dd），缺省不限；空结果返回 count:0（非错误）。
    """
    return tools_init.query_index_daily(index_code, start=start, end=end, limit=limit)


@mcp.tool()
def fetch_market_snapshot(trade_date: str | None = None) -> dict:
    """抓取全市场快照（约 5000+ 只 A 股）并落库：单次调用，腾讯批量报价 → 腾讯 rank 榜单 → 新浪直连 fallback（issue #116），按 (trade_date, stock_code) 幂等 upsert。

    API 返回的最新交易日优先于传入的 trade_date（yyyymmdd 或 yyyy-mm-dd）。
    错误三态（ADR 0007）：全源失败时 error_kind=upstream_unreachable（连接级故障，
    带 retry_advice 与逐源 attempted_sources 明细）或 fetch_failed；上游正常响应但
    该日期无数据返回 status ok + empty_kind=no_data_for_date（非失败）。
    """
    return tools_snapshot.fetch_market_snapshot(trade_date)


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
    return tools_snapshot.query_snapshot(
        trade_date, stock_code, aggregate, order_by, order, limit
    )


@mcp.tool()
def fetch_board_snapshot(trade_date: str | None = None, sections: str | None = None) -> dict:
    """抓取盘面快照并落库：指数/板块/涨跌停池/强势股/龙虎榜五 section 独立抓取、独立 commit（中途失败不回滚，按 trade_date 幂等，可用 sections 分段重试）。

    trade_date: yyyymmdd 或 yyyy-mm-dd，缺省今天；sections: 逗号分隔子集
    （可选 indices,boards,zt_pool,strong_stocks,lhb），缺省全量。
    核心 section（indices/boards/zt_pool/strong_stocks，ADR 0007 三态契约）因上游不可达
    失败 → 整体 error（error_kind=upstream_unreachable + retry_advice + per-section
    成败/行数/逐源明细）；lhb 永不进核心集。盘中龙虎榜无数据返回
    rows:0 + note + empty_kind=no_data_for_date（盘后发布，非失败）；lhb 抓取失败返回
    status error + error_kind + attempted_sources，与"未发布"可区分。
    """
    return tools_board.fetch_board_snapshot(trade_date, sections)


@mcp.tool()
def query_board_data(
    table: str, trade_date: str | None = None, code: str | None = None
) -> dict:
    """库内盘面数据查询：按表/日期/代码过滤；日期缺省取该表库内最新日期。

    table 可选：market_indices/market_boards/zt_pool/strong_stocks/lhb_basic/
    lhb_stock_detail/lhb_stock_statistic/lhb_yyb_capital/lhb_yyb_most。
    code 为各表业务代码（指数代码/板块名称/股票代码/营业部名称）。
    """
    return tools_board.query_board_data(table, trade_date, code)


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
    stock_daily/market_snapshot；limit 缺省 100、上限 500。空结果 count:0 非错误。
    """
    return tools_ledger.query_collection_log(trade_date, section, status, limit)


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
        lambda: tools_fundamentals.get_fundamentals(stock_code),
    )


@mcp.tool()
def mx_query(tool_query: str) -> dict:
    """妙想 mx-data 透传（proxy 能力面）：把自然语言问句原样发给 mx-data，返回上游原始 JSON（data 为完整响应 body），不规格化、不落库、不进 fallback 链。

    需要环境变量 MX_APIKEY（妙想开放平台 apikey），未配置返回 status:"error" 与
    明确原因。本地每日配额：默认上限 20 次/日（MX_DAILY_LIMIT 通用覆盖，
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

    需要环境变量 MX_APIKEY 与 PG_DSN，未配置返回 status:"error" 与明确原因。
    subject 缺省大盘级（market/_market）；个股资讯传 subject_type="stock" +
    subject_code=6 位代码，同一资讯可挂多个 subject。本地每日配额独立于
    mx_query：默认上限 20 次/日（MX_DAILY_LIMIT 通用覆盖，
    MX_DAILY_LIMIT_MX_SEARCH 单 skill 覆盖），触顶不调上游；每次响应回显
    quota:{skill,used,limit}；上游业务码非 0 走统一 error 契约，绝不伪造数据。
    """
    return tools_mx.mx_search(
        query, subject_type=subject_type, subject_code=subject_code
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
    return tools_mx.query_news(
        subject_type=subject_type,
        subject_code=subject_code,
        start=start,
        end=end,
        limit=limit,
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
    return tools_conclusions.save_conclusion(
        subject_type, subject_code, trade_date, conclusion_type, payload
    )


@mcp.tool()
def query_conclusions(
    subject_type: str | None = None,
    subject_code: str | None = None,
    trade_date: str | None = None,
    conclusion_type: str | None = None,
) -> dict:
    """库内结论查询：按 subject_type / subject_code / trade_date / conclusion_type 任意组合过滤，全部缺省返回全表。日期格式 yyyymmdd 或 yyyy-mm-dd。"""
    return tools_conclusions.query_conclusions(
        subject_type, subject_code, trade_date, conclusion_type
    )


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
