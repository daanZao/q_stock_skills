---
name: daily-review
description: 每日复盘编排（午市/全天），市场级总结。当用户请求每日复盘/收盘复盘/午市复盘时使用；当日盘面/快照/指数历史缺失经 qstock-scheduler 固定 CLI 补采后经 MCP 查询消费，历史模式禁一切采集/写 CLI、盘中禁写；agent 生成复盘结论与 markdown 报告，结论经 save_conclusion 落库（daily_review.close / daily_review.midday），报告由本 skill 落盘、路径记入结论 payload；核心数据上游不可达（三态契约）时中止复盘并落异常报告（files/daily_review_<date>_anomaly.md）；采集第四态 planned_absent（已定方向待接线的 section 占位缺席）非故障——不触发中止线、不进异常报告误报、按"计划缺席"降级出报；申万板块当日只读官网 current、历史只读官网 trend，缺失披露不转自算；个股历史只读 query_daily_qfq；涨停/连板章节经 limit-up-analysis 子技能，指数历史经 query_index_daily，相关性矩阵、量价判定与偏离值累计经 indicator-tools 管道（corr/vol_price/deviation/ma）计算。
---

# 每日复盘

收盘后（午市或全天）基于当日盘面数据做的市场级总结（术语见 `CONTEXT.md`）。本 skill 为每日复盘编排的 agent skill，**轻脚本、重编排**：编排逻辑在本文件，agent 自身即 LLM，复盘结论与 markdown 报告由 agent 手写生成，不调外部 LLM API。数据查询一律经 MCP 查询工具（盘面/快照经 `query_board_data`、`query_snapshot`，指数历史经 `query_index_daily`，资讯经 `mx_search`、`query_news`），不直接访问数据库；当日缺失补采只经 `qstock-scheduler` 固定 CLI 写入后经 MCP 重查（映射见"当日补采固定入口"），MCP 不做市场写入；相关性矩阵、量价判定与偏离值累计经 indicator-tools 管道（`corr` / `vol_price` / `deviation` / `ma`，指标目录见 `skills/indicator-tools/SKILL.md`）计算，agent 不得手算这些数字；涨停/连板章节由 limit-up-analysis 子技能承担（见 `skills/limit-up-analysis/SKILL.md`），其晋级率/梯队数字只认其落库结论 `limit_up.close`。结论经 `save_conclusion` 落库（通用结论表，见 ADR 0003 `docs/adr/0003-generic-conclusions-table.md`）；markdown 报告不走 MCP，由本 skill 落盘，路径记入结论 payload。

**写方边界（#238 后）**：ADR 0022 已落地——`qstock-scheduler` CLI 是唯一市场数据写方；MCP 已退出 #237 过渡期的 17 工具与四个市场写工具，当前为 13 工具，只做查询、资讯/业务产物指定读写与无 PG 写入透传，市场数据表无 MCP 写路径。空库 schema 可由 `scripts/qstock_schema.sql` 一次性初始化；轻量初始化固定 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障，存量库迁移只经 CLI，MCP 不隐式建表。MCP 的 10 个 DB 工具只读受限账号 `MCP_PG_DSN`（#239 已实现，缺失返回统一配置错误，不回退 `PG_DSN`），CLI 使用写账号 `PG_DSN`；受限角色与验证见 `docs/mcp-pg-role.md`，生产授权未执行。历史模式禁一切采集/写 CLI、盘中禁写与各级降级语义不变。

**查询与租约边界**：个股历史只使用纯读 `query_daily_qfq`，不接受 `adj`，不触发上游、自愈或写库，不需要 baostock 租约；不得使用旧 `query_daily`、`query_daily_raw` 或 `fetch_daily`。其他仍需租约的 baostock 工具只有在实际调用时才先询问用户、确认后 acquire，并由持有实例显式 release。历史模式禁用一切采集/写 CLI 与 `mx_search`，不得为绕过租约或补齐 qfq 而补抓。

## 触发与模式

- 由用户手动触发；技能不内置调度，收盘后定时执行的现成配置见末节"调度配置"。
- **最佳复盘窗口 19:30 之后**（issue #121 落档）：各源当日数据就绪时间线为——腾讯 T+0（收盘后即可得当日行）、申万盘中实时、同花顺官方涨停池盘后、baostock 日 K 约 17:30·复权约 18:00、交易所 lhb 约 16:30–18:00（详见仓库根 README「各源当日数据就绪时间线」）。19:30 前执行 close 模式可能遇 zt_pool 尚未就绪——核心 section 缺数据会走故障中止分支（宁可今日无复盘，不产出残缺复盘）。
- `mode` 仅两个取值：`close`（默认，收盘后全天复盘）、`midday`（午市盘中复盘，产物须标注午市时点）。
- 结论类型与模式一一对应：`daily_review.close` / `daily_review.midday`；subject 固定为 `subject_type="market"`、`subject_code="_market"`。
- 同日两个模式各自独立成行（业务键含 conclusion_type），同日同模式重复跑为 upsert，不产生重复结论；close 不覆盖 midday。

## 当日补采固定入口（仅当日收盘后；历史模式与盘中禁用）

历史模式（`trade_date` < 今日）与交易时段（含午市/盘中）**禁用一切采集/写 CLI**。本表只用于当日收盘后的缺失补采：CLI 只写库，每次补采后按对应 MCP 查询重查。

| 缺失对象 | 固定 CLI（`<D>`＝复盘日 `yyyymmdd`） | 完成条件（MCP 重查） |
| --- | --- | --- |
| `market_snapshot` | `qstock-scheduler snapshot --date <D>` | `query_snapshot(trade_date=<D>, aggregate="breadth,amount")` 上涨+下跌+平盘家数 > 0 |
| `boards`（`market_boards`） | `qstock-scheduler sw-boards --date <D>` | `query_board_data("market_boards", trade_date=<D>)` `count>0` |
| `zt_pool` + `strong_stocks` | `qstock-scheduler limitpool --date <D>`（同花顺官方 REST fuyao：zt/dt/zb 三池各自独立成败，当日已采集自动跳过；限流/网络有界退避，无封禁语义） | `query_board_data("zt_pool", <D>)` / `query_board_data("strong_stocks", <D>)` `count>0` |
| `zt_pool`（**前一交易日**，仅 close 当日模式） | `qstock-scheduler limitpool --date <前一交易日>`（仅当该日台账为"未采集/采集失败"时调**一次**；该日已就绪不调） | `query_board_data("zt_pool", <前一交易日>)` `count>0` |
| `indices`（`market_indices`） | `qstock-scheduler close --date <D>`（固定重跑五 section；按业务键幂等，其他段也会执行并保留结果） | `query_board_data("market_indices", <D>, code="000001")` `count>0` |
| `lhb`（可选，非核心） | `qstock-scheduler lhb --date <D>` | `query_board_data("lhb_basic", <D>)` 有行即用，缺失不阻断 |
| 指数历史 `index_daily` | `qstock-scheduler index --date <D>`（缺更早窗口时 `--codes <code> --start <首缺日> --end <D>`） | 逐指数 `query_index_daily(index_code, limit=60)` 重查、缺口收敛即完成；仍缺按缺失降级 |

- 优先用对应单段 CLI 重试缺失分段；仅 `indices` 盘面缺失使用固定五 section 的 `close`，接受其幂等整批执行。已落库 section 按业务键幂等保留。
- `snapshot --date` 依赖主源日期时间戳；主源失败走无日期兜底源会被 `date_mismatch` 拒收，改用无参 `qstock-scheduler snapshot`（仅当日）按 `docs/snapshot-source-cli.md` 重试。
- **退出码不作为单独中止依据**：按 CLI 输出 JSON 的 section 状态与采集台账判定；`close` 可因可选 `lhb` 段 error 返回 exit 1，核心 sections（`indices`/`boards`/`zt_pool`/`strong_stocks`）与所需段正常即继续；`lhb` error 仅记 `data_gaps`，不触发核心中止线。
- **昨日 `zt_pool` 缺口的补采**：`limit-up-analysis` 的昨日晋级率与强势股并集依赖前一交易日 `zt_pool`；close 当日模式下若上日台账为"未采集/采集失败"，允许按上表对**前一交易日**调一次 `qstock-scheduler limitpool --date <前一交易日>` 后由 MCP 重查。**一次为限**：仍缺即按缺口披露（不循环重试、不改用其他口径填晋级率）；**历史模式与盘中一律禁止**；`strong_stocks` 因输入不完整跳过自算时，就绪台账按「未采集」+ 归因「输入不完整跳过自算（gap）」记录（**不是**"上游确认无数据"）。

## 批量 runner（单 MCP 会话，issue #255）

复盘取数与指标计算由 `skills/daily-review/scripts/review_runner.py` 一次完成——**单次启动、单个 MCP stdio 会话内串行**，把复盘从约 30 个 agent 回合压到 3–5 个回合；下文 9 步的语义、口径与降级规则完全不变：

```bash
python skills/daily-review/scripts/review_runner.py --trade-date <yyyymmdd> --mode close \
    --out /tmp/qstock_review_<yyyymmdd> [--server .venv/bin/qstock-mcp] \
    [--step-timeout 60] [--total-timeout 900] [--top 75] [--board-days 40]
```

