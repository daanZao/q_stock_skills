# 库内数据面基线：现役维度 / 明确不做的维度 / 派生可得 / 落库硬契约

- **票**：GitHub issue #307（Part of #305）。research 型，**纯仓库内盘点**。
- **方法**：只读。`gh issue view/list` + Read/Grep/Glob + 只读 `git log`。**零网络请求、零数据库访问、零仓库文件改动**（本文件是唯一写入，位于会话 scratch）。
- **引用约定**：`仓库相对路径:行号`，仓库根 = `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills`。
- **证据边界**：本报告不含任何库内实测行数；凡"现役表 x 张 / 指数 7 个 / 指标 14 个"均取自源码与文档的**声明值**，不是本轮 SQL 计数。时点证据一律标明出处日期，不外推。
- **非目标遵守**：不评价 fuyao 端点（邻票 #306/#296–#299）。

---

## 0. 结论摘要

1. **现役数据面 = 23 张表 + 3 个非表数据面**（`get_fundamentals` 透传、代码内交易日历、MCP 13 工具查询面）。表清点见 `docs/database-dictionary.md:76-100`（速查表 23 行）+ `docs/knowledge-graph.md:36`（`hot_pool` 为第 23 张）、`docs/knowledge-graph.md:144`（23 表 / 15 序列）。**所有个股历史的唯一对外价格口径是 `stock_daily_qfq`**（`docs/adr/0021-raw-qfq-event-reanchor.md:14-15`）。
2. **明确不做（或已永久退役）的维度 24 条**，其中 3 条是"永久弃用、不进 `data_gaps`"：概念板块维度整体（`docs/adr/0013-concept-dimension-retired.md:12-18`）、板块资金流/量比/领涨股 4 字段（`src/qstock_cli/tools_board.py:137-147`）、基本面 `base_info` section（`src/qstock_core/domain/deprecations.py:10-19`）。
3. **可派生 vs 不可派生的分界**：判据只有两条——(a) 输入是否在现役表内且字段原子性足够（`docs/database-dictionary.md:26-35` 的 U/UD/L/M 标记）；(b) 是否被 ADR 明文禁止混口径（如 `zt_pool` 未复权价不得与 qfq 派生，`docs/adr/0024-...:12`；`strong_stocks` 类派生必须写明输入/窗口/完整性，`docs/database-dictionary.md:348`）。**分钟级/tick、Level-2、筹码分布、股本/分红、结构化公告研报、历史营业部榜、概念体系**为"不可派生"，其余绝大多数"看起来我们没有"的行情统计量都可本地派生。
4. **落库硬契约 5 条最短清单**见 §4.7。
5. 读方（MCP 13 工具 + 4 个 skill）**抱怨的缺口多为"技能路径/口径披露"问题，而非数据面缺失**（`docs/research/2026-12-19-daily-review-report-shortcomings.md:13-16`、`:44-49`）。

---

## 1. 现役 23 张表 + 3 个非表数据面

表级只分四类（原始事实 / 派生结果 / 业务产物 / 系统记录），字段级用 **U/UD/L/M** 标记（`docs/database-dictionary.md:17-35`）。下表"字段面"只列**该表相对于其他表的独占列**，全列以 `scripts/qstock_schema.sql` 为准。

### 1.1 逐表（业务维度 + 字段面）

