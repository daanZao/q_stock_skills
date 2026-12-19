# 同花顺金融数据服务（fuyao.aicubes.cn）调研

日期：2026-12-18。对象：官方仓库 <https://github.com/Hithink-Tech-Org/Financial-API>（提交 `c9ab78f`，
快照 `2026.12.18.1`）与线上 `https://fuyao.aicubes.cn`。**只读研究**：不改代码、配置、表或 issue；
凭据按用户要求保密，未写入本文件、日志或仓库。

证据口径：官方契约与能力见该仓库 `docs/api/`、`docs/mcp*.md`、`AGENTS.md`（**本文不复述**，只说文档
没写、写错或有出入的地方）；「实测」为 2026-12-18 12:57–13:30 CST 本机串行探针（两轮共约 90 次请求，
原始响应在会话临时目录，随会话删除）；「只读查库」为 `qstock_prod` 只读查询（未写入）。单轮样本只
代表当次，不外推为长期容量结论。

## 0. 结论

1. **是官方服务**（同花顺/HiThink 自营，MIT），REST + 6 个 HTTP MCP + npm CLI + Python SDK 共用一把
   `X-api-key`；成功判定是 HTTP 200 **且** 信封 `code == 0`。
2. **今天的全市场未复权日线与库内 baostock 完全一致**：2026-12-17 可比 5,218 只，
   `open/high/low/close/volume/amount`（元→万元）**0 条不一致**。差异只在集合边界：同花顺独有 359 只
   北交所 `920xxx`；库内独有 5 只全是停牌，而 dump 里**停牌股没有行**。
3. **复权口径不同，不能当 `stock_daily_qfq` 的等价源**：同花顺 `adjust=forward` 是**差额法**（600519
   在 35 根里「未复权 − 前复权」恒为 25.6 元除息额），本仓库是 baostock `foreAdjustFactor` **乘数法**
   （ADR 0021）。事件流可作第三方旁证。
4. **全市场回补成本降到 3 次请求**（3 个 dump 端点），但 dump 是 **T-1**，且停牌无行。
5. **历史深度是硬边界**：单次历史 K 线只允许一个标的、跨度 ≤ **3652 天**；涨停池/龙虎榜等特色数据
   只有一年量级的历史；分钟 K、tick、Level-2、资金流、高频、筹码属端内专用（`2004`），不开放。
6. **MCP 只适合对话型消费**：线上 `/mcp/a-share` 21 个工具，没有 dump、批量历史、资讯。

## 1. 实测要点（文档没写或有出入的部分）

| 项 | 实测 | 与本仓库的关系 |
| --- | --- | --- |
| 全市场日线一致性 | 2026-12-17：同花顺 5,577 行 vs 库内 5,223 行，交集 5,218 只，四价 + 量 + 额 0 不一致 | `stock_daily_raw` 可用它做交叉校验或替代采集 |
| 集合边界 | 同花顺独有 359 只北交所；库内独有 5 只（`301611 600180 603213 603359 688311`）全为 `tradestatus=0` 停牌 | 北交所是 baostock 缺口，同花顺能补齐 |
| 停牌语义 | dump/Parquet 里停牌股**无行**；`prices/snapshot` 对其返回 `last_price: null`、`prev_price` 有值、`volume: 0` | 与库内「保留停牌行」不同，回补要自行安排 |
| dump 体量 | `daily-k` 183.7 MB（约 945 万行）、`daily-k-10d` 1.0 MB（55,783 行 / 5,581 只 / 10 交易日）、`adjustment-factors` 300 KB（头 `row-count` 57,996） | 全市场回补/追赶的首选路径 |
| dump 时效 | 12-18 12:58 取到的 dump，`generated-at=2026-12-17T16:00+08`、最新数据日期 2026-12-17 | **T-1**，当日只能走 REST |
| dump 取法 | 预签名 URL 300 秒过期，且**绑定 GET：`HEAD` 403、`Range: bytes=0-0` 206** | 估体积只能用 Range GET |
| 前复权 | 差额法，量额不变（`volume`/`turnover` 逐根相同） | 口径说明 |
| 后复权 | **连量额一起改**（12-18 `volume` 269,096 vs 未复权 1,498,610） | 不要用于任何对账 |
| 复权事件流 | 同窗口 6 条，最新 `ex_date=2026-12-18`、`dividend_per_share=25.6`，与库内 `stock_qfq_event`（该票 0 条，尚未登记）自洽 | 可做事后事件比对 |
| 历史跨度上限 | 3652 天 `code=0`（2,429 根）；3653 天、4,369 天均 `1003`，上限 = `10 × 365.25` 天，与官方 SDK `TEN_YEARS_MS` 一致 | 回补要自行按 10 年切窗 |
| 涨停池 | 2026-12-17 共 50 只，库内 `zt_pool` 47 只**全部命中**；同花顺独有 `002514`、`300472`（均 `is_st=true`）、`920876`（北交所） | 官方口径可替换现有抓取链路 |
| 涨停池历史 | 2025-12-17 有数据（`total=57`）；2024-12-17 返回 `1002` | 深史仍需既有回滚链 |
| 单位 | `volume` 股、`turnover`/`seal_money` 元（本仓库金额统一万元） | 需 ÷10000 |
| 交易日历 | 固定「今日 −1 年」，实测 243 条 | 不能替代历史日历 |
| MCP 工具面 | 线上 21 个；文档工具页 33 个是超集 | 以 `tools/list` 为准 |
| 限流 | MCP 响应头 `X-RateLimit-Limit: 20`、`Remaining` 出现过 `19.14`/`18.66`（像令牌桶）、`Mcp-Session-Id`；REST 响应头**无任何限流字段**；连续 20 次 `tools/call` 与 22 次 `tools/list` + 25 次 `tools/call` 全部 200，**未触发 `4001`/429**；2026-12-19 复核官方文档：**机制写明、数值仍无**（见 §5） | 未验证前按串行、低频用 |
| 认证失败 | 缺 Key 与错 Key 都回 `2003`（文档另有 `2001` 未认证码，本轮未取到样本） | 按 `2003` 处理 |
| 端内专用 | `capital-flow/*`、`high-frequency/*`、`chip-shape/*`、`turnover-prediction-snapshot`、`news/events-search` 等 → `2004` + 引导下载客户端 | 继续不接 |

