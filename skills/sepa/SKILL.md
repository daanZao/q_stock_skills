---
name: sepa
description: SEPA（Specific Entry Point Analysis，Minervini 超级绩效）分析方法论。当用户请求对个股做 SEPA 分析/趋势模板检查/VCP 入场点评估，或对三源选股结论做妙想 mx-data 抽样验证时使用；经 MCP query_daily_qfq + indicator-tools 管道获取指标、get_fundamentals 获取基本面，产出覆盖趋势、基本面、入场点、风险排查的结构化结论，验证结论落 sepa.mx_verified；缺数据不自动补抓，仅提示用户用固定 CLI 补齐后重跑。
---

# SEPA 方法论

Minervini SEPA 框架的 A 股分析指引。本 skill 为方法论 skill，主体是**判断逻辑**；指标计算一律调用 `indicator-tools`（工具函数 skill，不内嵌实现），数据查询一律来自 MCP 工具（`query_daily_qfq`、`get_fundamentals`），不直接访问数据库。本 skill 不调用任何采集/写 CLI；数据缺失时不自动补抓，仅在结论中提示用户可用固定 CLI 补齐后重跑（见"数据补齐（可选，由用户执行）"）。`query_daily_qfq` 输出结构为跨仓库稳定契约，见 ADR 0001（`docs/adr/0001-mcp-server-boundary.md`）。

**查询与租约边界**：`query_daily_qfq` 为纯读固定 qfq，不触发上游、自愈或写库，不需要 baostock 租约，不得改用旧 `query_daily`、`query_daily_raw` 或 `fetch_daily`。`get_fundamentals` 等仍需租约的 baostock 相关工具无锁时返回 `baostock_locked`；只有实际调用这些工具时才先询问用户，确认后 acquire，并由持有实例显式 release。

核心哲学：只做 Stage 2（上升阶段）的市场领导者；只在 VCP 突破枢轴点时入场；7-8% 硬止损；拒绝抄底、拒绝弱势股、拒绝无催化剂交易。

## 输入契约（取数链路）

1. **日线数据**：MCP `query_daily_qfq(stock_code, days=400)`（固定前复权，无 `adj` 参数；需 ≥250 个交易日以覆盖 200 日线与 52 周窗口；400 根同时保证 EMA 收敛）。OHLC/preclose 为 10 位小数字符串，直接交给 indicator-tools 处理。查询只读现有数据，缺数据不自动补抓（用户可选 CLI 指引见"数据补齐"节）。**`count < 250` 时明确报告数据缺口并终止，不硬算**；`status != ok` 时保留 `error_kind` 并如实转述，不拿旧数据充数。`error_kind=mixed_adjustflag` 表示整窗不可用，不能按行过滤后继续。`empty_kind=outside_qfq_universe`（如北交所）表示默认 Universe 外，不是普通空数据或全市场失败，同样终止本股分析。`adjustment_pending=true` 时必须在报告中列出 `pending_event_dates`、事件原因说明和涉及价格行的 `value_origin` / `qfq_anchor_date`；pending 不等于当日及之后新行错误，但受影响历史结论须降低置信度，不得静默忽略。
2. **指标结果**：将 `query_daily_qfq` 的 JSON 输出作为 stdin 管道给 `indicator-tools` 的 `scripts/indicators.py`（指标口径与边界规则见该 skill，此处不重复）：
   - `ma --periods 5,10,20,50,150,200`（趋势模板、均线排列）
   - `macd`（动量辅助：0 轴上方运行、死叉次数）
   - `rolling_max`/`rolling_min --window 250`（52 周高/低点）
   - `maxdd --window 250`（最大回撤）
   - `chg --window 250`（个股 250 日涨幅；与沪深300 同期对比得 RS 近似，指数基线取法见第 4 条）
   - `ma --on volume --periods 20`（20 日均量，VCP 量能判断）
   - `diff1 --on ma200`（200 日线方向判断，判定口径见判断逻辑第一/二步）
   - 指标返回 `insufficient_data` 时按数据缺口处理（加大 `days` 重新 `query_daily_qfq` 后重算；仍不足则报告缺口）。
