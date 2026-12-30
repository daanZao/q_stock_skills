---
name: daily-review
description: 每日复盘编排（午市/全天），市场级总结。当用户请求每日复盘/收盘复盘/午市复盘时使用；当日盘面/快照/指数历史缺失经 qstock-scheduler 固定 CLI 补采后经 MCP 查询消费，历史模式禁一切采集/写 CLI、盘中禁写；agent 生成复盘结论与 markdown 报告，结论经 save_conclusion 落库（daily_review.close / daily_review.midday），报告由本 skill 落盘、路径记入结论 payload；核心数据上游不可达（三态契约）时中止复盘并落异常报告（files/daily_review_<date>_anomaly.md）；采集第四态 planned_absent（已定方向待接线的 section 占位缺席）非故障——不触发中止线、不进异常报告误报、按"计划缺席"降级出报；申万板块当日只读官网 current、历史只读官网 trend，缺失披露不转自算；个股历史只读 query_daily_qfq；涨停/连板章节经 limit-up-analysis 子技能，指数历史经 query_index_daily，相关性矩阵、量价判定与偏离值累计经 indicator-tools 管道（corr/vol_price/deviation/ma）计算；收盘报告按 ADR 0040 的 v5 契约输出正式/决策/一页速览三变体。
---

# 每日复盘

收盘后（午市或全天）基于当日盘面数据做的市场级总结（术语见 `CONTEXT.md`）。本 skill 为每日复盘编排的 agent skill，**轻脚本、重编排**：编排逻辑在本文件，agent 自身即 LLM，复盘结论与 markdown 报告由 agent 手写生成，不调外部 LLM API。数据查询一律经 MCP 查询工具（盘面/板块经 `query_board_data`，指数历史经 `query_index_daily`，全市场日线聚合与前 75 经 `query_amount_rank`，快照仅交叉披露经 `query_snapshot`，资讯经 `mx_search`、`query_news`），不直接访问数据库；当日缺失补采只经 `qstock-scheduler` 固定 CLI 写入后经 MCP 重查（映射见"当日补采固定入口"），MCP 不做市场写入；相关性矩阵、量价判定与偏离值累计经 indicator-tools 管道（`corr` / `vol_price` / `deviation` / `ma`，指标目录见 `skills/indicator-tools/SKILL.md`）计算，agent 不得手算这些数字；涨停/连板章节由 limit-up-analysis 子技能承担（见 `skills/limit-up-analysis/SKILL.md`），其晋级率/梯队数字只认其落库结论 `limit_up.close`。结论经 `save_conclusion` 落库（通用结论表，见 ADR 0003 `docs/adr/0003-generic-conclusions-table.md`）；markdown 报告不走 MCP，由本 skill 落盘，路径记入结论 payload。

**写方边界（#238 后，当前 #446）**：ADR 0022 已落地——`qstock-scheduler` CLI 是唯一市场数据写方；MCP 已退出 #237 过渡期的 17 工具与四个市场写工具，当前为 21 工具（#434/#440/#443/#446 陆续新增只读工具），只做查询、资讯/业务产物指定读写与无 PG 写入透传，市场数据表无 MCP 写路径。空库 schema 可由 `scripts/qstock_schema.sql` 一次性初始化；轻量初始化固定 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障，存量库迁移只经 CLI，MCP 不隐式建表。MCP 的 18 个 DB 工具只读受限账号 `MCP_PG_DSN`（#239 已实现，缺失返回统一配置错误，不回退 `PG_DSN`），CLI 使用写账号 `PG_DSN`；只读白名单 34 张（含 `index_minute60`/`stock_minute60_qfq`）；受限角色与验证见 `docs/mcp-pg-role.md`，生产授权未执行。历史模式禁一切采集/写 CLI、盘中禁写与各级降级语义不变。

**查询与租约边界**：个股历史只使用纯读 `query_daily_qfq`，不接受 `adj`，不触发上游、自愈或写库，不需要 baostock 租约；不得使用旧 `query_daily`、`query_daily_raw` 或 `fetch_daily`。其他仍需租约的 baostock 工具只有在实际调用时才先询问用户、确认后 acquire，并由持有实例显式 release。历史模式禁用一切采集/写 CLI 与 `mx_search`，不得为绕过租约或补齐 qfq 而补抓。

## 触发与模式

- 由用户手动触发；技能不内置调度，收盘后定时执行的现成配置见末节"调度配置"。
- **最佳复盘窗口 19:30 之后**（issue #121 落档）：各源当日数据就绪时间线为——腾讯 T+0（收盘后即可得当日行）、申万盘中实时、同花顺官方涨停池盘后、baostock 日 K 约 17:30·复权约 18:00、交易所 lhb 约 16:30–18:00（详见仓库根 README「各源当日数据就绪时间线」）。19:30 前执行 close 模式可能遇 zt_pool 尚未就绪——收盘复盘核心输入（ADR 0035：3 槽 `index_daily` / `market_boards` / `zt_pool` + `stock_daily` 日线覆盖判据；`market_snapshot` 已移出核心）缺数据会走故障中止分支（宁可今日无复盘，不产出残缺复盘）。
- **60 分钟线复盘窗口（ADR 0036 / ADR 0039 / #447）**：指数 60m 由 `close` 非核心 section `index_minute60` 在 20:30 批落库；**20:30 前运行收盘复盘时当日指数 60m 必缺**（个股 60m 全市场回填/增量仍待外部票），按固定四标签 `minute60_not_backfilled` / `minute60_day_missing` / `minute60_incomplete` / `minute60_layer_not_ready` 记缺口降级，**不等待、不轮询、不代拉、不把缺口当故障**；**midday 午市一律不取 60m（零 MCP 请求）**。三层独立就绪/降级：指数层（9 指数）、全市场个股聚合层（覆盖 ≥95% 工程阈值，待验证）、窄池逐股明细层（成交额前 75 须 100% 齐全才出明细）。60m 全部数字只作描述性/探索性（口径未验证），**不得用尾盘或单根 60m 预测次日涨跌/作买点/进选股排序**；「下影线=承接」已被大样本证伪，禁止以长下影/尾盘收回作承接证据；收盘 CLV 一律取日线（high==low 标「一字」），不由 60m 反推。
- `mode` 仅两个取值：`close`（默认，收盘后全天复盘）、`midday`（午市盘中复盘，产物须标注午市时点）。
- 结论类型与模式一一对应：`daily_review.close` / `daily_review.midday`；subject 固定为 `subject_type="market"`、`subject_code="_market"`。收盘 v5 多版本（ADR 0040）另用既有独立类型 `daily_review.close_predictive` 落决策版；一页速览只落文件不落库；不新建结论类型。
- 同日两个模式各自独立成行（业务键含 conclusion_type），同日同模式重复跑为 upsert，不产生重复结论；close 不覆盖 midday。

## 当日补采固定入口（仅当日收盘后；历史模式与盘中禁用）

历史模式（`trade_date` < 今日）与交易时段（含午市/盘中）**禁用一切采集/写 CLI**。本节只用于当日收盘后的缺失补采：CLI 只写库，每次补采后按对应 MCP 查询重查。

**目标态（ADR 0029，#355 文档 / #356 CLI 实施）——实施前仍按下文「实施前旧映射」逐段调：**

1. **逐面经 MCP 探测当日有没有行**（只看有无，不在这一步读数值）：收盘复盘核心输入 3 槽位（ADR 0035）——`query_board_data`（`market_boards` / `zt_pool`）、9 大指数逐个 `query_index_daily(index_code, end=<D>, limit=60)`（须含当日 `<D>` 行；`count<60` 的指数逐个记窗口缺口，不回判未采集）、**日线覆盖**：`query_collection_log(trade_date=<D>, section="stock_daily") == "ok"` 且 `query_amount_rank(trade_date=<D>, limit=75)` 当日回满 75 行（覆盖不足按无台账=未采集、`error`=采集失败计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪）；需要归因时加 `query_collection_log(trade_date=<D>, section=<台账 section>)`（核心台账 section：`index_daily` / `boards` / `zt_pool` / `stock_daily`）。**`market_snapshot` 非核心**：仅 `query_snapshot(trade_date=<D>, aggregate="breadth,amount")` 作交叉披露，缺失只记 `data_gaps`、不触发核心补采/中止。**非核心**：`market_indices` 仅为量比列原值来源（探测用 `code="000001"` 单点或逐 code，缺失则量比列「—」并记一条汇总缺口，不触发补采）；`strong_stocks` 是本地派生非核心参考项，不单独探测、不作补采或完成条件。
2. **缺任一核心槽位或日线覆盖不足 → 按同表下方「实施前旧映射」的固定入口补采**（`#356` 落地后的目标态：`qstock-scheduler close --date <D>` 一次覆盖盘面五 section（boards / zt_pool / strong_stocks / lhb / indices）+ 全市场快照 + 9 大指数当日行 + 当日 raw/qfq 增量，内部顺序 raw/qfq → `strong_stocks` 自算（后者的输入就是当日 qfq 行）；实施前 core 缺 `index_daily` 走 `index`；`market_snapshot` 已非核心，缺失不再触发 `snapshot` 补采）。
3. **仍缺 → `qstock-scheduler close --date <D> --sections <缺的面>` 逐段重试**（面名：`snapshot` / `index_daily` / `stock_daily` / `boards` / `zt_pool` / `strong_stocks` / `indices` / `lhb`；**`#356` 目标态，实施前按下方旧映射**）。已落库 section 按业务键幂等保留。`#356` 落地后 `close --sections index_daily` 与 `index --date <D>` 补的是同一 `index_daily` 表（不重复造入口）；`market_snapshot` 非核心，不再因其缺失触发补采（存在时仅作交叉披露）。

**实施前旧映射（#356 落地后删除）：**

| 缺失对象 | 固定 CLI（`<D>`＝复盘日 `yyyymmdd`） | 完成条件（MCP 重查） |
| --- | --- | --- |
| `market_snapshot`（非核心交叉披露，缺失不触发补采/中止） | 不再作为核心槽位；存在时 `query_snapshot(trade_date=<D>, aggregate="breadth,amount")` 仅作两口径交叉披露 | `query_snapshot(trade_date=<D>, aggregate="breadth,amount")` 上涨+下跌+平盘家数 > 0（缺失只记 `data_gaps`） |
| `boards`（`market_boards`） | `qstock-scheduler sw-boards --date <D>` | `query_board_data("market_boards", trade_date=<D>)` `count>0` |
| `zt_pool` | `qstock-scheduler limitpool --date <D>`（同花顺官方 REST fuyao：zt/dt/zb 三池各自独立成败，当日已采集自动跳过；限流/网络有界退避，无封禁语义） | `query_board_data("zt_pool", <D>)` `count>0`（`strong_stocks` 非核心参考项，不单独作为补采触发或完成条件） |
| `zt_pool`（**前一交易日**，仅 close 当日模式） | `qstock-scheduler limitpool --date <前一交易日>`（仅当该日台账为"未采集/采集失败"时调**一次**；该日已就绪不调） | `query_board_data("zt_pool", <前一交易日>)` `count>0` |
| `index_daily`（9 大指数日线当日行） | `qstock-scheduler index --date <D>`（窗口 60 根不足需补区间时 `--codes <code> --start <首缺日> --end <D>`；#356 落地后也可 `close --sections index_daily`，补的是同一 `index_daily` 表） | MCP `query_index_daily(index_code, end=<D>, limit=60)` 重查确认 9 指数当日行齐全；60 根窗口不足只降级长窗指标并记 `data_gaps`，不回判未采集 |
| `lhb`（可选，非核心） | `qstock-scheduler lhb --date <D>` | `query_board_data("lhb_basic", <D>)` 有行即用，缺失不阻断 |

- 优先用对应单段 CLI 重试缺失分段；已落库 section 按业务键幂等保留。`indices`（quote 截面 `market_indices`）不是收盘复盘核心输入，仅为量比列可选原值来源：**量比对应 `market_indices` 缺失时，当日模式也不自动触发补采 CLI**（量比列填「—」+ 一条汇总缺口）；`strong_stocks` 不单独触发补采。
- `snapshot --date` 依赖主源日期时间戳；主源失败走无日期兜底源会被 `date_mismatch` 拒收，改用无参 `qstock-scheduler snapshot`（仅当日）按 `docs/snapshot-source-cli.md` 重试。
- **退出码不作为单独中止依据**：按 CLI 输出 JSON 的 section 状态与采集台账判定；`close` 可因可选 `lhb` 段 error 返回 exit 1，只要收盘复盘核心输入 3 槽位加日线覆盖（`index_daily`/`market_boards`/`zt_pool`；`stock_daily` 台账 `ok` 且 `query_amount_rank(trade_date, limit=75)` 回满 75 行）判定的所需数据正常即继续；`lhb` error 仅记 `data_gaps`，不触发核心中止线。**注意**：CLI `close` 的 `CORE_SECTIONS`（`indices`/`boards`/`zt_pool`/`strong_stocks`）本身不改（ADR 0034）；收盘复盘核心中止按 3 槽位 + 日线覆盖判据各自的就绪状态判定，`market_snapshot` 缺失/error 只记 `data_gaps`、不触发核心中止；CLI `indices`（quote 截面段，含 `date_mismatch`）或 `strong_stocks` 的 `error` 不再单独触发收盘复盘核心中止，**不要仅凭 CLI `close` 整体 exit 1 / 顶层 `status=error` 判复盘核心中止**；`index_daily` 当日行已齐全时不因陈旧 `error` 台账中止。
- **核心集的边界**：`close` 新增的三个面（`snapshot` / `index_daily` / `stock_daily`）与 CLI「核心 section」是采集侧概念，不等于收盘复盘核心输入（ADR 0035：`market_boards` / `zt_pool` / `index_daily` 3 槽 + `stock_daily` 日线覆盖判据）；`market_snapshot` 已移出核心（缺失只记 `data_gaps`、不触发补采/中止），`upstream_unreachable` 只落该部分台账、不触发采集侧核心 fail-fast；盘面数据缺失按各自归因与「数据缺失红线」处理并记 `data_gaps`。
- **昨日 `zt_pool` 缺口的补采**：`limit-up-analysis` 的昨日晋级率与强势股并集依赖前一交易日 `zt_pool`；close 当日模式下若上日台账为"未采集/采集失败"，允许按上表对**前一交易日**调一次 `qstock-scheduler limitpool --date <前一交易日>` 后由 MCP 重查。**一次为限**：仍缺即按缺口披露（不循环重试、不改用其他口径填晋级率）；**历史模式与盘中一律禁止**；`strong_stocks` 移出收盘复盘核心探针——因输入不完整跳过自算时属非核心参考项，不进核心就绪台账与永久缺失分子，也不触发补采。

## 批量 runner（单 MCP 会话，issue #255）

复盘取数与指标计算由 `skills/daily-review/scripts/review_runner.py` 一次完成——**单次启动、单个 MCP stdio 会话内串行**，把复盘从约 30 个 agent 回合压到 3–5 个回合；下文 9 步的语义、口径与降级规则完全不变：

```bash
python skills/daily-review/scripts/review_runner.py --trade-date <yyyymmdd> --mode close \
    --out /tmp/qstock_review_<yyyymmdd> [--server .venv/bin/qstock-mcp] \
    [--step-timeout 60] [--total-timeout 900] [--top 75] [--board-days 40]
```

