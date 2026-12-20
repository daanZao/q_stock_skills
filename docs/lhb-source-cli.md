# 龙虎榜固定入口操作手册（`qstock-scheduler lhb`）

> **口径变更提醒（D4 / issue #313 / ADR 0027）**：自切换日 `20261221`（= 上线日）起，
> `lhb_basic` 的**主源是同花顺官方 fuyao REST**（`dragon-tiger-list`，`date` **仅一年内**）；
> 交易所官方适配器**职责收窄**为 ① 一年窗口外的历史 ② `lhb_stock_detail` 席位明细承载
> ③ 可选校验（`--check` 仍交易所官方 vs 新浪）。`buy/sell/net` 由「交易所席位自算（买前五/
> 卖前五）」变为**同花顺聚合口径**、`total_amount` **置 NULL**、只落 `range_days == 1`；
> **存量行是交易所官方口径的真实历史，不回填不覆盖**（同表新旧混存）；
> `lhb_basic`/`lhb_stock_detail` 无 `source` 列 → 逐日归因看 `collection_log.detail`。
> **CLI 参数面未变**（外部契约快照零漂移）。

issue #114（spec #111）：龙虎榜迁移交易所官方源——深交所 ShowReport API（零鉴权 JSON，
汇总+席位明细）、上交所 showTradePublicFile.do（自写定宽文本解析器，需 Referer）、
北交所 bseinfo.net callAuctionController（curl_cffi TLS 指纹；**不走 bse.cn** 的 JS
挑战）。新浪 akshare 五函数留作互补校验（`--check` 手动触发对拍）。本手册是该能力的
固定 CLI 入口说明——抓取、历史回溯、对拍都走同一入口，可重复运行、可挂定时任务；
不使用一次性临时脚本。

## 适用场景

| 场景 | 命令要点 |
| --- | --- |
| 收盘后当日龙虎榜落库（切换日起且在一年窗口内：basic 取 fuyao、席位明细取交易所官方） | `lhb --date <当日>`（T 日盘后 16:30–18:00 发布） |
| 一年窗口**外**或**切换日（`20261221`）之前**的历史日（自动走交易所官方，不请求 fuyao） | `lhb --date <一年多前或切换日前的交易日>` |
| 历史回补/回溯 | `lhb --start <起> --end <止>`（逐交易日，单日失败不中断） |
| 最近 90 个交易日整窗刷新 | `lhb --trading-days 90`（basic/沪深详情按日替换 + statistic 重算） |
| 迁移后数据质量验证 | `lhb --date <交易日> --check`（新浪对拍，不写库） |
| 收盘后批（五 section 同跑） | `close [--date]`（lhb 段自动走本专用链） |

历史回溯深度（调研实测）：深交所/上交所回溯到 **2015 年**（2021-10-08 前上交所
为"前三只"口径，解析器天然兼容）；北交所回溯到 **2021-11 开市当周**（注意历史
数据保留旧证券代码，入库前自动经官方对照表归一化到 920 新码）。

## 前置条件

- 已完成 editable 安装：`.venv/bin/pip install -e ".[sources,dev]"`（`sources`
  extras 含 curl_cffi——北交所 bseinfo.net WAF 需 Chrome TLS 指纹，未装时北交所
  子项报明确错误、沪深不受影响）；
- 环境变量 `PG_DSN` 指向业务库（写库模式必需；`--check` 只需只读连库——
  读取 statistic 自算快照与新浪 ggtj 对照，不落库不落台账）；
- 数据库表已由 CLI 或空库 `scripts/qstock_schema.sql` 初始化（轻量初始化固定 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障）；存量库迁移只经 CLI，MCP 工具不隐式执行 `ensure_schema`。

## 命令

```bash
# 单日抓取落库（缺省当日；幂等，可重跑）
qstock-scheduler lhb --date 20261020

# 历史回溯（深圳默认同花顺主采；周末自动跳过；单日失败不中断）
qstock-scheduler lhb --start 20261001 --end 20261020

# 沪市/北交所官方失败时，显式启用同花顺市场级后备
qstock-scheduler lhb --trading-days 90 --fallback ths

# 整窗重抓，包括替换默认保留的完整官方日
qstock-scheduler lhb --trading-days 90 --force

# 新浪互补对拍：交易所官方 vs 新浪转载面，不落库
qstock-scheduler lhb --date 20261020 --check
```