3. **基本面数据**：MCP `get_fundamentals(stock_code)`（proxy 透传，字段名保留上游，需自行解读）。需要：最近 4 个季度 EPS、营收、毛利率、扣非净利润、ROE。各数据源 section 不同（**fuyao 主源**：`ths_income_statement`/`ths_balance_sheet`/`ths_cash_flow_statement`（同花顺三报表，单报告期、金额原币**元**、`fiscal_period` 标 FY/Q1–Q4、`report_date_ms`/`period_end_ms` 是毫秒时间戳）+ `ths_financial_indicators`（同花顺指标，`value` 是原始数值字符串、百分比按百分数值，未映射的 `index_id` 记在该 section 的 `unmapped_index_ids`）；**旧承载仅在 fuyao 失败时回落**：akshare `financial_abstract` 新浪财务摘要 / `valuation` 百度股市通估值日序列；baostock `profit`/`growth` 单季；`base_info` 已随东财链路退役（弃用声明见响应 `planned_absent` 键，issue #121）；估值段 `valuation` 始终由 akshare 百度承载，响应以 `section_notes` 说明），`data` 中可能带 `errors` 键列出失败 section。E 维度五字段（EPS/营收/毛利率/扣非/ROE）**优先读同花顺 `ths_*` 新 sections**（EPS ← `ths_income_statement.basic_eps`、营收 ← `ths_income_statement.operating_income`、归母净利润 ← `parent_holder_net_profit`、毛利率 ← `ths_financial_indicators` 的 `sale_gross_margin`、ROE ← `index_weighted_avg_roe`（加权口径）与扣非 `index_deduct_weighted_avg_roe`；**逐 `index_id` 覆盖率仍未验证**，缺某个字段就回落到旧承载 `financial_abstract`/`profit`/`growth`）；两套口径名不完全对齐（如 ROE「加权 vs 平均」、中文指标名 vs 上游字段名），逐项引用时须注明来源与换算，**不得只因主源成功就假定字段齐全**；**`status=error`（全部数据源失败）或所需字段缺失时，E 维度明确降级标注缺失，不臆断计分，绝不编造**（计分口径见输出契约第 3 条；兜底态 baostock 缺扣非净利润/营收同比，"加速/4 季度"类判断不可做，按降级规则标注）。
4. **指数基线**：沪深300 等指数使用 `query_index_daily(index_code, limit=400)` 获取历史日线，并复用 chg/ma 等管道；不得用 `query_daily_qfq` 查询指数。指数行数不足 250 或缺少所需交易日时，RS 与大盘阶段明确标注缺口；只有无法取得指数历史时，才用 `query_board_data("market_indices")` 盘面快照做近期表现近似，并标注"近似/降级"及置信度影响。
5. **催化剂/风险信息**：近期公告、新闻（会话中由用户提供或检索获得；不可得则标注缺失）。

## 判断逻辑（按顺序执行，任一否决即终止）

### 第一步：阶段分析（Stage Analysis）—— 第一否决权

Weinstein 四阶段，只做 Stage 2。Stage 2 判定（须全部满足）：

1. 价格高于**上升中的** 200 日均线（`diff1 --on ma200` 近 30 日均值为正）
2. 价格高于 150 日线，且 150 > 200
3. 价格高于 50 日线，且 50 > 150 > 200
4. 价格结构呈现更高的高点与更高的低点
5. 相对强度 RS ≥ 70（个股 250 日涨幅位于市场前 30%；用 `chg` 与指数基线对比近似，降级时标注）

Stage 1/3/4 或 200 日线走平向下：**一票否决，输出"放弃"并终止**。

### 第二步：趋势模板八条铁律（缺一不可）

1. 现价 > 150 日线；2. 现价 > 200 日线；3. 150 日线 > 200 日线；4. 200 日线向上（高于 30 天前）；5. 50 日线 > 150 且 > 200；6. 现价 ≥ 52 周低点 × 1.3；7. 现价 ≥ 52 周高点 × 0.75；8. RS ≥ 70。

任一 Fail → 不得买入，终止分析。

### 第三步：四要素深度分析

- **S 入场点**：识别 VCP——Stage 2 中的整理基部，2-6 次回调且波动率递减（如 -20%→-12%→-6%），回调缩量、反弹温和放量；枢轴点 = 最终收缩区最高价 + 0.5~1% 缓冲；触发 = 突破枢轴点且当日量 ≥ 20 日均量 140-150%。三种入场路径：A 标准突破（50-100% 目标仓位）；B 预期性入场（供应枯竭、突破前试探 25-50%）；C 突破后 3-5 日内健康回踩 10/20 日线且未破枢轴（补票加仓）。首次突破失败（放量滞涨/长上影/次日收阴破枢轴）则该基部作废。
- **E 盈利**：季度 EPS 同比 ≥20%（理想 ≥40-50% 且加速），营收同比 ≥15%（理想 ≥25% 且加速），利润率稳定或扩张，ROE ≥17%；加速 = 最近 3 个季度 EPS 同比递增；QoQ 优秀为加分。A 股辅助：归母净利润环比趋势与同比方向一致；警惕季节性（Q1 环比 Q4 允许回落）。**数据不可得则该维度标注缺失，不按满分也不按零分臆断**。
- **P 价格行为**：趋势模板（第二步）+ RS Rating 分级（90-99 S 级 / 80-89 A / 70-79 B / 50-69 C / <50 D 一票否决）+ 动量健康度（最大回撤 ≤15%、收益/回撤 ≥2:1 为健康；回撤 >35% 否决；连续 20 日新高 ≥5 次为动量透支）+ VCP 结构质量 + 杯柄形态（杯底→回踩 20 日线确认→放量突破杯口，为重大机会信号）。MACD 参考：0 轴上方运行、本轮 0 轴上方死叉 <3 次为佳。
- **A 催化剂**：新产品/重大合同/监管批准/行业政策/业绩窗口/管理层变动；无明确催化剂 → 仓位减半或观望；催化剂与盈利共振最佳。