- **覆盖**：就绪探测（`query_collection_log` + 3 核心槽位：`market_boards` / `zt_pool` 经 `query_board_data`；`index_daily` 当日行由随后 9 指数序列结果派生、不重复查询；`stock_daily` 日线覆盖由 `query_collection_log(section="stock_daily")` 与 `query_amount_rank(trade_date, limit=75)` 回满 75 行判定；`market_snapshot` 仅可选交叉披露、缺失只记 `data_gaps`；`lhb_basic` 可选；`market_indices` / `strong_stocks` 不探测）→ 9 指数 60 根（`query_index_daily` 显式 `end=<trade_date>`）→ 9 个 `market_indices`（仅量比列可选原值来源，缺则「—」并只记一条汇总缺口，不进核心槽位）→ 前 75 与当日全市场日线聚合（`query_amount_rank(trade_date, limit=75)` 的 `rows`/`details` 与 `market_summary`）→ 40 个有数据交易日的 `market_boards`（#317 V7：20 日 RS 曲线需板块序列 40 交易日）→ **三池 `zt_pool`**（当日三池行复用就绪探测，不重复查询；回溯窗口 T-10..T-1 逐日 10 次 + `query_collection_log(section="zt_pool")` 1 次 + 当日三池个股申万归属逐股查询，79 次量级）→ 龙虎榜四表 → 75 只 `query_daily_qfq`（显式 `start` = 复盘日 T 前推 365 自然日、`end=<trade_date>`——即 52 周窗口，M1）→ 75 只 `sw_industry_class` point-in-time 归属 → **30 日上榜步 `amount_rank`**（窗口 T-30..T-1 逐日 `query_amount_rank(trade_date=日, limit=75)` 共 30 次、不含当日；排序来源 `stock_daily_qfq.amount` 全市场逐日重排，M7/M8；同批 `market_summary` 缓存供断档指标零新增请求）→ indicator-tools 管道（指数 20/60 日 corr、指数 `chg(20)`/`rolling_max|min(20)` 区间位置、指数 `ma`（close 5/20 与 amount 20，含当日）→ MA5/MA20/20 日均额/序关系/距 MA20%/近 5 日涨跌序列（仅 close 模式）、上证 `vol_price`、前 75 `vol_price` 与个股-所属指数 20 日 corr、板块 5/10 日 `chg`、**板块轮动排名矩阵（`board_rotation`，复用板块窗口、零新增查询）**、前 75 `window_median` / `pct_rank`（`--on close`，窗口 = 该股窗口行数）→ 52 周中位 / 差值 / 分位（M2–M4；窗口内交易日 < 20 者不计算、不排序，M6）、板块 20 日 `chg` 与 20 点 `slope`（`board_rs` 曲线，探索类，V4–V12）及本地消费派生：断档三指标、CLV、板块放量贴地暴跌探针、快照交叉披露（零新增 MCP 请求））。
  close 模式另以**零新增 MCP 查询**复用上述指数/板块/个股序列，运行 `price_action` 与 `volatility_state` 两个组合管道，输出 K 线、成交额、BOLL/ATR/MACD 与技术状态三轴（#338）。
  close 模式在 `indicators` 之后另跑六步**只读 MCP**消费（非核心、不直查 SQL、不触发上游）：`weekly_labels`（1 次 `query_weekly_qfq(aggregate="breadth", end=<trade_date>, limit=260)` 取服务端规范周末日轴与排除周 + 75 次逐股 `query_weekly_qfq(stock_code, end=<trade_date>, limit=260)`，本地按公式派生四项周线标签）、`financials`（75 次 `query_financials(stock_code, statement="income", as_of_date=<trade_date>, limit=8)` 排雷与一致预期兑现门槛；`quarterly` 固定 Q1–Q3 单季、`annual` 取 FY 去重、PIT 只用法定披露截止日保守近似并声明 `report_date_ms` 不可信）与 `overseas_anchors`（1 次只读 `query_overseas_daily(codes=["SOX","IXIC","NVDA","HXC"], limit=40)`，正文固定 4 锚点 + 最近已收盘美股交易日/是否昨夜新收盘/时点滞后披露；**零外部请求、不需要 baostock 租约**，其余 19 只不进正文默认表）、`mx_consensus`（1 次只读 `query_consensus_forecast(limit=250)` + 1 次只读 `query_collection_log(trade_date=<trade_date>, section="consensus_forecast", limit=10)` 解析台账 detail；只进「排雷 + 一致预期兑现门槛」小节，披露 `partial_error`/`missing_codes`/`unexpected_entities`/`deferred_codes`/TTL 14 自然日/样本数/`pool_date`/`pool_fallback`/`fetched_at` 年龄）与 `mx_flow`（1 次只读 `query_stock_fund_flow(trade_date=<trade_date>, limit=200)` + 1 次只读 `query_collection_log(trade_date=<trade_date>, section="stock_fund_flow", limit=10)` 解析台账 detail；个股主力资金流只作辅助交叉证据，同族披露字段与旧数据标记）、`minute60`（9 次 `query_index_minute60(index_code, start=<T-20 交易日>, end=<trade_date>, limit=1000)` + 1 次 `query_minute60_qfq(aggregate="market", trade_date=<trade_date>)` + 75 次 `query_minute60_qfq(stock_code, start=<T-20 交易日>, end=<trade_date>, limit=1000)`，只读 MCP、零外部请求；三层独立就绪/降级，正文照抄 `summary.json.minute60` 台账）。六步缺失/失败只记 `data_gaps`/披露（周线/财报另记 `failures`；妙想两槽故障只记 `data_gaps`/披露、不进 `failures`）并留 `null`/空行，不阻断核心复盘；`midday` 午市均 `status=skipped`（`overseas_anchors`/`mx_consensus`/`mx_flow`/`minute60` 零查询）。
- **产物**：`<out>/summary.json`（机器可读汇总 + 分步 `elapsed_s`/`requests`/`failures` + 数据就绪台账 + `data_gaps`）与 `<out>/render.md`（已渲染表格）；stdout 只打印小摘要（产物路径、总耗时、缺口/失败计数），大 JSON 不进入 agent 上下文。`summary.json` 的 `indices[]` 每条含 `daily`（`index_daily` 复盘日当日行：`trade_date`/`close`/`change_percent`/`amplitude`/`amount`）与六个三表字段 `ma5` / `ma20` / `ma20_amount` / `ma_order` / `ma20_spread_pct` / `last5_change_pct`（5 个 `{trade_date, change_percent}`，change_percent 显式舍入 2 位）——close 模式外键恒在、值 null（#288 D11），agent **照抄、不自己排序关系符号串**；`render.md` 的「一、指数表现」在 close 模式即三张表（D8）。`summary.json` 另有 `board_rotation`（#289：`industry_l1`/`industry_l2` × `gain`/`loss`，按日期新→旧、每日 10 行）与 `zt_pool`（#291：`overview` 三池家数/炸板率/连板原值分布、`industry` 当日申万一级分布、`lookback` 10 日回溯与缺池日）——两者在 `render.md` 已渲染为「表 A–表 D」与「三、涨停/连板」块，agent 照抄不自算。`summary.json` 另有 `top75_52w`（#294 票 B：`[{code, stock_name, close, median, diff, pct_rank, rows, status, note}]`，按分位降序、样本不足/缺失列末，`rows` = 窗口内交易日样本根数；`status` ∈ `ok` / `未满20日` / `序列缺失`）、`top75_30d_rank`（`[{code, stock_name, days}]`，按次数降序）；六张榜在 `top75_rankings`（`a1_diff_max` / `a2_diff_min` / `a3_pct_rank_max` / `a4_pct_rank_min` / `b1_days_max` / `b2_days_min`，并列全列，附 `window_52w` / `window_30d` 窗口元数据），以及 `board_rs`（#317：`boards` 10 个申万二级样本、`indices` 9 个指数、`series` 90 条曲线各含 20 点 `points` + `slope` + 5 采样点 `samples`、`sample_point_dates` 与 `exploratory: true` / `label: "探索类指标，口径未经验证"`）；`render.md` 对应「表 A / 榜 A1–A4 / 表 B / 榜 B1–B2」与「附录 · 相对强弱（RS）曲线」，corr 矩阵行列头与所属指数列渲染为中文指数名（#317 V1）。
- **本地消费汇总字段（#433 / ADR 0035）**：`summary.json` 增 `market_daily`（主口径 `stock_daily_qfq` 排除北交所：`up`/`down`/`flat`/`no_change`/`equal_weight_return_pct`/`amount_total`/`prev_amount_total`/`amount_chg_pct`/`snapshot_cross` 交叉披露与两口径家数差）、`drawdown_indicators`（断档三指标）、`board_crash_probe`（放量贴地暴跌探针，阈值注明用户决策未验证）、`indices[]`/`boards.rows[]`/`top75[]` 的 `clv`/`clv_label` 与 `zt_pool.overview.is_st_counts`（只读 `zt_pool.is_st` 原值）；`market_daily_series`（ADR 0040）从 30 日 `amount_rank` 同批缓存的 `market_summary` + 当日汇总导出 `window`/`rows`/`missing_dates`（零新增 MCP 请求，缺失日不插值、不补 0，每行含 `trade_date`/`up`/`down`/`flat`/`no_change`/`total_rows`/`equal_weight_return_pct`/`amount_total`/`amount_chg_pct`）；`render.md` 已渲染主口径涨跌家数/成交额、多日序列、交叉披露、断档指标、CLV 列与板块探针表。v5.1 归因增强（ADR 0040 §5）另输出：`minute60.timeline`（指数层+前75已就绪子集4时段时序，partial/low_coverage 明示）、`hot_boards`（当日热门板块5/10日排名、成交额/前5前10均额、领涨票/容量票）、`top75_flow`（30日成交占比序列/分位、新进/退出与连续上榜、高成交方向强弱与阶段描述）、`top75_atr_risk`（近10日高点回撤的ATR倍数与1/2ATR观察区，仅描述性）、`board_history_compare`（本月/上月/去年同月/去年全年板块对比）与`board_linkage`（最近20日一级/二级/跨级相关系数与同向比例）；历史锚点仅少量只读 `query_board_data` 请求（缺失/失败记 data_gaps，不阻断核心复盘）。
  v4 另有 `summary.json.technical`：`indices` / `boards` / `top75` 三组，每项含 `kind/code/name/rows/status` 与两个管道完整结果；`series` 为最近 10 根，`latest` 为末点，`volatility_state.latest` 含 `background/macd/trigger/confirmation`。midday 为 `status=skipped`，不计算未完结日 K。
- **超时/挂起**：单次 MCP 调用受 `--step-timeout`（缺省 60s）、整轮受 `--total-timeout`（缺省 900s）约束；超时立即中止并写 `status=timeout` 摘要，**退出码 1**（不允许静默挂起）；传输出错同样 exit 1，参数错误 exit 2。
- **失败降级**：单股/单表失败记 `failures` 与 `data_gaps` 后继续（退出码仍 0）；`outside_qfq_universe`、`mixed_adjustflag`、板块窗口不足、历史根数不足等逐条进 `data_gaps`，与"普通空数据"严格区分。
- **只读边界**：runner 只调用 MCP 只读查询工具，不调 CLI、不写库、不新增 MCP 工具；当日模式与历史模式走同一批只读调用（历史模式禁一切采集/写 CLI、盘中禁写仍由步骤 1/2 把关）。
- **兜底通道**：`scripts/mcp_dump.py` 保留为单工具大结果落盘/本地聚合的备用通道（runner 不可用或只需单表时使用）。
- **失败处置**：runner 退出 1 或 `status != ok` 时按"数据缺失红线"处理——不得用其他口径补齐，缺口如实进报告与结论 `data_gaps`。

## 本地消费口径（ADR 0035 / #421，close 模式）