参数说明：

- `--date`：单日 yyyymmdd；与 `--start/--end/--trading-days` 互斥。盘中/非交易日三所全空是
  **正常语义**（status ok + `empty_kind=no_data_for_date` + note，非失败）。
- `--start/--end`：回溯闭区间（自然日），区间内逐交易日抓取；缺省无（不传即
  单日模式）。统计前置 staging 与正式回溯分别报告开始、进度和结束；进度经
  stderr 双阈值报（每 20 日或 ≥60s，issue #89）。
- `--trading-days N`：含截止日在内 N 个 A 股交易日，可用 `--end` 改截止日，
  缺省截止最近已收盘交易日；与 `--start` 互斥。
- `--fallback ths`：仅历史回溯及统计前置 staging 可用，单日与 `--check` 拒绝。
  用于沪市/北交所官方失败时补 basic；深圳默认同花顺主采并复用同页详情，无需此参数。
  上海详情只认交易所文件，故上海官方失败而由同花顺补 basic 时会留下可重跑的详情缺口。
  同花顺每日期最多一次请求、日期间 20 秒退避，封禁后停止本轮后续日期。
- `--force`：历史整窗同时重抓 basic 与详情。缺省保留 basic/详情均完整的日期；
  basic 完整但详情缺失或部分失败时只补详情，不重写 basic。staging 始终优先复用
  库内完整 basic，不写窗外业务表或详情。
- `--check`：对拍模式（不落库、不落台账；只读连库读取 statistic 自算快照）。
  逐股比对：
  - 股票集合双向差集（`stock_set_diff`，信息级——两源归类口径不同，差集供
    人工核对，不算失败）；
  - 全日成交额（交易所明细精确值 vs 新浪每日详情，rel 容差 0.005）；
  - 席位净买额（交易所席位明细自算 vs 新浪 getLHBComBSData 去重后 Σnet，
    万元，rel 容差 0.005；新浪席位缺失的只标注 note 不判差异）。
  - statistic 校验位（`statistic` 段）：库内 lhb_basic 自算快照 vs 新浪 ggtj
    近 60 日窗口，逐股比对上榜次数（精确）与买/卖/净额（rel 0.005）；
    `buy/sell_seat_count` 自算恒 NULL（官方汇总无席位计数来源，不伪造）
    不参与比对；ggtj 窗口锚定采集执行日，与 `--date` 非同日时差异含窗口
    滑移成分，供人工核对。
  - 指标（上榜原因）文案两源口径不同（交易所披露原文 vs 新浪归类），
    **不逐条比对**（输出 note 说明）。

## 输出与退出码

stdout 只输出一份 JSON（日志走 stderr）。stderr 统一为“当前本地时间（含时区）｜
任务类型｜进度或事件｜key=value 上下文”四列，普通追加、不做单行刷新；WARNING
等非进度事件也使用同一格式。例如：

```text
2026-10-29T15:04:05+08:00 | lhb.staging | start | total=39
2026-10-29T15:04:25+08:00 | lhb.backfill | 20/90 | date=20260714 status=ok rows=45 source=exchange
```

fetch/backfill 模式 JSON 示例：

```json
{"job":"lhb","mode":"fetch","status":"ok","trade_date":"20261020",
 "lhb":{"rows":45,"source":"exchange","status":"ok","detail_rows":180,
 "detail_status":"ok","detail_missing":0,"detail_source":"exchange"},
 "failed_sections":[]}
```

- fetch：`lhb.status` ok / error（三态结构化：`error_kind` +
  `attempted_sources`，lhb 永不进核心集、不触发整批中止）；营业部榜或沪深席位
  详情部分失败时 status 仍 ok 但带 `partial_error`，详情 partial/missing 只作
  降级告警，不单独使 CLI 失败。`rows` 保持 basic/statistic/营业部榜合计口径，
  详情由 `detail_rows` 单列；`detail_status` 为 ok/partial/missing，
  `detail_missing` 只统计需要详情的沪深 A 股父记录，`detail_source` 记录详情实际来源。
  statistic 由库内自算（见数据口径），无子项失败语义。