- **覆盖**：就绪探测（`query_collection_log` + 核心表 + `query_snapshot` 聚合）→ 9 指数 60 根（`query_index_daily` 显式 `end=<trade_date>`）→ 9 个 `market_indices` → 前 75（`query_snapshot order_by="amount", limit=75`）与前一交易日聚合（成交额环比）→ 40 个有数据交易日的 `market_boards`（#317 V7：20 日 RS 曲线需板块序列 40 交易日）→ **三池 `zt_pool`**（当日三池行复用就绪探测，不重复查询；回溯窗口 T-10..T-1 逐日 10 次 + `query_collection_log(section="zt_pool")` 1 次 + 当日三池个股申万归属逐股查询，79 次量级）→ 龙虎榜四表 → 75 只 `query_daily_qfq`（显式 `start` = 复盘日 T 前推 365 自然日、`end=<trade_date>`——即 52 周窗口，M1）→ 75 只 `sw_industry_class` point-in-time 归属 → **30 日上榜步 `amount_rank`**（窗口 T-30..T-1 逐日 `query_amount_rank(trade_date=日, limit=75)` 共 30 次、不含当日；排序来源 `stock_daily_qfq.amount` 全市场逐日重排，M7/M8）→ indicator-tools 管道（指数 20/60 日 corr、指数 `chg(20)`/`rolling_max|min(20)` 区间位置、指数 `ma`（close 5/20 与 amount 20，含当日）→ MA5/MA20/20 日均额/序关系/距 MA20%/近 5 日涨跌序列（仅 close 模式）、上证 `vol_price`、前 75 `vol_price` 与个股-所属指数 20 日 corr、板块 5/10 日 `chg`、**板块轮动排名矩阵（`board_rotation`，复用板块窗口、零新增查询）**、前 75 `window_median` / `pct_rank`（`--on close`，窗口 = 该股窗口行数）→ 52 周中位 / 差值 / 分位（M2–M4；窗口内交易日 < 20 者不计算、不排序，M6）、板块 20 日 `chg` 与 20 点 `slope`（`board_rs` 相对强弱曲线，探索类，V4–V12））。
- **产物**：`<out>/summary.json`（机器可读汇总 + 分步 `elapsed_s`/`requests`/`failures` + 数据就绪台账 + `data_gaps`）与 `<out>/render.md`（已渲染表格）；stdout 只打印小摘要（产物路径、总耗时、缺口/失败计数），大 JSON 不进入 agent 上下文。`summary.json` 的 `indices[]` 每条含 `daily`（`index_daily` 复盘日当日行：`trade_date`/`close`/`change_percent`/`amplitude`/`amount`）与六个三表字段 `ma5` / `ma20` / `ma20_amount` / `ma_order` / `ma20_spread_pct` / `last5_change_pct`（5 个 `{trade_date, change_percent}`，change_percent 显式舍入 2 位）——close 模式外键恒在、值 null（#288 D11），agent **照抄、不自己排序关系符号串**；`render.md` 的「一、指数表现」在 close 模式即三张表（D8）。`summary.json` 另有 `board_rotation`（#289：`industry_l1`/`industry_l2` × `gain`/`loss`，按日期新→旧、每日 10 行）与 `zt_pool`（#291：`overview` 三池家数/炸板率/连板原值分布、`industry` 当日申万一级分布、`lookback` 10 日回溯与缺池日）——两者在 `render.md` 已渲染为「表 A–表 D」与「三、涨停/连板」块，agent 照抄不自算。`summary.json` 另有 `top75_52w`（#294 票 B：`[{code, stock_name, close, median, diff, pct_rank, rows, status, note}]`，按分位降序、样本不足/缺失列末，`rows` = 窗口内交易日样本根数；`status` ∈ `ok` / `未满20日` / `序列缺失`）、`top75_30d_rank`（`[{code, stock_name, days}]`，按次数降序）；六张榜在 `top75_rankings`（`a1_diff_max` / `a2_diff_min` / `a3_pct_rank_max` / `a4_pct_rank_min` / `b1_days_max` / `b2_days_min`，并列全列，附 `window_52w` / `window_30d` 窗口元数据），以及 `board_rs`（#317：`boards` 10 个申万二级样本、`indices` 9 个指数、`series` 90 条曲线各含 20 点 `points` + `slope` + 5 采样点 `samples`、`sample_point_dates` 与 `exploratory: true` / `label: "探索类指标，口径未经验证"`）；`render.md` 对应「表 A / 榜 A1–A4 / 表 B / 榜 B1–B2」与「附录 · 相对强弱（RS）曲线」，corr 矩阵行列头与所属指数列渲染为中文指数名（#317 V1）。
- **超时/挂起**：单次 MCP 调用受 `--step-timeout`（缺省 60s）、整轮受 `--total-timeout`（缺省 900s）约束；超时立即中止并写 `status=timeout` 摘要，**退出码 1**（不允许静默挂起）；传输出错同样 exit 1，参数错误 exit 2。
- **失败降级**：单股/单表失败记 `failures` 与 `data_gaps` 后继续（退出码仍 0）；`outside_qfq_universe`、`mixed_adjustflag`、板块窗口不足、历史根数不足等逐条进 `data_gaps`，与"普通空数据"严格区分。
- **只读边界**：runner 只调用 MCP 只读查询工具，不调 CLI、不写库、不新增 MCP 工具；当日模式与历史模式走同一批只读调用（历史模式禁一切采集/写 CLI、盘中禁写仍由步骤 1/2 把关）。
- **兜底通道**：`scripts/mcp_dump.py` 保留为单工具大结果落盘/本地聚合的备用通道（runner 不可用或只需单表时使用）。
- **失败处置**：runner 退出 1 或 `status != ok` 时按"数据缺失红线"处理——不得用其他口径补齐，缺口如实进报告与结论 `data_gaps`。

## 编排流程（按顺序执行）
**执行方式**：步骤 2–4 与步骤 5 的 corr/chg/vol_price/rolling 指标经上文「批量 runner」一次脚本调用完成（产出的 `summary.json` / `render.md` 即读数与指标结果）；**连板股 deviation 输入不在 runner 内**（`limit_up.close` 梯队的 10/30 日偏离值仍按步骤 5 逐股组装 `deviation` 输入）。9 步语义、判定线与降级规则不变；runner 不可用（退出 1 或 `status != ok`）时按本节逐条查询执行，并如实记录缺口。

1. **确定交易日与模式**：先取当前日期时间，判断今日是否处于交易日交易时段——工作日 9:30–15:00（含午间休市）一律视为交易时段；周末与节假日为非交易日。**必须询问用户复盘哪一天，不得静默默认当日**。**若当前处于交易时段（或当日收盘数据尚未就绪），当日复盘不可执行**：明确提示用户只能选前一交易日或更早——盘中执行会拉取未完结的盘中 bar，污染指标与数据库。**收盘前（含以 midday 名义）不得对当日执行 close 内容**；midday 模式仅限午市时段（约 11:30–13:00 前后）对当日的盘中复盘。15:00 后的当日复盘仍须经步骤 2 数据就绪检查兜底。`trade_date` 格式 `yyyymmdd`。
   - **历史模式（`trade_date` < 今日）**：**禁用一切采集/写 CLI 与 `mx_search`**（`qstock-scheduler` 的 `init`/`close`/`snapshot`/`sw-boards`/`limitpool`/`lhb`/`index`/`backfill`/`morning`/`qfq-*` 等任何写库命令一律不调；服务端防线（issue #78）只是第二道防线，skill 侧自觉不触发；MCP 不提供市场写工具）——历史日期的缺失是既定事实，补抓只会污染或徒劳。就绪检查改为**读采集台账归因**（步骤 2 历史分支）；历史复盘可对缺失维度降级出报（见判定线），绝不补数。
   - **判定线（历史模式）**：核心 section（`market_boards`/`zt_pool`/`strong_stocks`/`market_indices`/`market_snapshot`）经台账归因判为**永久缺失**（未采集/采集失败，非上游无数据）≥ 2 项时，**开工前提示用户确认是否仍出报**（默认继续，用户可否决）；< 2 项直接降级出报，报告显著标注 + `data_gaps` 全列。**第四态 `planned_absent`（计划缺席）不计入本条判定**——计划缺席是已定方向的迁移占位（非故障、非未采集），相关维度按"计划缺席"降级出报即可。