- **核心输入与就绪**：收盘复盘核心输入为 3 槽（`market_boards` / `zt_pool` / `index_daily`）+ 日线覆盖判据（`query_collection_log(section="stock_daily") == "ok"` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行）；覆盖不足按既有归因（无台账=未采集、`error`=采集失败）计入永久缺失分子，台账 ok 但名单为空/骤降/未回满属**异常缺口披露**、不冒充就绪。`market_snapshot` 已移出核心：缺失只记 `data_gaps`，不触发核心补采/中止；存在时仅作交叉披露。`midday` 午市行为不变。
- **广度/量能主口径**：`stock_daily_qfq` 当日全市场（**排除北交所**）`change_percent` 聚合上涨/下跌/平盘/无涨跌幅家数与等权收益、`amount` 合计（万元）。`market_snapshot` 存在时只作交叉披露：两口径家数差并列披露、不混算（差异归因北交所/新股/停牌/退市待验证）。前 75 由 `query_amount_rank` 提供（`stock_daily_qfq.amount` 降序；`rows` + `details`）。
- **断档三指标**：① 上证连续下跌天数 = `index_daily` 上证收盘连跌交易日数；② 两日累计跌幅 = 指数 `index_daily` 上证 `close/close_{T-2}−1`，广度用日线聚合等权收益两日累计 `((1+r_{T-1})(1+r_T)−1)×100`（分列不混）；③ 成交额相对常态 = 当日全市场（剔北交所）`amount` 合计 ÷ 前 5 个交易日（不含当日）均额 − 1，附前 5 日中位数对照；缺任一交易日该项 `null` 记缺口，不代填。
- **收盘位置 CLV**：`CLV = (close − low)/(high − low)`；`high == low` 输出 `null` 并标「一字」，不以 0/1 代替。个股用 `stock_daily_qfq`，板块/指数用 `market_boards`/`index_daily` 的 `high/low/latest_price(close)`，current/trend 同公式同口径；披露于指数段、板块行、前 75/龙头行。只作承接证伪：`CLV ≤ 0.1` 不作买点、不进选股排序。
- **板块放量贴地暴跌探针**：仅申万官方 `market_boards.board_type='industry_l2'`；条件为当日 `change_percent ≤ −5.0`、当日 `amount ≥ 前 10 个交易日（不含当日）均额 × 1.5`、`CLV ≤ 0.1`；`high == low` 不触发仅旁注。**阈值为 2026-12-24 #421 用户决策（未验证；研究原标定为前 5 日均额×1.2）**，命中频次与次日表现不得写成已验证结论。
- **周线趋势成色标签（ADR 0035 §5/#439，仅 close 模式）**：runner 只经只读 MCP `query_weekly_qfq` 消费（`aggregate="breadth"` 取服务端规范周末日轴 + 逐股 `rows`），**不直查 SQL、不重算/改写 `stock_weekly_qfq`**。口径：`dist20 = close / MA20周 − 1`（分层主口径）；`bias10 = close / MA10周 − 1` **仅作乖离风控阈值**（`>15%` 警戒、`>20%` 禁追买、`>30%` 高危）；`ret4` = 近 4 周涨幅（`close / 4 周前 close − 1`）及自身历史分位；`w_bull = close > MA10周 且 MA10周相对 4 周前上行`。**不使用**旧「高于 10 周线 +40%」口径。只认**规范周末日**（ISO 周分组、当周 `stock_weekly_qfq` 行数 ≥1000 的最后一个交易日；非规范周不参与任何标签、缺周不插值，runner 不得用相邻周补造）；缺数据/缺周/空结果按既有 `data_gaps`/降级规则披露（相关 MA/标签留 `null`），不阻断核心复盘。**报告强制声明：周线标签只作结构成色与风控阈值，不作下周涨跌择时器**（周线广度与下周上证相关 ≈ 0）；结果在 `summary.json.weekly_labels`（`declaration`/`basis`/`old_basis_retired`/`canonical_weeks`/`excluded_weeks`/`rows`）与 `render.md` 附节，agent 照抄、不自算、不择时化。
- **财报排雷与一致预期兑现门槛（ADR 0035 §8/#439，仅 close 模式）**：runner 只经只读 MCP `query_financials(stock_code, statement="income", as_of_date=<trade_date>)` 消费前 75，**不直查 SQL、不触发上游**，也不得作为增速排名预测因子/选股排序因子或宣称预测力。五项强制约束：① 固定 `quarterly` 取 Q1–Q3 单季（服务端年累计差分：Q1 原值、Q2=H1−Q1、Q3=Q3累计−H1）、`annual` 取 FY 去重（20251231 两类型同值并存保留 annual 行）；② 报告期披露只用**法定披露截止日**保守近似并显式声明 `report_date_ms` 不可信、不作时点判据（`pit_basis` 随结果披露）；③ 银行 `operating_costs`/研发 100% NULL，**毛利率与研发强度只算非银**，缺失保持 `null` 不补零、不编造；④ 金额列**万元**（不换算；`basic_eps` 元/股不套万元）；⑤ 只作**排雷 + 一致预期兑现门槛**（如 Q4 环比门槛、低 PE 陷阱等按 Spec/研究界限表述，不宣称预测力）。缺季/缺行返回空字段并披露、不伪造；缺失/错误只记 `data_gaps`/`failures`，不阻断核心复盘。结果在 `summary.json.financials`（`role`/`amount_unit`/`basis`/`series_basis`/`pit_basis`/`rows` 含 `annual`/`quarterly`/`gross_margin_pct`/`rd_intensity_pct`/`risk_flags`/`data_gaps`）与 `render.md` 附节。
- **海外收盘锚点（ADR 0038 / #441，仅 close 模式；非核心「海外先行变量」）**：runner 只经只读 MCP `query_overseas_daily` 消费（单次请求 `codes=["SOX","IXIC","NVDA","HXC"]`、`limit=40`；**零外部请求、不直查 SQL、不需要 baostock 租约、不写库**）。**正文固定只展示 4 个锚点** `SOX`（费城半导体）/`IXIC`（纳斯达克综指）/`NVDA`（英伟达）/`HXC`（纳斯达克中国金龙），展示交易日、收盘、涨跌幅、昨收、开高低、成交量(股)、成交额(万美元)、实际收盘时点(UTC)、取数方式与说明；**其余 19 只只落库/MCP 可查，不进正文默认表**（响应多返回非锚点也严格过滤）。定位为**非核心「海外先行变量」**：只管开盘方向与外部情绪映射，**不进 A 股个股/板块隔夜荐股预测打分或排序**；缺失、旧数据、滞后或 MCP 错误只进 `data_gaps`/披露段，**不阻断收盘复盘就绪**（不进 3 槽 / 日线覆盖 / `core_missing_permanent`，不触发补采/中止/换源），不进 `failures`（仅周线/财报仍按各自规则记 `failures`）。**时点与保守披露**：附 `latest_trade_date`（最近已收盘美股交易日）+ `is_latest_expected` 三态（`true` 才确认最近已收盘、`false` 旧数据/滞后、`null` 待确认）+ `lag_note` + `date_basis` + 官方美股节假日/提前收盘日历未完整接入（待验证）声明；**`null`/旧行不得说成已确认的昨夜新收盘**，不硬编码猜测节假日日期。场景示例：① 正常最新收盘：`latest_trade_date=20261217`、`is_latest_expected=true`，展示收盘/涨跌/实际 `quote_time`；② 休市/节假日或采集滞后（如 `latest=20261216` 且 `is_latest_expected=null`、`lag_note` 说明可能美股休市或滞后）：保守标「待确认（不视为已确认的昨夜新收盘）」并进 `data_gaps`；③ 旧数据/滞后（`latest` 早于库内白名单最新、`is_latest_expected=false`）：标「否（非昨夜新收盘/旧数据滞后）」、原样 `lag_note` 并进 `data_gaps`；④ 提前收盘（如 2026-12-24 13:00 ET 提前收盘，`quote_time` 照实为 `18:00Z`）：时点以行内 `quote_time` 为准、不硬编码 16:00，日历未核验保守待确认；⑤ 缺失/空结果/MCP 错误：缺失锚点行标「—/缺失（不伪造）」，`data_gaps` 披露，其余锚点与核心复盘照常；`daily_k` 回补行 `pre_close`/`change_percent`/`quote_time` 恒 NULL 标「—」（不用相邻不复权收盘硬算），指数行 `volume`/`amount` 恒 NULL，价格保留美元/点位原始不复权价、`amount` 为万美元（不换算人民币）。结果在 `summary.json.overseas_anchors`（`role`/`declaration`/`basis`/`calendar_disclosure`/`body_anchor_codes`/`non_anchor_policy`/`latest_trade_date`/`is_latest_expected`/`is_latest_expected_label`/`lag_note`/`date_basis`/`rows`/`missing_codes`/`data_gaps`/`status`）与 `render.md` 附节（## 附：海外收盘锚点）；`midday` 为 `status=skipped`（零 MCP 请求）。
- **妙想一致预期增强槽位（ADR 0037 / #444，仅 close 模式；非核心、非预测因子）**：runner 只经只读 MCP `query_consensus_forecast(limit=250)`（缺省每只股票最新 `as_of_date` 行）与 `query_collection_log(trade_date=<trade_date>, section="consensus_forecast", limit=10)` 台账 detail 消费（**零外部请求、不直查 SQL、不触发 MX 上游、不写库**）；**只进「排雷 + 一致预期兑现门槛」小节**（如 Q4 环比门槛、低 PE 陷阱等按 Spec/研究边界表述），**明确非预测因子、非核心增强槽位、不作独立买点、不进隔夜预测打分或选股排序**。金额 `net_profit_forecast_wan` 万元（ADR 0006）、`yoy_pct` 百分数值原值（不除以 100）；历史 as-of 序列仅上线后逐日积累，**非 PIT、不回填**。披露字段：台账 `status`/`source`/`rows`/`error_kind`/`detail`、`pool_date`/`pool_fallback`（回退最近有 qfq 行交易日）、`deferred_codes`（超出每日 25 只预算顺延次日；台账 detail 只记计数，逐码名单在 CLI 响应）、`partial_error`、`missing_codes`、`unexpected_entities`、样本数（股票数/行数）、TTL=14 自然日与 `fetched_at` 年龄（按复盘日上海自然日保守计算，>=14 天视为过期）、`as_of_dates`、`query_version`。缺失/空结果/未采/MX 故障/`partial_error`/顺延/TTL 过期只记 `data_gaps` 与披露、**不阻断核心复盘**（不进 `core_missing_permanent`、不触发补采/中止/换源、不进 `failures`）；结果在 `summary.json.mx_consensus` 与 `render.md` 附节（## 附：机构一致预期）；`midday` 为 `status=skipped`（零查询）。
- **妙想个股主力资金流增强槽位（ADR 0037 / #444，仅 close 模式；非核心、非预测因子）**：runner 只经只读 MCP `query_stock_fund_flow(trade_date=<trade_date>, limit=200)`（只认复盘日当日截面）与 `query_collection_log(trade_date=<trade_date>, section="stock_fund_flow", limit=10)` 台账 detail 消费（**零外部请求、不直查 SQL、不触发 MX 上游、不写库**）；**个股主力资金流只作辅助交叉证据**，**明确非预测因子、非核心增强槽位、不作独立买点、不进隔夜预测打分或选股排序**，且**不是板块/概念资金流**。金额 `main_net_inflow_wan`/`super_large_net_inflow_wan` 万元（ADR 0006）、`reason` 固定顺序词表 `new_in,new_in_streak,vol_surge,gain_top5,loss_top5`、`as_of_ts` 为上游实时块分钟戳；只落当日截面，不开放历史回填/p4。披露字段：台账 `status`/`error_kind`/`detail`、`pool_date`/`pool_size`/`trigger_count`、`partial_error`、`missing_codes`、`unexpected_entities`、样本数、`fetched_at` 年龄（ADR 0037 未定义资金流 TTL，保守按复盘日上海自然日，>0 天视为旧数据只披露）、`deferred_codes` 不适用（触发子集不截断、无每日顺延）；缺失/空/未采（`no_trigger`/`pool_unavailable`）/MX 故障/旧数据只记 `data_gaps` 与披露、**不阻断核心复盘**（不进 `core_missing_permanent`、不触发补采/中止/换源、不进 `failures`）；结果在 `summary.json.mx_flow` 与 `render.md` 附节（## 附：个股主力资金流）；`midday` 为 `status=skipped`（零查询）。
- **60 分钟线三层消费（ADR 0036 / ADR 0039 / #447，仅 close 模式）**：runner 只经只读 MCP `query_index_minute60` 与 `query_minute60_qfq` 消费（**零外部请求、不直查 SQL、不需要 baostock 租约、不写库**），`summary.json.minute60` 含 `status`/`ready`/`scope`/`covered_symbols`/`missing_symbols`/`suspended_exempt`/`gap_tags`/`data_gaps` 与 `layers.index|market|top75`；三层**独立就绪、独立降级**，任一层未就绪只在该层记缺口，不得把整节判缺失或用另一层数字冒充。指数层 9 指数每交易日恒 4 根标准时刻（无停牌豁免；Tencent 回退行 `amount=NULL` 披露 `amount_missing`）；全市场聚合层排除北交所、覆盖率门槛 **≥95%**（工程阈值、待验证），不返回全市场原始行，未达门槛整层降级、不用覆盖子集出「全市场」数字；窄池逐股明细层取成交额前 75，**核心池 100% 齐全才出逐股明细**，否则明细留空并记缺口。六项指标：`first_hour_return`（10:30 bar close / 首根 open − 1）、`return_1030_1130`、`return_1130_1400`、`return_1400_1500`、`tail_volume_ratio`（bar4.volume ÷ Σ4 volume；20 日对比 = 同股自身近 20 交易日尾盘量占比均值之比 `mean_ratio_vs_20d`）、`close_clv`（取日线 `(close−low)/(high−low)`，`high==low` 输出 null 标「一字」，不由 60m 反推）。固定四标签：`minute60_not_backfilled`（窗口外或表内该日 0 行）、`minute60_day_missing`（应存在标的无行）、`minute60_incomplete`（bar 数/时刻/量价校验/停牌外缺行）、`minute60_layer_not_ready`（该层未达门槛）。**红线**：60m 全部数字标「描述性/探索性，口径未验证」，不得用尾盘或单根 60m 预测次日涨跌、不作买点、不进选股排序；「下影线=承接」已被证伪。结果在 `summary.json.minute60` 与 `render.md`「## 60 分钟线」节，agent 照抄台账、不自算覆盖率；`midday` 为 `status=skipped`（零查询）。
- **连板/晋级率/ST**：一律读 `zt_pool` 原值（`consecutive_boards` 不重算、不自算改写）；ST 直接读 `zt_pool.is_st`（1 是 / 0 否 / null 未知；官方池含 ST），**不使用** `stock_daily_qfq.is_st`（2026-12-02 起大面积 NULL），不新增名称前缀过滤。
- **缺口披露**：`data_gaps`/报告披露覆盖缺窗口、缺日、异常缺口与快照交叉缺失；runner 只经只读 MCP 取数、**零外部请求**，不改 CLI `close` 核心 section 与三态契约。

## 编排流程（按顺序执行）
**执行方式**：步骤 2–4 与步骤 5 的 corr/chg/vol_price/rolling 指标经上文「批量 runner」一次脚本调用完成（产出的 `summary.json` / `render.md` 即读数与指标结果）；**连板股 deviation 输入不在 runner 内**（`limit_up.close` 梯队的 10/30 日偏离值仍按步骤 5 逐股组装 `deviation` 输入）。9 步语义、判定线与降级规则不变；runner 不可用（退出 1 或 `status != ok`）时按本节逐条查询执行，并如实记录缺口。

1. **确定交易日与模式**：先取当前日期时间，判断今日是否处于交易日交易时段——工作日 9:30–15:00（含午间休市）一律视为交易时段；周末与节假日为非交易日。**必须询问用户复盘哪一天，不得静默默认当日**。**若当前处于交易时段（或当日收盘数据尚未就绪），当日复盘不可执行**：明确提示用户只能选前一交易日或更早——盘中执行会拉取未完结的盘中 bar，污染指标与数据库。**收盘前（含以 midday 名义）不得对当日执行 close 内容**；midday 模式仅限午市时段（约 11:30–13:00 前后）对当日的盘中复盘。15:00 后的当日复盘仍须经步骤 2 数据就绪检查兜底。`trade_date` 格式 `yyyymmdd`。
   - **历史模式（`trade_date` < 今日）**：**禁用一切采集/写 CLI 与 `mx_search`**（`qstock-scheduler` 的 `init`/`close`/`snapshot`/`sw-boards`/`limitpool`/`lhb`/`index`/`backfill`/`morning`/`qfq-*` 等任何写库命令一律不调；服务端防线（issue #78）只是第二道防线，skill 侧自觉不触发；MCP 不提供市场写工具）——历史日期的缺失是既定事实，补抓只会污染或徒劳。就绪检查改为**读采集台账归因**（步骤 2 历史分支）；历史复盘可对缺失维度降级出报（见判定线），绝不补数。
   - **判定线（历史模式）**：收盘复盘核心输入 3 槽位 + 日线覆盖（ADR 0035：`market_boards`/`zt_pool`/`index_daily` 台账 section 对应 `boards`/`zt_pool`/`index_daily`，以及 `stock_daily` 台账 `ok` 且 `query_amount_rank(trade_date=<复盘日>, limit=75)` 回满 75 行）经台账归因判为**永久缺失**（未采集/采集失败，非上游无数据）≥ 2 项时，**开工前提示用户确认是否仍出报**（默认继续，用户可否决）；< 2 项直接降级出报，报告显著标注 + `data_gaps` 全列。`market_snapshot`（非核心交叉披露，缺失只记 `data_gaps`）、`market_indices`（量比可选来源）与 `strong_stocks`（本地派生参考项）**不计入**本分子。**第四态 `planned_absent`（计划缺席）不计入本条判定**——计划缺席是已定方向的迁移占位（非故障、非未采集），相关维度按「计划缺席」降级出报即可。