- backfill：`status` ok / partial_error / error；`results` 逐日包含上述详情字段。
  仅详情缺口时批次 status 为 ok；basic 等硬失败仍按既有规则汇总。`empty_days`
  统计上游确认无数据日（非故障）。深圳主采时 `source_detail.szse_primary`
  记录请求源、实际源和行数，其他市场后备由 `source_detail.fallback` 记录；
  完整日保留时 `preserved=true`，只补详情时 `detail_repaired=true`。采集台账分别
  记录 basic 与 detail 的行数、完整性及来源。
- check：`status` ok / mismatch / error；`mismatch_count` 为差异股数
  （basic 对拍 + statistic 校验位差异都计入整体 status）；
  `results` 携带双方原值供人工核对。
- 批次摘要与逐日结果均含 `detail_rows`、`detail_status`、`detail_missing`。
- `close` 输出增加 `partial_sections`；LHB 详情 partial/missing 时列入作为告警，
  但不单独改变 close 的 ok 状态或退出码，其他 section 的既有失败语义不变。
- 退出码：0 = ok（含 empty 无数据、LHB 详情缺失或部分可用）；1 = 失败/差异/输入非法；
  2 = 参数错误。

## 数据口径

### D4 主源切换（issue #313 / ADR 0027，切换日 = 上线日 `20261221`）

**谁在哪一天发请求**：分流判据在代码里（`fuyao_adapter.lhb_fuyao_carried`）——**两道闸门**：
① `trade_date >= 切换日 20261221` ② 在**一年窗口内**（`lhb_window_start` /
`lhb_date_in_window`，按查询基准日向前滚动 1 个自然年，越界不发请求）。

| 目标交易日 | `lhb_basic` | `lhb_stock_detail` | 台账 `source` |
| --- | --- | --- | --- |
| 切换日起且一年窗口内 | fuyao `dragon-tiger-list`（只 `range_days == 1`） | 交易所官方 | `fuyao+exchange` |
| **一年窗口内但切换日之前** | 交易所官方（存量口径不被回填覆盖） | 交易所官方 | `exchange` |
| 一年窗口外 | 交易所官方（历史链深市仍 THS 主采、官方补缺） | 交易所官方 | `exchange` / `ths+exchange` |

- **切换日是真护栏不是披露数字**：`lhb_basic` 无 `source` 列，fuyao 行会以
  `ON CONFLICT DO UPDATE` 覆盖同日官方存量行 → 切换日之前的日期连 fuyao 请求都不发。
- **窗口内 fuyao 失败即当日失败**：不重试 `1xxx`/`2xxx`（含一年越界 `code=1003`）、
  `daily_limited`/`2003` 立即致命、限流与网络/`5xxx` 各 `(1,2,4)` 秒最多 3 次退避；
  **不静默换回交易所官方**（`--fallback ths` 才是历史回溯的显式人工开关）。
  **工具层不叠同源重试**（`max_retries=0`，按实际链成员判定：fuyao 承载的日期单日 1 次
  尝试；切换日前/窗口外的交易所官方路径仍保留链级 3 次尝试）。
  请求纪律沿用 ADR 0024 的**未验证缺省**（串行 0.5 秒最短间隔；秒限额/日额度/并发
  「待验证」），龙虎榜每日 1 次请求。
- **上榜原因承载方整轮失败 → 当日不出行**：`lhb_reason` 只能引用「同日交易所官方披露的
  上榜原因」，拿不到就报当日失败（`FetchError`）；不写空原因行——`upsert_lhb_day` 是业务键
  upsert 不是整日替换，空原因行会被后续成功重跑**追加**并虚增 `lhb_stock_statistic.appear`。
- **可重取性**：近一年内可重取（fuyao 为主源）；更早日期只能靠备份恢复或走交易所
  官方补缺（fuyao `date` 仅一年内是硬边界）。
- **口径变更**：`buy/sell/net` 变为同花顺聚合口径（上游 `buy_value`/`sell_value`/
  `net_value`），深市/北交所与交易所官方系统不等（fuyao ≥ 官方，最大 +8,503 万元 /
  +1,415 万元）、沪市近同源（差在 float32）；跨源金额**不可互比**，对拍容差固定
  `0.01 万元 + float32 半 ulp`（严格相等不可用——库内列是 `real`）。