2. **数据就绪检查**：
   - **历史模式分支（`trade_date` < 今日，先读台账后探测）**：逐核心 section 调 `query_collection_log(trade_date=<复盘日>, section=<台账 section 名>)` 归因——台账 section 名用采集词汇（`boards`/`zt_pool`/`strong_stocks`/`indices`/`market_snapshot`，分别对应表 `market_boards`/`zt_pool`/`strong_stocks`/`market_indices`/`market_snapshot`）——`count=0`（无台账行）= **未采集**；末行 `status=error` = **采集失败**；`status=empty` = **上游确认无数据**（正常空数据，走降级规则）；`status=ok` = 就绪；`status=planned_absent` = **计划缺席**（第四态：已定方向待接线的迁移占位，收盘后批每日落占位台账，非故障非未采集）——判定「计划缺席」，对应维度按降级规则出报、不计入"永久缺失"判定线，表述与"未采集/采集失败"严格区分（不得混用）。"未采集/采集失败"表述为"**未采集（非正常空数据）**"并进 `data_gaps`，与"上游确认无数据"严格区分（不得混用）；台账启用日（20261017）之前的日期恒无台账行，归因写"台账启用前，采集情况不可考"，按"未采集"同等进 `data_gaps`（第四态启用前的日期同理：无 planned_absent 行不臆断）。归因后逐表查行数确认（同下方当日模式的探测法，纯查询不 fetch）。**历史模式不调任何补采 CLI、轮询或重试。**
   - 当日模式逐表查行数——
   - 核心 section（任一 `count=0` 即数据不全）：`market_boards` / `zt_pool` / `strong_stocks` 经 `query_board_data(table, trade_date)`；`market_indices` 整表必超结果预算，探测用单 code `query_board_data(table="market_indices", trade_date=<当日>, code="000001")`（`count>0` 即该 section 就绪，9 指数逐个取在步骤 3）；`market_snapshot` 经 `query_snapshot(trade_date=<当日>, aggregate="breadth,amount")` 探测（上涨+下跌+平盘家数 > 0 即就绪，结果同时是第一节广度/成交额数据源，复用不重查）。
   - 可选：`lhb_basic` 经 `query_board_data("lhb_basic", trade_date)`。
   - 核心缺失先补采后重查（**仅当日模式**）：按"当日补采固定入口"选择对应 CLI，写入后用 MCP 重查；历史模式禁一切采集/写 CLI、盘中禁写，见步骤 1。
   - **防竞态轮询**：CLI 补采调用超时或报错后不得立即以 `count=0` 判缺失——CLI/服务端可能仍在落库（20261014 取证：超时调用约两分钟后同表 0→71 行）。按默认 **5s × 6 次**轮询重查缺失表，期间转正即继续；轮询结束仍为 0 才判缺失，区分"0 行"与"抓取进行中"。
   - **分段重试**：优先用"当日补采固定入口"中对应缺失 section 的单段 CLI，避免整把重抓；`indices` 盘面缺失例外，只能经固定五 section 的 `close` 幂等整批执行。分段重试后仍 `status=error`（按 CLI 输出 JSON/台账）→ 按三态中止线处理（可选 lhb 除外）。
   - **boards 当日缺失判定线**：`market_boards` 经 `sw-boards` 补采、防竞态轮询与分段重试后仍 `count=0`，且 boards 段非 `status=error`（error 走下方三态中止线）→ 判「boards 当日缺失」，板块轮动节按官网 current 缺口披露，见"板块节缺口：申万官网行情"节；不得切换申万自算口径。
   - **三态判定与中止线**（三态契约见 ADR 0007）：补采/分段重试后，CLI 输出 JSON 或采集台账中任一核心 section `status=error`（`error_kind` 为 `upstream_unreachable` 或 `fetch_failed`），或 `snapshot` 结果 `status=error` → 进入"故障中止分支"（见下节），落异常报告、今日无复盘。**不单独以 CLI 退出码判定**：`close` 可因可选 `lhb` 段 error 返回 exit 1，核心 sections 正常时继续，lhb error 只记 `data_gaps`。`no_data_for_date`（上游正常响应但当日无数据，如非交易日/盘后未发布）与 `empty_ok`（查询条件合理的空集）为正常语义非失败，按"数据缺失红线"的降级规则继续，绝不触发中止。
   - **第四态 `planned_absent`（计划缺席，非故障非空数据）**：CLI 响应或采集台账中某 section `status="planned_absent"`（`note` 含缺席原因）= 该 section 已定方向待接线、迁移占位——**不触发中止线、不进异常报告、不按缺失红线降级**：对应维度按"计划缺席"出报（报告"数据就绪台账"节判定列记「计划缺席」、`data_gaps` 注明占位原因与已定方向，不记"未采集/采集失败"）；分段重试**跳过** planned_absent 的 section（重试只会得到同样的占位响应）。当前 planned_absent 清单以 CLI 响应（`close`/`sw-boards` 等 sections）与采集台账（`status=planned_absent` 行）为准。
   - `lhb_basic` 为 0 不阻断（lhb 永不进核心集）：close 模式仅记 warning（龙虎榜盘后发布，可能尚未更新），midday 模式属预期内；当日模式需要时可用 `qstock-scheduler lhb --date <D>` 补采后重查，历史模式与盘中不改用 CLI。lhb 段 `status=error`（三态结构化错误）与"未发布"（`empty_kind=no_data_for_date` + note）可区分：前者记入 `data_gaps`，后者属正常语义。
   - 指数历史（相关性/量价复盘的前置）：9 个主要指数逐个 `query_index_daily(index_code, limit=60)`（000001/399001/399006/000300/000016/000905/000688/000852/000680），`count<60` 的指数标注出来。这 9 条 60 根序列同时是第一节三表的唯一取数源（#288 D9），不另查、不重查。当日模式缺失时可经 `qstock-scheduler index --date <当日>`（缺更早窗口时 `--codes <code> --start <首缺日> --end <当日>`）补齐后经 MCP 重查；历史模式禁用一切采集/写 CLI、不得补齐；仍缺则归因与量价复盘的相关性维度降级，列入 `data_gaps`，不阻断其余复盘。
   - 资讯搜索落库（可选）：就绪检查后 `mx_search(query=<资讯问句>)` 搜近期资讯并落库 `news_items`——大盘级用缺省 subject（`market`/`_market`，如"今日A股市场要闻"），焦点个股传 `subject_type="stock"` + `subject_code=<6 位代码>`。mx-search 配额与 mx-data **独立计数**（默认各 20 次/日，响应回显 `quota:{skill,used,limit}`），单次返回上限约 15 条（响应内重复条目落库前已按 news_code 去重）；本地配额触顶（`status:"error"`，不调上游）、上游自身日限（code=113）或 `MX_APIKEY`/数据库连接（MCP 读取 `MCP_PG_DSN`，缺失时在 MX 上游前返回配置错误）未配置时跳过本步，资讯缺失记入 `data_gaps`，不阻塞复盘。
3. **读数**：`query_board_data` 取各核心表当日行——`market_indices` **逐 code 取**，9 大指数（000001/000016/000300/000688/000905/399001/399006/000852/000680）各一次 `query_board_data(table="market_indices", trade_date=<当日>, code=<指数代码>)`（整表千余行必超工具结果预算，禁止整表拉；indices 段抓取含 9 指数白名单定点补漏，正常应全命中，缺 code 记入 `data_gaps`、报告对应列标"—"）；`market_boards` / `zt_pool` / `strong_stocks` 整表取，超结果预算时走落盘通道（见下）。`market_snapshot` **不整表拉**（全市场约 5900 行、约 3MB）——广度与成交额走 server 聚合 `query_snapshot(trade_date=<当日>, aggregate="breadth,amount")`（就绪检查已取则复用），成交额前 75 走排序取前 N `query_snapshot(trade_date=<当日>, order_by="amount", limit=75)`（`order` 缺省 desc，行字段与整表一致，约 50KB 内）；聚合/topN 不可用（旧版 server）时走**落盘通道**（stdio JSON-RPC 驱动同一 MCP server 的 tools/call，结果落盘后本地取数，仍走 MCP 工具层、不直连数据库）：
   ```bash
   python skills/daily-review/scripts/mcp_dump.py --tool query_snapshot \
       --params '{"trade_date": "<yyyymmdd>"}' \
       --out /tmp/qstock_<yyyymmdd>/snapshot.json --local-aggregate breadth,amount
   ```
   server 路径缺省 `.venv/bin/qstock-mcp`（`--server` 可覆盖）；广度/成交额取 stdout 聚合，前 75 从落盘 rows 按 `amount` 降序本地取。lhb 各表有数据则一并取（`lhb_basic` / `lhb_stock_statistic` / `lhb_yyb_capital` / `lhb_yyb_most`）。**取数纪律：所有历史序列取数以 `trade_date` 为上限**——`query_daily_qfq` 显式传 `end=<trade_date>`（否则 `end` 缺省为执行日，执行日晚于复盘日时会把执行日盘中行带进序列末点）；`query_index_daily` 支持 `start`/`end`/`limit`，显式传 `end=<trade_date>`（runner 即如此），取回后仍按 `≤ trade_date` 过滤兜底再喂管道。近期资讯经 `query_news` 读库（按资讯发布时间倒序）：大盘级 `query_news(subject_type="market", subject_code="_market", start=<近 7 日起>, limit=10)`，焦点个股按 `subject_type="stock"` + `subject_code` 同法读取；`count:0`（库内无资讯）属正常，非错误。新增块的取数路径：
   - **指数历史**：就绪检查已逐指数取回 60 根（`query_index_daily(index_code, limit=60)`，rows 按 trade_date 升序，含 OHLCV/amount/turnover_rate/amplitude/change_percent），直接复用，不重复查询。close 模式三表（表 1/2/3）全部复用这 9 条序列与管道末点，零新增查询：收盘/涨跌幅/振幅/成交额取序列末日（复盘日）行（`indices[].daily`），量比仍取 `market_indices`（`index_daily` 无 `volume_ratio`，唯一来源，缺则「—」并记缺口）；末日早于复盘日时 `daily` 为 null、三表新字段不计算并入 `data_gaps`，**不得以前一日行冒充当日**。
   - **成交额前 75 名单**：`query_snapshot(trade_date=<当日>, order_by="amount", limit=75)` 排序取前 75（落盘通道备用：从落盘 rows 本地按 `amount` 降序取）；名单（代码/名称/成交额/涨跌幅）即报告附录表格的数据源。
   - **前 75 行业归属（申万成分字典，issue #256）**：逐股 `query_board_data(table="sw_industry_class", trade_date=<当日>, code=<6 位代码>)` 取 point-in-time 归属（`effective_date <= trade_date` 取该股最新生效行，只读 'sw' 体系），返回 `level1_code`/`level1_name`（行业码前 2 位）与 `level2_code`/`level2_name`（前 4 位）及 `effective_date`（归属生效日，供报告注明换口径基准）。`count=0`（字典无该股归属）或名称为 null 时该股按"归属未确认"单列，不得凭记忆归类、不得改用其他口径凑数；字典查询失败或整批缺失记入 `data_gaps`。**归属是每股一次查询（前 75 即 75 次调用）**，整表拉会超结果预算（返回体量超 50KB 服务端从 `stock_code` 序末尾截断并带 `truncated`）。
   - **前 75 个股历史序列**：逐股 `query_daily_qfq(stock_code, start=<trade_date 前推约 90 自然日>, end=<trade_date>)`（明确接受 75 次调用——热门股成交对其指数/板块影响大，是重要因子）；**历史场景一律用 start/end 显式区间**（`days` 与 `start/end` 互斥，且 `days` 以执行日为锚，历史复盘会带进执行日后的序列）。OHLC/preclose 的 10 位小数字符串直接交给指标管道。`error_kind=mixed_adjustflag` 为整窗不可用，`empty_kind=outside_qfq_universe` 为默认 Universe 外（北交所等），分别记录，不得写成普通空数据；单股其他查询失败或行数不足时记入 `data_gaps` 并从相关个股分析中剔除，不中断其余个股。`adjustment_pending=true` 时保留 `pending_event_dates`、note 和涉及行的 `value_origin`/`qfq_anchor_date`，不得误述为当日价格错误。
   - **两市成交额环比基准**：`query_snapshot(<前一交易日>, aggregate="breadth,amount")` 取昨日聚合（前一交易日探测法与 limit-up-analysis 同：自然日回溯，最多 5 个自然日，命中上涨+下跌+平盘家数 > 0 即停）；环比 = 当日 `total_amount` ÷ 昨日 `total_amount` - 1。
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
6. **生成两份产物**：agent 手写结构化结论 JSON 与 markdown 复盘报告（内容框架与报告格式见下）。所有数字必须来自步骤 3–5 的查询与管道结果，绝不编造；归因叙事由 agent 撰写，但每个数字必须锚定 query / corr / vol_price 的输出。
7. **报告落盘**：写入 `skills/daily-review/reports/daily_review_<yyyymmdd>_<mode>.md`（目录不存在则创建）。
8. **结论落库**：`save_conclusion(subject_type="market", subject_code="_market", trade_date=<yyyymmdd>, conclusion_type="daily_review.<mode>", payload=<结论 JSON>)`；payload 必须含 `report_path`（报告相对仓库根的路径）。**返回 `status != "ok"` 即中止复盘**，向用户报告失败原因与已生成产物的位置——不产生"分析了但没存下"的假象，落库成功才算复盘完成。
9. **核验（可选）**：`query_conclusions(subject_type="market", trade_date=<yyyymmdd>, conclusion_type="daily_review.<mode>")` 确认落库行存在且仅一行；重跑时步骤 8 的 `save_conclusion` 返回 `outcome: "updated"`。