2. **数据就绪检查**：
   - **历史模式分支（`trade_date` < 今日，先读台账后探测）**：逐核心输入槽位调 `query_collection_log(trade_date=<复盘日>, section=<台账 section 名>)` 归因——台账 section 名用采集词汇（`boards`/`zt_pool`/`index_daily`/`stock_daily`，分别对应表 `market_boards`/`zt_pool`/`index_daily`/`stock_daily`；`market_snapshot` 仅非核心交叉披露，不参与核心归因）——`count=0`（无台账行）= **未采集**；末行 `status=error` = **采集失败**；`status=empty` = **上游确认无数据**（正常空数据，走降级规则）；`status=ok` = 就绪；`status=planned_absent` = **计划缺席**（第四态：已定方向待接线的迁移占位，收盘后批每日落占位台账，非故障非未采集）——判定「计划缺席」，对应维度按降级规则出报、不计入"永久缺失"判定线，表述与"未采集/采集失败"严格区分（不得混用）。**`index_daily` 当日行齐全（9 指数 `query_index_daily` 含复盘日行）优先判就绪**，不被历史遗留 `error` 台账推翻；缺行时再按最新台账 status 归因（无行=未采集、`error`=采集失败、`empty`=上游确认无数据、`status=ok` 但缺行=异常缺口披露、`status=planned_absent`=计划缺席）；60 根窗口不足只记长窗指标降级 `data_gaps`，不回判「未采集」。**`stock_daily` 日线覆盖就绪须台账 `ok` 且 `query_amount_rank(trade_date=<复盘日>, limit=75)` 当日回满 75 行**；未回满按台账归因（无行=未采集、`error`=采集失败计入永久缺失分子；`ok` 但名单为空/骤降/未回满记异常缺口披露、不冒充就绪）。"未采集/采集失败"表述为"**未采集（非正常空数据）**"并进 `data_gaps`，与"上游确认无数据"严格区分（不得混用）；台账启用日（20261017）之前的日期恒无台账行，归因写"台账启用前，采集情况不可考"，按"未采集"同等进 `data_gaps`（第四态启用前的日期同理：无 planned_absent 行不臆断）。归因后逐表查行数确认（同下方当日模式的探测法，纯查询不 fetch）。**历史模式不调任何补采 CLI、轮询或重试。**
   - 当日模式逐表查行数——
   - 核心输入槽位（3 槽 + 日线覆盖）：`market_boards` / `zt_pool` 经 `query_board_data(table, trade_date)`；`index_daily` 经 9 指数 `query_index_daily(index_code, end=<当日>, limit=60)` 查当日行齐全（当日行不齐/缺 code 按最新 `section="index_daily"` 台账归因；60 根窗口不足只降级长窗指标并记缺口）；**日线覆盖**须 `query_collection_log(section="stock_daily") == "ok"` 且 `query_amount_rank(trade_date=<当日>, limit=75)` 当日回满 75 行（缺台账=未采集、`error`=采集失败计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪；同日 `market_summary` 提供广度/量能主口径）。`market_snapshot` 移出核心：经 `query_snapshot(trade_date=<当日>, aggregate="breadth,amount")` 仅作交叉披露，缺失只记 `data_gaps`、不触发核心补采/中止。**非核心**：`market_indices` 量比快照用单 code `query_board_data(table="market_indices", trade_date=<当日>, code="000001")` 可选探测或读数时逐 code 取（缺失量比列「—」+ 一条汇总缺口，不触发补采/中止）；`strong_stocks` 不探测、不作补采或完成条件。`auction_snapshot`（#340，**可选维度**）经 `query_board_data("auction_snapshot", trade_date=<当日>)` 探测（`count>0` 即就绪；`code` 为该表 `thscode`，带交易所后缀如 `600519.SH`）；缺失按台账 section `auction_snapshot` 归因——`planned_absent`（非交易日或未到 09:25 定盘）记「计划缺席」、`error`（含采集池全源无池）记「采集失败」、`empty` 记「上游确认无数据」；**竞价快照不计入核心 section 数据不全、不触发中止线**，只在 `data_gaps` 披露、相应维度按缺口降级（历史日期 `close --date` 对该段是 `unsupported`：不可回补，按「未采集」同等披露）。
   - 可选：`lhb_basic` 经 `query_board_data("lhb_basic", trade_date)`。
   - 核心缺失先补采后重查（**仅当日模式**）：按"当日补采固定入口"选择对应 CLI，写入后用 MCP 重查；历史模式禁一切采集/写 CLI、盘中禁写，见步骤 1。
   - **防竞态轮询**：CLI 补采调用超时或报错后不得立即以 `count=0` 判缺失——CLI/服务端可能仍在落库（20261014 取证：超时调用约两分钟后同表 0→71 行）。按默认 **5s × 6 次**轮询重查缺失表，期间转正即继续；轮询结束仍为 0 才判缺失，区分"0 行"与"抓取进行中"。
   - **分段重试**：优先用"当日补采固定入口"中对应缺失槽位的单段 CLI，避免整把重抓；`market_indices` 量比快照不是核心输入、缺失不触发补采，`strong_stocks` 不单独触发补采。分段重试后仍 `status=error`（按 CLI 输出 JSON/台账）→ 按三态中止线处理（可选 lhb 除外）。
   - **boards 当日缺失判定线**：`market_boards` 经 `sw-boards` 补采、防竞态轮询与分段重试后仍 `count=0`，且 boards 段非 `status=error`（error 走下方三态中止线）→ 判「boards 当日缺失」，板块轮动节按官网 current 缺口披露，见"板块节缺口：申万官网行情"节；不得切换申万自算口径。
   - **三态判定与中止线**（三态契约见 ADR 0007）：补采/分段重试后，收盘复盘核心输入 3 槽位（`index_daily` / `market_boards` / `zt_pool`）加日线覆盖判据（`stock_daily` 台账 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行；覆盖不足按无台账=未采集、`error`=采集失败计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪）在 CLI 输出 JSON 或采集台账中 `status=error`（`error_kind` 为 `upstream_unreachable` 或 `fetch_failed`）→ 进入"故障中止分支"（见下节），落异常报告、今日无复盘。**`market_snapshot` 已移出核心输入**：缺失/`error` 只记 `data_gaps`、不触发补采或中止。**不单独以 CLI 退出码判定**：`close` 可因可选 `lhb` 段 error 返回 exit 1，核心槽位正常时继续，lhb error 只记 `data_gaps`；CLI `indices`（quote 截面段，含 `date_mismatch`）或 `strong_stocks` 的 `error` 不再单独触发核心中止；`index_daily` 当日行已齐全时不因陈旧 `error` 台账中止。`no_data_for_date`（上游正常响应但当日无数据，如非交易日/盘后未发布）与 `empty_ok`（查询条件合理的空集）为正常语义非失败，按"数据缺失红线"的降级规则继续，绝不触发中止。
   - **第四态 `planned_absent`（计划缺席，非故障非空数据）**：CLI 响应或采集台账中某 section `status="planned_absent"`（`note` 含缺席原因）= 该 section 已定方向待接线、迁移占位——**不触发中止线、不进异常报告、不按缺失红线降级**：对应维度按"计划缺席"出报（报告"数据就绪台账"节判定列记「计划缺席」、`data_gaps` 注明占位原因与已定方向，不记"未采集/采集失败"）；分段重试**跳过** planned_absent 的 section（重试只会得到同样的占位响应）。当前 planned_absent 清单以 CLI 响应（`close`/`sw-boards` 等 sections）与采集台账（`status=planned_absent` 行）为准。
   - `lhb_basic` 为 0 不阻断（lhb 永不进核心集）：close 模式仅记 warning（龙虎榜盘后发布，可能尚未更新），midday 模式属预期内；当日模式需要时可用 `qstock-scheduler lhb --date <D>` 补采后重查，历史模式与盘中不改用 CLI。lhb 段 `status=error`（三态结构化错误）与"未发布"（`empty_kind=no_data_for_date` + note）可区分：前者记入 `data_gaps`，后者属正常语义。
   - 指数历史（相关性/量价复盘的前置与 `index_daily` 核心槽位）：9 个主要指数逐个 `query_index_daily(index_code, end=<当日>, limit=60)`（000001/399001/399006/000300/000016/000905/000688/000852/000680）；**9 指数当日行齐全即收盘复盘核心 `index_daily` 槽位就绪**（runner 就绪台账 `index_daily` 的 `rows` = 当日行齐全的指数个数，9 = 全齐），不被历史遗留 `error` 台账推翻；缺当日行时按最新 `section="index_daily"` 台账归因（无行=未采集、`error`=采集失败、`empty`=上游确认无数据、台账 `ok` 但缺行=异常缺口披露）；`count<60` 只记窗口深度缺口并降级受影响长窗指标（不回判未采集）。这 9 条 60 根序列同时是第一节三表的唯一取数源（#288 D9），不另查、不重查。当日模式 `index_daily` 当日行缺失时可经 `qstock-scheduler index --date <当日>`（缺更早窗口时 `--codes <code> --start <首缺日> --end <当日>`）补齐后经 MCP 查 `query_index_daily(index_code, end=<当日>, limit=60)` 确认 9 指数当日行；历史模式禁用一切采集/写 CLI、不得补齐；量比快照 `market_indices` 缺失不触发补采（量比列「—」+ 一条汇总缺口）；指数序列仍缺则归因与量价复盘的相关性维度降级，列入 `data_gaps`，不阻断其余复盘。
   - 资讯搜索落库（可选）：就绪检查后 `mx_search(query=<资讯问句>)` 搜近期资讯并落库 `news_items`——大盘级用缺省 subject（`market`/`_market`，如"今日A股市场要闻"），焦点个股传 `subject_type="stock"` + `subject_code=<6 位代码>`。mx-search 配额与 mx-data **独立计数**（默认各 500 次/日，响应回显 `quota:{skill,used,limit}`），单次返回上限约 15 条（响应内重复条目落库前已按 news_code 去重）；本地配额触顶（`status:"error"`，不调上游）、上游自身日限（code=113）或 `MX_APIKEY`/数据库连接（MCP 读取 `MCP_PG_DSN`，缺失时在 MX 上游前返回配置错误）未配置时跳过本步，资讯缺失记入 `data_gaps`，不阻塞复盘。
3. **读数**：`query_board_data` 取各表当日行——`market_boards` / `zt_pool` 整表取（超预算走落盘通道）；`market_indices` 仅作表 1 量比列可选原值来源：**逐 code 取** 9 大指数（000001/000016/000300/000688/000905/399001/399006/000852/000680）各一次 `query_board_data(table="market_indices", trade_date=<当日>, code=<指数代码>)`（整表千余行必超结果预算，禁止整表拉；缺 code 量比列标"—"并只记一条汇总缺口，缺失不触发核心中止或补采）；`strong_stocks` 是非核心参考项，不进核心读数与缺口判定（`midday` 聚类的既有用法不变）。**收盘复盘广度/量能主口径改为本地日线聚合**：`query_amount_rank(trade_date=<当日>, limit=75)` 一次取回前 75 与 `market_summary`（`stock_daily_qfq` 当日全市场排除北交所的上涨/下跌/平盘/无涨跌幅家数、等权收益、成交额合计，附 pending/混合隔离代码披露；只读、不触发上游）；`market_snapshot` 存在时仅用 `query_snapshot(trade_date=<当日>, aggregate="breadth,amount")` 作交叉披露，两口径家数差并列、不混算，缺失只记 `data_gaps`、不触发核心补采/中止。`market_snapshot` **不整表拉**（全市场约 5900 行、约 3MB）；旧版 server 无聚合/排序时走**落盘通道**（stdio JSON-RPC 驱动同一 MCP server 的 tools/call，结果落盘后本地取数，仍走 MCP 工具层、不直连数据库）：
   ```bash
   python skills/daily-review/scripts/mcp_dump.py --tool query_snapshot \
       --params '{"trade_date": "<yyyymmdd>"}' \
       --out /tmp/qstock_<yyyymmdd>/snapshot.json --local-aggregate breadth,amount
   ```
   server 路径缺省 `.venv/bin/qstock-mcp`（`--server` 可覆盖）；上述 `query_snapshot` 落盘通道仅作旧版 server 的快照交叉披露回退（主口径由 `query_amount_rank` 的 `market_summary` 提供，前 75 取其 `rows`/`details`）。lhb 各表有数据则一并取（`lhb_basic` / `lhb_stock_statistic` / `lhb_yyb_capital` / `lhb_yyb_most`）。**取数纪律：所有历史序列取数以 `trade_date` 为上限**——`query_daily_qfq` 显式传 `end=<trade_date>`（否则 `end` 缺省为执行日，执行日晚于复盘日时会把执行日盘中行带进序列末点）；`query_index_daily` 支持 `start`/`end`/`limit`，显式传 `end=<trade_date>`（runner 即如此），取回后仍按 `≤ trade_date` 过滤兜底再喂管道。近期资讯经 `query_news` 读库（按资讯发布时间倒序）：大盘级 `query_news(subject_type="market", subject_code="_market", start=<近 7 日起>, limit=10)`，焦点个股按 `subject_type="stock"` + `subject_code` 同法读取；`count:0`（库内无资讯）属正常，非错误。新增块的取数路径：
   - **指数历史**：就绪检查已逐指数取回 60 根（`query_index_daily(index_code, end=<trade_date>, limit=60)`，rows 按 trade_date 升序，含 OHLCV/amount/turnover_rate/amplitude/change_percent），直接复用，不重复查询。close 模式三表（表 1/2/3）全部复用这 9 条序列与管道末点，零新增查询：收盘/涨跌幅/振幅/成交额取序列末日（复盘日）行（`indices[].daily`），量比仍取 `market_indices` 上游原值（`index_daily` 无 `volume_ratio`，唯一可选来源，缺则「—」并只记一条汇总缺口、不自动补采）；`index_daily` 9 指数当日行齐全是收盘复盘核心就绪条件（60 根窗口不足只降级长窗指标并记缺口，不回判未采集，也不用快照 `latest_price` 兜底收盘价/区间位置）；末日早于复盘日时 `daily` 为 null、三表新字段不计算并入 `data_gaps`，**不得以前一日行冒充当日**。
   - **成交额前 75 名单**：`query_amount_rank(trade_date=<当日>, limit=75)` 提供（`stock_daily_qfq.amount` 降序；`rows` 为 rank/stock_code/amount，`details` 带名称/收盘/涨跌幅）；名单即报告附录表格的数据源，`market_snapshot` 不再作为前 75 来源。
   - **前 75 行业归属（申万成分字典，issue #256）**：逐股 `query_board_data(table="sw_industry_class", trade_date=<当日>, code=<6 位代码>)` 取 point-in-time 归属（`effective_date <= trade_date` 取该股最新生效行，只读 'sw' 体系），返回 `level1_code`/`level1_name`（行业码前 2 位）与 `level2_code`/`level2_name`（前 4 位）及 `effective_date`（归属生效日，供报告注明换口径基准）。`count=0`（字典无该股归属）或名称为 null 时该股按"归属未确认"单列，不得凭记忆归类、不得改用其他口径凑数；字典查询失败或整批缺失记入 `data_gaps`。**归属是每股一次查询（前 75 即 75 次调用）**，整表拉会超结果预算（返回体量超 50KB 服务端从 `stock_code` 序末尾截断并带 `truncated`）。
   - **前 75 个股历史序列**：逐股 `query_daily_qfq(stock_code, start=<trade_date 前推约 90 自然日>, end=<trade_date>)`（明确接受 75 次调用——热门股成交对其指数/板块影响大，是重要因子）；**历史场景一律用 start/end 显式区间**（`days` 与 `start/end` 互斥，且 `days` 以执行日为锚，历史复盘会带进执行日后的序列）。OHLC/preclose 的 10 位小数字符串直接交给指标管道。`error_kind=mixed_adjustflag` 为整窗不可用，`empty_kind=outside_qfq_universe` 为默认 Universe 外（北交所等），分别记录，不得写成普通空数据；单股其他查询失败或行数不足时记入 `data_gaps` 并从相关个股分析中剔除，不中断其余个股。`adjustment_pending=true` 时保留 `pending_event_dates`、note 和涉及行的 `value_origin`/`qfq_anchor_date`，不得误述为当日价格错误。
   - **两市成交额环比基准**：主口径由 `query_amount_rank(trade_date=<前一日>)` 的 `market_summary.amount_total` 取得（`stock_daily_qfq` 当日全市场、排除北交所；runner `market_daily.prev_amount_total` 同源）；环比 = 当日 `amount_total` ÷ 前一日 `amount_total` − 1。`market_snapshot` 存在时仅作交叉披露（两口径家数差并列、不混算），缺失只记 `data_gaps`、不触发补采。
   - **板块历史（板块 5/10 日涨跌前置）**：`query_board_data("market_boards", trade_date=<逐日>)` 逐日取回最近 11 个交易日的全部板块行（**不加 code 过滤**，每日一次调用、本地按板块名过滤；前一交易日探测法同上；单日全板块行约 155 行，远低于结果预算）。只消费申万官网 `board_type=industry_l1/industry_l2` 行：当日为 current，历史为 `backfill --source sw` 的 trend。窗口内 trend 缺日必须逐日列入 `data_gaps`，受影响行业的 5/10 日栏标"—"，不得跳过缺日凑足窗口，也不得调用 `query_sw_board_daily` 或拼接自算结果。存量东财口径行（industry/concept，source 为 NULL/'push2his'）不参与本节计算。本节取回的窗口同时是板块轮动排名矩阵（`board_rotation`，#289）的数据源——**零新增查询**，矩阵按窗口最近 10 个交易日逐日取 `change_percent` 原值，口径与 5/10 日累计列分别注明。
   - **板块估值维度（申万分析报表，T+1）**：`query_board_data("sw_board_valuation", trade_date=<当日>)` 取申万一级/二级板块的换手率/PE/PB/流通市值（万元）/股息率（次晨批 `morning` 落库；当日盘中/晚间复盘时该表当日行尚不存在——T+1 次晨才就绪，收盘版报告不消费本表，次日修订版可用）。
   - **前 75 概念归属（已退役）**：概念板块维度已永久退役——东财口径随 #118 退役、THS 概念承接未过准入闸（issue #119：成分端点 IP 级封禁实测不通，按 #106 弃用方案定稿）——本块不再执行，概念相关栏目（第二节概念强度、第四节概念聚类）整栏不设；存量 market_boards 概念行与成分字典 'em' 体系行仅为历史数据保留只读，不参与求交。