- **`total_amount` 置 NULL**：fuyao 没有「买前五 + 卖前五合计」的对应字段（文档的
  `amount` 语义是全日成交额且实测 235/235 未返回）→ 不伪造，也不写 `buy + sell`。
- **只落 `range_days == 1`**：`range_days` 实测取值 `1`/`3`/`10`（`10` 官方文档未列），
  `3` 与 `10` 都是区间累计事实，**不落 `lhb_basic`**，只计数披露
  （`range_days_dropped=10:3,3:16`）。代价：官方**区间类**上榜原因的席位明细也没有
  父记录 → 同轮丢弃并披露（`range_reason_rows`、`detail_rows_unparented`）。
- **`lhb_reason` 与业务键**：fuyao 无上榜原因（`limit_reason` 是涨跌停题材，**不冒充**）
  → 用**同日交易所官方披露的上榜原因**（官方披露承载方整轮失败 → 当日不出行，不写空原因
  行）；无官方原因的行（科创板 `688xxx`、可转债等
  多原因多行」语义保持（每行金额为同一条 fuyao 聚合金额，与存量官方多原因行同构）。
- **科创板/可转债从「无」变「有」**：库内 `lhb_basic` 整表 3,745 行零条 `688xxx`；
  fuyao 单日集 100% 覆盖库内单日行并多出科创板与 1 只可转债 → 属**覆盖口径变化**，
  已披露、不伪造、不硬删，也**不得写成「修正历史」**。
- **席位明细仍由交易所官方承载**：fuyao `dragon-tiger-stock-institution` 只有席位
  索引（`{name, department_id}`，`department_id ≠ seat_code`）+ 机构聚合金额，**无逐席
  金额**、`org_buy_num` 与金额不自洽 → 不当明细用；明细期望父行按「有官方上榜原因的
  父行」判定（空 `lhb_reason` 的 fuyao 独有行不计 `detail_missing`，否则每日假报缺口）。
- **混存与归因**：`lhb_basic`/`lhb_stock_detail` **无 `source` 列**（ADR 0026 §5.5）→
  当日承载源只写台账 `collection_log.detail`（`lhb_basic_source=fuyao;
  lhb_detail_source=exchange; lhb_switch=20261221; range_days_dropped=...;
  fuyao_only_rows=...; range_reason_rows=...; detail_rows_unparented=...`），
  响应另带 `lhb_disclosure` 与 `note`。**不得从单条台账反推整表来源**——同表混存，
  逐日按切换日 + 台账归因。新增披露字段都是台账 detail 片段，不改表、不加列。
- **`lhb_stock_statistic` 混合窗口**：60 日历日重算窗口跨切换日（`交易日 ∈ [切换日,
  切换日+60 天]`）时，快照是「前段交易所官方口径 + 后段同花顺聚合口径」的混合口径
  窗口——**统计公式未改**，响应 `lhb_disclosure.statistic_window` 与台账
  `statistic_window=mixed(<起>~<止>,switch=20261221)` 明确披露。
- **不落库的 fuyao 独有字段**：`net_rate`/`hot_rank`/`concept_list`/`org_net_value`/
  `hot_money_net_value`（上游已算 UD）与 `change`（小数涨跌幅，×100 换算未拍板）——
  本票不加列、不落库，要落另立票（schema 变更 + 消费方）。

### 未变部分（存量行与窗口外仍适用）

- **金额**：全库万元（ADR 0006）。交易所席位明细为原始元，适配器映射层
  ÷1e4 收敛。**交易所官方口径**下 lhb_basic 的 buy/sell/net 为**买前五/卖前五席位
  合计**（东财同口径），`total_amount = buy + sell`（与存量行一致）；全日成交金额随行
  携带 `day_amount` 元数据键仅供对拍（非落库列，repository 忽略）。
- **close_price / change_percent**：交易所官方汇总不提供（披露文本中的
  "偏离值"是偏离基准的数值，≠ 个股涨跌幅，**不伪造**置 null）。需要时可与
  `stock_daily_qfq` 按 (stock_code, trade_date) join 补齐。
- **turnover_rate**：仅披露原因为"日/当日换手率达到X%"时可从文本提取实际
  值；其余情形（振幅/偏离值等）置 null。