## 故障中止分支与异常报告

**触发线**：步骤 2 补采/分段重试后，CLI 输出 JSON 或采集台账中任一核心 section（`indices`/`boards`/`zt_pool`/`strong_stocks`）`status=error`，或 `market_snapshot` 补采结果 `status=error`（`error_kind` 为 `upstream_unreachable` 或 `fetch_failed`，三态契约见 ADR 0007）。**不以 CLI 退出码单独判定**：`close` 可因可选 `lhb` 段 error 返回 exit 1 而核心 sections 正常，此时不触发中止，只在 `data_gaps` 记录 lhb。第四态 `planned_absent` **不在触发线内**——计划缺席非故障，失败 section 清单不得收录 planned_absent 的 section（见模板末"计划缺席（非故障）"节）。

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
- 主机侧可达性复测（在主机执行并附结果；探针覆盖收盘后批五 section 的承载源与 fallback 链，issue #121 定稿——不再探测东财）：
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

## 复盘内容框架（总体立场 + 六节）

**写作总原则**：总体立场只给结论、论据全部后置；**每个数据点全报告只有一个出处**（如炸板率只在第三节出现，总论与其他节引用结论而不复述数字）；能表格化的不堆文字，没有数据支撑的叙述（如仅凭印象的日内回顾）不写。

0. **总体立场**（≤5 行摘要）：递进结构——大盘一句话 → 分类指数一句话 → 板块主线一句话 → 一句归因推论。涨跌停家数、连板梯队、龙虎榜等细节**不进总论**。
1. **一、指数表现**（#288 定稿）：close 模式拆 **三张表**（D8），九只指数（000001 上证 / 000016 上证50 / 000300 沪深300 / 000688 科创50 / 000905 中证500 / 000852 中证1000 / 399001 深证成指 / 399006 创业板指 / 000680 科创综指）固定行序，不做一张 20 列宽表。新字段由 runner 直接写进 `summary.json`（`indices[]`），**agent 照抄，不自己排序关系符号串、不手算**（D11）；取值路径括注在列后。
   - **表 1 · 行情与量能**：`指数 | 收盘 | 涨跌幅% | 振幅% | 量比 | 成交额(亿元) | 20日均额(亿元) | 20日涨跌% | 20日区间位置% | 20日区间(低~高)`。收盘 / 涨跌幅 / 振幅 / 成交额取 `index_daily` 复盘日当日行（`daily.close` / `daily.change_percent` / `daily.amplitude` / `daily.amount` ÷1e4 换亿元，D9）；量比取 `market_indices`（`market.volume_ratio`，`index_daily` 无此列、唯一来源，缺则「—」并记缺口）；20 日均额取 `ma20_amount`（`ma --on amount --periods 20` 末点，÷1e4）；20 日涨跌取 `history.chg20`；20 日区间上下沿与位置取 `history.rolling_min20` / `rolling_max20` / `range_position_pct`。
   - **表 2 · 均线关系**：`指数 | MA5 | MA20 | 序关系 | 距MA20%`。MA5 / MA20 取 `ma5` / `ma20`（`ma --on close --periods 5|20` 末点，含当日）；序关系取 `ma_order` 原样照抄——只用符号串、六种穷举 `收>MA5>MA20` / `收>MA20>MA5` / `MA5>收>MA20` / `MA5>MA20>收` / `MA20>收>MA5` / `MA20>MA5>收`，不出「多头排列 / 空头排列」等中文档位词（D4），任两项相等时 `ma_order` 为 null、报告标「—」；距MA20% 取 `ma20_spread_pct` = (收盘 − MA20) ÷ MA20 × 100（D5）。
   - **表 3 · 近 5 日涨跌幅%**：行 = 九指数，列头 = 最近 5 个交易日**日期**（yyyymmdd，含当日；交易日历 = 九条 `index_daily` 序列日期的并集），值取 `last5_change_pct`（5 个 `{trade_date, change_percent}`，`index_daily.change_percent` 显式舍入 2 位，D7）；某指数缺交易日时该列值 null、报告标「—」并列入 `data_gaps`（不把更早的交易日挤进 5 列）。
   - 不设「额比」/「量能比」列（D2）；`render.md` 的「一、指数表现」在 close 模式已渲染同样三张表，可照抄。
   - **午市（midday）不承诺三张新表**（D12）：20 日均额 / 均线关系 / 5 日序列只有 close 模式出，午市指数表现维持现行单表（`market_indices`：收盘点位 / 涨跌幅 / 振幅 / 量比 / 成交额 / 20 日涨跌 / 20 日区间位置）；九只指数为白名单级全局变化，午市同样看到 9 只、不设「午市退回 7 只」特例。
   - **涨跌家数**（全市场及分市场、环比昨日）与**两市成交额及环比**并入本节（`market_snapshot` 聚合），两种模式都出。
2. **二、板块轮动**（#289 定稿）：两块，各自注明口径——**每日排名矩阵**（本节主读数 = "换没换"）与**5 日 / 10 日累计极值表**（10 日累计方向）。
   - **每日涨跌幅前 10 排名矩阵**：四张表 —— 表 A 一级行业每日涨幅前 10 / 表 B 一级行业每日跌幅前 10 / 表 C 二级行业每日涨幅前 10 / 表 D 二级行业每日跌幅前 10。行 = 排名 1..10，列 = 交易日**日期**（新→旧，最左 = 当日），单元格 = `板块名 ±x.xx%`（2 位小数带符号）。窗口 = 最近 10 个交易日（含当日）；一级 31 家 / 二级 124 家各取前 10。排序 = 每日按 `change_percent` 降序（涨幅榜）/ 升序（跌幅榜），同值按 `board_code` 升序，**不剔负值行**（普跌日第 10 名可以是负的，如实呈现）；取值 = 逐日 `change_percent` **原值**，不做 `chg --window 1` 重算。窗口内缺日 → 该日期整列标「—」并进 `data_gaps`，**不跳过凑窗**。
   - 矩阵数据全部来自 runner 的 `summary.json` → `board_rotation`（`industry_l1` / `industry_l2` × `gain` / `loss`，每个数组按日期新→旧，每日 `{trade_date, rows: [{rank, board_code, board_name, change_percent}]}` 10 行），**零新增查询**（复用板块窗口 11 个交易日的 `market_boards` 行）；`render.md` 的「表 A–表 D」已按同一版式渲染，可照抄。
   - **5 日 / 10 日累计极值表**（保留）：当日 + 5 日 + 10 日涨跌（当日 current、历史 trend，chg 管道末点，见步骤 3"板块历史"），与矩阵**不同源**，表下各自注明口径。原「当日一级/二级领涨领跌」列表**已删除**（#289 R7，已被矩阵最左列覆盖）。
   - **数据源与口径**：只用自家申万官网口径（`market_boards`，`board_type=industry_l1/industry_l2`，issue #118 东财口径退役；当日 current + 历史 trend），报告标「申万官网口径」；不引其他口径数字、不作跨口径对账。current/trend 缺失按"板块节缺口"规则披露，不消费自算。
   - **不做（#289 R8）**：其他口径表格的强度 / 涨停数 / 涨跌比 / 主力净流入 tab（资金流为永久弃用面、涨跌比官网不发布、行业涨停数需新归属计算且非官网发布事实）；不加「在榜次数」汇总榜；不新增趋势读数段。
   - `sw-boards`/`close` 响应的 `planned_absent_fields` 已机器可读声明申万不发布的三字段（主力资金净流入/量比/领涨股，永久弃用口径）——本节不设对应栏目、不入 `data_gaps`、列恒 NULL 不表述为缺口；涨跌平家数、成分覆盖和停牌统计同样因官网结构性不提供而不设栏目；**概念板块强度栏目已永久退役**（issue #119 准入闸未过，#106 弃用方案定稿）：整栏不设、不入 `data_gaps`（弃用面非数据缺口）。