| # | 表 | 分类 | 日期轴 | 业务维度（1–2 行） | 字段面要点与出处 |
|---|---|---|---|---|---|
| 1 | `index_daily` | 原始事实（混合） | `trade_date` | 7 个主要指数（000001/399001/399006/000300/000016/000905/000688）发布点位日线；指数无复权、无 `adj` | OHLCV、`amount`（万元）、`turnover_rate`、`amplitude`、`change_percent`、`change_amount`、`source`。`docs/database-dictionary.md:108-113`；白名单 `src/qstock_core/domain/indices.py:10-20`；`amplitude` 2026-12-19 只读核验**非空**（`docs/research/2026-12-19-daily-review-report-shortcomings.md:229`） |
| 2 | `market_indices` | 原始事实（混合） | `trade_date` | 指数**实时/收盘截面**，7 大指数，不是历史日线；本表 0 行不得判 `index_daily` 缺失 | 多 `volume_ratio`（`index_daily` 无该列）；无行级 `source`。`docs/database-dictionary.md:115-123`；专场：`docs/research/2026-12-19-daily-review-report-shortcomings.md:231`（该表在 prod 只有 2 个交易日） |
| 3 | `market_snapshot` | 原始事实（混合） | `trade_date` | 全市场个股**时点截面**（约 5900 行）；仅盘中/午市时点分析与明确增强，不是 close 事实源 | 多 `pe_ratio`、`pb_ratio`、`market_cap`、`float_cap`、`volume_ratio`、`latest_price`。`docs/database-dictionary.md:127-132`；`docs/database-dictionary.md:315`（市值/PE 归因目标=删除/独立增强/另找基本面或股本事实） |
| 4 | `stock_daily_raw` | 原始事实（混合） | `trade_date` | **内部**不复权日线事实，仅供 qfq 追加/事件核验/内部覆盖；**不形成公共查询契约** | 多 `amplitude`、`change_amount`、`tradestatus`（权威停牌）、`turnover_rate`、`is_st`。`docs/database-dictionary.md:158-164`；`docs/adr/0021-...:14` |
| 5 | `stock_daily_qfq` | 上游响应归档 + 事件驱动派生**读模型** | `trade_date` | **唯一对外日线服务**（`query_daily_qfq` 纯读）；价格 10 位小数字符串；可变历史、非 point-in-time | 多 `adjustflag`、`value_origin`（upstream_qfq/raw_identity/local_reanchor）、`qfq_anchor_date`、`adjustment_status`（NULL/factor_unverified/reanchor_pending）、`is_st`、`tradestatus`、`turnover_rate`、`change_percent`。`docs/database-dictionary.md:134-140`；`docs/adr/0021-...:15-21` |
| 6 | `stock_qfq_event` | 原始事实（混合，含本地判据） | `ex_date` | 前向除权事件与重锚判据，键 `(stock_code, ex_date)`，防重复乘算 | `fore_latest`(U)、`event_factor=fore_prev/fore_cur`(L)、`source`、`created_at`。`docs/database-dictionary.md:142-148`；`docs/adr/0021-...:42` |
| 7 | `qfq_backfill_commit` | 系统记录（提交台账） | 无业务日期轴 | `qfq-backfill` 提交判据，键 `(run_id, stock_code)`；**不是**审计流水 | `window_start/end`、`target_hash`、`pre_hash`、行数、首末日、`anchor_date`（全本地元数据）。`docs/database-dictionary.md:150-156` |
| 8 | `market_boards` | 原始事实（混合，含留档） | `trade_date` | **上游发布**板块指数行情；物理键 `(trade_date, board_type, board_name)`（**不是 `board_code`**）；现役申万 `industry_l1/l2` + 退役 `industry/concept` 留档 | `change_percent/change_amount/amplitude/pre_close/volume_ratio/stock_count/leading_stock`、`source`（NULL=current / 'swsresearch'=trend / 'push2his'=退役存量）。`docs/database-dictionary.md:168-177`；`docs/adr/0020-...:14-26` |
| 9 | `zt_pool` | 原始事实（混合） | `trade_date` | 涨停 zt / 跌停 dt / 炸板 zb **事件池**，键 `(trade_date, pool_type, stock_code)`；22 列（#270 后） | `latest_price`、`limit_up_time`（HHMMSS 首封）、`consecutive_boards`、`sealed_amount`、`max_sealed_amount`、`reason_type`、`is_st`、`is_new`、`turnover_rate`、`continue_day_text`、`last_limit_time`；**`industry`/`volume`/`zt_price`/`limit_up_type`(部分)/`dt_price` 恒 NULL**。`docs/database-dictionary.md:181-188`；`docs/adr/0024-...:15-19` |
| 10 | `hot_pool` | 原始事实（混合） | `snap_date`（**执行时刻上海自然日，非交易日**） | 同花顺官方热榜当前榜快照，`list_type` ∈ `hot`/`skyrocket`，键 `(snap_date, list_type, stock_code)`；探索性积累、非权威事实 | `rank`、`heat`（**原串 text，不转数值**）、`rank_change`、`rank_trend`、`snap_ts`（审计列）；无价格/量/额。`docs/database-dictionary.md:190-198`；`docs/adr/0025-...:39-44`、`:77-80` |
| 11 | `strong_stocks` | **派生结果** | `trade_date` | 本地规则选股池：60 交易日新高 ∪ 近 10 交易日涨停 ≥2 次，键 `(trade_date, stock_code)` | `reason`（规则文本，L）、`consecutive_boards`（复制 zt_pool）、`turnover_rate`；**市值/行业无真源保持 NULL**。`docs/database-dictionary.md:200-207`；`docs/adr/0012-...:26-30` |
| 12 | `sw_board_valuation` | 原始事实（UD 为主） | `trade_date` | 申万**每日分析报表**估值维度（T+1），键 `(trade_date, board_code)` | `close_index`、`turnover_rate`、`pe_ratio`、`pb_ratio`、`float_cap`（万元）、`dividend_yield`、`level`。`docs/database-dictionary.md:209-214` |
| 13 | `sw_industry_meta` | 原始事实（参考种子） | 无业务日期轴 | 申万行业代码/名称/级别参考表，键 `industry_code`，来自仓库内置 CSV 种子 | `name`、`level`(1–3)。`docs/database-dictionary.md:216-221` |
| 14 | `sw_industry_class` | 原始事实（含 `em` 留档） | `effective_date` | 股票→行业**生效日期变更史**（point-in-time），键 `(source_system, stock_code, board_code, effective_date)`；现役只读 `'sw'` | `source_system`（`'em'` 为退役概念预留，存量只读）。`docs/database-dictionary.md:223-229`；`CONTEXT.md:110` |
| 15 | `lhb_basic` | 原始事实 + L 汇总列 | `trade_date` | 按上榜原因拆分的龙虎榜**父事件**，键 `(trade_date, stock_code, lhb_reason)`；同股同日可多原因 | `close_price`、`change_percent`、`turnover_rate`、`buy_amount`/`sell_amount`/`net_buy_amount`/`total_amount`（L 汇总，`total=buy+sell`）。`docs/database-dictionary.md:233-239` |
| 16 | `lhb_stock_detail` | 原始事实 + L 兼容列 | `trade_date` | 席位明细，代理键 `id` + 外键 `basic_id`，**无业务唯一键**，按父组整体替换 | `seat_name`/`seat_code`/`seat_type`（buy/sell）、`buy_amount`/`sell_amount`/`net_buy_amount`、`amount`（方向金额兼容列）。`docs/database-dictionary.md:241-247` |
| 17 | `lhb_stock_statistic` | **派生结果** | `trade_date` | 近 **60 日历日** 的 LHB 聚合物化快照，键 `(trade_date, stock_code)` | `appear_count_3m`（其实是窗口 basic **行数**、同股多原因分别计）、`buy/sell/net_buy_3m`、`buy_seat_count`/`sell_seat_count`（官方无源恒 NULL）。`docs/database-dictionary.md:249-254` |
| 18 | `lhb_yyb_capital` | 原始事实（当前累计榜快照） | `trade_date`（快照归属交易日）+ `fetch_date`（抓取日） | 同花顺营业部**当前累计资金榜**按交易日快照，键 `(trade_date, seat_name)` | 排名/席位/累计金额为 U/UD；**卖出、净额、均额无源恒 NULL**。`docs/database-dictionary.md:256-261`；`docs/adr/0023-...:16-20` |
| 19 | `lhb_yyb_most` | 原始事实（当前排行快照） | 同上 | 同花顺营业部**当前上榜排行**按交易日快照，键 `(trade_date, seat_name)` | 排名/上榜次数/年内买入股票只数（UD）；`buy_amount` 实为"合计动用资金"（买+卖）。`docs/database-dictionary.md:263-268` |
| 20 | `stock_list` | 原始事实（当前参考清单） | 无历史业务日期轴 | 当前 A 股代码+名称清单，键 `stock_code`；**不能重建历史 Universe** | `stock_name`、`source`、`updated_at`。`docs/database-dictionary.md:272-278` |
| 21 | `news_items` | 原始事实 + 本地主体关联 | `publish_time` | 资讯按市场/股票主体沉淀，键 `(news_code, subject_type, subject_code)`；**唯一由 MCP 写**的市场外数据 | 类型/标题/正文截断/`publish_time`(timestamptz)/来源/链接/研报机构评级/`raw` jsonb。`docs/database-dictionary.md:280-285`；`src/qstock_cli/sql/011_news_items.sql:1-4` |
| 22 | `conclusions` | **业务产物** | `trade_date` | agent 生成 JSON 结论，键 `(subject_type, subject_code, trade_date, conclusion_type)`；同键 upsert **无版本历史** | `payload` jsonb（server 不校验语义）、created/updated。`docs/database-dictionary.md:287-292`；`docs/adr/0003-...:12-17` |
| 23 | `collection_log` | 系统记录 | `trade_date` + 起止时间 | **append-only** 采集/导入/自算/拒收/计划缺席台账，仅代理 `id`、无业务唯一键；就绪归因唯一依据 | `section`/`status`（CHECK 四值 ok/empty/error/**planned_absent**）/`source`/`rows`/`error_kind`/`detail`/`started_at`/`finished_at`。`docs/database-dictionary.md:294-299`；`src/qstock_cli/sql/013_collection_log.sql:1-10`；`scripts/qstock_schema.sql:9-27` |

### 1.2 三个非表数据面

**A. `get_fundamentals` 基本面透传（不落库、不规格化、不享万元/股规约）**

- 通道：MCP 工具 → `qstock_core.runtime.fundamentals`，链 **akshare → baostock**，不经东财（`docs/adr/0011-...:12`；`src/qstock_core/runtime/fundamentals.py:10-12`）。
- 现行 section：`financial_abstract`（新浪财务摘要）、`valuation`（百度股市通估值日序列，五指标 `总市值/市盈率(TTM)/市盈率(静)/市净率/市现率`，`period=近一年`）、`profit`/`growth`（baostock 季度兜底，向前最多回溯 4 季）（`src/qstock_core/runtime/fundamentals.py:57-61`、`:144-148`；`docs/adr/0011-...:13-15`）。
- `base_info` 为**决策性弃用**，以 `planned_absent` 键显式声明，不进 errors（`docs/adr/0011-...:16`；`src/qstock_core/domain/deprecations.py:10-19`）。
- 明确缺口：PS、股息率、流通市值、行业**无隐式兜底**；百度段有改版/风控风险；北交所基本面覆盖未由三源统一保证（`docs/adr/0011-...:22-24`）。**上游原单位、上游原字段名**（`docs/adr/0006-...:16`）。
- 调用需 baostock 显式租约（无租约返回 `baostock_locked`）（`src/qstock_mcp/server.py:266-278`）。

**B. 交易日历（在代码里，不是表）**

- 常量 `_MARKET_CLOSURES` 硬编码 2023–2026 年休市日（2026 年取自上证公告〔2025〕45 号），**2027 起须按公告补齐**，否则休市日会被当作交易日（`src/qstock_core/utils/dates.py:17-54`）。
- 判定 `is_trading_day` = 非周末且不在休市表（`src/qstock_core/utils/dates.py:78-81`）；派生 `next/prev_trading_day`、`is_trading_time`（09:30–15:00 盘中禁写防线）、`last_closed_trading_day`、`trading_day_window(--trading-days N)`、`trading_days_between`（`src/qstock_core/utils/dates.py:84-157`）。
- 引用方：覆盖核验 `tools_coverage`/`tools_index --verify`、`qfq_reconcile`、`direct_delivery`（交易日历文件哈希校验 `src/qstock_cli/direct_delivery.py:1229`）；ADR 0023 明确"交易日判定沿用 `is_trading_day` 休市表"（`docs/adr/0023-...:42`）。**无 `trade_calendar` 表，也无落库计划**。

**C. MCP 13 工具查询面**（`docs/adr/0022-...:22-26`；`src/qstock_mcp/server.py:76-402`）

| 面 | 工具 | 行号 | 读/写的表或上游 |
|---|---|---|---|
| 租约 | `baostock_lock` | `server.py:76-98` | 本地锁/配额文件，不触 PG |
| 个股 | `query_daily_qfq` | `server.py:102-123` | `stock_daily_qfq`（纯读、无 adj、免租约） |
| 板块 | `query_sw_board_daily` | `server.py:127-147` | `sw_industry_class` × `stock_daily_qfq`（**研究/诊断口径**） |
| 指数 | `query_index_daily` | `server.py:151-175` | `index_daily`（7 指数白名单） |
| 快照 | `query_snapshot` | `server.py:179-211` | `market_snapshot`（含 `aggregate=breadth,amount`、`order_by+limit`） |
| 盘面 | `query_board_data` | `server.py:215-233` | 11 表白名单：market_indices/market_boards/sw_board_valuation/zt_pool/strong_stocks/lhb_basic/lhb_stock_detail/lhb_stock_statistic/lhb_yyb_capital/lhb_yyb_most/**sw_industry_class**（`:220-227`） |
| 台账 | `query_collection_log` | `server.py:237-262` | `collection_log` |
| 透传 | `get_fundamentals` | `server.py:266-278` | 上游 akshare→baostock，不落库 |
| 妙想 | `mx_query` | `server.py:282-292` | 上游 mx-data，不落库、不进 fallback |
| 妙想 | `mx_search` | `server.py:296-318` | 上游 mx-search → 写 `news_items` |
| 资讯 | `query_news` | `server.py:322-352` | `news_items`（纯读） |
| 结论 | `save_conclusion` / `query_conclusions` | `server.py:356-402` | `conclusions`（写/读例外） |

- **不存在的查询面**：`stock_daily_raw`、`qfq_backfill_commit`、`stock_qfq_event`、`hot_pool`、`sw_industry_meta`、`stock_list` 均无 MCP 直查工具（表清单对照 `server.py:220-222` 白名单 + `server.py:102-402`；`hot_pool` 明写"当前仅落库，MCP 暂无查询面" `docs/database-dictionary.md:195`）。

---

## 2. 曾有过 / 现在明确不做的维度（24 条）

> 每条给一手出处。标 `【永久弃用】` 的面**不登记 `planned_absent`、不进 `data_gaps`**（`docs/adr/0007-...:36-38`；`CONTEXT.md:126`）。

| # | 维度 | 结论 | 一手出处 |
|---|---|---|---|
| N1 | **概念板块维度整体**（成分、行情、概念强度、聚类、交叉命中、领涨股） | 【永久弃用】不设采集/回补/自算路径；只有风控策略公开变化并取得新证据才可重新立项，**不做周期自动复检**；存量 `market_boards` 概念行与 `sw_industry_class.source_system='em'` 只读留档；妙想个股概念问答仍可用但**不得与退役概念清单求交** | `docs/adr/0013-...:12-18`；`CONTEXT.md:205`；issues #106 / #119（准入闸未过，#106 弃用方案定稿）；`skills/daily-review/SKILL.md:192`；`skills/limit-up-analysis/SKILL.md:52` |
| N2 | **板块资金流（主力资金净流入）** | 【永久弃用】申万官网不发布；不在表列；报告不设栏目 | `src/qstock_cli/tools_board.py:137-141`；`docs/adr/0020-...:33`；issue #118 |
| N3 | **板块量比 / 领涨股 / 领涨股涨跌幅** | 【永久弃用】申万不发布，列恒 NULL；领涨股标注"可选增强=成分×全市场快照派生（spec #111 列演进项，**本期不实施**）" | `src/qstock_cli/tools_board.py:142-147`；`docs/adr/0020-...:33` |
| N4 | **东财（东财系）全部板块/资金/龙虎榜/基本面承载** | 东财 industry/concept 口径退役不入链；`push2his` 回补与概念板块回补整体摘除，`BoardHistoryAdapter` 协议退役；东财 `lhb` legacy 兜底摘除；`efinance` 整体退役 | `CONTEXT.md:205`；`docs/knowledge-graph.md:198`；`CONTEXT.md:15`（`_Avoid_` 侧语义）；issue #121 |
| N5 | **异源口径共存同一业务键** | `market_boards` 业务键 `(trade_date, board_type, board_name)`、唯一键**不含 source**，"同键不同来源不能并存为多套事实" | `docs/adr/0020-...:35`；`docs/database-dictionary.md:176` |
| N6 | **自算板块作为正式/降级口径** | `query_sw_board_daily` 的 `sw_amount_weighted` 仅供研究/诊断，**任何日期不得消费**；恢复正式消费须先有 #228 对齐研究 + 新决策 | `docs/adr/0020-...:41-44`；`docs/database-dictionary.md:174`；`skills/daily-review/SKILL.md:172`；`src/qstock_mcp/server.py:134-137` |
| N7 | **历史缺口转自算 / 以当前成分回看历史** | 拒绝：算法混用、成分前视与幸存者偏差 | `docs/adr/0020-...:43` |
| N8 | **基本面 `base_info` section** | 【弃用】随东财链路退役，改由百度估值序列承载；`planned_absent` 显式声明 | `docs/adr/0011-...:16`；`src/qstock_core/domain/deprecations.py:10-19`；issue #115 / #121 |
| N9 | **乐咕 `valuation_indicator` section** | akshare 已移除该接口，section 退役 | `src/qstock_core/runtime/fundamentals.py:96-98`；`docs/adr/0011-...:8` |
| N10 | **hfq / back 复权因子 / B0 / 归一累计因子 F** | 不提供 hfq；不建立或消费 B0、F、hfq 中间表或旧价格状态机；`backAdjustFactor`、`adjustFacto(r)` 不参与前复权派生或 pending 门禁 | `docs/adr/0021-...:19`；`CONTEXT.md:225`；AGENTS.md 数据契约段 |
| N11 | **对外 raw 日线** | `stock_daily_raw` 是内部事实，**不向 MCP/skill/indicator-tools 提供公共查询**；"同时对外提供 raw/qfq 查询"被显式拒绝 | `docs/adr/0021-...:14`、`:129`；`docs/database-dictionary.md:160-162` |
| N12 | **北交所进入默认 qfq Universe** | 默认只沪深 A 股；显式北交所选项默认关闭，不得静默改变 Universe；北交所复权另需独立来源/验收 | `docs/adr/0021-...:25-28`、`:128`；issue #168（OPEN） |
| N13 | **混合响应只过滤 `3` 行后使用 `2` 行** | 拒绝：窗口内任一 `adjustflag=3` 整窗不可用、不可重锚，只能由可信纯 `2` 整窗替换解除 | `docs/adr/0021-...:17-18`、`:124` |
| N14 | **point-in-time qfq / 固定历史前复权价** | qfq 是以最新除权事实为锚的可变历史视图，不承诺 PIT | `docs/adr/0021-...:20`；`CONTEXT.md:230` |
| N15 | **涨停池历史回填早于「今日 −1 年」** | 官方池接口只滚动一年（实测 2025-12-18 可取、2025-12-01 返 `1002`），更早只能保留既有库内数据 | `docs/adr/0024-...:17`；`CONTEXT.md:245-246` |
| N16 | **涨停池高频重试 / 并发压测 / 同源自动重试** | 秒级连发即 IP 级封禁；新源也只做串行低频 + 有界退避；不做并发/压力测试 | `docs/adr/0012-...:19-20`、`:39`；`docs/adr/0024-...:26`；`docs/database-dictionary.md:185` |
| N17 | **热榜 `hot-stock-list-history` 日榜 / `hot-stock-rank-trend` / `period=hour` 榜** | 均**不落库**；当前榜不承诺连续性与回填 | `docs/adr/0025-...:32-35`、`:72-73`；`docs/database-dictionary.md:197` |
| N18 | **营业部两榜的历史逐日回补** | 上游无日期参数，仅取当前；回溯只在运行开始取一次快照，窗口内其余交易日**没有行**，缺就缺、不编造 | `docs/adr/0023-...:20`、`:41`；`docs/database-dictionary.md:261` |
| N19 | **北交所 / 非 A 股的龙虎榜席位详情** | 保留基本行、跳过详情、不计缺失 | `docs/adr/0023-...:31`；`CONTEXT.md:189`；`docs/database-dictionary.md:247` |
| N20 | **结论 payload 的版本历史** | 同业务键 upsert，**不保留结论版本历史**；server 不校验 payload 结构 | `docs/adr/0003-...:15`、`:23` |
| N21 | **通用 offset 分页** | `query_snapshot` 明确不做通用 offset 分页（防翻页拼全表）；只做聚合与 `order_by+limit` | `docs/knowledge-graph.md:151`；`src/qstock_mcp/server.py:193-195` |
| N22 | **妙想账号操作能力（mx-zixuan / mx-moni）** | 不属于数据服务边界，不接入 | `docs/adr/0005-...:15` |
| N23 | **复盘报告里的"额比/量能比"比值列、涨跌比/行业涨停数 tab、在榜次数汇总榜、板块 10 日★矩阵（A3）、全市场 10 日三池家数序列（A1）、连板跌停/炸板题材归因** | 用户 2026-12-19 逐条拍板**不做**（决策已定、待实施票内明确列入"不做"段） | issue #288 D2；issue #289 R8；issue #291 L1、L12 |
| N24 | **板块相关性矩阵** | skill 明文"**板块相关性不做**"（板块历史深度不满足相关性窗口），只做 5/10 日涨跌 | `skills/daily-review/SKILL.md:98` |

**附：明确"不是缺口、不当缺失报"的三类**（写进 Spec 时不要误列为差集）
- 永久弃用面（N1–N3、N8 不进 `data_gaps`）：`CONTEXT.md:126`、`docs/adr/0007-...:38`。
- 计划缺席 `planned_absent`：已定方向待接线的 section 才占位；当前 `PLANNED_ABSENT_SECTIONS: dict[str, str] = {}` 为空（`src/qstock_cli/tools_board.py:130`）。
- 停牌占位行不是"无数据"：`tradestatus=0` 权威标注、`suspended/suspended_basis` 字段、指标入口剔除并记 `excluded_suspended`（`CONTEXT.md:133`；`docs/adr/0009-...:12-18`）。

---

## 3. 派生可得清单（候选 → 能否派生 → 依据表字段 → 缺口）

判据：表内字段**原子性**与**口径禁令**（`docs/database-dictionary.md:26-35`、`:348`）。"组 20/60"= 交易日窗口，需完整序列。

| 候选维度 | 能否派生 | 依据表与字段 | 缺口 / 硬约束 |
|---|---|---|---|
| 52 周高/低 | **是** | `stock_daily_qfq.close`（10 位字符串转 float）→ 250 交易日 `rolling_max/rolling_min`；SEPA 已按 `days=400` 取够 ≥250 根 | 新股不足窗口 → `insufficient_data`；pending/混合窗口须一并披露（`skills/sepa/SKILL.md:16`；`docs/knowledge-graph.md:218`） |
| 52 周中位数 / 当前价分位 | **是（管道缺口）** | 同上 `close`；窗口 = T 前推 365 自然日 | 指标管道 14 个指标**无中位数/分位**类，需新增 `window_median`/`pct_rank`（issue #294 M2/M3/M11）；"分位"与"20 日区间位置"不同口径，名字不得混用（#294 M3） |
| 均线 MA5/MA20/MA60/MA200 | **是** | `stock_daily_qfq.close` / `index_daily.close` → `ma` | 无（`skills/indicator-tools/SKILL.md:62`） |
| 振幅 | **是**（字段也可得） | `(high-low)/preclose`，源 `stock_daily_qfq`/`stock_daily_raw.amplitude`；指数侧 `index_daily.amplitude` **已非空** | 口径附注需改：SKILL 里"字段长期 null（无来源）"已过时（`docs/research/2026-12-19-...shortcomings.md:229`；`skills/daily-review/SKILL.md:206`） |
| 换手率 | **是（已落库，不需派生）** | `stock_daily_qfq.turnover_rate`、`stock_daily_raw.turnover_rate`、`market_snapshot.turnover_rate`、`index_daily.turnover_rate`、`zt_pool.turnover_rate`(dt/zb)、`sw_board_valuation.turnover_rate`、`lhb_basic.turnover_rate` | 各表覆盖范围不同；快照侧仅当日 |
| 量价形态（放量上涨/缩量…） | **是** | `stock_daily_qfq.close`+`amount` → `vol_price` | 形态标签**只取管道输出**，agent 不得改写标签含义（`skills/daily-review/SKILL.md:111`；C5 案例 `shortcomings.md:81-85`） |
| 20 日涨跌 / 20 日区间上下沿 / 区间位置 | **是** | `index_daily.close` → `chg(20)`、`rolling_min|max(20)`；位置 `(c-low)/(high-low)` | 报告 20261217 只给百分位漏上下沿，runner 已算 `rolling_min20/max20`（`shortcomings.md:103-107`） |
| 指数 20 日均额 | **是** | `index_daily.amount` → `ma --on amount --window 20` | `market_indices` **无历史**（prod 只 2 个交易日），只能走 `index_daily`（`shortcomings.md:231`；issue #288 D9） |
| 连板统计（高度/梯队） | **是** | `zt_pool.consecutive_boards` / `continue_day_text` / `is_st` / `is_new` → `promote` 管道（`ladder`/`ladder_detail`） | `dt/zb` 无连板计数字段（issue #291 L4）；昨日池缺 → 仅晋级率维度降级，`ladder` 仍有效（`docs/knowledge-graph.md:29`） |
| 晋级率 | **是** | 当日 + 昨日 `zt_pool(zt)` 的连板前缀 | 昨日 `zt_pool` 缺失即降级（`promote_rate/promoted/failed=null, missing_yesterday=true`）；**技能侧无跨日补采路径**（`shortcomings.md:44-49`） |
| 涨跌停家数 / 炸板率 | **是** | `zt_pool` 按 `(trade_date, pool_type)` 计数；炸板率 = zb ÷ (zt + zb)（单点定义） | 官方池**含 ST**（换源口径变化，非数据错误）；跨换源日序列不平滑（`docs/adr/0024-...:20`、`:27`；`shortcomings.md:192`） |
| 收盘涨跌停/疑似炸板（日线自算） | **部分** | `stock_daily_raw` OHLCV + 当日有效交易制度判定 | **未决**：#201 Spec 待核实——缺各日适用涨跌幅制度、ST/上市/复牌阶段、最小价位舍入；日线无法给首封时间/封单额/炸板次数/题材；自算属 L 派生结果、未决前不得混入 `zt_pool`（issue #201；`docs/database-dictionary.md:188`） |
| 首封时点分布 / 封板节奏 | **否（非派生，直接字段）** | `zt_pool.limit_up_time`（首封 HHMMSS）、`last_limit_time` | 需行集非空；1217 报告漏给属"可算未算"（`shortcomings.md:135-139`） |
| 市场广度（涨/跌/平家数） | **是** | 全市场 `stock_daily_qfq.change_percent` 聚合（含沪/深/北分市场） | 目标消费明确要从个股日线本地聚合，`market_snapshot` 0 行不得阻断（`docs/database-dictionary.md:309`、`:132`）；现实现仍走 `query_snapshot aggregate=breadth,amount`（`server.py:189-196`） |
| 两市成交额及环比 | **是** | `stock_daily_qfq.amount` 合计（万元）→ `chg`/自算环比 | 同上，目标源是个股日线；环比需前一交易日聚合（`skills/daily-review/SKILL.md:88`） |
| 成交额前 75 | **是** | `stock_daily_qfq.amount` 降序 + `stock_list.stock_name` | **现只有逐股查询，无全市场按日排行入口**→ #294 M9 需新增 MCP 读侧能力（13→14 工具）；`market_snapshot` 仅 3 天不可回补（issue #294 M8/M9） |
| 前 75 成交额占两市比例 | **是** | 前 75 `amount` 合计 ÷ 全市场 `amount` 合计（均万元） | 1217 报告未算（`shortcomings.md:129-133`） |
| 30 日/近 N 日上榜次数 | **是** | 全市场逐日 `stock_daily_qfq.amount` 降序重排 | 同 #294 M7/M8：需全市场按日排行入口 |
| 前 75 行业聚类（申万一/二级） | **是** | `sw_industry_class`（`effective_date <= trade_date` point-in-time）× 代码前 2/4 位 + `sw_industry_meta.name` | 每股一次查询（75 次）；`count=0` 计"归属未确认"；`board_code` 前 2 位→一级、前 4 位→二级（`docs/database-dictionary.md:227`；`server.py:223-227`） |
| 行业/板块 5/10 日涨跌 | **是** | `market_boards`（`industry_l1/l2`）`change_percent` 逐日行 → `chg(5/10)` | 只消费官网 current(当日)/trend(历史)；**窗口内 trend 缺日必须逐日披露、不得跳日凑窗口**（`skills/daily-review/SKILL.md:89`） |
| 板块排名矩阵（涨幅/跌幅榜×10 日） | **是（零新查询）** | 同上 `change_percent` 原值，逐日排序，同值按 `board_code` 升序 | 不做 `chg --window 1` 重算；"最强/涨跌比/行业涨停数"等 tab 不做（issue #289 R4/R5/R6/R8） |
| 个股-所属指数 20 日相关性 | **是** | `stock_daily_qfq.change_percent` × `index_daily.change_percent`（同 `trade_date` 交集）→ `corr` | 需 ≥2 共同交易日；基准指数按上市板归属（60→000001、688→000688、00→399001、30→399006），北交所跳过（`skills/daily-review/SKILL.md:98`） |
| 7/9 指数两两相关性矩阵 | **是** | `index_daily.change_percent` → `corr`（20/60 日） | 1235 报告贴表不解读属呈现问题（`shortcomings.md:123-127`） |
| 连板股偏离值 dev10/dev30 | **是** | `query_daily_qfq` + 基准指数 `index_daily` → `deviation`（`--skip-leading 5`） | 阈值 80%：— 主/创/科 10 日+100%、30 日+200%，北交所 +150%/+300%（`skills/daily-review/SKILL.md:110`） |
| 龙虎榜 60 日历日聚合（"近三月常客"） | **是（已落库且可重算）** | `lhb_basic` 近 60 日历日按股聚合 → `lhb_stock_statistic` | **`appear_count_3m` 是窗口 basic 行数、同股多原因分别计，不是自然三个月**；SKILL 文本"近三月"错（`shortcomings.md:67-72`；`docs/database-dictionary.md:334`） |
| 龙虎榜席位汇总（buy/sell/net/total） | **是（已落库）** | `lhb_basic` 汇总列 = `lhb_stock_detail` 前五席位 L 汇总 | `total_amount` **不是**全日成交额（`docs/database-dictionary.md:333`）；换源/详情子集会影响汇总列 |
| 营业部席位画像/历史累计 | **否** | — | 上游无日期参数、仅当前；`fetch_date` 不能连历史 `trade_date`（`docs/database-dictionary.md:336`） |
| 停牌比例 / 停牌剔除 | **是** | `stock_daily_qfq.tradestatus`（`=0` 停牌占位行）、`suspended`/`suspended_basis` | 指标管道已自动剔除并给 `excluded_suspended`（`skills/daily-review/SKILL.md:241`） |
| 市值 / PE / PB 归因 | **部分 / 缺真源** | `market_snapshot.market_cap/float_cap/pe_ratio/pb_ratio`（仅当日）；`sw_board_valuation.pe_ratio/pb_ratio/float_cap`（板块级 T+1）；`get_fundamentals` 的 `valuation` 五指标（个股，透传不落库） | **库内无总股本/流通股本列**（全仓 grep 无 `股本`/`share_count` 列）→ 市值无法由日线派生；PE/PB 只能靠透传或快照；目标消费=删除/独立增强/另找事实源（`docs/database-dictionary.md:315`） |
| 个股 30 日/60 日新高（强势股） | **是（已落库）** | `stock_daily_qfq` 60 交易日窗口 ∪ `zt_pool` 近 10 日 ≥2 次 | pending/混合窗口只阻断新高分支；必需输入缺失按 `no_data_for_date` 跳过、不得单分支冒充并集（`docs/adr/0012-...:26-30`） |
| 复权因子 / 除权事件 | **是（已落库）** | `stock_qfq_event.event_factor`（= fore_prev/fore_cur）、`fore_latest`；`stock_daily_qfq.qfq_anchor_date` | 只保存前向事件；初始化不补历史；fore 会随新锚重算，**不把绝对值当永久缓存**（`docs/database-dictionary.md:147-148`） |
| 交易日历 / 交易日窗口 | **是（代码常量）** | `_MARKET_CLOSURES` + 周末规则 | **2027 年起须按公告补齐**，否则休市日被判交易日（`src/qstock_core/utils/dates.py:19`） |
| 分钟线 / 分时 / tick / 逐笔 / Level-2 | **否** | 无任何表、无任何入口 | 仓库内**没有落库面也没有明文 ADR**（Grep `分钟|分时|tick` 在 docs/ADR/skills 无相关决策）；只能记为"未立项的新数据面"——**不能记作"我们决定不做"** |
| 筹码分布 / 龙虎榜之外的资金流（北向、席位标签） | **否** | 无表 | 同上，无一手决策 |
| 结构化公告 / 研报（评级、目标价序列） | **部分** | `news_items`（`subject_type`/`news_code`/`publish_time`/研报机构评级列） | 只有 `mx_search` 抓到的内容（问句驱动、不保证同集合、单次约 15 条、配额 20/日）；**不是**结构化公告库（`docs/database-dictionary.md:285`；`src/qstock_mcp/server.py:283-290`） |
| 概念强度/聚类/交叉命中 | **否（永久退役）** | — | N1 |
| 板块资金流/量比/领涨股 | **否（永久弃用）** | — | N2/N3 |
| 历史 Universe / 历史成分发布版本 | **否** | `stock_list` 仅当前；`sw_industry_class` 只有生效日变更史 | 用当前清单解释历史 = 误用（`docs/database-dictionary.md:342`） |

---

## 4. 落库侧硬契约（引入任何新数据面必须遵守）

### 4.1 CLI 写 / MCP 只读（ADR 0022）

- 市场数据**只由 CLI 写入**：个股/板块/指数日线、快照、涨跌停、强势股、龙虎榜、清单、行业参考与估值、派生结果、采集台账（`docs/adr/0022-...:14`）。MCP 对市场数据**只有查询和内存计算**，不执行 INSERT/UPDATE/DELETE/DDL（`docs/adr/0022-...:15`）。
- 两个**明文写例外**：`mx_search` 写 `news_items`、`save_conclusion` 写 `conclusions`；新增写例外需新的明确决策（`docs/adr/0022-...:16`、`:126`）。
- 无 PG 写入的三类：`get_fundamentals`、`mx_query`、`baostock_lock`（本地租约/配额文件不算 DB 写入）（`docs/adr/0022-...:17`）。
- 工具面**固定 13 个**（`docs/adr/0022-...:22-28`；`docs/knowledge-graph.md:139`）。扩容需同步 `docs/contracts/qstock-external-contract.json`（`docs/knowledge-graph.md:248`）。
- 权限：MCP 的 **10 个 DB 工具**只读受限 `MCP_PG_DSN`，缺失返统一配置错误、**不回退 `PG_DSN`**（`docs/adr/0022-...:32-33`；`src/qstock_mcp/server.py:61-72`）。受限角色白名单 **18 张只读表仅 SELECT**，只对 `news_items`/`conclusions` 给 SELECT/INSERT/UPDATE，**不授 DELETE/TRUNCATE**（`scripts/mcp_pg_role.sql:238-261`）。
- 依赖方向：只有 CLI→core、MCP→core，两者互不 import（`docs/adr/0022-...:50-56`；门禁 `tests/infra/test_core_import_boundaries.py`）。

### 4.2 金额统一万元（ADR 0006）

- 库内**所有金额列**（成交额、市值、龙虎榜买卖净额…）统一万元（`docs/adr/0006-...:12`）。
- 换算**集中在适配器映射层**：元÷10000、亿元×10000、中文金额串按显式单位解析；工具层与 repository **不再重复换算**（`docs/adr/0006-...:13`、`:15`）。
- 例外：**基本面与 proxy 透传保持上游原单位**（`docs/adr/0006-...:16`；`docs/adr/0011-...:18`）；历史结论 payload 与已落盘报告不自动改写（`docs/adr/0006-...:17`）。
- 新增金额列默认万元，**适配层测试必须含单位断言**（`docs/adr/0006-...:22`）；上游不提供的金额字段保持 NULL（`:23`）。

### 4.3 volume 统一为股（ADR 0008）

- 库内**所有 `volume` 列**统一股（个股/指数/快照/盘面）（`docs/adr/0008-...:12`）；换算在适配器映射层（手×100、股原样）（`:13`）。
- baostock volume 原生为股，其他源必须按接口实际口径换算，**不能按源名猜所有字段单位**（`:14`）。
- 存量迁移是一次性可审计运维动作，不徒手批量改库（`:15`）；消费方不在查询侧再换算（`:22`）。

### 4.4 三态错误契约 + 第四态 planned_absent（ADR 0007）

- 抓取三态：`upstream_unreachable`（**请求未获得任何 HTTP 响应**的连接级故障，带 `retry_advice`）/ `no_data_for_date`（上游正常响应但目标日无数据，**非故障**，成功状态 + `empty_kind`）/ `empty_ok`（合理空集）；其他已收响应但抓不成的归 `fetch_failed`；by-design 不支持用 `unsupported`（`docs/adr/0007-...:14-18`）。
- 聚合规则：全源失败时任一源为连接故障即 `upstream_unreachable`（`docs/adr/0007-...:24`）；逐源 `failure_kind` ∈ `unsupported`/`connection`/`other`（`:22`）。
- **实时/日期防线**：实时 `boards`/`indices` 不支持历史日期（`unsupported` + `detail="realtime_section_no_backfill"`，零落库）；写前校验上游生效日与请求日不符即 `date_mismatch` 零落库；交易时段内遵守盘中禁写（`docs/adr/0007-...:30-32`；issue #78）。
- 第四态 `planned_absent`：已定方向待接线面占位——不抓取、零落库、不记 `error_kind`、不触发核心 section fail-fast；**永久弃用面不占位，直接删**（`docs/adr/0007-...:36-38`）。
- 台账内部分日线用 `stock_daily_raw` / `stock_daily_qfq` 两个 section 分别记；提交断点/事件/pending 由业务表 + 运行工件判定，**不用台账代替事务状态**（`docs/adr/0007-...:39`）。

### 4.5 可重复工件与 `collection_log` 台账

- 一切写库路径（fetch / init / 调度 / 手动补抓 / 导入）每次执行落一行；append-only、全历史保留；`status` 词表 = `ok`/`empty`/`error`/`planned_absent`（CHECK 约束在库层）（`src/qstock_cli/sql/013_collection_log.sql:1-10`；`scripts/qstock_schema.sql:9-27`；`CONTEXT.md:122`）。
- 就绪检查语义：**无台账行=未采集**、`empty`=上游确认无数据、`error`=采集失败、`planned_absent`=计划缺席（`CONTEXT.md:122`；`src/qstock_mcp/server.py:245-249`）。
- `zt_pool`「每日一次」守卫读台账（section 级，当日已 ok/empty 即跳过上游）（`CONTEXT.md:122`；`docs/database-dictionary.md:182`）；`hot_pool` **无**每日一次守卫（快照语义：同日重跑覆盖）（`docs/adr/0025-...:48-50`）。
- 落账失败只 log 不拖垮主流程；status 词表外值 fail-fast（`docs/knowledge-graph.md:158`）。
- 每条 DDL 文件头必须写**表承载契约**（"承载：写 X；读 Y"）；新增表或新写入路径必须同步头注（`CONTEXT.md:129-130`；范例 `src/qstock_cli/sql/005_zt_pool.sql:4`）——Spec 里引"谁写谁读"应以此为准，不只看字典。
- 业务写语义两类：多数表**业务键 upsert**（不保证整日集合完整、不清理消失行）；`zt_pool` 与 `hot_pool` 是**整日整池/整日整榜 DELETE+INSERT 原子替换**（`rows is None` 保留旧行、确认空则删空）（`docs/adr/0024-...:14`；`docs/adr/0025-...:45-47`；`docs/database-dictionary.md:72`）。

### 4.6 schema 变更流程、编号规则与一致性门禁

**流程（改表必走）**
1. 迁移真源在 `src/qstock_cli/sql/`；`scripts/qstock_schema.sql` 是由其**生成的空库安装快照**，二者通过空库 catalog 对比保持一致（`docs/database-dictionary.md:3`；`docs/adr/0022-...:43`）。
2. 新增/修改 DDL 后**重新生成空库 schema**，并在两个一次性空库分别执行迁移 DDL 与安装快照，按 catalog 对比**列、默认值、约束、索引和序列归属**；不从未清理的业务库直接导出（`docs/database-dictionary.md:347`；`docs/knowledge-graph.md:144`；`scripts/qstock_schema.py:21-25` 的 HEADER）。
3. 门禁脚本：`scripts/qstock_schema.py` 在随机 `qstock_test_schema_*` 空库执行现役 DDL 后经 `pg_dump` 规范化生成快照（`scripts/qstock_schema.py:17-25`）；`tests/cli/test_schema_script.py` 在两个空库验证 `list_tables == anchor tables`、逐表 schema 等值、序列归属等值（`tests/cli/test_schema_script.py:101-135`）。现声明值为 **23 表 / 15 序列**（`docs/knowledge-graph.md:144`）。
4. 存量库迁移**只经 CLI**；MCP 不提供初始化工具、不隐式 `ensure_schema`（`docs/adr/0022-...:42`；`docs/knowledge-graph.md:18-19`）。`ensure_schema` 按文件名排序执行 `sql/*.sql` 全部 DDL（`src/qstock_cli/ddl.py:11-22`）。
5. 新增现役表必须**同一次交付**同步：`docs/contracts/qstock-rc1-database-anchor.json`（表 + 抽样键）、`restore_acceptance.RESTORE_TABLE_KEYS`、`scripts/mcp_pg_role.sql` + `docs/mcp-pg-role.md` 只读白名单、`docs/contracts/qstock-external-contract.json`（若动 CLI）、数据库字典、操作手册（`docs/adr/0025-...:66-71`；`docs/knowledge-graph.md:255`）。先例：`hot_pool` 使锚点 22→23、白名单 17→18、CLI 命令 27→28（`docs/adr/0025-...:66-71`）。
6. 新增派生结果必须写明**输入表、窗口、完整性条件、代码/种子版本**，以及"从空输入重建"和"旧表重跑"两种行为（`docs/database-dictionary.md:348`）。新增"可重取一致"声明必须附**真实限定样本证据**（`:349`）。
7. 数据库写入必须走**可重复、可还原工件**（脚本 + 操作手册 / 固定 CLI 入口）；测试触库单次 ≤100 行且结束即还原（`AGENTS.md` 数据库纪律段）。

**编号规则（从现役清单 + git 历史观测，非成文规定）**
- 现役文件号 **002–026**，递增且唯一，文件名 `NNN_<slug>.sql`（`src/qstock_cli/sql/` 目录清单）。
- 空缺号 **001 / 014 / 020**：退役于 `#234`（commit `77dbaa4`，删除 `001_stock_daily.sql`、`014_stock_daily_tradestatus.sql`、`019_adjustment_shadow.sql`、`020_adjustment_switch.sql`）；删除的文件不留在现役清单。
- **一次真实撞号事故**：`017_sw_board_valuation.sql` 与 `017_zt_pool_ths_columns.sql` 曾同号并存，后由 commit `d19b01f`「spec #111 收尾修正——sql 撞号」改名 `018_sw_board_valuation.sql` 消除（`git log --diff-filter=A -- src/qstock_mcp/sql/018_sw_board_valuation.sql`）。**结论：新增文件前必须确认号未被占用**。
- 号可被"让位复用"：`019` 由已删的 `019_adjustment_shadow.sql` 于同一提交（`77dbaa4`）让给 `019_stock_daily_raw.sql`（两文件都在该提交出现/消失）。
- 迁移文件必须**幂等**（`ADD COLUMN IF NOT EXISTS`、CHECK 换值 no-op、`ALTER INDEX ... RENAME` 等），且头注写回滚语句（先例 `src/qstock_cli/sql/017_zt_pool_ths_columns.sql:6`、`016_collection_log_planned_absent.sql:5-6`）。

**已知不一致坑（#283，OPEN）**
- `qstock_prod` 现库索引名与迁移/空库快照/anchor 不一致：`idx_lhb_yyb_capital_date` / `idx_lhb_yyb_most_date`（prod） vs `idx_lhb_yyb_capital_fetch_date` / `idx_lhb_yyb_most_fetch_date`（迁移与快照现役行为 `src/qstock_cli/sql/007_lhb.sql:105`/`:126` 与 `scripts/qstock_schema.sql:570`/`:573`；#283 正文按当时快照写的是 `scripts/qstock_schema.sql:536-537`，`hot_pool` 加入后行号已位移——引用请以**文件名级**为准）。
- 另注：DDL 现役同时存在 `idx_lhb_yyb_capital_trade_date`（`src/qstock_cli/sql/007_lhb.sql:104`）与 `_fetch_date`（`:105`）两个索引，prod 的旧名是 `idx_lhb_yyb_capital_date`——差异是**索引名**而非索引列。两库**列名/类型/默认值/约束一致**，只差 `lhb_yyb_*` 列顺序（ALTER 追加 vs 建表）与这个索引名；无查询计划级影响，但"**空库建出的库 ≠ prod 的 schema 快照**"（issue #283）。
- **现有门禁看不出来**：`tests/cli/test_schema_script.py` 只比 anchor（也是 `_fetch_date`）与新建空库，**不连 prod**（issue #283）。
- 另有一条同类历史记录：2026-11-18 只读核验发现 `lhb_stock_detail.id` 实际 integer/DDL bigserial、`sw_industry_class` 迁移遗留列顺序差异，正式修复另立任务（`docs/database-dictionary.md:351`）。
- **对 Spec 的直接影响**：任何"空库快照等价 prod"的断言都必须先解决 #283，或显式标注该差异。

### 4.7 落库硬契约 5 条最短清单

1. **市场数据只由 CLI 写，MCP 只读；写例外只有 `news_items`/`conclusions`；MCP 固定 13 工具、10 个 DB 工具只读 `MCP_PG_DSN`（白名单 18 表仅 SELECT）** — `docs/adr/0022-...:14-17`、`:22-28`、`:32-34`；`scripts/mcp_pg_role.sql:238-261`。
2. **金额一律万元、volume 一律股，换算只发生在适配器映射层；透传不规格化** — `docs/adr/0006-...:12-16`；`docs/adr/0008-...:12-14`。
3. **三态错误 `upstream_unreachable`/`no_data_for_date`/`empty_ok`（+`fetch_failed`/`unsupported`）+ 编排第四态 `planned_absent`；永久弃用面不占位、直接删** — `docs/adr/0007-...:14-18`、`:36-38`。
4. **每次写库动作落一行 `collection_log`（append-only、四值 CHECK），就绪归因只认台账；事务断点另由业务表/工件承载** — `src/qstock_cli/sql/013_collection_log.sql:1-10`；`CONTEXT.md:122`；`docs/adr/0007-...:39`。
5. **改 schema 走 `src/qstock_cli/sql/NNN_*.sql`（幂等、编号唯一）→ 重新生成 `scripts/qstock_schema.sql` → 两个空库 catalog 全等（23 表 / 15 序列）→ 同一次交付同步 anchor/恢复抽样键/角色白名单/字典/手册；#283 索引名不一致尚未收口** — `docs/database-dictionary.md:3`、`:347`；`docs/knowledge-graph.md:144`、`:255`；`tests/cli/test_schema_script.py:101-135`；issue #283。

---

## 5. 读方现场：现役工具与 skill 实际消费什么、抱怨缺什么

### 5.1 MCP 侧（13 工具 → 表映射）

见 §1.2 C 表（逐工具行号）。要点：**20 张业务事实表里，MCP 只能直查 11 张**（`query_board_data` 白名单 11 表 + `query_daily_qfq` 读 qfq + `query_index_daily` 读 `index_daily` + `query_snapshot` 读 `market_snapshot` + `query_collection_log` 读台账 + `query_news`/`query_conclusions`）；**无直查**：`hot_pool`（`docs/database-dictionary.md:195`）、`stock_list`、`sw_industry_meta`、`stock_daily_raw`、`stock_qfq_event`、`qfq_backfill_commit`。

### 5.2 skill 侧消费面

| skill | 消费的工具/表 | 出处 |
|---|---|---|
| **indicator-tools**（工具函数） | 只吃 `query_daily_qfq` 输出 JSON（`corr`/`promote`/`deviation` 为专用输入）；**不访问数据库、不物化**；14 个指标 `ma/macd/boll/rsi/diff1/diff2/rolling_max/rolling_min/maxdd/chg/corr/vol_price/promote/deviation` | `skills/indicator-tools/SKILL.md:8`、`:18`、`:62`；`issue #294` 支撑事实段 |
| **sepa**（方法论） | `query_daily_qfq(days=400)`、`query_index_daily(index_code, limit=400)`、`get_fundamentals`；指数历史不足时才用 `query_board_data("market_indices")` 降级并标注；`count<250` 即报缺口不硬算 | `skills/sepa/SKILL.md:16`、`:26`、`:27`、`:65` |
| **daily-review**（编排） | 就绪探测 `query_collection_log` + 核心表；7 指数 60 根 `query_index_daily`；7 个 `market_indices`；前 75 `query_snapshot(order_by=amount, limit=75)`；前一交易日聚合；11 日 `market_boards` 逐日；龙虎榜四表；75 只 `query_daily_qfq`；75 只 `sw_industry_class`；`query_news`；`query_conclusions(limit_up.close)`；`save_conclusion` | `skills/daily-review/SKILL.md:28-33`、`:49`、`:77-90`、`:92`、`:115` |
| **limit-up-analysis**（编排） | `query_board_data("zt_pool")`（核心）、`query_board_data("strong_stocks")`、`query_snapshot`、`query_board_data("market_boards")`、`query_board_data("sw_industry_class")`（可选增强）、`query_news`/`mx_search`、`promote` 管道、`save_conclusion(limit_up.close)` | `skills/limit-up-analysis/SKILL.md:26-28`、`:52`、`:58-59`、`:69` |
| **daily-review 脚本** | `review_runner.py` 单 MCP stdio 会话串行完成 9 步，产物 `summary.json`/`render.md`；`mcp_dump.py` 兜底落盘通道 | `skills/daily-review/scripts/review_runner.py`（存在）；`docs/knowledge-graph.md:29`；`skills/daily-review/SKILL.md:49`、`:79` |

### 5.3 读方抱怨/暴露的"缺口"（区分**数据面缺失**与**技能/口径问题**）

**A. 真数据面边界（不是缺陷，是决策）**
- 概念维度、板块资金流/量比/领涨股：报告不得出现、**不入 `data_gaps`**（`docs/research/2026-12-19-...shortcomings.md:197` 已核实为非缺陷）。
- `market_indices`/`market_snapshot` 实时语义**不可回补**：`market_snapshot` prod 只有 3 个交易日、`market_indices` 2 个交易日 → "20 日均额/均线/近 5 日"只能来自 `index_daily`（`shortcomings.md:231`；issue #294 支撑事实段）。
- 新指数 `000852`/`000680` 库内 **0 行** → 加指数**必须回补历史**，不是读侧放开白名单即可用（`shortcomings.md:230`）。
- `zt_pool` 与 raw 同口径、**不得与 qfq 比较或派生**（`docs/adr/0024-...:12`）；`dt/zb` 现行已接官方端点、各自独立成败（`docs/adr/0024-...:19`；`docs/database-dictionary.md:182`）——**注意** shortcomings §C6（`:87-91`）写于 #271 接三池之前，属已过期的现状漂移，Spec 引用需按 ADR 0024 决策 8 校正。
- 北交所：qfq 默认 Universe 外、无对应主要指数；龙虎榜不存详情（N12/N19）。

**B. 技能/口径问题（盘点时必须与数据面分开）**
- 昨日 `zt_pool` 缺 → 技能**无跨日补采路径**（固定入口表把 `<D>` 限定为复盘日），而 `limitpool --date 20261216` 是现役可用命令（`shortcomings.md:44-49`）。
- `promote` 昨日缺时只降级晋级率，`ladder` 仍有效；1217 报告把整节置 "—" 是工具衔接缺口（已由 #257 修）（`shortcomings.md:31-36`）。
- 板块历史缺日被写成"官网 trend 缺日"（把本地超时说成上游无数据，违 ADR 0007 语义）（`shortcomings.md:38-42`）。
- `amplitude` 口径附注（"字段长期 null"）已过时（`shortcomings.md:229`）。
- `lhb_stock_statistic` 被写成"近三月"，实为近 60 日历日（`shortcomings.md:67-72`）。
- 报告可复现性：`--out`/`summary.json` 路径、`save_conclusion` 结果未留痕（`shortcomings.md:157-179`）。

**C. 用户/后续票认领的增量维度（未实施）**
- 指数 7→9 + 20 日均额 / MA5·MA20 关系 / 距 MA20% / 近 5 日涨跌序列（issue #288 D1–D9）。
- 板块轮动改名次矩阵（一/二级 × 涨跌各 10 × 10 日）（issue #289 R1–R7）。
- 涨停/连板段三池重设计 + 10 日回溯 + 当日板块分布（issue #291 L1–L13）。
- 前 75 的 52 周中位数/分位、30 日上榜次数（issue #294 M1–M13，需新增 MCP 读侧全市场按日排行 → 工具数 13→14）。
- 这些**都是"可派生 + 管道/读侧缺口"，不是数据面缺失**。

---

## 6. 容易被误判成"我们缺失"、其实可本地派生的 15 条

1. **振幅** — `(high−low)/preclose` 从 `stock_daily_qfq`/`stock_daily_raw` 可得；指数侧 `index_daily.amplitude` 已非空（`shortcomings.md:229`）。
2. **52 周高/低** — `stock_daily_qfq.close` + `rolling_max/rolling_min`（`skills/sepa/SKILL.md:16` 已按 `days=400` 取够）。
3. **52 周中位数 / 当前价分位** — 同上 `close`，只缺管道指标（issue #294 M2/M3）。
4. **换手率** — 五张表都有 `turnover_rate` 列（`stock_daily_qfq`/`raw`/`market_snapshot`/`index_daily`/`sw_board_valuation`）。
5. **均线与均线关系** — `ma --on close|amount`（issue #288 D3/D4）。
6. **20 日涨跌 / 20 日区间上下沿 / 区间位置** — `chg` + `rolling_min|max`（runner 已算，`shortcomings.md:107`）。
7. **指数 20 日均额、近 5 日涨跌序列** — `index_daily.amount` / `change_percent`（issue #288 D7）。
8. **市场广度（涨/跌/平家数）与两市成交额** — 全市场 `stock_daily_qfq.change_percent` / `amount` 聚合；目标消费本来就要从个股日线派生（`docs/database-dictionary.md:309`）。
9. **成交额前 75 与占比** — 全市场 `stock_daily_qfq.amount` 排序 + 合计；只缺全市场按日排行读侧入口（issue #294 M9）。
10. **连板梯队 / 晋级率 / 连板高度** — `zt_pool.consecutive_boards`/`continue_day_text` + `promote` 管道。
11. **涨跌停家数 / 炸板率** — `zt_pool` 三池计数（官方口径含 ST）。
12. **首封时点分布 / 封板节奏** — `zt_pool.limit_up_time`（直接字段，非派生）。
13. **龙虎榜"近 N 日常客"** — `lhb_basic` 60 日历日窗口聚合（已落库 `lhb_stock_statistic`，可重算）。
14. **前 75 / 涨停股的申万行业聚类与行业分布** — `sw_industry_class`（point-in-time）× `sw_industry_meta`，每股一次查询即可。
15. **板块 5/10 日涨跌、板块排名矩阵** — `market_boards` 官网 `change_percent` 逐日行（issue #289 R6；"零新查询"）。
16. **停牌比例 / 停牌剔除** — `stock_daily_qfq.tradestatus/suspended`，管道已给 `excluded_suspended`。
17. **个股-指数、指数两两相关性 / 偏离值 dev10·dev30** — `corr`/`deviation` 管道 + `change_percent` 序列。

> 反向澄清（**不是**可派生，别写进"我们能补"）：市值/PE/PB（库内无股本列、估值只在透传与当日快照）、历史营业部榜、分钟/tick/Level-2、筹码、结构化公告研报、历史 Universe/历史成分版本、概念体系。

---

## 7. 未验证与边界

1. 本报告**未连任何数据库**，所有"现役 23 表/15 序列/7 指数/14 指标/10 DB 工具/13 工具"均取源码与文档 declared 值（`docs/knowledge-graph.md:144`、`src/qstock_core/domain/indices.py:10-20`、`docs/adr/0022-...:22-26`）。
2. `docs/research/2026-12-19-daily-review-report-shortcomings.md` 是**用户工作区未跟踪文件**，本次只读引用、未改动；其 §C6（dt/zb 无自动采集路径）写于 #271 之前，已被 ADR 0024 决策 8 推翻，引用时须校正。
3. "分钟线/tick/Level-2/筹码"在仓库内**没有任何 ADR 或 issue 明文决策**——只能标为"无落库面、无立项"，**不得**写成"我们决定不做"（对比 N1–N24 都有出处）。
4. 派生可行性判定基于**列存在性 + 口径禁令**，未实际跑指标管道；行数/覆盖率（如 `zt_pool` 深史、`market_boards` 缺日、`hot_pool` 单轮样本）一律不外推。
5. `#283` 索引名不一致仍未修复（issue OPEN、`needs-triage`），空库快照与 prod 的 catalog 等值断言在有结论前不可用。