- **lhb_stock_statistic**：**库内自算**（issue #114 定稿，spec 冲突修正）——
  CLI `lhb`/`close`（固定 CLI 写入口；MCP 固定 13 工具只做查询，ADR 0022）落 lhb_basic 后由
  `repository.recompute_lhb_statistic` 以**近 60 日历日窗口**（含当日，
  承接原新浪 ggtj「近 60 日」窗口语义）按股聚合：appear=窗口行数（业务键含
  lhb_reason，同股当日多榜单各计一次）、买/卖/净额=窗口合计（万元）。
  DELETE+INSERT 幂等可重跑，窗口滑出/上游修订自愈（旧快照股票不再入窗即
  删除）。`buy_seat_count`/`sell_seat_count` 恒 NULL，不因详情接线而隐式改变
  统计口径。新浪 ggtj 回归 `--check` 对拍校验位（不落库）。`trade_date` 为
  快照交易日，业务键 (trade_date, stock_code)。历史回溯使用窗口前 60 个日历日
  basic 作为连接级临时 staging，优先复用库内完整 basic，只抓缺失或来源不明日；
  staging 不写入窗外业务表或详情。
- **历史回溯一致性**：正式窗口写 `lhb_basic`、沪深 `lhb_stock_detail` 与
  statistic。basic/详情均完整缺省保留；basic 完整但详情缺失或部分失败时只补
  详情，营业部榜失败不触发 basic 重抓；其余日期按日完整替换 basic/详情并在同一
  事务重算 statistic；`--force` 同时重抓两者。basic 单所缺失或双源失败仍保留旧日，
  详情部分失败则保存有效 basic/详情并报告 `partial_error`，但仅详情缺口不使批次
  失败。两个营业部榜没有历史日期参数，按交易日快照（ADR 0023）：回溯运行开始时
  取一次当前快照、按抓取时刻最近已收盘交易日写入 `trade_date`（`fetch_date` 记
  实际抓取日），窗口内其余历史日不产生该两表行、也不逐日请求。
- **lhb_stock_detail（席位级表）**：按 basic 父业务键整体替换，重复执行不产生
  重复子行；完整父记录须同时有买、卖席位行。只补详情时仅替换本次返回有效新
  详情的父组，其他父组旧详情保留，日期错位的新详情拒收并计缺口。
  `seat_type=buy/sell`，兼容列 `amount` 等于方向金额；新增可空 `seat_code`、
  `buy_amount`、`sell_amount`、`net_buy_amount`。同花顺保留 `orgcode`、双向金额
  与原始净额；官方源缺席位代码、反向金额或原始净额时置 NULL，不算来源能力错误。
  百分比和三个月计数无可靠来源，恒 NULL。席位代码优先判重；无代码的具体营业部
  按方向与规范化名称判重，通用标签（机构专用/深股通专用/沪股通专用）仅完全重复
  才拒收。重复席位或金额矛盾使该父记录的新详情整组拒收，其他父记录继续。
- **非 A 股与未知代码**：允许保留 basic；详情分类遇到无法识别代码时跳过相关
  详情并记录告警，不抛出异常中止采集，也不计入 `detail_missing`。该兼容不吞掉
  basic 自身的抓取、解析或落库错误；长期代码分类口径见 issue #139。
- **北交所**：历史行旧码自动归一化 920 新码（官方 248 条对照表，未覆盖的
  极少数旧码原样保留）；不保存席位详情且 `detail_missing` 不计北交所父记录。
  北交所特有的严重异常波动分类资金（yzycbdList）本期不接线。
- **上交所情形覆盖与席位块归属**（issue #266，ADR 0023）：14 类情形全部纳入
  解析——六～十（连续三日累计类）汇总行带一列 `异常期间`，按可选尾列容忍；
  十一、十二（融资买入/融券卖出占比）等段落没有 `1、A股` 小节标记，按单一
  小节处理。非 A 小节（B股/封闭式基金）汇总行不落 basic，也**不进入席位解析**
  （此前会掉进席位正则变成垃圾席位）。个股席位块只绑定**本情形**内尚未绑定的
  同代码汇总行；找不到即跳过并告警，绝不跨情形串挂。