## 2. 官方文档的模糊与疑点

| 疑点 | 现状 | 影响 |
| --- | --- | --- |
| 限流与额度 | 2026-12-19 复核官方文档（§5）：**机制写明、数值全无** —— 秒限额/日限额触发时 HTTP 429 + `code=4001`，`message` 分 `rate_limited`（降频退避重试）与 `daily_limited`（停止自动重试、明日再试）；日额度、并发上限、限流窗口与秒限额数值仍不公布。SDK 自己默认 `min_interval_seconds=0.2`，注释称「safe default」，但无出处 | 容量参数仍按未验证处理；但 `daily_limited` 说明**日额度确实存在**，不能按「没写就是没有」处理；本轮 90 次请求未撞限 |
| 特色数据的历史年限 | `dragon-tiger-list`、热榜文档明写「一年内」；`limit-up-pool`/跌停/炸板/天梯**文档不写**，实测 2024 年即 `1002`，但分不清是「超年限」还是「不接受更早日期」 | 深史能力边界要靠试，不能靠文档 |
| `interval` 枚举 | REST 文档写当前仅 `1d`；MCP `inputSchema` 却枚举 `1d/1w/1mo`；`5m` 被 `1002` 拒 | 以实际请求为准 |
| `2001` 未认证 | 文档有该码，实测缺 Key/错 Key 都是 `2003` | 只写 `2003` 分支即可 |
| `1003` 边界表述 | 文档只说「超过 10 年」，实际按 `10 × 365.25` 天算（3652 可、3653 不可） | 切窗用 SDK 的 `TEN_YEARS_MS` |
| dump 规模是粗估 | 文档写 `daily-k-10d`「~25 万行」实际 55,783；`adjustment-factors`「~5.2 万行」实际约 58,000 | 不能拿文档数字做校验基准 |
| 预签名 URL | 文档只说过期会 403，**没提 `HEAD` 也不可用** | 只能用 Range GET |
| 复权事件字段 | 单只端点只有 `dividend_per_share`/`per_share_bonus`，没有事件类型与登记日；`allotment_*` 只在 dump 里 | 做不了唯一事实源，只适合旁证 |
| MCP 与文档清单不一致 | 文档 33 个工具页 vs 线上 21 个（缺 batch、IPO 日历、涨停统计、异动监控、营业部三件套等） | 以 `tools/list` 为准 |
| dump 头 `ticker-count=5587` | 与窗口内 distinct 5,581 差 6 只，口径未说明 | 未定位 |

## 3. 与本仓库的分工判断（建议，不含实施）

| 场景 | 建议 |
| --- | --- |
| 全市场 `stock_daily_raw` 回补/追赶 | 用 `daily-k` / `daily-k-10d` dump，成本远低于 baostock；须接受 T-1 与停牌无行，按 `(thscode, date_ms)` UPSERT，停牌行仍由既有源或本地推广前收盘补齐 |
| `zt_pool`、`lhb_basic`、`lhb_yyb_*` | 官方 `special-data/*` 是同花顺自家口径，可替换现有 `ths_adapter`（直调 dataapi，秒级连发即封）与 akshare 同花顺链路；代价是把历史回滚限制在一年内 |
| `stock_daily_qfq` | **不要**用同花顺 `adjust=forward`（差额法 ≠ 本仓库乘数法）；事件流只做审计旁证 |
| 分钟 K / 资金流 / 高频 / 筹码 | 公开面不提供，继续不接 |
| 交易日历 | 只近一年且无参数，不能替代本仓库历史日历 |
| MCP | 对话型消费用；批量与全市场落盘走 REST 或 CLI |