4. **涨停/连板子模块（close 模式）**：编排调用 limit-up-analysis 技能（其自行做数据就绪检查、promote 管道计算并落库 `limit_up.close`）；随后 `query_conclusions(conclusion_type="limit_up.close", trade_date=<当日>)` 读其 payload，取 `summary`/`ladder`/`ladder_detail`/`promote_rate`/`attribution`/`leaders` 编入复盘（第三节 ①② 的梯队、晋级率与龙头点评以此为准）。**midday 模式不调用**（该技能仅 close 模式）：第三节改用 runner `summary.json` 的 `zt_pool`（`overview` 三池家数/炸板率/`consecutive_boards` 原值分布、`industry` 当日申万一级分布、`lookback` 10 日回溯）加 `strong_stocks` 入选理由聚类；严重异动（deviation）不做。三池当日与回溯窗口的取数、缺池判定与换源注记见第三节六块骨架与"三池缺池"红线。
5. **指标管道计算**（输入经临时文件或 heredoc 传 stdin，与 limit-up-analysis 调 promote 同法；退出码语义：0 = ok / insufficient_data，1 = 输入错误，2 = 参数错误）：
   - **指数两两相关性**：7 份 `query_index_daily` 输出组装 corr 输入 `{"status":"ok","series":{<index_code>:{"status":"ok","rows":[...]}}}`；corr 窗口由传入序列长度控制（`--tail` 不适用），按序列尾部切 20 根 / 60 根各喂一次，得 20 日与 60 日两张矩阵（相关性标准口径为涨跌幅序列，两处都用 `--on change_percent`）：
     ```bash
     <corr 输入 JSON> | python skills/indicator-tools/scripts/indicators.py --indicator corr --on change_percent
     ```
   - **个股-所属指数相关性**：前 75 逐股与其所属指数做一次 corr（个股 `query_daily_qfq` 输出 + 该指数 `query_index_daily` 输出两个 series，尾部 20 根，同样 `--on change_percent`），识别跟涨指数还是独立行情。所属指数按上市板归属：沪市主板（60 开头）→ 000001、科创板（688 开头）→ 000688、深市主板（00 开头）→ 399001、创业板（30 开头）→ 399006；北交所个股（4/8/9 开头）无对应主要指数，跳过并标注。**板块相关性不做**（板块历史自初次落库日起积累，深度不满足相关性窗口；板块维度只做 5/10 日涨跌，见下）；个股相关性只对所属指数计算。
   - **大盘量价判定**：上证指数（000001）的 `query_index_daily` 输出直接喂 vol_price（其 rows 含 close/amount，与 `query_daily_qfq` 输出契约同形）：
     ```bash
     <query_index_daily 输出 JSON> | python skills/indicator-tools/scripts/indicators.py --indicator vol_price
     ```
     取输出末点（当日）的 `price_chg`/`amount_chg`/`vol_price`/`divergence`；与两市成交额环比（当日快照聚合 ÷ 昨日快照聚合 - 1）互相印证。
   - **前 75 异常放量标注**：逐股把 `query_daily_qfq` 输出喂 vol_price，取末点 `amount_chg`；`amount_chg ≥ +100%`（成交额翻倍，本 skill 约定口径，报告中注明）的标注为异常放量，列入复盘。
   - **板块 5/10 日涨跌**：对板块轮动节上榜板块，把步骤 3 取回的申万官网历史行重排为指标输入形状（`close=latest_price`，OHLCV/amount 同名直取，数据重排不属于指标计算），喂 chg 管道 `--window 5` / `--window 10` 取末点；价格比值与逐日 change_percent 连乘数学等价（实测差 <1e-4），且不受上游涨跌幅四舍五入漂移影响。含 trend 缺日的窗口不计算，直接按缺口规则标"—"。
   - **连板股偏离值（严重异动监控，仅 close 模式）**：对 `limit_up.close` 梯队的连板股逐股组装 deviation 输入——`{"status":"ok","stock":<该股 query_daily_qfq 输出>,"benchmark":<所属指数 query_index_daily 输出>}`：
     ```bash
     <deviation 输入 JSON> | python skills/indicator-tools/scripts/indicators.py --indicator deviation --windows 10,30
     ```
     基准指数按上市板归属（同个股-指数相关性规则；北交所个股跳过并标注）；**新股（上市未满窗口 + 5 个交易日，以 query_daily_qfq 序列自上市首日起且行数不足判断）传 `--skip-leading 5`**——上市前 5 日无涨跌幅限制，涨跌不计入异动。取末点 `dev10`/`dev30` 对照交易所阈值预警：主板/创业板/科创板 10 日 +100%、30 日 +200%，北交所 10 日 +150%、30 日 +300%（下跌方向：-50%/-70%，北交所 -60%/-75%）；**累计达到阈值的 80% 即标注预警**。"N 日内 M 次同向异常波动"情形不监控（异常波动仅出公告不停牌）。
   - **采信纪律**：相关系数、`price_chg`/`amount_chg`、`vol_price` 形态标签、`divergence`、偏离值累计一律取管道输出，agent 不得手算或改写；`insufficient_data` 处理见"数据缺失红线"。单指标保留顶层 pending 披露，corr 读取 `series_disclosures`，deviation 读取 `leg_disclosures`；任一标的 `error_kind=mixed_adjustflag` 时先剔除并记录整窗不可用，不得让对齐或 `insufficient_data` 掩盖隔离原因。**形态档位词原样引用**：`vol_price` 形态标签（放量/平量/缩量 × 上涨/下跌）与其 `divergence` 一律照抄，正文解释句不得引入其他档位词（例如把"平量上涨"写成"缩量反弹"）——要补量能证据就引 `amount_chg` 数值。
   - **技术状态（close，仅 close 模式）**：runner 已对关注池运行 `price_action` / `volatility_state`；agent 只读 `summary.json.technical`，不另行手算 K 线、ATR、带宽、分位、MACD 或触发条件。
6. **生成产物**：agent 手写结构化结论 JSON 与 markdown 复盘报告（内容框架与报告格式见下）。所有数字必须来自步骤 3–5 的查询与管道结果，绝不编造；归因叙事由 agent 撰写，但每个数字必须锚定 query / corr / vol_price 的输出。close 模式按 ADR 0040 生成正式（A）、决策（B）、一页速览（C，可选但用户要多变体时产出）三个变体；midday 保持单版本。
7. **报告落盘**：全部写入 `skills/daily-review/reports/`（目录不存在则创建）：A `daily_review_<yyyymmdd>_close.md`；B `daily_review_<yyyymmdd>_close_predictive.md`；C `daily_review_<yyyymmdd>_close_onepager.md`；midday 为 `daily_review_<yyyymmdd>_midday.md`。正文 `report_path` 必须与实际文件逐字一致。
8. **结论落库**：`save_conclusion(subject_type="market", subject_code="_market", trade_date=<yyyymmdd>, conclusion_type=<类型>, payload=<结论 JSON>)`：A 用 `daily_review.close`，B 用既有 `daily_review.close_predictive`，C 不落库（路径写入 A 的 `report_variants`）；midday 用 `daily_review.midday`。payload 必须含 `report_path`（报告相对仓库根的路径）与对应 `report_version`/`report_style`。**返回 `status != "ok"` 即中止复盘**，向用户报告失败原因与已生成产物的位置——不产生"分析了但没存下"的假象，落库成功才算复盘完成。
9. **核验（可选）**：`query_conclusions(subject_type="market", trade_date=<yyyymmdd>, conclusion_type="daily_review.<mode>")` 确认落库行存在且仅一行；重跑时步骤 8 的 `save_conclusion` 返回 `outcome: "updated"`。

## 故障中止分支与异常报告

**触发线**：步骤 2 补采/分段重试后，收盘复盘核心输入 3 槽位（`index_daily`/`market_boards`/`zt_pool`）加日线覆盖判据（`stock_daily` 台账 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行；覆盖不足按无台账=未采集、`error`=采集失败计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪）在 CLI 输出 JSON 或采集台账中 `status=error`（`error_kind` 为 `upstream_unreachable` 或 `fetch_failed`，三态契约见 ADR 0007）→ 进入"故障中止分支"（见下节），落异常报告、今日无复盘。**`market_snapshot` 已移出核心输入**：缺失/`error` 只记 `data_gaps`、不触发核心补采或中止。**不以 CLI 退出码单独判定**：`close` 可因可选 `lhb` 段 error 返回 exit 1 而其他段正常，此时不触发中止，只在 `data_gaps` 记录 lhb；CLI `indices`（quote 截面段，含 `date_mismatch`）或 `strong_stocks` 的 `error` 不再单独触发收盘复盘核心中止；`index_daily` 当日行已齐全时不因陈旧 error 台账中止。第四态 `planned_absent` **不在触发线内**——计划缺席非故障，失败 section 清单不得收录 planned_absent 的 section（见模板末"计划缺席（非故障）"节）。

**动作（顺序执行）**：

1. **立即中止复盘**：不执行后续步骤，不落库任何结论（无 `daily_review.<mode>`），不写复盘报告——故障场景不降级出报，宁可今日无复盘。
2. **落异常报告** `files/daily_review_<yyyymmdd>_anomaly.md`（仓库根 `files/`，沿用阻塞清单命名），模板如下。
3. **向用户复述要点**：缺哪些 section、三态分类、建议（稍后重试 / 今日无复盘）。

异常报告模板：

````markdown
# <yyyymmdd> 每日复盘异常报告（未产出复盘）

- **日期 / 模式**：<yyyymmdd> / <close|midday>
- **状态**：复盘中止于数据就绪阶段；未落库结论、未产出复盘报告。
- **建议**：<稍后重试（upstream_unreachable，附工具 retry_advice）/ 今日无复盘>

## 失败 section 清单

| section / 表 | 三态分类 | CLI / 工具报错 |
|---|---|---|
| <boards> | upstream_unreachable | <工具返回的 error 串> |
| <market_snapshot> | upstream_unreachable | <...> |

## 关键证据

- 工具返回：`error_kind` / `retry_advice` / `attempted_sources` 逐源明细（含逐源 failure_kind）原样摘录，区分单源问题与集群性故障。
- 主机侧可达性复测（在主机执行并附结果；探针覆盖收盘后批七 section 的承载源与 fallback 链，issue #121 定稿——不再探测东财）：
  ```bash
  # 腾讯（快照/指数/个股日线主源；200 即通）
  curl -s -m 8 -o /dev/null -w "%{http_code}\n" "https://qt.gtimg.cn/q=sh000001"
  # 新浪（快照/指数 fallback 第 2 位；上游校验 Referer，缺省 403）
  curl -s -m 8 -o /dev/null -w "%{http_code}\n" -H "Referer: https://finance.sina.com.cn" "https://hq.sinajs.cn/list=sh000001"
  # 申万官网（boards 行业段单源；WAF 要求浏览器 UA，裸 curl 可能 508——带 UA 复测）
  curl -sk -m 8 -o /dev/null -w "%{http_code}\n" -H "User-Agent: Mozilla/5.0" -H "Referer: https://www.swsresearch.com/institute_sw/allIndex/releasedIndex" "https://www.swsresearch.com/institute-sw/api/index_publish/current/?indextype=%E4%B8%80%E7%BA%A7%E8%A1%8C%E4%B8%9A&page=1&page_size=1"
  # 同花顺官方数据服务 fuyao（zt_pool 三池单源，ADR 0024；X-api-key 取仓库根 .env 或
  # 环境变量 HITHINK_FINANCE_API_KEY。无 IP 封禁语义；限流与网络/5xxx 各 (1,2,4)s × 3 次有界重试）
  .venv/bin/qstock-scheduler limitpool --probe   # 单次最小请求 page=1&size=1，不落库
  # 交易所官方（lhb 主源，深所 JSON 零鉴权探活）
  curl -s -m 8 -o /dev/null -w "%{http_code}\n" -H "Referer: https://www.szse.cn/disclosure/deal/public/" "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1842_xxpl&TABKEY=tab1&PAGENO=1&random=0.1"
  ```

## 已落库部分

<本次已成功 section 与行数；已落库数据保留，恢复后经对应固定 CLI 分段幂等补采缺失分段，不必整把重抓>

## 计划缺席（非故障，不触发中止）

<当日 status=planned_absent 的 section 及缺席原因（note 原样摘录）；计划缺席是已定方向待接线的迁移占位，本节仅为信息记录——该类 section 不进入上方"失败 section 清单"，无本节时整个删掉>
````

## 板块节缺口：申万官网行情（current/trend 缺失）

**唯一正式口径**：板块轮动节只消费申万官网发布指数——当日 current、历史 trend。`query_sw_board_daily` 的 `sw_amount_weighted` 是研究/诊断口径，与官网指数的对齐尚未经 #228 证明；本 skill 任何日期都不得调用或引用其数值，不得以"口径断交"为由把另一套算法写入正式报告。

**当日 current 缺失**：步骤 2 经 `sw-boards` 补采后判定为非故障空数据时，板块轮动节整节按缺口处理，不填替代数值，`data_gaps` 记录缺失表、日期和台账归因；总论不写板块主线方向，可写"板块节数据缺口"。其余数据就绪的章节照常出报；boards 段 `status=error` 仍走故障中止分支，不在本节降级。

**历史 trend 缺失**：逐日披露缺日。当日 current 行齐全时当日栏可正常出数；5/10 日窗口含缺日的行业，对应栏标"—"并入 `data_gaps`，不得跳过缺日改用较短窗口冒充 5/10 日，也不得把 current/trend 与任何自算结果拼成同一序列。板块轮动排名矩阵（#289）在缺日时**该日期整列标「—」**（`board_rotation.<type>.<side>[].rows` 为空），同样不跳过凑窗。历史模式禁用一切采集/写 CLI，只按台账归因。

**结构性不提供字段**：官网 current/trend 不提供涨跌平家数、成分覆盖、成分数或停牌剔除统计，报告不设这些栏目，不用自算补入，也不把它们列为官网字段缺口。板块表只保留代码、名称、当日涨跌、5 日、10 日、成交额等官网实际提供或可由其历史行计算的字段。

**后续修订**：官网 current/trend 就绪后可重跑修订报告；修订仍只读官网事实，不补做历史自算。#228 得出对齐结论并有新的明确消费决策前，本规则不变。

官网 current/trend 三场景演练：`skills/daily-review/examples/board_section_official_gaps.md`。

## v4 技术状态（close，proposal.1）