- **链序**：两条链的唯一成员都是**组合适配器 `FuyaoLhbAdapter`**（ADR 0027）——
  按目标交易日做**两道闸门**的分流判定（切换日 + 一年窗口，`lhb_fuyao_carried`）：
  切换日起且在窗口内 `lhb_basic` 取 fuyao、席位明细取交易所官方；**切换日之前**与
  窗口外整日交回交易所官方。单日 `default_lhb_adapters()` 的交易所官方是纯官方实例；
  历史 `default_lhb_history_adapters()` 的 `exchange` 在窗口外**深圳仍组合同花顺主采**
  （成功时不请求深交所，失败才由官方补缺，沪市/北交所仍走官方），而窗口内的
  `detail_exchange` 是**纯交易所官方**实例（不为席位明细发同花顺网页请求）。显式 `--fallback ths` 只启用其他
  市场后备，同花顺同一日期页面缓存复用，不重复请求。深交所官方汇总/个股明细
  与上交所交易文件均有最多 3 次（0.5/1 秒退避）的防御性重试。同花顺
  buy/sell/net 的上游元/万元/亿元与普通行 `day_amount` 均统一为万元；累计行
  `day_amount` 置 null，`turnover_rate` 无独立
  实际值时恒 null。异常 HTML、业务键重复、日期错位或双源失败时当日失败并
  保留旧数据，staging 不继续也不写窗外表。**历史链不逐日请求营业部两榜**
  （`include_yyb=False`，issue #266）：两榜只有当前快照语义、上游无日期参数，
  逐日请求既浪费上游也把其瞬时失败误判成 staging/历史日错误；回溯运行开始时经
  `ExchangeLhbAdapter.fetch_yyb()` 取**一次**当前快照写入（不改单日 `lhb --date`
  / `close` 的写入路径）。

## 落库与回滚

单日实时 CLI 写 basic、沪深席位详情、两个营业部榜与 statistic（窗口内 basic 来自
fuyao、席位明细来自交易所官方；营业部两榜与 statistic 路径未变，ADR 0023/0027）；历史回溯写
basic、沪深详情与 statistic，并在运行开始时写一份营业部两榜当前快照（按
`trade_date` 整体替换），另写 append-only 台账 `collection_log`。实际重抓日
按日替换，完整保留日不重写也不新增采集台账；只补详情时 basic 不变。恢复旧值须
从事先备份回写，不能假设 upsert 可反推旧行。台账不回滚。
按日期清理后可重跑：

```sql
DELETE FROM lhb_basic WHERE trade_date = '20261020';
DELETE FROM lhb_stock_statistic WHERE trade_date = '20261020';
-- 台账 collection_log 为审计表，append-only，不回滚
```

注意：statistic 为逐日快照语义，删除某日的 basic 行后重跑当日抓取即可重建
该日快照（窗口聚合只读历史）；删除某执行日的快照不影响其他日期。

## 定时任务示例（launchd）

收盘后 18:30 抓当日龙虎榜（示例；路径按实际仓库替换）：

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/q_stock_skills/.venv/bin/qstock-scheduler</string>
  <string>lhb</string>
</array>
<key>StartCalendarInterval</key>
<dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>30</integer></dict>
```

不传 `--date` 时由 CLI 取当日。更完整的 launchd 安装步骤见
[`scheduler-launchd.md`](scheduler-launchd.md)。

## 验证

- 单元/集成：`.venv/bin/pytest tests/adapters/test_lhb_parsers.py tests/adapters/test_lhb_exchange_adapter.py tests/adapters/test_fuyao_lhb_adapter.py tests/cli/test_lhb_tools.py tests/cli/test_lhb_fuyao_primary.py`（**全离线**：fixture 手写自官方文档形状与 #303 实测字段面，fake 注入，零真实上游请求）
- 全量：`.venv/bin/pytest tests/`（PG 不可达自动 skip）
- 真实冒烟（写测试库，不写业务库）：

  ```bash
  PG_DSN=postgresql://localhost/qstock_test qstock-scheduler lhb --date 20261020
  # 期望：status ok、source=exchange、rows>0（当日有上榜股票时）
  PG_DSN=postgresql://localhost/qstock_test qstock-scheduler lhb --date 20261020 --check
  # 期望：status ok（或少量 single_source/mismatch 供人工核对）
  ```