### 第四步：风险管理铁律

- 技术止损：VCP 最后收缩低点下方 1-2%（风险 3-5%）；绝对硬止损：入场价下方 7-8%；时间止损：5-10 个交易日未脱离入场区 3% 主动减仓。
- 头寸：单笔风险 ≤ 账户 1.25-2.5%；仓位 = 风险预算 ÷（入场价-止损价）。渐进暴露：先试 50%，站稳枢轴加满，入场日收阴/破枢轴/放量滞涨立即砍。
- 退出：盈利 20-25% 卖 1/3；盈利 10-15% 后止损移至成本；剩余用 10 日线/21 日 EMA 跟踪，收盘跌破清仓；确认进入 Stage 3 全部离场。禁止固定目标价、禁止等到跌破 100 日线才离场、禁止亏损加仓。

### 第五步：市场环境过滤

大盘（沪深300/上证）需处于 Stage 2 或至少高于 200 日线，历史序列经 `query_index_daily` 获取。指数历史不足时，才用 `query_board_data("market_indices")` 快照做近似判断并标注降级（见输入契约第 4 条）。大盘 Stage 4：仓位减半或空仓；大盘横盘：只参与 RS 90+ 且止损收紧至 5%。

## 输出契约（结构化结论）

输出 markdown 报告，固定章节：

1. **阶段判定**：Stage X、200 日线方向、均线排列、通过/否决
2. **趋势模板检查**：8 条逐条 Pass/Fail 及数值
3. **SEPA 评分（48 分制）**：S(10) + E(13) + P(15) + A(10)；≥40 强烈买入 / 32-39 买入 / 24-31 观察等待 / <24 放弃。某维度数据缺失时**该维度不计分**（既不按满分也不按零分臆断），注明缺失维度、实际计分口径（如"E 缺失，总分 38/35 可评维度"）及置信度影响
4. **E 盈利深度分析**（数据缺失时明确标注，不编造）
5. **P 价格行为与动量验证**：RS 分级、区间收益、最大回撤、VCP 结构（收缩次数/波动率递减/枢轴点价/量能）、杯柄形态
6. **交易计划**：触发价、止损价、部分止盈、移动止损、建议仓位、入场路径
7. **市场环境**：大盘阶段与对仓位的影响（近似判断需标注）
8. **风险排查**：减持/预亏/监管/解禁/政策利空、估值状态
9. **最终结论**：强烈买入/买入/观察等待/放弃；明确 stage 类型与所处位置、推导依据；"观察等待"须列出后续观察要点
10. **数据缺口声明**：逐项列出缺失/降级数据（基本面 section、指数基线、催化剂等）及其对结论可信度的影响

**数据缺失红线**：关键数据（日线、基本面）无法获得时，结论中明确标注缺失项及其对结论可信度的影响，不得编造数据补齐分析。

**结论持久化（可选）**：最终结论可经 MCP `save_conclusion(subject_type="stock", subject_code=<代码>, trade_date=<交易日>, conclusion_type="sepa.full", payload=<结论 JSON>)` 落库；payload 结构由本 skill 自行约定，同键重复写入为 upsert。妙想验证结论落 `sepa.mx_verified`，见下节。

## 数据补齐（可选，由用户执行）

**agent 不自动补数**：本 skill 只查询与判断。发现缺数据时在结论与数据缺口声明中说明缺什么，并提示用户可用下列固定 CLI 补齐；命令由用户另行执行，补齐后再由用户要求重跑本 skill。agent 不得自行调用这些写库 CLI，也不得因 `insufficient_data` 或 `count < 250` 自动重试补采。