- **唯一数据源**：`summary.json.technical`。计算口径、阈值与暖机边界唯一归 `skills/indicator-tools/SKILL.md` 的 `price_action` / `volatility_state`；daily-review 不复制公式，不另写运算脚本，不新增 MCP 工具。
- **正文嵌入**：§一、§二、§四各选会改变判断的关键对象，用紧凑表 `对象 | 当天价格表现 | 波动与成交 | 趋势倾向 | 判断或突破状态`。先给一句明确结论，再解释表中少数关键证据；不要把完整计算字段和逐项条件搬进正文。
- **必须翻成中文**：报告不得直接展示英文状态枚举。`neutral` 写「中性/平稳」，`compressed` 写「压缩」，`expanding` / `expanded` 写「扩张/局部扩张」，`pullback` 写「回撤」，`bull_continuation` 写「多头延续」，`rebound` 写「反弹」，`bear_continuation` 写「空头延续」，`upside` / `downside` 写「向上突破/向下破位」，`confirmed` / `failed` 写「信号继续有效/信号失效」。K 线、MACD、DIF、DEA、ATR、布林线等通用金融术语可用，首次出现时用中文解释，不展示 `background`、`macd.bias`、`trigger.direction` 等程序路径。
- **分层解读**：正文分别说清价格行为、波动与成交、趋势倾向、突破是否成立，不混成一个「技术分」。压缩不等于马上变盘，MACD 倾向不等于确定方向，单根大实体或触轨不等于突破确认；proposal.1 不提升核心结论强度。
- **附录 G**：只给正文引用对象的最近 10 根数值表与关键状态，表头和说明也用中文。完整阈值、历史根数和复核细节可放附录，正文不写「照抄产物」「不手算」「空值」等执行过程。采用文字/表格，不生成图片。
- **降级**：历史不足或没有行情时，正文直接写「暂不判断」或省略该对象，影响结论时在附录 F 说明；midday 全部跳过，不以前一交易日冒充当日完整 K 线。

## 复盘内容框架（v5：跨日连续性 + 决策主线 + 增强维度 + 附录）

**写作目标**：报告是当日市场判断与下一交易日观察清单，不是查询结果汇编。正文只保留会改变市场判断、主线认定或次日观察的内容；其余明细进入附录，`summary.json` 仍是完整机器可读产物。v5 适用于 close 模式；midday 沿用既有午市内容与格式。

**版本定位与表达边界（ADR 0040）**：

- **A 正式 v5**（`report_style="formal"`，落 `daily_review.close`）：决策/风险优先、条件情景化；不含无数据依据的点位、概率或买卖动作。
- **B 决策版**（`report_style="decision"`，落既有 `daily_review.close_predictive`）：可含由 OHLC/均线派生的关键价位、显式标注「主观判断、非回测概率」的情景权重，以及次日 10:30 首根 60 分钟线的可观察条件与阈值；**不得预填未发生的盘中数据、不得写买入/减仓/止损等动作指令**。任何 60m 条件只写条件与阈值、不进正式版。
- **C 一页速览**（`report_style="onepager"`，只落文件）：≤35 行，聚焦跨日断档、CLV、板块放量贴地暴跌探针、周线高低位结构与业绩排雷；不写操作指令。
- 三个变体共享同一事实集与口径，差异只在呈现与前瞻表达强度；A/C 不得出现 B 的点位与主观权重，B 也不得把主观权重写成统计概率或保证收益。所有版本都必须保留数据缺口与口径声明。

**成稿纪律**：

- **结论先行**：每个二级章节先用 1–3 句回答「今天到底怎么样」，再给关键表格和证据。证据足够就明确写「今日没有确认主线」「权重只是防守」等结论，不把每句话都写成模棱两可的「可能、关注、待观察」。证据不足就写「暂不判断」或留空，不能为了填满模板硬写。
- **面向读者，不暴露实现**：复盘正文不得出现数据库表名、字段名、JSON 路径、工具函数名、英文状态枚举、命令行、报错堆栈或取数/重试过程。数据来源和统计口径用中文表达，例如「当天没有指数日线和快照」「平稳 70 / 压缩 18 / 扩张 4」。内部标识只能留在供复核的附录，且不影响正文阅读时也优先翻成中文。
- **不写思维过程中间态**：正文只呈现最终判断、支撑判断的关键证据和必要反证。不得写「事实 → 交叉验证 → 结论」「照抄 summary」「不手算」「本次未重算」「不提升结论强度」等生成过程，也不逐条交代为何排除一个信号。确实需要说明口径时，在具体句子后标注「见附录 F/G」，由附录承接。
- **使用通用、口语化表达**：把「指数与广度背离」写成「指数有支撑，但多数股票走弱」，把「父子同向」写成「一级和二级行业一起上涨」，把「分位桶」写成「价格位置分组」，把「额态」写成「成交额变化」。「中军」「三轴」「触轨」等圈内缩写若没有必要就不使用；确需使用时先用一句中文定义。
- **大胆分段**：报告标题用一级标题，主要章节用二级标题，章节内部按「结论 / 数据 / 技术状态 / 风险」等主题使用三级标题。一个段落只讲一个意思，通常 1–3 句；不要用长分号把事实、解释、口径和反证塞在同一段。正文表格优先 4–6 列，过宽或需要长句的字段拆表或改成短段。
- **三层表达**：表格给事实，紧随其后的短段给明确解读，末节只给可观察的条件情景。每个数字必须能追溯到查询或指标结果，但追溯关系放附录，不在正文展示程序字段。推断不得写成已发生事实。
- **唯一出处**：同一数值只在一张主表或一个正文段落出现，其他位置引用章节或结论。核心结论不复述涨跌停、晋级率、成交额等明细数字。重复数据、无解释价值的表格和没有临近阈值的清单直接省略。
- **正文预算**：close 模式 A 从标题到「七、下一交易日观察」约 180–280 行，B 不超过 350 行，C ≤35 行；完整矩阵、逐股清单与数据质量记录不计入正文。不得为压缩正文省略会影响结论方向的反证或数据边界，也不得以控制行数为由压缩必要分段。
- **并排用左右合表**：同类窄表合并为一张 Markdown 表的左右两组列，例如 `排名 | 领涨行业 | 涨幅 | 领跌行业 | 跌幅`；净买/净卖、高分位/低分位同理。合并后超过 10 列或长文本难以阅读时仍分表。
- **附录按需生成**：只保留正文实际引用的附录；空表、全 null 表、原始 JSON、工具报错堆栈、重复运行日志不进报告。附录 F 只记录会影响结论的数据缺口、统计口径和复现信息，不记录成功的重试、调用次数对比等无关过程。
- **复盘时点隔离**：历史复盘只使用 `trade_date` 当日及此前信息。席位次日溢价、事后题材验证等使用复盘日之后数据的研究另文输出，不进入当日报告，也不作为当日结论的证据。

0. **核心结论**（正文开头，替代长段总体立场）：一张 4–6 行表 `维度 | 结论 | 详见`，维度固定覆盖大盘/风格、跨日状态、板块主线、情绪结构、成交结构、次日关键矛盾；「详见」只写章节或附录引用。结论要直接回答市场状态，每格一两句，不展开数字与个股点评。

1. **一、跨日连续性与市场状态**：
   - 用 `drawdown_indicators` 与 `market_daily_series` 回答「今天是第几天、相对常态放量还是缩量」，先写结论再给近 3–6 个交易日的 `交易日 | 上涨 | 下跌 | 等权收益% | 成交额 | 环比%` 紧凑表；连续性指标（上证连跌天数、两日累计跌幅分列指数/广度、当日成交额相对前 5 日常态均额与中位数）必须来自 runner，缺失标「—」并进附录 F，不得手算或拿更早快照拼凑。
   - 板块放量贴地暴跌探针命中项在此或第三节同步点名，阈值必须注明「用户决策、未验证」；只作次日惯性下杀风险提示，不写成已验证概率。若当日无 `market_daily_series` 或缺失日，不使用相邻日期插值，也不写「全市场 CLV 分布」（无数据路径）。
2. **二、指数与多数股票表现**：
   - 正文主表只列有当日行情的指数：`指数 | 收盘 | 当日涨跌% | 成交额(亿元) | 20日涨跌% | 20日区间位置% | 均线状态 | CLV`。九指数固定顺序仍用于完整附表；当日无行的指数不在正文铺整行「—」，在数据质量附录说明影响。
   - 涨跌家数、分市场广度、两市成交额与环比放一张小表 `指标 | 当日 | 前一交易日 | 变化`；昨日快照缺失时「变化」标「—」，量能解读改用日线聚合与 `vol_price`，并明确口径。
   - **全天时序**：增加一张 4 时段紧凑表 `时段 | 指数平均值/上涨数 | 前75焦点池平均值/上涨数（覆盖率）`，数据只取 `minute60.timeline`：指数层为9大指数；焦点池为成交额前75中已有60分钟数据的子集（用前75/核心权重股替代板块分钟线，披露 `covered/expected` 与 `partial/low_coverage`）；未达50%覆盖或 `low_coverage=true` 时只作方向参考，不得称为全市场，不把指数层与焦点池混算；不得用单根或尾盘60m预测次日或作买点。无数据则写缺口。
   - 表后按「市场状态 / 风格 / 量能」组织短段，先写结论再补证据，不逐指数复述表格。完整三表（行情与量能、5日/20日均线、近 5 日序列、20 日平均成交额与区间上下沿）放附录 A；午市仍只给现行九指数单表。
3. **三、板块轮动**：
   - 正文只给当日一级、二级行业两张左右合表，各取前 3–5：`排名 | 领涨行业 | 涨跌幅% | 领跌行业 | 涨跌幅%`。四张 10 日排名矩阵与 5/10 日累计极值完整表移附录 B。
   - 用一张「方向判断表」完成结构化概括：`方向 | 支持证据 | 缺少的证据 | 结论`。同时检查一级/二级行业是否一起上涨、近 5/10 日是否持续、成交额前列是否有代表股、涨跌停是否配合。只列 2–4 个关键方向，必须同时写支持与缺失证据；证据不足就直接写「没有确认主线」，不能只按当日涨幅封“主线”。
   - 板块表与正文对正文引用板块披露 CLV（一字标「一字」，不写 0/1）；探针命中表只列命中板块（`板块 | 当日涨跌% | 成交额放大 | 收盘位置`）并注明阈值未验证。申万官网 current/trend 口径、缺日与退役字段规则不变。正文不单设“明日观察”，统一汇入第七节。
   - **热门板块画像**：用 `hot_boards` 对当日一级/二级热门板块各取前3–5，表格 `板块 | 当日% | 5/10日排名 | 成交额较前5/前10日均额 | 领涨票 | 核心容量票`；10日排名取 `rank_10d`（同时给 `rank_5d`/`rank_today`），量能取 `amount_ratio_5d`/`amount_ratio_10d`（>1为放量、<1为缩量；缺历史标「—」）；领涨票/容量票只来自前75归属该板块个股（`leaders` 按涨幅、`capacity_stocks` 按成交额），为空时说明前75无对应样本，不得声称全板块全量。
   - **历史对比与阶段定位**：用 `board_history_compare` 给本月至今 vs 上月（窗口内完整月）vs 去年同月 vs 去年全年的板块收益/排名对比，至少列出本月前5–8与排名变化最大方向；历史锚点缺失/不足时标「—」进附录 F。用 `top75_flow.stage_note` 与 `share_stats` 描述前75集中度在自身30日的分位、高成交方向涨跌与当前阶段特征（如「高集中+多数下跌=拥挤/分歧阶段特征」），明确描述性、未验证预测力。
   - **板块联动**：用 `board_linkage` 给最近20日一级板块、二级板块及跨级（一级×二级）相关系数最高的若干配对（含同向比例与共同交易日数），只作历史联动描述，不作领先预测、不构造交易信号；样本不足/常数序列不输出配对。
4. **四、涨停/连板、龙虎榜与成交额前 75**：
   - **情绪概览**：三池家数、炸板率、最高连板、晋级率各只在本节出现一次；梯队用 `高度 | 家数 | 代表个股` 紧凑展示。`limit_up.close` 仍是 close 模式梯队、晋级率与龙头点评的唯一来源；其缺失时按原降级规则处理。ST 只读 `zt_pool.is_st` 原值，不用名称前缀或 `stock_daily_qfq.is_st` 推断。
   - **龙头与结构**：只列最高板、次高板及有代表性的断板/炸板股，字段 `代码 | 名称 | 板数/状态 | 首封时间 | 板型 | 涨停原因标签 | 行业确认`。`reason_type` 只称「涨停原因标签」，可归纳当日标签，但不构造“20 日概念活跃池”、不输出概念强度，也不把标签共现当作已验证题材因果。
   - **行业交叉确认**：只列与主线判定有关的行业，合并 `行业 | 涨停 | 跌停 | 炸板 | 与行业指数/前75的关系`。完整行业分布、10 日回溯、跌停/炸板明细移附录 C。封板节奏与封单额仅在能解释当日情绪变化时给摘要，不铺全量分布。
   - **严重异动**：仅列达到交易所阈值 80% 预警线的实际标的及管道输出；没有时写一句“无临近阈值标的”，不外推下一日偏离值。
   - **龙虎榜独立块**：按股票去重后，用左右合表给净买/净卖各前 5（代码、名称、净额），再概括机构/游资/北向的主要方向。`lhb_stock_statistic` 统一称「近 60 日历日上榜常客（库内自算）」。原始 `lhb_basic` 全字段、重复上榜原因和席位明细不进正文；次日溢价回测另文，不与本节混写。
   - **成交额前 75 结构**：一级、二级行业聚类优先左右合表，各列前 5，并分别补 `其他行业` 与 `归属未确认` 行；只数、成交额、占比必须各自闭合到 75/75（或明确实际有效覆盖数），合计行只出现一次。「覆盖 75/75」只指归属查询成功率，与表内行覆盖分开表述；前 75 合计成交额占两市成交额的比例必须给出，分母取第一节日线聚合主口径两市成交额。正文用一张结构表回答“谁在支撑/拖累指数”：`分组 | 只数 | 成交占比 | 当日表现 | 结论`；分组只选当日有解释力的价格高/低位置、近 30 日常客/新进等，不机械堆齐所有分组。52 周中位数、差值、分位与 30 日次数的完整 75 股数据合并为附录 D 的一张逐股表；A1/A2 绝对差跨股榜不进入报告，A3/A4 分位榜与 B1/B2 次数榜若有助于正文结论，分别左右合表放附录 D。
   - **前75节奏与ATR回撤**：用 `top75_flow` 写清当日前75成交占比处于自身30日序列的分位（附近30日区间/均值）、新进/退出名单数量、`persistent_20plus`/`frequent_10_19`/`new_or_streak1` 家数及连续上榜代表；再用 `top75_breadth` 说明高成交方向上涨/下跌家数与等权收益，禁止把集中度直接写成确定预测。用 `top75_atr_risk` 发布前75 ATR 回撤观察：`代码 | 收盘 | 近10日高 | 回撤/ATR | 1ATR区 | 2ATR区`（可只列进入1ATR/2ATR区或回撤最大的前5–10只），必须注明以近10日最高价为参考、≥1×ATR14为1ATR观察区、≥2×ATR14为2ATR观察区，仅描述性、不构成止损指令/买卖建议；ATR缺失标「—」。
   - **绝对金额/比例唯一出处**：前75相关金额、占比、ATR倍数只在 §四 或附录出现一处，正文核心结论只引用结论不复制明细。