3. **三、涨停/连板与龙虎榜**（#291 定稿，**六块骨架**）：取数用 runner `summary.json` → `zt_pool`（`overview` / `today` / `industry` / `lookback`）与 `lhb`；close 模式的连板梯队、晋级率、龙头点评、严重异动仍引用 limit-up-analysis 子技能落库的 `limit_up.close` 结论（原样引用并注明来源）。
   - ① **三池概览**：涨停 / 跌停 / 炸板家数（当日，`zt_pool.overview.counts`）+ **炸板率** = 炸板家数 ÷（涨停家数 + 炸板家数）× 100（`overview.zb_rate_pct`）+ 连板梯队与晋级率。**连板梯队 / 晋级率以 `limit_up.close` 的 `ladder` / `ladder_detail` / `promote_rate`（promote 管道输出）为准**；午市等无 `limit_up.close` 时才用 runner 的 `overview.consecutive_boards_distribution`（`consecutive_boards` 原值分布）并注明来源，两者不并列为两个数字（`consecutive_boards` 为 null 的涨停行不计入、不补 1，记 `missing_consecutive_boards_rows`）。
   - ② **龙头点评 + 严重异动**：close 模式引用 `limit_up.close` 的 `leaders`；**严重异动监控（仅 close 模式）**：连板股 10/30 日偏离值累计（deviation 管道输出）与临近阈值预警（达交易所阈值 80% 即预警）；**高标躲异动回调时提示观察同题材后排承接**（题材以 `reason_type` 为准，一两句提示，不展开）。
   - ③ **当日板块分布（申万一级）**：每行业 `涨停家数 / 跌停家数 / 炸板家数`（`industry.level1`，只列家数 > 0 的行业）+ 涨停家数行业榜（`industry.top_gainers`）。归属 = 申万成分字典 point-in-time（`effective_date ≤ trade_date`），**逐股查询当日三池个股**（79 次量级）；字典无归属或查询失败的个股单列"归属未确认"，不凭记忆归类。**只做当日**——10 日板块涨停矩阵不做（需 524 只归属，另票）。
   - ④ **10 日回溯（今日三池个股的窗口轨迹，`lookback`）**：列 = 代码 / 名称 / 今日池 / 今日连板 / 10 日涨停次数 / 10 日跌停次数 / 10 日炸板次数 / 最高连板 / 涨停日期串。**窗口 = T-10..T-1（前 10 个交易日，不含当日）**；**行 = 今日三池个股中窗口内至少一次入选者**，其余不做表、正文只写一句汇总计数（`lookback.omitted_count`）。次数 = 窗口内 `pool_type` 行数（不含当日）；**最高连板 = 窗口内涨停行 `consecutive_boards` 同花顺源原值，不重算**（跌停 / 炸板行没有连板计数，该格「—」）；涨停日期串 = 窗口内涨停日期升序。表下注：「窗口 `<window_start>–<window_end>`（T-10..T-1，不含当日）；缺池日不计入，次数为可得日下界（见数据缺口）」。
   - ⑤ **龙虎榜（独立成块）**：`lhb_basic` 净买卖前列、`lhb_stock_statistic` 近 60 日历日常客（库内滚动自算窗口，含当日——不得写成"近三月"）、`lhb_yyb_capital` / `lhb_yyb_most` 席位动向，按**交易所披露口径**（异动 / 换手等触发）独立撰写；**涨停股未必上榜——不把龙虎榜当涨停结构的延伸或佐证，不写"涨停必上榜"类因果**；数据缺失则标注，不强行展开。
   - ⑥ **数据缺口 / 换源注记**：逐日列缺池日（`lookback.missing_days` + `days[].verdicts`）；**换源注记** = zt_pool 三池自 20261218 起由同花顺官方 REST（fuyao，ADR 0024）单源采集，官方池**含 ST**（旧 dataapi 源不含），涨跌停家数与炸板率按官方口径解释，**换源日前后不作同口径跨日比较**（量化差：旧 57/20/17 vs 新 50/12/17，炸板率 25.37% → 22.97%）。
   - **旧块保留、只对涨停池**：`reason_type` 题材聚类、市值 / PE 分档、`strong_stocks` 入选理由聚类（两种模式均保留）按旧口径保留——dt / zb 行没有 `reason_type`，不得套用。
   - **跌停 / 炸板细度**：跌停只给家数 + 明细（代码 / 名称 / 涨跌幅 / 首封时间 `limit_up_time` / `limit_up_type` 原值），**不做连板跌停、不做题材归因**（dt 行没有 `consecutive_boards` / `reason_type`，取到也是 null）；炸板给家数 + `zb_info` 原值 + 时间分布。明细取自 runner `summary.json` → `zt_pool.today.dt` / `today.zb`（池内已有列原样透传、缺列为 null，`render.md` 的「①附 · 当日跌停 / 炸板明细」即同源），`today.zt` 供旧块（题材聚类 / 封单额 / 连板）使用。`is_st` / `is_new` 等 #270 六列等 prod 迁移后再补规则。
   - midday 模式：无 `limit_up.close`，本节按 `zt_pool` 三池概览 + `industry` 当日板块分布 + `lookback` 回溯 + `strong_stocks` 聚类出，梯队用 `overview.consecutive_boards_distribution` 并注明来源；严重异动（deviation）不做。
   - **涨停 / 跌停 / 炸板家数与炸板率为全报告唯一出处**（其他节引用结论、不复述数字）。
4. **四、成交额前 75 结构分析**（#294 票 B 增列：以下既有内容**全部保留、只增列不改既有列**，M13）：口径为 `query_snapshot` 当日快照按成交额（`amount`）降序前 75（`order_by="amount", limit=75`，落盘通道备用，见步骤 3）。**行业聚类分一级/二级两档**——"前 75 中 X 行业占 N 只、合计成交 Y 亿"（行业归属经 `query_board_data(table="sw_industry_class", trade_date=<当日>, code=<6 位代码>)` 取申万成分字典 point-in-time 归属，用返回的 `level1_code`/`level1_name`（行业码前 2 位）与 `level2_code`/`level2_name`（前 4 位）分两档聚类，与 boards 主口径同源；`effective_date` 为归属生效日）；**概念强度栏目已随概念板块永久退役**（issue #119，同第二节，不设栏目、不入 `data_gaps`）；结合热门股对其指数的影响因子（成交额占两市比例、经 corr 与所属指数的 20 日相关性）；异常放量、量价背离标注保留。定性分析为主；完整 75 只名单放报告附录表格。无法确认归属的个股单列"归属未确认"，不得凭记忆归类。**聚类表必须闭合**：列出一级/二级各自的行之后，各补一行「其余 N 个行业 M 只 / 合计 X 亿元」（可只列 top N 行，但该缺口行必给，两档各自闭合）；「覆盖 75/75」指归属查询成功率，与表内行覆盖不是一回事，二者不得混写在同一句里。**前 75 合计占两市成交额的比例必给**（分母取第一节两市快照合计 `total_amount`）。
   - **表 A · 52 周位置（今日前 75，新增）**：`代码 | 名称 | 收盘 | 52 周中位数 | 差值(元) | 分位%`，**按分位降序**。**52 周窗口 = 复盘日 T 前推 365 自然日内的全部交易日**（M1；`query_daily_qfq` 显式 `start = T-365、end=T`，runner `DAILY_LOOKBACK_CALENDAR_DAYS` = 365）；**52 周中位数**取管道 `window_median`（`--on close`，窗口 = 该股窗口行数，M2）；**分位%**取管道 `pct_rank`（同窗，`≤ 当前收盘价的根数 ÷ 有效根数 × 100`，0~100，M3）——它是「当前收盘价在**它自己** 52 周收盘序列里的排名百分位」，与既有「20 日区间位置」`(c−low)/(high−low)` **不是同一口径，名字不得混用/互换**；**差值(元)** = `收盘 − 52 周中位数`（**绝对差**，正 = 高于中位，不做相对差 %，M4）。表里同时给 52 周中位数本身（M5）。**样本不足规则（M6）**：窗口内交易日 **< 20** 的股票不计算、不出数、不参与排序，表 A 四格（收盘 / 52 周中位数 / 差值 / 分位）均写「**上市交易日未满 20 日，不计算**」，`top75_52w` 该股 `status="未满20日"`、`note="上市交易日未满 20 日，不计算"`。数据全部来自 runner `summary.json` → `top75_52w`（`[{code, stock_name, close, median, diff, pct_rank, rows, status, note}]`，`rows` 即窗口内交易日样本根数；`status` ∈ `ok` / `未满20日` / `序列缺失`）——**agent 照抄，不自己算中位数/分位/差值**。
   - **榜 A1–A4（新增）**：差值最大前 10（A1）/ 差值最小前 10（A2）/ 分位最高前 10（A3）/ 分位最低前 10（A4），每榜 3 列 `代码 | 名称 | 值`（差值 元 / 分位 %）。**并列全列（M10）**：每榜取前 10，**第 10 名并列时把并列的全部列出**（不截断）；样本不足（`未满20日`）与序列缺失者从 A1–A4 **剔除不排序**。取自 `summary.json` → `top75_rankings.a1_diff_max` / `a2_diff_min` / `a3_pct_rank_max` / `a4_pct_rank_min`（按序照抄，agent 不得自排）。
   - **表 B · 30 日上榜次数（今日前 75，新增）**：`代码 | 名称 | 上榜次数`。**30 日上榜次数（M7）** = 今日前 75 的每只在 **T-30..T-1（不含当日）** 进入「全市场成交额前 75」的天数；排序来源 = `stock_daily_qfq` 全市场逐日 `amount` 降序重排（M8；runner `amount_rank` 步逐日 `query_amount_rank(trade_date=日, limit=75)` **共 30 次**——`market_snapshot` 全表只有 3 个交易日、实时语义不可回补，不能用）。取自 `summary.json` → `top75_30d_rank`（`[{code, stock_name, days}]`，按次数降序）。表下注：「窗口 `<window_30d.window_start>–<window_30d.window_end>`（T-30..T-1，不含当日）；全市场成交额按 `stock_daily_qfq.amount` 降序逐日重排、每日取前 75；单位万元（ADR 0006）」；某日无行 → 次数为可得日下界（见数据缺口，不补 0）。
   - **榜 B1–B2（新增）**：次数最多前 10（B1）/ 次数最少前 10（B2），3 列 `代码 | 名称 | 值`，**并列全列**（同 A1–A4）；取自 `top75_rankings.b1_days_max` / `b2_days_min`。
   - `render.md` 的「### 表 A · 52 周位置（今日前 75，按分位降序）」「### 榜 A1–A4」「### 表 B · 30 日上榜次数（今日前 75）」「### 榜 B1–B2」已按同一版式渲染，可照抄；`summary.json` 另有 `top75_rankings` 的窗口元数据 `window_52w`（`calendar_days`/`start`/`end`/`min_rows`）与 `window_30d`（`window`/`window_start`/`window_end`/`excludes_trade_date`/`missing_days`）。