- **个股 qfq 日线**：
  - 日常增量：`qstock-scheduler morning`（次晨批权威 raw 与 qfq 追加，缺省前一交易日）
  - 恢复基线后有界追赶：`qstock-scheduler qfq-catchup --end <yyyymmdd> --report-dir <dir> --backup <dump> --restore-baseline <restore-baseline.json>`（恢复基线、生产授权与写前备份见 `docs/qfq-catchup-cli.md`）
  - 单票完整恢复：`qstock-scheduler qfq-refresh --code <股票代码> --end <yyyymmdd> --reason <人工原因> --report-dir <dir>`（生产另需 `--backup-dir`、`--max-runtime-seconds` 与生产写入授权，见 `docs/qfq-cli-design.md` 与 `docs/baostock-lease.md`）
- **指数历史基线**：`qstock-scheduler index --codes <index_code> --start <起始日> --end <截止日>`（或 `--date <yyyymmdd>` 补单日；补齐后经 `query_index_daily` 重查）
- **基本面**：`qstock-scheduler fundamentals --codes <股票代码>` 仅做基本面透传链路巡检与状态报告，不落库、不写缓存；E 维度仍按 `get_fundamentals` 查询结果计分或标注缺失。

## 妙想验证（三源选股后的抽样复核，可选）

SEPA 选股结论可经妙想 mx-data（东财官方口径）抽样复核后落库，形成"三源选股 → 验证 → 结论持久化"闭环。mx-data 每日配额上限（默认 500 次/日，每次响应回显 `quota:{skill,used,limit}`）——**只抽查不批量**；本地配额触顶（`status:"error"`，不调上游）或上游自身日限（code=113）时改日再验，选股结论照常产出并在数据缺口声明中标注"未经妙想验证"。

### 工作流

1. **抽样**：从入选个股挑 1-3 只验证，每只 1-2 次调用。
2. **提问**：`mx_query(tool_query=<问句>)`。问句按库内口径组装——写清证券（名称或 6 位代码）+ 报告期范围 + 指标名；mx 默认按**单季**返回，无需指定，需要累计口径时在问句中写明（如"2025年累计净利润"）；用宽问句一次覆盖多期（如"潍柴动力2024年至2026年各季度净利润"），比逐期问省配额。
3. **比对**：mx 返回值与 E 维度已有的 `get_fundamentals` 数据逐项对照（口径换算见守则）。
4. **落库**：`save_conclusion(subject_type="stock", subject_code=<代码>, trade_date=<交易日>, conclusion_type="sepa.mx_verified", payload=<字段约定见下>)`；同键重复写入为 upsert（见上节），复核结论更新即覆盖。

### payload 字段约定（sepa.mx_verified）

- `queries`：问句原文列表，每条附口径说明（报告期、单季/累计、指标口径码如 NETPROFIT_S）
- `metrics`：摘录的关键指标比对，每项含 `name`（指标名）、`period`（报告期）、`mx_value`（mx 值）、`source_value`（三源值）、`match`（是否一致）
- `verdict`：`consistent` / `mismatch` / `partial`（部分期间不可验）
- `notes`：披露状态校验结果、港股过滤说明、解析变体等自由文本

### 消费方守则（mx-data 实测陷阱；server 只透传不解析，解析责任全在消费方）

- **口径先换算**：mx 默认返回**单季**，三源财务接口默认**累计**——比对前把三源累计换算为单季（本期累计 − 上期累计）。
- **指标名不等于口径**：mx"净利润"是含少数股东损益的总净利润（`field.returnSourceCode=NETPROFIT_S`）；已退役的 efinance 源"净利润"实为归母净利润（历史注记，issue #121 摘除后仅作跨源对齐提醒）——跨源对齐时显式区分归母 vs 总额；取值走 `rawTable` 原始精度，并用 `field` 元信息（`returnSourceCode`/`dateGranularity`/`unitName`）核对口径。
- **未披露期间静默回退**：问未披露期间不报错，返回最近已披露期的旧值，且单期响应的 `headName` 只显示证券名、不带报告期标签。先以三源或披露日历确认该期已披露，再采信 mx 数值；宽问句下未披露期直接从结果表缺席，可据此辨识。
- **过滤港股行**：实体识别会顺带返回港股行（如潍柴动力带 02338.HK），按 `entityTagDTO.secuCode` 锁定 A 股代码，不信任行序。
- **响应两种变体分派解析**：指标类查询 `table` 键为数字指标码（需 `nameMap` 解码，附 `field` 元信息）；分红类查询直接用中文列名、无 `field`。按键型与 `headName` 语义分派，不写死单一结构。
- **错误如实转述**：`status:"error"`（`MX_APIKEY` 未配置 / 上游 code 100 参数错误 / 113 配额上限 / 114 密钥无效）时终止验证并如实标注，不拿旧结论充数。