5. **五、结构与外部变量**：
   - **周线成色**：用 `weekly_labels` 披露核心指数/正文引用板块与个股的 `dist20`、`bias10`、`ret4` 与 `w_bull`；强制写「周线标签只作结构成色与风控阈值，不作下周涨跌择时器」。明确 `bias10 >15%` 警戒、`>20%` 禁追买、`>30%` 高危（用户风控阈值），高位股按距 20 周线距离分层，不把「周线多头」直接写为安全买点。缺周、非规范周排除与 `null` 如实披露。
   - **60 分钟线**：只描述 T 日日内路径与分层台账，标注「描述性/探索性，口径未验证」。正文只用当日就绪层；指数层、全市场聚合层、窄池明细层独立披露，未达门槛写缺口与四标签，不得用就绪层冒充未就绪层；全文时序使用 `minute60.timeline`（指数+焦点池子集，partial/low_coverage 明示，焦点池不等于全市场）；不得用单根或尾盘 60m 预测次日、作买点或进排序，不得再称下影线/尾盘收回为承接。决策版可在「下一交易日观察」写 10:30 首根 60m 的可观察条件与阈值，但不预填数据、不写买卖动作。
   - **海外收盘锚点**：固定 4 锚点（费城半导体、纳斯达克综指、英伟达、纳斯达克中国金龙）表格，披露最近已收盘美股交易日、是否昨夜新收盘、时点滞后与说明；`null`/旧行/休市待确认不得说成已确认的昨夜新收盘，缺失标「—/缺失（不伪造）」。只作开盘方向与外部情绪参考，不进 A 股个股/板块隔夜荐股打分或排序。
   - **财报排雷与一致预期兑现门槛**：用 `financials` 列排雷与兑现门槛摘要（如亏损/高负债/现金流失衡、Q4 隐含环比门槛、低 PE 陷阱），并声明单季差分、法定披露截止日保守近似、`report_date_ms` 不可信、银行不适用毛利率/研发、金额万元；不得作增速排名预测因子或选股排序因子，不宣称预测力。
   - **妙想增强槽位**：`mx_consensus` 只进一致预期兑现门槛，`mx_flow` 只作辅助交叉证据；二者均为非核心、非预测因子，不作独立买点、不进隔夜评分或选股排序。按台账披露样本数、池日期/回退、缺失/多余实体、部分失败、顺延、TTL/样本年龄；空结果（如 0 行）只作缺口披露，不得编造已接入数据。
   - 各增强块只在有数据且影响判断时进正文，其余完整明细放附录并在附录 F 汇总缺口；不把本节写成查询结果汇编。
6. **六、综合判断**：
   - 按「上涨靠什么 / 下跌集中在哪里 / 量价与风格」组织，每项先给最终判断，再列 2–3 个关键证据和必要反证。证据表只保留 3–6 个关键板块，完整行业数据由第三、四节附录承接；龙虎榜不作归因要素。
   - 量价正文用中文引用上证当日涨跌、成交额变化、量价形态与是否背离，严格沿用指标结果，不把「平量」改写为「缩量」。相关性正文只写 20/60 日最高、最低配对及结构含义，完整矩阵移附录 E。**RS 不进入正式日复盘**：探索类 RS 曲线及采样点保留在 `summary.json`/`render.md` 供研究，默认不进入报告附录或结论 payload，也不参与主线和次日判断；用户单独要求 RS 研究时另出研究文档并保留「探索类指标，口径未经验证」标注。
7. **七、下一交易日观察**：
   - 全文只在这里集中写前瞻，一张 3–5 行表：`优先级 | 观察对象 | 当前判断 | 判断继续成立的信号 | 需要修正判断的信号`。至少覆盖指数/风格、主线持续性、情绪梯队、量能；有实际严重异动或已核实外部事件时再增对应行。
   - 信号必须是下一交易日可观察的相对变化或事件，例如“成长指数收复 MA20 / 继续远离 MA20”“主线由子行业扩散到一级行业且出现成交中军 / 领涨子行业退回且三池确认消失”。不得只写“关注走势”“注意风险”，也不得给无数据依据的点位、概率或确定性涨跌预测。B 决策版可增列由 OHLC/均线派生的关键位、标注主观权重的情景与 10:30 可观察阈值，但必须写成条件与证伪线，不写买卖动作、不写未发生数据。
   - 当前状态只引用前文，不重复数值；确认与失效条件应尽量对称，使读者能判断原结论何时需要修正。政策、公告、资讯等增量风险只有在有来源时才写，并按资讯约定标注。计划缺席字段、永久退役维度和官网结构性不发布字段不是增量风险，不列入本节；需要时只写推断限制。

**附录与数据质量**：附录 A 指数完整三表；附录 B 板块历史矩阵；附录 C 三池与龙虎榜明细；附录 D 前 75 合并逐股表；附录 E 相关性矩阵；附录 F 数据缺口、统计口径与复现信息；附录 G 技术状态与最近 10 根（仅正文引用对象）。附录 F 用 `对象 | 数据或口径限制 | 归因 | 对结论的影响` 汇总真正影响结论的事项，并记录生成时点与 MCP 工具数、取数摘要路径、请求/耗时/失败数、临场补取计数（与 runner 分列）和结论保存结果；能力断言附核实时点。报告中的对象名称、状态和缺口说明统一用中文，不直接罗列库表字段。环境未配置、采集失败等只在确实影响某项结论时登记一次，不在各章反复解释。判定仍只使用「就绪、未采集、采集失败、上游确认无数据、计划缺席」五类，补充说明放归因列；强势股（`strong_stocks`）为收盘复盘非核心参考项，缺失不阻断、不进核心缺口判定。

内部计算字段名以实际查询返回为准；库内金额字段统一为**万元**（ADR 0006），报告展示为亿元时按万元 ÷1e4 换算。**报告展示名必须翻成中文，不能直接照搬数据库表名、字段名或程序枚举。**

**v5.1 归因增强缺口规则**：`minute60.timeline.focus_pool.partial/low_coverage` 时须在正文/附录 F 标注覆盖率，不得写成全市场；`hot_boards` 的领涨票/容量票为空时写「前75内无对应样本」而非编造；`top75_flow` 缺日/缺比例时标「—」并进 `data_gaps`，阶段描述只作描述性判断；`top75_atr_risk` 仅描述性风险刻度，不写止损指令；`board_history_compare` 缺历史锚点/样本不足时标「—」并记缺口；`board_linkage` 样本不足或常数序列不输出配对。

## 口径附注（W6）

- **振幅口径**：振幅取 `index_daily` 复盘日当日行，与收盘、涨跌幅、成交额同源；字段非空时直接取现值，为 null 时才按（当日最高 − 当日最低）÷ 昨收 × 100% 派生并明确标注「（派生）」，派生输入不足则标「—」，不得用其他交易日补值。现值与派生不得混写，报告须写明本日振幅来源。
- **资金流字段永久弃用**（issue #113，spec #111/#102）：板块/概念维度的主力资金净流入等资金流字段为永久弃用面——已从采集清单删除（无任何抓取/落库路径），报告不设该栏目、`data_gaps` 不列、不降级表述；历史报告中该栏目为弃用前产物。类似弃用面（整 section）从采集清单删除后同样不得出现在任何报告/落库尝试中。
- **概念维度永久退役**（issue #119，spec #111；调研 #106）：概念板块维度（概念强度栏目、前 75 概念聚类、个股概念归属）为永久弃用面——THS 概念成分端点准入闸实测未过（q.10jqka.com.cn 成分分页端点对本机 IP 级封禁，带有效 hexin-v + Referer 首请求即 403 Nginx forbidden，2026-10-20/10-25 两次独立实测同结论），按 #106 弃用方案定稿。报告不设概念栏目、`data_gaps` 不列（弃用面非数据缺口）、不按缺失降级；存量 market_boards 概念行与成分字典 'em' 体系行保留只读，不参与任何计算；领涨股/成分交叉命中无自算来源，一并弃用。
- **申万板块口径与三字段缺席**（issue #118，spec #111）：boards 行业维度主口径为申万官网双级（board_type=industry_l1 一级 31 / industry_l2 二级 124），历史经 `backfill --source sw` 深至 1999；申万不发布的量比/领涨股/资金流三字段按 planned_absent 语义处理——`sw-boards`/`close` 响应 `planned_absent_fields` 与采集台账 detail 机器可读声明，列恒 NULL，不设栏目、不入 `data_gaps`、不表述为数据缺口；板块估值维度（换手率/PE/PB/流通市值/股息率）为 T+1（次晨批落 `sw_board_valuation`），收盘版报告不消费、次日修订版可用。
- **炸板率**（单点定义 + 换源口径）：炸板率 = 炸板家数 ÷（涨停家数 + 炸板家数）× 100。全报告唯一数值出处是第三节（`zt_pool.overview.zb_rate_pct`），其他节引用结论不复述数字。**换源口径**：`zt_pool` 三池自 20261218 起由同花顺官方 REST（fuyao）单源采集（ADR 0024），官方池**含 ST**（旧 dataapi 源不含），涨跌停家数与炸板率按官方口径解释——换源日前后**不作同口径跨日比较**（20261218 换源量化差：旧 57/20/17 vs 新 50/12/17，炸板率 25.37% → 22.97%；仅作换源注记，不用于推断趋势）。**池口径须披露**：涨停 / 跌停 / 炸板家数一律注明池口径（官方池含 ST；是否含北交所按库内池实际成分声明），库内池家数与官方公开家数不一致时须披露差异与数量，不得径称"全市场涨停 N 家"。**子池采集边界**：现行 `limitpool` 自动采集三池（zt / dt / zb 各自独立成败，部分失败只写在台账 `detail` 的 `partial_error=` 段）——某池当日无行（未采集 / 采集失败）时该池口径不可用，三池口径（含炸板率）仅在库内当日各池已有行时成立；缺池按数据缺失披露，不手算、不以涨停池替代、不写成"上游确认无数据"。
- **板块轮动 / 板块趋势**（#289 词条，见 `CONTEXT.md`）：**板块轮动** = 每日领涨/领跌榜的换手与名次迁移（读数 = §二 排名矩阵，看"换没换"）；**板块趋势** = 同一板块跨日累计方向与延续性（读数 = §二 5/10 日累计列与极值表，走 `chg` 管道末点）。两者不同源、不同窗口语义，报告中分别注明口径，不互相替代。
- **52 周分位 ≠ 20 日区间位置**（#294 M3 非目标）：`pct_rank`（52 周分位）= 该股当前收盘价在其**自己** 52 周（T 前推 365 自然日内交易日）收盘序列里的排名百分位（`≤ 当前值的根数 ÷ 有效根数 × 100`，0~100，管道 `pct_rank --on close` 输出）；「20 日区间位置」= `(c − rolling_min20) / (rolling_max20 − rolling_min20) × 100`（第一节指数三表）。两者**不是同一口径，名字不得混用/互换**；52 周中位数同理只认 `window_median` 管道输出，agent 不得手算。
- **相对强弱（RS，探索类指标，口径未经验证）**（#317 V3–V10，词条见 `CONTEXT.md`）：定义 `RS_t(板块, 指数) = 板块 20 日累计涨跌幅_t − 该指数同窗 20 日累计涨跌幅_t`，对 9 个指数分别各算一条（90 条曲线）；板块样本 = 申万二级 5 日累计涨跌幅 top5 + bottom5；曲线取 T-19..T（板块序列 40 交易日）；斜率 = 20 点最小二乘（`slope --window 20`，%/交易日）。**不做回归/拟合/beta/R²**；`summary.json` → `board_rs` 仅作研究留痕，v3 正式报告与结论 payload 默认不消费、不展示。用户单独要求 RS 研究时另文输出，并保留探索类标注。
- **corr 序列末日剔除**：corr 输入序列末日早于 `trade_date` 的（该标的当日无有效数据），剔除该序列并在矩阵旁标注覆盖率（如"4/9"）；与"行数不足 20/60 窗口剔除"同属剔除规则，分别注明原因。
- **指数三表口径（#288 D2–D9）**：窗口类列统一**含当日**（D3）——20 日均额 = `ma --on amount --periods 20` 末点、MA5/MA20 = `ma --on close --periods 5|20` 末点，不做"取倒数第二个点"的位移技巧。序关系与距MA20% 均由 runner 计算写进 `summary.json`（D11，六种符号串与平局规则沿用 #288），**不出中文档位词、不设「额比 / 量能比」列**（D2/D4）；距MA20% = (收盘 − MA20) ÷ MA20 × 100（D5）。表 1 的收盘 / 涨跌幅 / 振幅 / 成交额统一取 `index_daily` 复盘日当日行，量比仍取 `market_indices` 上游原值（D9；仅可选列来源，缺则「—」并只记一条汇总缺口，不进核心输入、不自动补采）；成交额 / 20 日均额报告展示按万元 ÷1e4 换亿元（ADR 0006 从万元起算）。近 5 日涨跌序列列头为交易日日期、值 = `index_daily.change_percent` 显式舍入 2 位（D7）。

## 结论 payload 契约

payload 结构由本 skill 约定（server 不校验，见 ADR 0003；v5 见 ADR 0040）。payload 保存可检索的结论摘要，不复制整份报告或 runner 大表；完整数值留在报告附录与 runner 产物。

- `mode`、`report_path`（必填；报告相对仓库根路径，必须与实际文件逐字一致）、`report_version`（close v5 填 `"v5"`；midday 保持既有 `"v4"`）、`report_style`（close 取 `formal` / `decision` / `onepager`；midday 可省略）
- `report_variants`（A 正式边必填数组，每项 `{style, report_path, conclusion_type}`；列出 B 决策版与 C 一页速览的路径与定位；C 的 `conclusion_type` 为 `null`）
- `overall_stance`（核心结论表的结构化摘要）、`core_logic`（事实 → 交叉验证 → 结论的主线）
- `cross_session`（close 必填：连跌天数、两日累计跌幅分列、成交额相对前 5 日常态，来自 `drawdown_indicators` 摘要；缺项写明 null，不填造）
- `indices`（市场状态、风格、量能与广度摘要；明细通过 `report_path` 查附录 A）
- `sectors`（主线判定表摘要：方向、持续性/成交/情绪确认、结论与反证；官网 current/trend basis 与缺口规则不变，概念强度恒为 null；含板块放量贴地暴跌探针命中摘要及「阈值用户决策未验证」声明）
- `limit_up_lhb`（三池与梯队摘要、实际 `deviation_alerts`、行业交叉确认、龙虎榜独立摘要；`limit_up_ref` 保留对 `limit_up.close` 的引用，失败时置 null 并入 `data_gaps`）
- `top75_structure`（闭合的一级/二级聚类摘要、有效覆盖率、关键高低分位/常客/新进分组及 `detail_ref`；不在 payload 再复制 75 股完整数组，概念强度恒为 null）
- `attribution_vol_price`（领涨/领跌/指数与活跃股关系、市场量价摘要、相关性极值与 `matrix_ref`；不包含 `board_rs` 曲线）
- `technical_states`（close 必填、midday 为 null）：仅关键对象的 `{kind, code, name, candle_tags, amount_state, percent_b, atr_pct, background, macd_bias, trigger, confirmation, rule_version}` 摘要；完整 10 根序列不进 payload，proposal.1 不提升核心结论强度。
- `enhanced_disclosures`（close 建议：周线成色/60m 分层就绪与缺口/海外锚点状态/财报与妙想缺口摘要；只存状态与缺口，不存完整表；不得把未就绪层写成就绪）
- `decision_overlay`（仅 B 决策版可选）：`{scenario_weights: [{scenario, weight_pct, basis, subjective: true}], price_levels: [{symbol, level, label, derivation}], session_gate}`；必须显式 `subjective: true`，点位标注 OHLC/均线派生来源；不含买卖动作；A 正式版与 C 不得出现。
- `next_session_outlook`（必填数组，每项含 `priority`、`observation`、`current_ref`、`confirmation`、`invalidation_or_escalation`；只存条件情景，不存确定性预测）
- `data_gaps`（缺失对象及其对结论的影响，无缺失为空数组）

## 资讯引用约定

报告引用资讯为观点佐证（如板块轮动引用相关政策新闻、下一交易日展望引用减持公告），散布在各维度章节，不单独设资讯章节：

- 每条引用注明**标题 + 发布时间 + 来源**；`source` 可空，缺失时标"来源未标注"。
- `url` 可空（研报等条目无原文链接）：有链接附链接，无链接以"标题 + 来源 + 时间"为标识，不虚构链接。
- 资讯只作佐证，不构成数字来源。

## 报告格式与交付检查

固定顺序（close v5）：一级标题「日期 + 每日复盘（收盘）v5」→ 核心结论 → 一、跨日连续性与市场状态 → 二、指数与多数股票表现 → 三、板块轮动 → 四、涨停/连板、龙虎榜与成交额前 75 → 五、结构与外部变量 → 六、综合判断 → 七、下一交易日观察 → 附录 A–G（无内容则省略）→ 数据来源、快照时点与复现信息。主要章节使用二级标题，章节内部按主题使用三级标题。midday 保持既有午市格式与「日期 + 每日复盘（午市）v4」标题。执行说明与运行记录集中放附录 F，不在正文重复。