5. **五、归因与量价复盘**（#317 定稿）：
   - **相关性（9×9 矩阵 + 中文表头，V1）**：9 个主要指数两两相关性矩阵（20 日 / 60 日两张，`corr --on change_percent` 输出），上限 **9×9**；矩阵**行/列头为纯中文指数名**（上证指数 / 深证成指 / 创业板指 / 沪深300 / 上证50 / 中证500 / 科创50 / 中证1000 / 科创综指，中文名取 `summary.json` 的 `indices[].index_name`），**全文不以裸代码指代指数**；`summary.json` 的 `index_corr.symbols` 可保留代码键，render 侧转中文；不足 9 个指数按可得子集出并注明覆盖率（同「指数历史缺失降级」）。附录前 75「所属指数」列（`top75[].benchmark`）同改中文名。前 75 个股与所属指数的 20 日相关性，识别跟涨指数还是独立行情。**矩阵后各写一句极值读法**（最高与最低配对的指数及数值 + 一句共振/分化结论），不得只贴表不解读；正文承诺"见附录"的任何分析必须真实存在于附录（附录只有数值列而无解读文字时，不得写"见附录"）。
   - **量价**：大盘以上证指数日线喂 vol_price，得当日成交额环比与量价形态（放量上涨/缩量上涨等）及 `divergence` 判定，与两市成交额环比印证；前 75 中异常放量个股标注。
   - **定性归因（V2）**：归因素材 = **§三 三池（涨停 / 跌停 / 炸板 + 当日申万一级行业聚合）＋ §四 前 75（行业聚类、成交额权重、量价形态）**；**龙虎榜不作为归因要素**（按 #291 L10 独立成块，不写与涨停/板块的因果）。输出 = **领涨、领跌各一段定性文字** ＋ **一张证据表**：`板块 | 前 75 内只数 / 合计成交额 | 涨停家数 | 跌停家数 | 代表个股`（数值取自 `summary.json` 的 `zt_pool.industry.level1` 与 `top75`，只做定性，不编造指数点数贡献——`market_boards` 无板块权重）；**文中引个股只写名称 + 方向，不复述数字**（守「每个数据点全报告只有一个出处」）。资讯佐证按"资讯引用约定"随文标注。本节是总论归因推论的论据所在，展开写。
   - **相对强弱（RS 差值曲线，探索类，V3–V13）**：不做回归 / 拟合 / beta / R²（V3，原 `fit` 指标提案撤回）。`RS_t(板块, 指数) = 板块 20 日累计涨跌幅_t − 该指数同窗 20 日累计涨跌幅_t`（V4），**对 9 个指数分别各算一条**（V5，不做等权综合版）→ 10 板块 × 9 指数 = **90 条曲线**。板块样本 = 申万二级按 **5 日累计涨跌幅 top5 + bottom5**（共 10 个，并列按 `board_code` 升序，V6）。曲线取**最近 20 个交易日（T-19..T）**每日一个点（V7）→ 板块序列需 40 交易日（T-39..T；runner `BOARD_HISTORY_TRADING_DAYS` = 40、`--board-days` 缺省 40）。**斜率** = 对 20 个点做最小二乘线性拟合（管道 `slope --window 20 --on close` 输出，单位 %/交易日，V8）。数据来自 `summary.json` → `board_rs`（`boards` 样本 10 个、`indices` 9 条、`series` 90 条曲线各含 20 点 `points` + `slope` + 5 采样点 `samples`、`sample_point_dates` = T-19 / T-14 / T-9 / T-4 / T、`exploratory: true` / `label`）——**agent 照抄，不得手算 RS 或斜率**。**呈现（V9）**：`render.md` 与报告**正文只给一句文字概括**（每板块或整体的斜率均值最高/最低），**90 条曲线的数值表 / 采样点放后段附录**（「附录 · 相对强弱（RS）曲线」），不铺主文。**探索类标注（V10）**：正文、附录与结论 payload 均注「**探索类指标，口径未经验证**」——不参与结论强度，只作文字概括的辅助描述。**不写 ADR**（V13）。
   - 表下注：「RS = 板块 20 日累计涨跌幅 − 指数同窗累计涨跌幅（申万二级，当日 `latest_price` 序列走 `chg --window 20`）；斜率 = 20 点最小二乘；窗口 `T-39..T` 板块序列 40 交易日」。
6. **六、风险提示**：**只写前文未覆盖的增量风险**（政策变量、外部事件、数据异动等）；agent 判断有必要时可补充，但禁止复述前文已述内容（如高位退潮、量价背离等已在对应章节论述的不再重复）。**禁用面不得写成风险**：`planned_absent` 字段、永久退役维度（概念）、官网结构性不发布字段等弃用面不是数据风险，不得列入本节——该写的是推断限制（如"资金是否净搬家只能间接推断"），不是栏目/字段清单。

各表字段名以 `query_board_data` / `query_snapshot` 实际返回为准；金额字段（成交额/市值/龙虎榜金额等）单位统一为**万元**（ADR 0006），报告展示换算（如亿元）按万元起算（÷1e4）。

## 口径附注（W6）