## 4. 待验证

1. 限流桶的窗口与补充速率、秒限额与日额度的数值、REST 与 MCP 是否共用、并发上限（两轮都未触发）；「存在日额度」已由官方文档 `daily_limited` 确认（2026-12-19 复核，见 §5），数值仍未知。
2. `1004`/`3002`/`3004`/`4001`/`5xxx` 的线上形态本轮均未遇到。
3. `limit-up-pool` 系列返回 `1002` 的真实原因（超年限 vs 日期格式）。
4. `daily-k` 全量 dump 的行数、10 年覆盖起点与全历史一致性（本轮只核 1 个交易日、5,218 只）。
5. 涨停池比库内 `zt_pool` 多出的两只 ST 票的口径原因（是否曾被过滤）。
6. dump 生成时点与 T-1 滞后的稳定边界（只采到 1 次）。
7. 该 Key 的授权范围（是否覆盖 dump、基金/期货/期权域、付费档差异）。

---

需要复验时，按 `docs/api/README.md` 的通用协议用 `HITHINK_FINANCE_API_KEY` 发最小请求即可；本文不
重复接口清单与参数表，也不含任何凭据。探针原始响应与脚本只存在于会话临时目录，已随会话删除。

## 5. 2026-12-19 补记：官方文档复核（限流语义与三池字段）

来源：官方仓库 <https://github.com/Hithink-Tech-Org/Financial-API> 2026-12-19 当日 HEAD 树（只读拉取到会话
临时目录，未落本仓库），`docs/api/README.md` 错误处理段与错误码表、`docs/api/a-share/limit-up-data.md`
三池接口页。**本轮不发任何上游请求**，只核文档原文。

| 项 | 文档原文口径 | 与本仓库的关系 |
| --- | --- | --- |
| 429 + `4001` | 「账户触发秒限额或日限额时，REST API 返回 HTTP 429 和 `code=4001`」 | 采集端按 `message` 分派，不按「一律退避」处理 |
| `rate_limited` | 「请求过快，请降低请求频率并退避重试」 | 有界退避重试 |
| `daily_limited` | 「今日额度已达上限，请停止自动重试，明日再试」 | 立即停本轮并报错；**日额度确实存在**（数值未知） |
| 其他限流提示 | 「请降低并发量并稍后重试」 | 保持串行，不加并发 |
| 错误码分档 | `4001` = 限流（秒限时降频退避，日限时明日重试）；`1xxx`/`2xxx` 属调用方可修复错误，不应无条件重试；网络错误与 `5xxx` 可有界退避 | 与 ADR 0024 的「`1xxx`/`2xxx` 不重试」一致 |
| 数值 | 全库检索无次/秒、每分钟、并发上限、日配额数字（`配额`/`quota` 只命中 QDII 额度等无关内容） | 秒间隔与退避仍是用户决策的未验证参数起跑，注释标「待验证」 |

三池端点与字段（同页一手依据，供 #269/#271 对照）：`GET /api/a-share/special-data/limit-up-pool`（涨停：
`thscode`/`ticker`/`name`/`is_st`/`is_new`/`last_price`/`price_change_ratio_pct`/`limit_up_time`（`HH:MM`）/
`limit_up_reason`（上游空串已标准化为 `null`）/`continue_day_text`/`continue_day_cnt`/`seal_money`/
`max_seal_money`（元））、`limit-down-pool`（`first_limit_time`/`last_limit_time`/`turnover_ratio_pct`）、
`limit-break-pool`（`open_times`/`turnover_ratio_pct`/`turnover`）。三池均分页：`date_ms`（交易日上海零点
毫秒戳，省略时回退服务端当前自然日）、`page >= 1`、`size 1..200`、`sort_field`/`sort_dir` 白名单（非法
`1002`、越界 `1003`），`pagination` 给 `total`/`pages`/`size`/`page`。

两处对 #269/#271 的硬约束：**涨停池没有换手率字段**（`turnover_ratio_pct` 只在跌停池与炸板池），故
`turnover_rate` 对 `pool_type='zt'` 恒 NULL；`turnover`（炸板成交额）文档只写「成交额」**未写单位**，
响应示例 `1250000000` 推断为元，**待真实响应核验**。