交付前逐项检查：① 核心结论明确，正文各章先给判断且没有分散的“明日观察”；② 正文没有数据库表名、字段名、英文状态枚举、JSON 路径和思维/取数过程，技术状态均已翻成中文；③ 同类窄表已左右合表，正文没有完整历史矩阵、原始全字段表或同一 75 股的重复清单，长段已按主题拆分；④ 行业聚类闭合且给出前 75 成交额占两市比例，A1/A2 绝对差跨股榜、事后回测与 RS 曲线未进入正式报告；⑤ 次日每项观察都有继续成立与需要修正的条件；⑥ close 的关键指数/板块/个股已嵌入技术状态，三类信息未混写且附录 G 只含引用对象，midday 技术状态为空；⑦ 数据缺口写明归因与影响，证据不足的栏目已明确留空，复现路径和结论保存结果可查；⑧ 所有数字、指标结果、三态与换源口径仍符合前述红线；⑨ v5 变体边界：A 正式版与 C 无无依据点位/概率/买卖动作，B 的价位与情景权重已标注派生来源与「主观判断、非回测概率」且无买卖动作/未发生盘中数据；周线「不作择时器」与 60m 描述性声明齐全；⑩ 所有落盘路径实际存在且与 payload `report_path`/`report_variants` 逐字一致，A/B 分别对应 `daily_review.close` / `daily_review.close_predictive`，C 仅文件。 ⑪ v5.1 增强块已按口径使用：盘中时序含焦点池覆盖率/非全市场声明，热门板块含10日排名/量能比/领涨容量票，前75含占比分位/上榜节奏/ATR回撤观察，历史对比含本月/上月/去年，板块联动只描述；所有描述性指标未写成预测或止损指令。

## 数据缺失红线

- **数据缺失不编造**：某维度数据缺失时，在结论 `data_gaps` 与报告附录 F 标注缺失对象、归因及其影响，该维度结论降级为定性描述，不得编造点位、金额或家数。归因须区分本地未取到、取数失败、回补超时与上游确认无数据、上游缺日；运行过程记录不混入数据缺口。
- **指标只认管道输出**：相关系数矩阵、`price_chg`/`amount_chg`、`vol_price` 形态与 `divergence`、板块 5/10 日涨跌（chg）、偏离值累计（deviation）一律取自 indicator-tools 管道输出，agent 不得手算；管道返回 `insufficient_data`（如指数历史不足窗口、序列交集过短）时如实标注降级，不得用其他口径凑数。
- **技术状态不手算**：K 线标签、实体/影线比例、成交额形态、%b、BandWidth、ATR、压缩分位、MACD 倾向、触发与确认只认两个组合管道。`proposal.1` 是待回测规则，不写胜率/概率或确定涨跌；暖机不足保持缺失，不能用 10 根观察窗代替完整计算窗。
- **停牌表述**：`query_daily_qfq` 每行带 `tradestatus`/`suspended`/`suspended_basis`（停牌占位行，词汇见 CONTEXT.md）；指标管道入口已自动剔除停牌占位行（剔除明细见响应 `excluded_suspended`），无需也不许手工预处理。报告中个股停牌统一表述为"停牌"（不写"无数据"）；停牌期间序列末点不前的个股（序列末日早于 `trade_date`）按口径附注的 corr 剔除规则处理。
- **qfq 不可用与 pending 披露**：`mixed_adjustflag` 是整窗隔离，不得取部分行、不得记成普通 pending 或空数据；`outside_qfq_universe` 是默认 Universe 排除，不是全市场失败。`adjustment_pending=true` 时保留事件日期、原因和行级来源/锚日期，当日及之后新行仍有效，但受影响历史指标须附警告。北交所个股不做 qfq 相关性/偏离计算，按排除原因标注。
- **板块排名矩阵缺日**：窗口内某交易日申万官网无 `industry_l1`/`industry_l2` 行时，该日期整列标「—」并逐日进 `data_gaps`，**不跳过缺日凑窗**（窗口仍是最近 10 个交易日含当日）；`change_percent` 缺失的行排在榜单末位，不丢弃、不补 0。
- **三池缺池（缺池日）**：回溯窗口内某日某池 `pool_type` 行数 0 时按台账归因——台账 `detail` 的 `partial_error=` 段点名该池（成功池在 detail 里同样出现 `zt: rows=N`，**不能全文匹配**）或台账无行（启用前 / 未落）判「未采集」；台账 `status=error` 判「采集失败」；台账 `empty`（`no_data_for_date`）或同日他池有行且无该池失败文本判「上游确认无数据」（正常空池）。判「未采集 / 采集失败」的池该日标「—」、**不补 0**，回溯次数即**可得日下界**；缺池日逐日进 `data_gaps`，**不得把缺池日改判为重新采集**（历史模式禁写），回补由操作者经固定 CLI 另做（#290）。
- **板块历史不足降级**：申万官网 trend 的可用交易日不足或窗口内含缺日时，对应行业 5/10 日涨跌栏标"—"并逐日列入 `data_gaps`，不得跳过缺日硬算。`market_boards` **当日 current**缺失（非故障，判定线见步骤 2）时板块轮动节整节缺口披露，核心结论不写板块主线，不切换申万自算口径。
- **概念栏目已退役（无降级路径）**：概念维度为永久弃用面（issue #119，口径附注）——概念强度相关栏目整栏不设、无 mx-data 降级路径、不入 `data_gaps`、不按缺失降级；报告任何位置不得凭记忆归概念。
- **v5 多版本与前瞻表达红线（ADR 0040）**：A 正式版与 C 一页速览不得出现无数据依据的点位、概率或买卖动作；B 决策版可由 OHLC/均线派生关键位并标注「主观判断、非回测概率」情景权重，但不得写买入/减仓/止损等动作指令、不得预填未发生盘中数据；10:30 首根 60m 仅作可观察条件与阈值且只进 B；竞价过滤器按 spec #431 §14 不进入本轮任何版本；全市场 CLV 分布无 runner 数据路径不得手算或编造。
- **60 分钟线红线（ADR 0036 / ADR 0039）**：60m 仅描述性/探索性（口径未验证），**不得用单根或尾盘 60m 预测次日涨跌、不作买点、不进选股排序**；大样本已证伪「下影线/尾盘收回 = 承接」，禁止再作承接证据；CLV 只取日线，不由 60m 反推。runner 零外部取数，未就绪按固定四标签披露并回落日线口径，20:30 前指数层/未回填个股层缺口属正常披露而非故障；三层不得互相冒充。
- **指数历史缺失降级**：某指数 `query_index_daily` 行数不足 20/60 日窗口时，该指数从对应 corr 矩阵剔除并在矩阵旁标注；不足 9 个指数时矩阵按可得子集出，注明覆盖率。`index_daily` 核心槽位就绪看 9 指数当日行：齐全即就绪（不被旧 error 台账推翻），缺行按 `section="index_daily"` 台账归因（无行=未采集、`error`=采集失败、`empty`=上游确认无数据、台账 `ok` 但缺行=异常缺口披露）；60 根窗口不足只降级长窗指标并记 `data_gaps`，不回判未采集。close 模式三表同源降级：`index_daily` 末日早于复盘日（当日行缺失）时 `daily` 为 null、三表新字段不计算，表 1 全列（量比除外——仍取 `market_indices` 快照）与表 2 序关系/距MA20% 标"—"、表 3 不出序列，**20 日涨跌/区间位置/区间同样置 null**（不以昨日序列结果冒充当日），逐指数入 `data_gaps`——**不手算补齐**，也不用快照 `latest_price` 兜底收盘价或区间计算；`ma` 管道 `insufficient_data`（MA 需 20 根）时 `ma5`/`ma20`/`ma20_amount`/`ma_order`/`ma20_spread_pct` 留 null 并入 `data_gaps`。
- **前 75 个股序列部分缺失**：单股 `query_daily_qfq` 失败或行数不足时，该股从相关性与量价标注中剔除、名单表格对应列标"—"；前 75 由 `query_amount_rank(trade_date, limit=75)` 提供（`stock_daily_qfq.amount` 降序，`details` 带名称/价格/涨跌幅），`market_snapshot` 仅作交叉披露、不再作为名单来源；覆盖率在报告中注明。
- **归因只定性**：`market_boards` 无板块权重，指数涨跌归因只做定性表述，不得编造板块对指数点数的贡献值；归因素材限 **§三 三池 + §四 前 75**（证据表：板块 | 前 75 内只数 / 合计成交额 | 涨停家数 | 跌停家数 | 代表个股，V2），**龙虎榜不作归因要素**，文中引个股只写名称 + 方向、不复述数字。
- **52 周窗口 / 分位与 RS 的缺口规则**（#294 M6、#317 V10）：个股 `query_daily_qfq` 序列不可用或窗口内交易日 < 20 → `top75_52w` 写 `序列缺失` / `未满20日`，附录 D 对应字段标「—」并不进分位/差值榜；`query_amount_rank` 某日无行 → 30 日次数为可得日下界并进 `data_gaps`（不补 0）；`board_rs` 曲线样本不足 20 点 → 斜率 null 并进 `data_gaps`（不补点、不换口径）；探索类指标缺失不阻断其他章节，也不因此把 RS 表附进报告。
- **周线标签 / 财报只读消费缺口**：周线 `query_weekly_qfq` 空结果（`count=0`）、缺最新规范周、窗口内缺周或非规范周排除时，对应字段留 `null` 并逐项记 `data_gaps`（不插值、不用相邻周补造；非规范周不参与任何标签）；财报 `query_financials` 缺季/缺行、基期缺失（`missing_prior_cumulative`）、银行 `operating_costs`/研发 NULL 或查询失败时，字段留 `null`/空数组并披露，不补零、不伪造（银行不适用记披露、不计数据缺口）。两类缺口均**不阻断核心复盘**（不进核心就绪台账/中止线）；周线标签只作结构成色与风控阈值、不作择时器，财报只作排雷与一致预期兑现门槛、不作增速排名预测因子/选股排序因子（口径见「本地消费口径」）。
- **海外收盘锚点缺口**：`query_overseas_daily` 缺失行、空结果、MCP 错误、`is_latest_expected=false/null`（旧数据/滞后/休市或提前收盘待确认）时，对应锚点行标「—/缺失（不伪造）」、保留 `latest_trade_date`/`is_latest_expected`/`lag_note`/`date_basis` 原样披露并逐项记 `data_gaps`，**不阻断核心复盘**（不进 3 槽/日线覆盖/`core_missing_permanent`、不触发补采/中止、不换源、不进 `failures`）；`null`/旧行不得写成已确认的昨夜新收盘，官方美股节假日与提前收盘日历未完整接入（待验证）不得写成已验证；其余 19 只不入正文默认表，海外锚点不进 A 股个股/板块隔夜荐股预测打分或排序。
- **妙想增强槽位缺口（ADR 0037 / #444）**：`query_consensus_forecast` / `query_stock_fund_flow` 或对应台账 detail 只读查询失败、空结果、`partial_error`（`missing_codes`/`unexpected_entities`）、`deferred_codes` 顺延、`pool_unavailable`、`pool_date` 回退、TTL 过期（`fetched_at` 年龄 ≥14 自然日）或旧数据（资金流 `fetched_at` 早于复盘日）时，对应行留空/字段按实披露并逐项记 `data_gaps`，**不阻断核心复盘**（不进 3 槽/日线覆盖/`core_missing_permanent`、不触发补采/中止/换源、不进 `failures`）；两槽均非核心增强槽位、非预测因子，只进「排雷 + 一致预期兑现门槛」/辅助交叉证据，不作独立买点、不进隔夜预测打分或选股排序；`midday` 跳过且零查询。
- **故障即中止，空数据才降级**：收盘复盘核心输入 3 槽位（ADR 0035：`index_daily` / `market_boards` / `zt_pool`）加日线覆盖判据（`query_collection_log(section="stock_daily") == "ok"` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行；覆盖不足按无台账=未采集、`error`=采集失败计入核心缺失分子；台账 ok 但名单为空/骤降记异常缺口披露、不冒充就绪）经补采/分段重试后仍 `status=error`（三态分类 `upstream_unreachable` / `fetch_failed`，ADR 0007）时进入故障中止分支——落异常报告、今日无复盘，不得降级出报；判定按 CLI 输出 JSON/台账的槽位状态，不单独以退出码为准（`market_snapshot` 已移出核心，缺失只记 `data_gaps`、不触发核心补采或中止；可选 lhb error 不触发核心中止；CLI `indices` quote 截面段 error（含 `date_mismatch`）或 `strong_stocks` error 不再单独触发收盘复盘核心中止；`index_daily` 当日行齐全时不因陈旧 error 台账中止）。本节其余降级规则（标"—"、入 `data_gaps`、维度降级继续）仅适用于**正常空数据**（`no_data_for_date` 上游正常响应但当日无数据、`empty_ok` 查询条件合理的空集），故障场景不适用。
- **落库失败即中止**：`save_conclusion` 失败时向用户报告失败，不算复盘完成。
- **不绕过固定入口直写数据库**：CLI 或 MCP 入口失败（含上游脏数据撞键、落库缺陷）时记入 `data_gaps` 并向用户报告缺陷、等待修复后重跑；不得 import 仓库内部函数直连数据库写入——直写会绕过 schema 约束与入口层语义，且让缺陷隐形。

## 调度配置

本技能**不内置调度**；本节是给用户自行安装定时任务的现成配置，按需选用其一。定时触发等价于手动触发 close 模式——交易日判断与数据就绪检查由技能自身流程兜底（核心缺失经固定 CLI 补采后重查、故障即中止，见"编排流程""故障中止分支"与"数据缺失红线"），调度侧无需判断交易日、无需等数据就绪。样例按收盘后 15:45 唤起给出；**数据最全的复盘窗口是 19:30 之后**（THS 涨停池与 baostock 复权此时均已就绪，见"触发与模式"），追求完整涨停/连板章节可把下方时刻改为 19:35 之后。

### macOS launchd

写入 `~/Library/LaunchAgents/com.qstock.daily-review.plist` 后 `launchctl load ~/Library/LaunchAgents/com.qstock.daily-review.plist` 生效。`StartCalendarInterval` 按工作日（周一至周五）15:45（收盘后）唤起；`ProgramArguments` 为占位符——`kimi -p <提示词>` 或等效 CLI，按实际 agent 唤起方式替换。注意 launchd 不读 shell 配置：MCP 数据库连接变量（受限 `MCP_PG_DSN`）、CLI 写库变量（`PG_DSN`，当日补采需要）及可选 `MX_APIKEY` 需经 plist 的 `EnvironmentVariables` 或包装脚本显式给出。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.qstock.daily-review</string>
    <!-- 占位符：按实际 agent 唤起方式替换，如 kimi -p "执行每日复盘（close 模式）" -->
    <key>ProgramArguments</key>
    <array>
        <string>/path/to/kimi</string>
        <string>-p</string>
        <string>执行每日复盘（close 模式）</string>
    </array>
    <key>WorkingDirectory</key>
    <string>/path/to/q_stock_skills</string>
    <key>StartCalendarInterval</key>
    <array>
        <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>45</integer></dict>
        <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>45</integer></dict>
        <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>45</integer></dict>
        <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>45</integer></dict>
        <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>45</integer></dict>
    </array>
</dict>
</plist>
```

### crontab 备选

一行（`crontab -e`），命令同为占位符，按实际唤起方式替换：

```cron
45 15 * * 1-5 cd /path/to/q_stock_skills && /path/to/kimi -p "执行每日复盘（close 模式）"
```