- **振幅口径**：`market_indices.amplitude` 与 `index_daily.amplitude` 有主源映射（腾讯指数快照 `f[43]`，见 `src/qstock_cli/adapters/tencent_adapter.py`）——**字段非空时直接取现值**，不派生、不标"（派生）"；字段为 null 时按**派生口径**自算并注明"（派生）"：振幅 =（当日最高 − 当日最低）÷ 昨收 × 100%（经 20261013 创业板指数据交叉验证：派生 4.6885% ≈ 东财口径 4.69%）。字段为 null 属现状，不报错不入 `data_gaps`；派生所需 high/low/pre_close 同行为 null 时该栏标"—"。**两种来源不得混写**：报告须一句写明本日振幅取自现值还是派生（不得只写"无需派生补算"而不注取值字段）。
- **资金流字段永久弃用**（issue #113，spec #111/#102）：板块/概念维度的主力资金净流入等资金流字段为永久弃用面——已从采集清单删除（无任何抓取/落库路径），报告不设该栏目、`data_gaps` 不列、不降级表述；历史报告中该栏目为弃用前产物。类似弃用面（整 section）从采集清单删除后同样不得出现在任何报告/落库尝试中。
- **概念维度永久退役**（issue #119，spec #111；调研 #106）：概念板块维度（概念强度栏目、前 75 概念聚类、个股概念归属）为永久弃用面——THS 概念成分端点准入闸实测未过（q.10jqka.com.cn 成分分页端点对本机 IP 级封禁，带有效 hexin-v + Referer 首请求即 403 Nginx forbidden，2026-10-20/10-25 两次独立实测同结论），按 #106 弃用方案定稿。报告不设概念栏目、`data_gaps` 不列（弃用面非数据缺口）、不按缺失降级；存量 market_boards 概念行与成分字典 'em' 体系行保留只读，不参与任何计算；领涨股/成分交叉命中无自算来源，一并弃用。
- **申万板块口径与三字段缺席**（issue #118，spec #111）：boards 行业维度主口径为申万官网双级（board_type=industry_l1 一级 31 / industry_l2 二级 124），历史经 `backfill --source sw` 深至 1999；申万不发布的量比/领涨股/资金流三字段按 planned_absent 语义处理——`sw-boards`/`close` 响应 `planned_absent_fields` 与采集台账 detail 机器可读声明，列恒 NULL，不设栏目、不入 `data_gaps`、不表述为数据缺口；板块估值维度（换手率/PE/PB/流通市值/股息率）为 T+1（次晨批落 `sw_board_valuation`），收盘版报告不消费、次日修订版可用。
- **炸板率**（单点定义 + 换源口径）：炸板率 = 炸板家数 ÷（涨停家数 + 炸板家数）× 100。全报告唯一数值出处是第三节（`zt_pool.overview.zb_rate_pct`），其他节引用结论不复述数字。**换源口径**：`zt_pool` 三池自 20261218 起由同花顺官方 REST（fuyao）单源采集（ADR 0024），官方池**含 ST**（旧 dataapi 源不含），涨跌停家数与炸板率按官方口径解释——换源日前后**不作同口径跨日比较**（20261218 换源量化差：旧 57/20/17 vs 新 50/12/17，炸板率 25.37% → 22.97%；仅作换源注记，不用于推断趋势）。**池口径须披露**：涨停 / 跌停 / 炸板家数一律注明池口径（官方池含 ST；是否含北交所按库内池实际成分声明），库内池家数与官方公开家数不一致时须披露差异与数量，不得径称"全市场涨停 N 家"。**子池采集边界**：现行 `limitpool` 自动采集三池（zt / dt / zb 各自独立成败，部分失败只写在台账 `detail` 的 `partial_error=` 段）——某池当日无行（未采集 / 采集失败）时该池口径不可用，三池口径（含炸板率）仅在库内当日各池已有行时成立；缺池按数据缺失披露，不手算、不以涨停池替代、不写成"上游确认无数据"。
- **板块轮动 / 板块趋势**（#289 词条，见 `CONTEXT.md`）：**板块轮动** = 每日领涨/领跌榜的换手与名次迁移（读数 = §二 排名矩阵，看"换没换"）；**板块趋势** = 同一板块跨日累计方向与延续性（读数 = §二 5/10 日累计列与极值表，走 `chg` 管道末点）。两者不同源、不同窗口语义，报告中分别注明口径，不互相替代。
- **52 周分位 ≠ 20 日区间位置**（#294 M3 非目标）：`pct_rank`（52 周分位）= 该股当前收盘价在其**自己** 52 周（T 前推 365 自然日内交易日）收盘序列里的排名百分位（`≤ 当前值的根数 ÷ 有效根数 × 100`，0~100，管道 `pct_rank --on close` 输出）；「20 日区间位置」= `(c − rolling_min20) / (rolling_max20 − rolling_min20) × 100`（第一节指数三表）。两者**不是同一口径，名字不得混用/互换**；52 周中位数同理只认 `window_median` 管道输出，agent 不得手算。
- **相对强弱（RS，探索类指标，口径未经验证）**（#317 V3–V10，词条见 `CONTEXT.md`）：定义 `RS_t(板块, 指数) = 板块 20 日累计涨跌幅_t − 该指数同窗累计涨跌幅_t`，对 9 个指数分别各算一条（90 条曲线）；板块样本 = 申万二级 5 日累计涨跌幅 top5 + bottom5；曲线取 T-19..T（板块序列 40 交易日）；斜率 = 20 点最小二乘（`slope --window 20`，%/交易日）。**不做回归/拟合/beta/R²**；`summary.json` → `board_rs`，render 正文一句概括 + 附录 90 条曲线，正文/附录/结论均注「探索类指标，口径未经验证」，**不参与结论强度**、不写 ADR。
- **corr 序列末日剔除**：corr 输入序列末日早于 `trade_date` 的（该标的当日无有效数据），剔除该序列并在矩阵旁标注覆盖率（如"4/9"）；与"行数不足 20/60 窗口剔除"同属剔除规则，分别注明原因。
- **指数三表口径（#288 D2–D9）**：窗口类列统一**含当日**（D3）——20 日均额 = `ma --on amount --periods 20` 末点、MA5/MA20 = `ma --on close --periods 5|20` 末点，不做"取倒数第二个点"的位移技巧。序关系与距MA20% 均由 runner 计算写进 `summary.json`（D11，六种符号串与平局规则见「一、指数表现」表 2），**不出中文档位词、不设「额比 / 量能比」列**（D2/D4）；距MA20% = (收盘 − MA20) ÷ MA20 × 100（D5）。表 1 的收盘 / 涨跌幅 / 振幅 / 成交额统一取 `index_daily` 复盘日当日行，量比仍取 `market_indices`（D9）；成交额 / 20 日均额报告展示按万元 ÷1e4 换亿元（ADR 0006 从万元起算）。近 5 日涨跌序列列头为交易日日期、值 = `index_daily.change_percent` 显式舍入 2 位（D7）。

## 结论 payload 契约

payload 结构由本 skill 约定（server 不校验，见 ADR 0003），建议字段：

- `mode`、`report_path`（必填；报告落盘路径）
- `overall_stance`（总体立场一句话）、`core_logic`（核心逻辑）
- `indices`（第一节：close 模式含三表要点——表 1 行情与量能（`daily` 当日行 + `ma20_amount` + 20 日涨跌/区间位置）、表 2 `ma5`/`ma20`/`ma_order`/`ma20_spread_pct`、表 3 `last5_change_pct` 近 5 日序列，字段照抄 `summary.json`；午市为现行单表摘要；**并入涨跌家数与两市成交额及环比**，原 `breadth` 字段不再单列）
- `sectors`（第二节：申万官网双级行业当日/5 日/10 日涨跌要点，按日行注明 `basis: "official_current"` 或 `basis: "official_trend"`；**并含 `board_rotation` 矩阵要点**——`summary.json.board_rotation` 的一级/二级 × 涨幅/跌幅榜（日期新→旧、每日前 10、逐日 change_percent 原值），两块口径分别注明；缺口日不产出 sectors 数值，不携带 `sw_amount_weighted`；概念强度恒置 null——概念维度永久退役（issue #119），非降级语义）
- `limit_up_lhb`（第三节，六块骨架）：close 模式含 `limit_up.close` 结论的摘要与关键数字（`summary`/`ladder`/`promote_rate`，原样引用）+ `deviation_alerts`（连板股偏离值预警列表：`[{stock_code, dev10, dev30, threshold, ratio}]`，无临近标的为空数组）+ `pools`（`summary.json.zt_pool` 的三池家数与**炸板率**唯一出处、当日申万一级板块分布、10 日回溯：窗口、入表个股数、`omitted_count`、缺池日）+ `lhb`（净买卖前列/常客/席位动向摘要，**独立成块、不写与涨停的因果**）；midday 模式为三池概览 + 板块分布 + 回溯，deviation 不做、`deviation_alerts` 置 null
- `limit_up_ref`（对 limit_up.close 结论键的引用）：close 模式为 `{"conclusion_type": "limit_up.close", "trade_date": <yyyymmdd>, "summary": <原样引用>}`；midday 模式或子模块未跑/失败时置 null 并在 `data_gaps` 标注
- `top75_structure`（第四节）：`{"clusters": [{"板块", "家数", "合计成交额"}], "industry_level2": [...], "concept_strength": null（恒置，概念维度永久退役 issue #119，非降级语义）, "coverage": <可归属家数/75>, "index_influence": <热门股对指数影响要点>, "top75_52w": <照抄 summary.json.top75_52w（52 周中位/差值/分位，M1–M6）>, "top75_30d_rank": <照抄 summary.json.top75_30d_rank（30 日上榜次数，M7）>, "top75_rankings": {"a1_diff_max", "a2_diff_min", "a3_pct_rank_max", "a4_pct_rank_min", "b1_days_max", "b2_days_min", "window_52w", "window_30d"（并列全列，M10）}}`；快照缺失时置 null 并入 `data_gaps`
- `attribution_vol_price`（第五节）：`{"index_corr": {"window_20": <中文表头矩阵或摘要>, "window_60": <中文表头矩阵或摘要>}, "market_vol_price": {"price_chg", "amount_chg", "vol_price", "divergence"}, "abnormal_amount": <异常放量代码列表>, "attribution": {"leaders_text": <领涨一段定性>, "laggards_text": <领跌一段定性>, "evidence_table": [{"板块", "前75只数", "合计成交额", "涨停家数", "跌停家数", "代表个股"}]}, "board_rs": {"summary_line": <正文一句概括>, "exploratory": true, "label": "探索类指标，口径未经验证", "series_ref": <照抄 summary.json.board_rs.series（90 条曲线）>}}`；各子项缺失置 null 并入 `data_gaps`
- `risk_alerts`（第六节：**仅增量风险**，禁止复述前文）
- `data_gaps`（缺失块/子项列表，无缺失为空数组）

## 资讯引用约定

报告引用资讯为观点佐证（如板块轮动引用相关政策新闻、风险提示引用减持公告），散布在各维度章节，不单独设资讯章节：

- 每条引用注明**标题 + 发布时间 + 来源**；`source` 可空，缺失时标"来源未标注"。
- `url` 可空（研报等条目无原文链接）：有链接附链接，无链接以"标题 + 来源 + 时间"为标识，不虚构链接。
- 资讯只作佐证，不构成数字来源。

## 报告格式

固定章节：标题 `## <yyyymmdd> 每日复盘（收盘）` / `## <yyyymmdd> 每日复盘（午市）`（含日期与时点）→ **总体立场**（≤5 行摘要，递进：大盘→分类指数→板块主线→一句归因推论，无论据无细节数字）→ 一、指数表现（close 模式三张表：表 1 行情与量能 / 表 2 均线关系 / 表 3 近 5 日涨跌幅%，按 `render.md` 或 `summary.json` 照抄；午市维持现行九指数单表；两模式均含涨跌家数与两市成交额）→ 二、板块轮动（**每日涨跌幅前 10 排名矩阵四张表**（一级/二级 × 涨幅/跌幅，10 交易日，列头 = 日期新→旧）+ 保留的 5 日/10 日累计极值表，两块各自注明口径；原当日领涨领跌列表已删；概念强度栏目已退役不设）→ 三、涨停/连板与龙虎榜（**六块骨架**：① 三池概览（含跌停 / 炸板明细，L12）② 龙头点评 + 严重异动 ③ 当日板块分布（申万一级）④ 10 日回溯 ⑤ 龙虎榜独立成块 ⑥ 数据缺口/换源注记；close 模式注明"本节梯队与晋级率引自 limit_up.close 结论"；午市为三池概览 + 回溯统计）→ 四、成交额前 75 结构 → 五、归因与量价复盘 → 六、风险提示（仅增量）→ 数据缺口（逐条列出缺失维度、归因及其对结论的影响；归因须区分「本地未取到 / 取数失败 / 回补超时」与「上游确认无数据 / 上游缺日」，见"数据缺失红线"）→ **数据就绪台账**（各核心表/section 一行：count / 判定 / 归因（台账 source、error_kind、planned_absent 原因或"台账启用前不可考"）；**判定列只可五词**——就绪·未采集·采集失败·上游确认无数据·计划缺席，括号注记与补充说明一律移入「归因」列；`strong_stocks` 台账 `status=empty` 且 detail 以 `selfcalc_skip:` 开头判「未采集」、归因写「输入不完整跳过自算（gap）」，**禁止**写"上游确认无数据"；可选面（资讯 / lhb）配置缺失同样记「未采集」+ 归因（如 `MX_APIKEY` 未配置）；历史模式此节为台账归因的落盘记录，当日模式记录探测与补采结果）→ 附录：成交额前 75 完整名单（表格：代码/名称/成交额/涨跌幅/行业归属/所属指数（中文名）/与所属指数 20 日相关性，缺失列标"—"）与附录 · 相对强弱（RS）曲线（10 板块 × 9 指数 = 90 条曲线的采样点与斜率，标注「探索类指标，口径未经验证」，V9）→ 末尾注明数据来源表与快照时点。引用资讯按上节约定随文标注。**数据点唯一出处**：炸板率/涨跌停家数只在第三节，成交额环比只在第一节，各节引用结论不复述数字；

**报告页眉（执行说明）必填行**——写在标题下、正文之前，逐行给出：

- **生成时点**：`<YYYY-MM-DD HH:MM CST>`（精确到分钟）+ 当日所用 MCP 工具数（server 暴露的工具个数，如 13）；
- **取数方式**：`runner <完整命令与 --out 目录>`，并给出 `<out>/summary.json` 与 `<out>/render.md` 的路径；计数取 `summary.json` 的 `requests` / `elapsed_s` / `failures`（未用 runner 时写"未用 runner：取数 N 次 / 失败 M 次"）；
- **临场补取**（不在 runner 内：`zt_pool` 三池、`promote`、`deviation`、涨停股快照 / 行业归属、龙虎榜明细等）：调用次数与失败数，与 runner 计数**分列**，不得合并成"总计 N 次"；
- **结论落库**：`save_conclusion` 返回（`ok` / `updated`）+ `report_path`；
- **能力断言注明时点**：凡"某入口 / 能力不存在、某字段无来源"的断言须附核实时点（例：`截至 2026-12-18 09:02 CST，MCP 工具数 13，无 X 入口`），否则能力变更后读者无法判断该断言是否已过期。原样引用 `limit_up.close` 的 `summary` 时，该引文已含的数值（炸板率/晋级率/家数等）本节不得第二次出现、也不得同时标注"全报告唯一出处"——需要给口径时只写公式不写数值；各节归因只写板块名 + 方向，不复述涨跌数字。

## 数据缺失红线

- **数据缺失不编造**：某维度数据缺失时，在结论 `data_gaps` 与报告"数据缺口"章节标注，该维度结论降级为定性描述，不得编造点位、金额或家数。
- **缺口归因按三态区分（ADR 0007）**：每条缺口必写「归因 + 对结论的影响」；归因须区分**本地未取到 / 取数失败 / 回补超时**与**上游确认无数据 / 上游缺日**，禁止把本地超时或本地未取到写成"上游缺日"。运行过程记录（回补、追赶、resume、抽样对账、重试台账）**不进「数据缺口」节**——另设「运行记录」节或直接删除；执行说明若提及写库操作，须写明命令名与时点，且不得与"历史模式禁一切采集 / 写 CLI"自相矛盾。
- **指标只认管道输出**：相关系数矩阵、`price_chg`/`amount_chg`、`vol_price` 形态与 `divergence`、板块 5/10 日涨跌（chg）、偏离值累计（deviation）一律取自 indicator-tools 管道输出，agent 不得手算；管道返回 `insufficient_data`（如指数历史不足窗口、序列交集过短）时如实标注降级，不得用其他口径凑数。
- **停牌表述**：`query_daily_qfq` 每行带 `tradestatus`/`suspended`/`suspended_basis`（停牌占位行，词汇见 CONTEXT.md）；指标管道入口已自动剔除停牌占位行（剔除明细见响应 `excluded_suspended`），无需也不许手工预处理。报告中个股停牌统一表述为"停牌"（不写"无数据"）；停牌期间序列末点不前的个股（序列末日早于 `trade_date`）按口径附注的 corr 剔除规则处理。
- **qfq 不可用与 pending 披露**：`mixed_adjustflag` 是整窗隔离，不得取部分行、不得记成普通 pending 或空数据；`outside_qfq_universe` 是默认 Universe 排除，不是全市场失败。`adjustment_pending=true` 时保留事件日期、原因和行级来源/锚日期，当日及之后新行仍有效，但受影响历史指标须附警告。北交所个股不做 qfq 相关性/偏离计算，按排除原因标注。
- **板块排名矩阵缺日**：窗口内某交易日申万官网无 `industry_l1`/`industry_l2` 行时，该日期整列标「—」并逐日进 `data_gaps`，**不跳过缺日凑窗**（窗口仍是最近 10 个交易日含当日）；`change_percent` 缺失的行排在榜单末位，不丢弃、不补 0。
- **三池缺池（缺池日）**：回溯窗口内某日某池 `pool_type` 行数 0 时按台账归因——台账 `detail` 的 `partial_error=` 段点名该池（成功池在 detail 里同样出现 `zt: rows=N`，**不能全文匹配**）或台账无行（启用前 / 未落）判「未采集」；台账 `status=error` 判「采集失败」；台账 `empty`（`no_data_for_date`）或同日他池有行且无该池失败文本判「上游确认无数据」（正常空池）。判「未采集 / 采集失败」的池该日标「—」、**不补 0**，回溯次数即**可得日下界**；缺池日逐日进 `data_gaps`，**不得把缺池日改判为重新采集**（历史模式禁写），回补由操作者经固定 CLI 另做（#290）。
- **板块历史不足降级**：申万官网 trend 的可用交易日不足或窗口内含缺日时，对应行业 5/10 日涨跌栏标"—"并逐日列入 `data_gaps`，不得跳过缺日硬算。`market_boards` **当日 current**缺失（非故障，判定线见步骤 2）时板块轮动节整节缺口披露，总论不写板块主线，不切换申万自算口径。
- **概念栏目已退役（无降级路径）**：概念维度为永久弃用面（issue #119，口径附注）——概念强度相关栏目整栏不设、无 mx-data 降级路径、不入 `data_gaps`、不按缺失降级；报告任何位置不得凭记忆归概念。
- **指数历史缺失降级**：某指数 `query_index_daily` 行数不足 20/60 日窗口时，该指数从对应 corr 矩阵剔除并在矩阵旁标注；不足 9 个指数时矩阵按可得子集出，注明覆盖率。close 模式三表同源降级：`index_daily` 末日早于复盘日（当日行缺失）时 `daily` 为 null、三表新字段不计算，表 1 全列（量比除外——仍取 `market_indices` 快照）与表 2 序关系/距MA20% 标"—"、表 3 不出序列，**20 日涨跌/区间位置/区间同样置 null**（不以昨日序列结果冒充当日），逐指数入 `data_gaps`——**不手算补齐**；`ma` 管道 `insufficient_data`（MA 需 20 根）时 `ma5`/`ma20`/`ma20_amount`/`ma_order`/`ma20_spread_pct` 留 null 并入 `data_gaps`。
- **前 75 个股序列部分缺失**：单股 `query_daily_qfq` 失败或行数不足时，该股从相关性与量价标注中剔除、名单表格对应列标"—"，聚类的"合计成交"仍以快照为准（快照在则名单在），覆盖率在报告中注明。
- **归因只定性**：`market_boards` 无板块权重，指数涨跌归因只做定性表述，不得编造板块对指数点数的贡献值；归因素材限 **§三 三池 + §四 前 75**（证据表：板块 | 前 75 内只数 / 合计成交额 | 涨停家数 | 跌停家数 | 代表个股，V2），**龙虎榜不作归因要素**，文中引个股只写名称 + 方向、不复述数字。
- **52 周窗口 / 分位与 RS 的缺口规则**（#294 M6、#317 V10）：个股 `query_daily_qfq` 序列不可用或窗口内交易日 < 20 → `top75_52w` 写 `序列缺失` / `未满20日`（表 A 四格「上市交易日未满 20 日，不计算」）、不进 A1–A4 榜；`query_amount_rank` 某日无行 → 30 日次数为可得日下界并进 `data_gaps`（不补 0）；`board_rs` 曲线样本不足 20 点 → 斜率 null 并进 `data_gaps`（不补点、不换口径）；探索类指标缺失不阻断其他章节。
- **故障即中止，空数据才降级**：核心 section 或 `market_snapshot` 补采 `status=error`（三态分类 `upstream_unreachable` / `fetch_failed`，ADR 0007）时进入故障中止分支——落异常报告、今日无复盘，不得降级出报；判定按 CLI 输出 JSON/台账的 section 状态，不单独以退出码为准（可选 lhb error 不触发核心中止）。本节其余降级规则（标"—"、入 `data_gaps`、维度降级继续）仅适用于**正常空数据**（`no_data_for_date` 上游正常响应但当日无数据、`empty_ok` 查询条件合理的空集），故障场景不适用。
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
