# fuyao 增量引入的承载面硬约束：认证 / 限流 / 授权 / 历史深度 / 抓取节奏

- 票：GitHub issue **#308**（Part of #305）。
- 取证日期：**2026-12-20**（本机 CST；下文所有「今日」「近 N 年」按此日解释）。
- 口径标签（每条结论都带其一）：
  - **【文档级】** —— 官方文档 / 官方仓库原文可引，给 `文件:行号`；
  - **【既有实测】** —— 本仓库前序实测，注明日期与文件；
  - **【待验证】** —— 无一手证据，只能试。
- 一手来源（本轮实际取到，全部只读）：
  1. `https://fuyao.aicubes.cn/llms-full.txt` —— 2026-12-20 06:45 CST `curl` 成功，HTTP 200，**588,214 字节 / 16,567 行**，sha256 前缀 `5e551b8f3c05f6068fdea414`。落盘 `$PI_SCRATCH_DIR/llms-full.txt`。
  2. 官方仓库 `Hithink-Tech-Org/Financial-API` —— `git clone --depth 1` **超时失败**（`Recv failure: Operation timed out`），改用 `gh repo clone ... -- --depth 1` 成功，落盘 `$PI_SCRATCH_DIR/fin-api-308`。HEAD `ebf0d04`（2026-12-18 17:17:57 +0800，提交信息「快照 2026.12.18.2：优化账户限额提示并更新期权期货 K 线周期」）。比 2026-12-18 调研记录的 `c9ab78f`（快照 2026.12.18.1）新一版。
  3. 仓库内既有记录：`docs/research/2026-12-18-fuyao-hithink-finance-api.md`（下称**调研-1218**）、`docs/research/2026-12-19-ths-hot-list-fuyao-api.md`、`docs/adr/0024-*.md`、`docs/adr/0025-*.md`、`src/qstock_cli/adapters/fuyao_adapter.py`。
- **本轮零 `/api/**` 请求**（本机无 `HITHINK_FINANCE_API_KEY`，未伪造、未绕过）；结论只来自文档、官方源码、仓库既有实测。

---

## 0. 结论摘要

1. **接入面三分工是硬的，不是偏好**（§1）：REST 逐端点取数；`/api/dump/**` 只有两个日 K dump（10 年全量 / 近 10 交易日）加一个复权事件 dump，**全是 T-1、停牌无行、只出 Parquet**；托管 MCP 只覆盖同一批 REST capability 的一个子集（文档写 101 个工具）——**没有 dump、没有资讯、没有港股新股**，实测 `/mcp/a-share` 只有 21 个工具。
2. **限流：机制写得很清楚，数值一个都没有**（§2）。官方四处原文（`llms-full.txt:7-9`、`llms-full.txt:418-420`、`llms-full.txt:11949-11951`、`fin-api-308/docs/api/README.md:60`）只写「秒限额或日限额触发 → HTTP 429 + `code=4001`，`message` 分 `rate_limited` / `daily_limited`」。全库检索无次/秒、无日额度、无并发上限数字。**但官方 SDK/CLI 源码里有未被文档化作契约的自用参数**（0.2 秒 / 3 次 / 1.5 秒 / 指数退避 8 秒上限 / 尊重 `Retry-After`）——只能当「官方自己怎么打自己」的旁证，**不是承诺的上限**。
3. **授权与合规：文档未找到授权条款**（§3）。仓库 `LICENSE` 与 `README.md:250` 只有 MIT（**代码**许可）。`llms-full.txt`、官方仓库 `docs/`、`README`、`skills/` 全文检索，**没有任何关于数据落库、长期存储、再分发、商用的条款**。这是**合规前置项，本轮不推定**，需要法务/商务一手答复（§3.3 列了要问的四点）。
4. **历史深度是逐域硬边界，且分四种形态**（§4）：滚动窗口（指数/ETF 近 5 年、池与特色数据一年）、固定窗口（交易日历默认 `[今日-1年, 今日]`）、**仅当前**（快照类、热榜当前榜、榜单类，不可回填）、全量 dump（可反复重取全历史但 T-1）。
5. **节奏模板**（§5）：沿用 ADR 0024 的未验证缺省（串行、最短 0.5 秒、限流与网络各 `(1,2,4)` 秒 ≤3 次、`daily_limited` 立刻停轮），加上「单轮请求上限」与 `Retry-After` 优先级。**这组参数是用户 2026-12-19 决策的未验证缺省，不是已验证结论。**
6. **一处现役缺陷（本轮新发现，属事实不是建议）**：官方 SDK 与 CLI 判定日额度用的是 `message` **前缀加 `;` 后缀**（`"User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"`），而本仓库适配器用**精确等值** `msg == "daily_limited"`（`fuyao_adapter.py:558`）。按官方源码与测试样例，真实响应**不会**命中该分支（§6）。

---

## 1. 三接入面能力矩阵

| 维度 | REST（`/api/**`） | market-dumps（`/api/dump/**` + 预签名 S3） | 托管 MCP（`/mcp/*`） |
| --- | --- | --- | --- |
| 入口 | `https://fuyao.aicubes.cn` + Header `X-api-key`【文档级 `llms-full.txt:413-414`】 | 签名端点 `GET /api/dump/market-dumps/<kind>/download-url` + `X-api-key`；页面下载按钮走 `/dump/**` 登录 Cookie【文档级 `llms-full.txt:414`、`fin-api-308/docs/api/market-dumps.md:28-42`】 | 6 个托管服务：`/mcp/a-share`、`/mcp/a-share-index`、`/mcp/fund`、`/mcp/futures`、`/mcp/options`、`/mcp/meta`，同一把 `X-api-key`【文档级 `llms-full.txt:11955-11963`】 |
| 覆盖面 | 文档同步 **125 个端点**（`fin-api-308/docs/api/page-map.json` entries 计数：a-share 41 / fund 35 / futures 19 / news 9 / index 7 / meta 6 / options 5 / hk-share 3） | **仅 3 个文件**：`daily-k`（全市场约 10 年未复权日 K）、`daily-k-10d`（全市场近 10 交易日）、`adjustment-factors`（全市场复权事件流）【文档级 `fin-api-308/docs/api/market-dumps.md:5-11`、`llms-full.txt:782-790`】 | 文档「**101 个工具**」【文档级 `llms-full.txt:12042`】；**不含 dump、不含资讯（快讯/公告/专题/异动解读/个股分时新闻）、不含港股新股**（这两域「目前暂不支持通过公开 MCP 调用」）【文档级 `llms-full.txt:11966`】；官方仓库 `docs/mcp/` 实际工具页 103 个 `get_*.md`，其中 `planned/` 下 3 个未上线规划页；非规划工具页 **100** 个（a-share 33 / fund 34 / futures 20 / index 5 / meta 2 / options 6），与文档正文的 101 差 1，**未定位**【待验证】 |
| 工具/端点粒度 | 单标的 / 原生批量（`thscodes` ≤10 或 ≤100 token，见 §2） | 一文件一 dump，无参数（每日 K 无参数；无任何过滤参数） | 与对应 REST 同参数同字段【文档级 `llms-full.txt:11934`】；MCP 参数上限可能松于 REST（同一 `interval` 枚举 REST 写 `1d`、MCP `inputSchema` 写 `1d/1w/1mo`）【既有实测 调研-1218:56】 |
| 落盘 | JSON（大结果规则要求调用方自行落盘）【文档级 `fin-api-308/docs/api/README.md:80-82`】 | **只有 Parquet**（要 JSON 得走逐只 REST）【文档级 `fin-api-308/docs/api/market-dumps.md:145`】 | 不适用（对话型消费） |
| 时效 | 当日可达（收盘后即可取当日池/榜）【既有实测 调研-1218:35,123-127】 | **T-1**：2026-12-18 12:58 取到的 dump，`generated-at=2026-12-17T16:00+08`、最新数据日期 2026-12-17【既有实测 调研-1218:35】 | 同 REST |
| 认证失败语义 | 缺 Key / 错 Key 实测都回 `2003`（文档另有 `2001` 未认证码未取到样本）【既有实测 调研-1218:47】 | 签名为 `2002/2004` = 认证失败、`4040` = 数据未就绪、`5xxx` = 服务端错误【文档级 `fin-api-308/docs/api/market-dumps.md:48`】 | 同 REST |
| 端内专用能力是否可达 | **否**，`code=2004` + 引导下载客户端（资金流/高频/筹码/成交额预测/资讯事件库…）【既有实测 调研-1218:48；文档级 `fin-api-308/docs/api/README.md:50-56`、`llms-full.txt:372,3109-3128`】 | 端点本身不含端内专用数据 | 文档「工具一览」不含端内专用能力 |

**market-dumps 现况（一手）**：

| dump | dump_id | 主键 | 窗口 | 端点 | 体量 |
| --- | --- | --- | --- | --- | --- |
| 10 年全量日 K | `a_share_daily_k_1d_none_10y` | `(thscode, date_ms)` | `years=10` `FULL` | `GET /api/dump/market-dumps/daily-k/download-url` | 文档「~945 万行」；实测 183.7 MB【既有实测 调研-1218:34】 |
| 近 10 交易日日 K | `a_share_daily_k_1d_none_10d` | `(thscode, date_ms)` | `trading_days=10` `RECENT_TRADING_DAYS` | `GET /api/dump/market-dumps/daily-k-10d/download-url` | 文档「~25 万行」**与实测 55,783 行/5,581 只/10 交易日不符**【既有实测 调研-1218:59】 |
| 复权因子全量 | `a_share_adjustment_factors_event_none_all` | `(thscode, ex_date_ms)` | `FULL` 全量事件 | `GET /api/dump/market-dumps/adjustment-factors/download-url` | 文档「~5.2 万行」，实测头 `row-count` 57,996、300 KB【既有实测 调研-1218:34】 |

（三行 dump_id / mode / 主键取自 `llms-full.txt:782-790` 与 `:792-796`，同源 `fin-api-308/docs/api/market-dumps.md:9-11`。）

**预签名 URL 行为**（对采集实现的硬约束）：
- 有效期「约 5 分钟」【文档级 `llms-full.txt:775`、`fin-api-308/docs/api/market-dumps.md:21,50`】；**实测 300 秒过期**【既有实测 调研-1218:36】。
- 「不能将链接本身作为长期数据地址」「不要持久化或缓存」；预签名 URL 是短期授权凭据，**不写入对话、日志、持久文件或原始错误输出**【文档级 `llms-full.txt:765,775`、`fin-api-308/docs/api/market-dumps.md:21,149`】。
- **绑定 GET**：`HEAD` 返回 403，`Range: bytes=0-0` 返回 206 —— 文档只写「过期 403」，**没写 HEAD 不可用**【既有实测 调研-1218:36,60】。估体积只能用 Range GET。
- `daily-k-10d` 与本地数据可重叠，「按 `(thscode, date_ms)` 去重或 UPSERT」；本地落后 >7 个交易日建议改用 `daily-k` 全量【文档级 `fin-api-308/docs/api/market-dumps.md:105-106,148`】。
- dump 里**停牌股无行**；`prices/snapshot` 对停牌股返回 `last_price: null`【既有实测 调研-1218:33】。

---

## 2. 限流与额度

### 2.1 「文档无数值」已复核确认

| 出处 | 原文（节选） | 结论 |
| --- | --- | --- |
| `llms-full.txt:7-9`（文档首页「调用频率与限流」） | 「账户触发秒限额或日限额时，REST API 返回 HTTP 429 和 `code=4001`。请读取 `message`：`rate_limited` 表示请求过快，请降低请求频率并退避重试；`daily_limited` 表示今日额度已达上限，请停止自动重试，明日再试。遇到其他限流提示时，请降低并发量并稍后重试。」 | 机制全写、**数值零** |
| `llms-full.txt:418-420`（REST 通用约定「调用频率与限流」） | 同上逐字一致 | 同上 |
| `llms-full.txt:11949-11951`（MCP 概览「调用频率与限流」） | 同上逐字一致（**MCP 面用同一段话，未区分 REST 与 MCP 的配额**） | 是否共用额度：**文档未写**【待验证】 |
| `fin-api-308/docs/api/README.md:60` | 「账户触发秒限额或日限额时，REST API 返回 HTTP 429 和 `code=4001`……」 | 同上 |
| `fin-api-308/docs/api/README.md:75` | 错误码表 `4001` = 限流，「秒限时降频退避，日限时明日重试」 | 同上 |
| `fin-api-308/docs/api/README.md:78` | 「`1xxx` 和 `2xxx` 属于调用方可修复错误，不应无条件重试。网络错误和 `5xxx` 可在有界次数内退避重试。」 | 重试边界的**唯一**文档依据 |
| `llms-full.txt:471`（错误码 `1003`） | 「枚举非法、`limit <= 0`，或历史查询窗口超过接口上限」 | 窗口越界是 `1003`，不是限流 |
| `llms-full.txt:441`（响应信封） | 「HTTP 429 表示请求已被限流，无论响应体是否包含标准信封都应按限流场景处理」 | 429 可能无信封 → 解析必须容错 |
| `fin-api-308/README.md:70` 尾句 | 「实际权限、频率和时间范围以账号授权和接口文档为准。」 | 官方把频率上限**指向账号档位**，不公布 |

**全库检索确认无数字**：对 `llms-full.txt` 检索 `每秒 / 次/秒 / QPS / qps / 每分钟 / 并发上限 / 并发数 / 日额度 / 配额 / quota`，命中项全部与本服务限流无关（`quota` 命中的是 QDII 额度基金接口 `llms-full.txt:6750,6768,6832`）。**结论：官方文档中不存在任何秒限额、日额度、并发上限、限流窗口的数字。**

### 2.2 文档里**可引用**的上限数字（穷举，逐条带出处）

> 本表是「文档级」上限，全部出自 `llms-full.txt`（2026-12-20 抓取）；官方仓库同文（`fin-api-308/docs/api/**`）。**这不是限流额度**，是单请求的**参数级**上限——但它们直接决定「一轮抓取要发多少次请求」，是容量估算的分子。

**A. 批量标的数上限**

| 数字 | 适用 | 出处 |
| --- | --- | --- |
| **10** 个原始代码项 | 批量历史 K 线（A 股）、指数批量历史 K 线、场内基金批量历史日线、A 股利润表/资产负债表/现金流量表批量；**按去重前原始项数计**，重复代码仍占额度 | `llms-full.txt:424,426-431,683,1514,1608,1697,2224,5690` |
| **100** 个原始代码项 | ETF/LOF 行情快照（`thscode` 批量）；A 股个股行业/板块反查（`thscodes`） | `llms-full.txt:435,5517,1875,2141` |
| **100** 个原始 token | 估值快照 `valuations/snapshot` 的 `thscodes`（「该上限由服务端配置，调用方不能覆盖」） | `llms-full.txt:11780,11918,14193` |
| **50** 个 token | 个股异动原因按股票查询、集合竞价个股机会筛选 | `llms-full.txt:2698,2775` |
| **100** 个原始 token | A 股集合竞价快照 `thscodes`（按分隔后原始 token 去重前校验） | `llms-full.txt:2959,12300` |
| **5** 项 | 期货品种列表、期货 F10 基本面指标历史 | `llms-full.txt:7178,7442` |
| **1**（单只） | 复权事件流（`thscode` **不接受逗号**）；指数成分股查询单次一个指数代码；指数历史 K 线 | `llms-full.txt:1016,1022,1875,2073` |
| **1–20** 只 | 基金区间收益 / 最大回撤 / 批量最新净值快照 | `llms-full.txt:5939` |

**B. 分页 / 返回条数上限**

| 数字 | 适用 | 出处 |
| --- | --- | --- |
| `size` **1..200**，默认 50 | 涨停池 / 跌停池 / 炸板池（`page >= 1`） | `llms-full.txt:9386,9494,9573`；ADR 0024 调研已复核「`size 1..200`」见 调研-1218:111-112 |
| `limit` **最大 50**，默认 10 | 标的检索 `tickers/search` | `llms-full.txt:911` |
| `limit` **最大 10000**，默认 1000；`offset` 默认 0 | 标的列表 `tickers/list` | `llms-full.txt:1120-1121` |
| `limit` 默认 100，`offset` 默认 0（**无上限数字**） | A 股行情快照（省略 `thscodes` 时生效） | `llms-full.txt:520-521` |
| `limit` **1..100**，默认 30 | 热榜当前榜 `hot-stock-list` / `skyrocket-list`（**无分页**） | `llms-full.txt:2376-2377,8909,8956,8982` |
| 「最多 **30** 条」 | 历史热股排行 `hot-stock-list-history` | `llms-full.txt:9083` |
| `limit` **默认且最多 10** | 资讯热门深度专题（置顶条目不占名额） | `llms-full.txt:11080` |
| `limit` 最大 **10** | 基金前十大持有人 | `llms-full.txt:5060,14578` |
| `size` **1..30**，默认 30 | 异动股票（`state=current/history`）、营业部历史上榜 | `llms-full.txt:2507,3810` |
| `size` **1..20**，默认 20 | 集合竞价个股机会筛选、筹码形态股票筛选（端内专用） | `llms-full.txt:2779,3501` |
| `limit` **1..100**，默认 20 | 个股公告列表 | `llms-full.txt:10671` |
| `size` **1..100**（默认不写） | 个股分时新闻 | `llms-full.txt:10985` |
| `limit` **1-1000**，默认 100 | 期货合约基础信息列表、期权合约基础信息列表 | `llms-full.txt:8125,11466` |
| 每页 **50** 条 | 港股新股递表记录（`has_next` 判断续页） | `llms-full.txt:8668` |
| 无分页（固定全量） | 龙虎榜榜单（`llms-full.txt:3577`）、连板天梯（`:9648-9649` 无入参） | `llms-full.txt:3577` |

**C. 时间跨度 / 历史深度上限**

| 数字 | 适用 | 出处 |
| --- | --- | --- |
| 单请求跨度 **10 个自然年**；实测 **3652 天**（3653 天即 `1003`，= `10 × 365.25` 天，与官方 SDK `TEN_YEARS_MS` 一致） | A 股历史 K 线 | `llms-full.txt:603`（「`[start, end]` 窗口跨度不超过 10 年」）、`:675`（批量同限）；实测 调研-1218:40 |
| `limit` **1..20**（默认 4）或区间 **≤10 自然年**（两模式互斥） | 三类财务报表（含批量） | `llms-full.txt:1239,1274,1506,1600,1689` |
| 区间 **最多 10 个自然年**；省略起止 → `[今日-1年, 今日]`；允许恰好十年与同日；`20200229` 的十年上限为 `20300228` | 交易日历 | `llms-full.txt:1790,1797,1816-1817,12330,12339` |
| **近 5 个自然年滚动**（下界按查询日向前滚 5 年当地零点，不是任意 5 年跨度） | 指数历史 K 线（单只与批量） | `llms-full.txt:2073,2082,2216,2227,13038` |
| 窗口 **最长 5 个自然年**，实际行情为近 5 年，更早可能为空 | 场内基金历史日线（单只与批量） | `llms-full.txt:5594,5603,5682,5693` |
| 「**近 30 个交易日**」（无入参，固定滚动） | 连板天梯 | `llms-full.txt:9648-9649,13945-13946` |
| 「**一年**内」 | 龙虎榜 `date`（`1003` 越界）、涨停强度统计 `date`、历史热股排行 / 个股排名走势 `date` 与窗口、个股机构交易详情 `date` | `llms-full.txt:3607,3713,9770,9044,9083,9097,9107,9169,3911` |
| 1–3 天分段建议（非硬上限） | 日期范围异动解读：「建议与 `end_date` 相距 1 至 3 天」 | `llms-full.txt:10008` |

**D. 非参数类上限 / 规模数字（同样是文档级）**

| 数字 | 含义 | 出处 |
| --- | --- | --- |
| **3** 个 dump 端点、约 **945 万行**（10 年日 K）/ **25 万行**（10 交易日）/ **5.2 万行**（复权事件） | market-dumps 规模（后两项与实测不符，见 §1） | `llms-full.txt:782-790`、`fin-api-308/docs/api/market-dumps.md:9-11` |
| **约 5 分钟**（实测 300 秒） | 预签名 URL 有效期 | `llms-full.txt:765,775`；实测 调研-1218:36 |
| **101** 个 MCP 工具 / **6** 个托管 MCP 服务 | MCP 面规模（实测 `/mcp/a-share` 21 个） | `llms-full.txt:12042,11955-11963`；实测 调研-1218:45,62 |
| **6** 个公开快讯栏目 id（21103 A股 / 34843 公告 / 33775 期货 / 21111 异动 / 21105 港股 / 21107 美股） | 快讯面枚举 | `llms-full.txt:10445,10566` |
| 分钟级窗口 **最多 7 个自然日** / 日级不超过开始日 +1 年 | 资金流历史（**端内专用**，`2004`） | `llms-full.txt:3226,3321` |
| 回测 `max_buy_times` 等策略参数 | 基金在线回测（非承载面） | `llms-full.txt:4351` |

**E. 官方客户端源码里的自用参数（不是文档契约，只能当旁证）**

| 参数 | 值 | 出处 |
| --- | --- | --- |
| 最小请求间隔默认值 | `min_interval_seconds = 0.2`（注释「0.2s ≈ 5 QPS — safe default for the upstream A-share REST quota」） | `fin-api-308/python/marketdb/providers/rest.py:31-33` |
| 请求超时 | `timeout = 15.0` | `fin-api-308/python/marketdb/providers/rest.py:28` |
| 最大尝试次数 | `max_retries = 3`（循环 `range(1, max_retries + 1)`） | `fin-api-308/python/marketdb/providers/rest.py:29,73` |
| 退避 | `backoff_seconds = 1.5`，线性 `1.5 × attempt`，±20% 抖动；**优先用 `Retry-After`** | `fin-api-308/python/marketdb/providers/rest.py:30,50-67,98,104-107` |
| 可重试业务码 | `(4001, 5001, 5002, 5003)`，且 **`daily_limit_reached` 时不再重试** | `fin-api-308/python/marketdb/providers/rest.py:102-109` |
| 429 信封识别 | 仅 `status==429` 且 body `code==4001` 且 `message` 是字符串才返回 body，否则 `raise_for_status` | `fin-api-308/python/marketdb/quota.py:8-18` |
| dump 下载 | `retries = 1`、`timeout = 30.0`；每次重试**重新签名**；`3xx` 直接拒绝（不跟重定向） | `fin-api-308/python/marketdb/providers/dump.py:112-113,133-141,182-186` |
| Node CLI 指数退避 | `base = min(1000 × 2^attempt, 8000)` ms，+0%~20% 抖动 | `fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/retry.ts:7-9,87-93` |
| Node CLI `Retry-After` 上限 | `MAX_RETRY_AFTER_MS = 30_000` | `fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/retry.ts:40` |
| Node CLI 可重试码 / HTTP | 业务 `{4001,5001,5002,5003}`；HTTP `{429,502,503,504}` | `fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/retry.ts:38-39` |
| 日额度消息形态 | `code===4001 && /^User quota exceeded: daily_limited(?:;|$)/.test(message)` | `fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/client.ts:140-141` |
| 日额度样例（两种 HTTP 形态） | `429 + "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"` → **1 次**不重试；`200 + "User quota exceeded: daily_limited"` → 1 次；`429 + "User quota exceeded: rate_limited; 建议降低请求频率"` → **3 次** | `fin-api-308/python/tests/test_quota_response.py:17-42` |
| 批量请求不重试 | Node CLI：`maxAttempts = request.batch === true ? 1 : this.maxAttempts` | `fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/client.ts:355` |

> 读法：官方**自己**按 0.2 秒串行、最多 3 次、指数退避 8 秒封顶打自己的服务，并且**优先服从服务端 `Retry-After`**。这些是「官方默认值」不是「官方公布上限」，不得抄成容量结论。

### 2.3 既有实测（本仓库，注明日期）

| 项 | 实测 | 出处 |
| --- | --- | --- |
| MCP 响应头有限流字段 | `X-RateLimit-Limit: 20`、`Remaining` 出现过 `19.14`/`18.66`（像令牌桶）、`Mcp-Session-Id` | 既有实测 调研-1218:46（2026-12-18） |
| REST 响应头 | **无任何限流字段** | 既有实测 调研-1218:46 |
| 未触发限流 | 连续 20 次 `tools/call`、22 次 `tools/list` + 25 次 `tools/call` 全 200；两轮共约 90 次 REST 请求；2026-12-19 又 6 次 dt/zb 探针，**均未触发 `4001`/429** | 既有实测 调研-1218:8,46,120-121 |
| 一次传输层失败 | 2026-12-19 实采撞到一次 TLS EOF（促成网络错误改为有界退避） | 既有实测 `docs/adr/0024-*.md:26` |
| 日额度存在 | 由 `daily_limited` 文案确认「日额度确实存在」，数值未知 | 既有实测 调研-1218:54,78 |
| REST 与 MCP 是否共用额度 | **未知**（未实测） | 待验证 调研-1218:78；ADR 0025:58 |

> 样本边界：以上全部是**单轮/双轮小样本**（≤ 约 120 次请求），只代表当次，不推断长期可用性或全市场容量（AGENTS.md「数据源与性能纪律」）。

---

## 3. 授权与合规

### 3.1 结论

**文档未找到授权条款。** 对以下三处一手来源做全文检索（关键词 `授权 / 许可 / 再分发 / 转售 / 商用 / 商业使用 / 使用条款 / 服务条款 / terms of / commercial / 版权 / 知识产权 / 免责 / redistribut`）后，**没有任何条款规定**：能否把接口数据落库、能否长期存储、能否再分发或对外提供服务。

### 3.2 现存最接近的表述（都不是数据授权条款）

| 出处 | 原文 / 性质 | 能推出什么 |
| --- | --- | --- |
| `fin-api-308/LICENSE:1-21`、`fin-api-308/README.md:250` | 「本仓库采用 MIT License」——许可对象是**仓库代码/文档** | 只覆盖代码；**不覆盖**接口返回的数据 |
| `fin-api-308/README.md:70` | 「实际权限、频率和时间范围以账号授权和接口文档为准。」 | 授权范围挂在**账号**上；档位差异未公开 |
| `fin-api-308/docs/api/README.md:54` | 「API Key 不赋予端内专用能力的调用权限。」 | 能力边界，不是数据使用权 |
| `fin-api-308/docs/api/README.md:71` | `2004` = 当前凭据未获该能力授权 | 同上 |
| `fin-api-308/docs/api/market-dumps.md:21`、`llms-full.txt:755` | 预签名 URL「是短期授权凭据，仅在进程内使用，不写入对话、日志、持久文件或原始错误输出」 | **约束的是 URL 凭据的保管**，不是数据落库 |
| `llms-full.txt:346`（常见问题） | 「达到 API Key 数量上限：删除不再使用的 API Key 后重试」 | 只说明存在 Key 数量上限，**数值未给**【待验证】 |
| `fin-api-308/docs/api/README.md:80-82` | 「全市场、分页全集、多标的或多年数据**必须落盘**……全市场历史建库优先使用 Market Dumps」 | **正面鼓励落盘建库**（官方仓库 `python/marketdb` 自带 DuckDB 建库），但这是**使用方式建议，不是许可条款** |

### 3.3 合规前置项（未定，需人拍板；本轮不推定）

写进 spec 前必须由用户/法务向同花顺确认的四点（issue 里可引本表）：
1. 接口返回数据能否**落自有数据库长期保存**（含超出「近一年」窗口的增量累积）？
2. 能否**在内部多用户/多进程**复用同一份已落库数据（账号级 vs 组织级授权）？
3. 能否**再分发 / 对外提供服务**（本项目 MCP 只读面是否会构成再分发）？
4. 是否有**档位/账号类型差异**（`2004` 能力差异是否对应不同数据使用范围）？

> 提醒：`docs/api/market-dumps.md:3` 与 `llms-full.txt:759` 明写 dump 面向「批量回测、离线分析、**自建数据仓库**」——这是官方对落库用途的正面表述，可作沟通材料；但**不是**条款，仍属【待验证】。

---

## 4. 历史深度与逐域重取能力表

「重取能力」= 今天（2026-12-20）重发请求能拿回多久以前的数据。四类形态：**滚动窗口** / **固定窗口** / **仅当前（不可回填）** / **全量 dump**。

| 域（端点） | 形态 | 能取到的窗口 | 依据 |
| --- | --- | --- | --- |
| A 股日 K `prices/historical`（单只）/ `-batch`（≤10 只） | 滚动窗口（按标的补） | 单请求跨度 ≤10 自然年（实测 3652 天）；更早需按 10 年切窗，但**切窗能到多早文档未写** | 【文档级 `llms-full.txt:603,675`；既有实测 调研-1218:40】 |
| 全市场日 K `daily-k` dump | **全量 dump** | 约 10 年（`years=10`），未复权，**T-1**，停牌无行 | 【文档级 `llms-full.txt:766-768`；既有实测 调研-1218:33,35】 |
| 近端追赶 `daily-k-10d` dump | 全量 dump（短窗） | 最近 10 个交易日，T-1 | 【文档级 `fin-api-308/docs/api/market-dumps.md:10,94`】 |
| 复权事件 `corporate-actions/adjustment-factors` | 滚动/全量（按标的） | 单只、可传 `from`/`to`，示例「全部历史」；无窗口上限文字 | 【文档级 `llms-full.txt:1016-1035`】 |
| 复权事件 dump `adjustment-factors` | **全量 dump** | 全量事件，T-1 | 【文档级 `llms-full.txt:770-771`】 |
| 指数历史 K 线（单只与批量） | **滚动窗口** | **近 5 个自然年**（下界按查询日滚动） | 【文档级 `llms-full.txt:2073,2216,13038`】 |
| 场内基金（ETF/LOF）历史日线 | **滚动窗口** | 近 5 年，更早可能为空 | 【文档级 `llms-full.txt:5594,5682`】 |
| 财务报表（单只/批量） | 固定窗口 | `limit` 1..20 期，或区间 ≤10 自然年 | 【文档级 `llms-full.txt:1239,1506`】 |
| 交易日历 | **固定窗口（可传参扩到 10 年）** | 省略起止 = `[今日-1年, 今日]`；带参最多 10 自然年 | 【文档级 `llms-full.txt:1790,1797`；既有实测 调研-1218:44（243 条）】 |
| 行情快照 / 指数快照 | **仅当前** | 只能取当下那一刻 | 【文档级 `llms-full.txt:504-521,2004-2021`】 |
| 估值快照 | **仅当前** | 「不提供历史估值、分页、指标选择」 | 【文档级 `llms-full.txt:11781,14195-14196`】 |
| 涨跌停三池（zt/dt/zb） | **滚动窗口（一年）+ 实测佐证** | 文档**不写**窗口；实测 2025-12-17 可取、2024-12-17 返回 `1002`；ADR 0024 定「只提供今日 −1 年窗口」 | 【既有实测 调研-1218:42,55；ADR 0024:17】 |
| 连板天梯 | **仅当前滚动窗** | 近 30 个交易日，无入参不可指定日期 | 【文档级 `llms-full.txt:9648-9649`】 |
| 涨停强度/晋级统计 | 滚动窗口 | `date` 范围为一年 | 【文档级 `llms-full.txt:9770`】 |
| 龙虎榜榜单 `dragon-tiger-list` | 滚动窗口 | `date` 只支持一年内，非交易日 `1002`；固定全量不分页 | 【文档级 `llms-full.txt:3577,3607,3713`】 |
| 龙虎榜营业部（经典战绩 / 历史上榜 / 机构交易详情） | 混合：前两者**按 `department_id` 分页**（无日期窗口文字）；机构交易详情 `date` 一年 | 历史上榜深度文档未写 | 【文档级 `llms-full.txt:3738-3743,3807-3810,3911`】 |
| 异动股票 `abnormal-monitor-list` | 当前 + history（`state`） | 窗口文档未写 | 【文档级 `llms-full.txt:2502-2507`】 |
| 个股异动原因 `anomaly-analysis-list` | **仅当前当日** | 「查询**当日**个股异动原因」 | 【文档级 `llms-full.txt:2607`】 |
| 日期范围异动解读 `news/anomaly/analysis` | 区间可查（按天） | 文档不写总深度，只建议按 1–3 天分段 | 【文档级 `llms-full.txt:10008`】 |
| 同花顺热榜**当前榜**（`hot-stock-list` / `skyrocket-list`） | **仅当前** | 无 `date` 参数、无分页；`period=day` 是 24 小时滚动榜 | 【文档级 `llms-full.txt:8909,8982`；ADR 0025:8-21；既有实测 调研 2026-12-19-ths-hot-list-fuyao-api.md】 |
| 历史热股排行 `hot-stock-list-history` | 滚动窗口（按自然日） | `date` 只支持一年内，固定 Top30（仅 `rank`） | 【文档级 `llms-full.txt:9044,9083,9097`；ADR 0025:12】 |
| 个股排名走势 `hot-stock-rank-trend` | 滚动窗口 | 窗口与日期都限制在一年内 | 【文档级 `llms-full.txt:9107,9169`】 |
| 集合竞价快照 / 机会筛选 | 按日期，可选日期集由端点给出 | 可选日期集合 = 上游实际可用日期（深度未知，示例跨 2025-10 → 2026-10） | 【文档级 `llms-full.txt:2875-2930,3046`】 |
| 快讯（列表 / 刷新） | **游标向前翻，深度未写** | `seq` 游标，`items` 为空即无更多历史；`refresh` 取增量 | 【文档级 `llms-full.txt:10437-10460,10554-10570`】 |
| 公告列表 / 公告详情 / 个股分时新闻 | 游标（深度未写） | `ctime` / `offset` 游标；相邻页可能重复需按 `id` 去重 | 【文档级 `llms-full.txt:10663-10671,10965-10985`】 |
| 热门深度专题 | 游标（`limit` 最多 10） | `next_cursor`，置顶不占名额 | 【文档级 `llms-full.txt:11080`】 |
| 港股新股（递表/日历/详情） | 当前列表（每页 50） | 仅 REST，无 MCP | 【文档级 `llms-full.txt:8665-8690,11966`】 |
| 主力资金 / 筹码形态 / 高频 / 成交额预测 / 资讯事件库 | **不可取（`2004` 端内专用）** | API Key 不赋予权限 | 【既有实测 调研-1218:48；文档级 `llms-full.txt:3109-3128,3416-3433,4081-4098,7421-7440,372`】 |

**对照既有先例**：
- **ADR 0023（龙虎榜营业部日快照）** 与 **ADR 0025（热榜当前榜）** 同属「**仅当前 / 执行时刻快照**」形态：没有执行的自然日无行、不可回填（ADR 0025:72-73）。
- **ADR 0024** 属「**滚动一年**」形态：回填只能抢救当前窗口，更早只保留库内既有数据（ADR 0024:17）。
- **全量 dump** 是唯一「可反复重取全历史」的形态，代价是 T-1 + 停牌无行 + 只有未复权价 + 只有 Parquet。

---

## 5. 抓取节奏模板

### 5.1 未验证参数下的保守模板（可整段贴进代码注释）

```
# 数据源纪律（fuyao REST，ADR 0024 / ADR 0025；依据：官方只写限流机制、一个数值都不公布）
# 官方文档可引用的只有机制，没有数字（2026-12-20 复核 llms-full.txt:7-9 / 418-420 / 11949-11951
# 与 fin-api-308/docs/api/README.md:60,75,78）：
#   - 触发秒限额或日限额 → HTTP 429 + code=4001，message 分 rate_limited / daily_limited；
#   - 1xxx / 2xxx 属调用方可修复错误，不应无条件重试；网络错误与 5xxx 可在有界次数内退避重试；
#   - 429 可能没有标准信封（llms-full.txt:441），解析必须容错。
#
# 下面整组参数是「用户 2026-12-19 决策的未验证缺省」，待验证，不得写成已验证结论：
#   1) 串行、单线程、无并发（官方未公布并发上限）；
#   2) 相邻请求最短间隔 0.5 秒（含分页之间，上一请求完成后计时）；
#   3) 单页请求最坏 1 + 3 + 3 = 7 次：限流预算 (1,2,4) 秒 ≤3 次（rate_limited 与 message 缺失/未知的 4001）；
#      网络预算 (1,2,4) 秒 ≤3 次（传输层异常、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON、5000..5999）；
#   4) daily_limited → 立刻停止本轮全部请求，不重试，明日再试；2003 与其余 1xxx/2xxx 致命不重试；
#   5) 单轮请求上限由调用方按「本轮所需页数」硬约束（现有：三池各 ≤50 页、热榜 ≤2 次）；
#   6) 若响应头带 Retry-After，按服务端指示等待（官方 SDK/CLI 均优先用它：
#      fin-api-308/python/marketdb/providers/rest.py:61-67、hithink-finance-cli/src/infrastructure/fuyao/retry.ts:22-25,40），
#      但要设上限（官方 CLI 取 30 秒封顶：retry.ts:40），且不因此改成并发；
#   7) 大批量（dump 以外的全市场回补）不得与每日收盘批并发（对齐 AGENTS.md「大回填不得与 morning/close/daily 并发」）。
# 官方自用旁证（不是上限、不是承诺）：SDK 默认 0.2 秒串行 / 3 次尝试 / 1.5 秒线性退避 ±20%
# （python/marketdb/providers/rest.py:29-33,98）；Node CLI 指数退避 base=min(1000*2^attempt, 8000)ms ±20%
# （hithink-finance-cli/src/infrastructure/fuyao/retry.ts:87-93）。我们取更保守的 0.5 秒。
# 待验证：0.5 秒是否足以避免 rate_limited；日额度可支撑多少轮全量池采集；已知日额度存在（daily_limited 文案）
# 但数值未知，故不得按「没写就是没有」推断。
```

### 5.2 本仓库现有 fuyao 采集参数（逐条 `文件:行号`）

| 参数 | 值 | 出处 | 状态 |
| --- | --- | --- | --- |
| 请求最短间隔 | `MIN_INTERVAL_S = 0.5` | `src/qstock_cli/adapters/fuyao_adapter.py:155`（注释块 `:87-88,94-96`） | **用户 2026-12-19 决策的未验证缺省**（ADR 0024:26、ADR 0025:56） |
| 限流退避 | `RATE_LIMIT_BACKOFF_S = (1.0, 2.0, 4.0)`（4001 且 `rate_limited`／message 缺失或未知，≤3 次） | `fuyao_adapter.py:156`（注释 `:76-78`） | 同上，未验证 |
| 网络退避 | `NETWORK_BACKOFF_S = (1.0, 2.0, 4.0)`（传输层异常、非 JSON、`5000..5999`，≤3 次） | `fuyao_adapter.py:157`（注释 `:79-81`） | 同上，未验证 |
| 单页最坏次数 | `1 + 3 + 3 = 7` | `fuyao_adapter.py:74-75` | 派生自上面两行 |
| 请求超时 | `TIMEOUT_SEC = 20` | `fuyao_adapter.py:122` | 本仓库自选（官方 SDK 为 15 秒，`rest.py:28`）【待验证】 |
| 单页大小 | `PAGE_SIZE = 200`（官方 `size` 上限 1..200，取上限减少请求数） | `fuyao_adapter.py:158` | 官方上限【文档级 `llms-full.txt:9386`】 |
| 页数防御上限 | `MAX_PAGES = 50`（50×200=10000 行，超限报错不静默截断） | `fuyao_adapter.py:159` | 本仓库自选【未验证】 |
| 排序参数 | `SORT_FIELD = "last_price"`、`SORT_DIR = "desc"` | `fuyao_adapter.py:164-165` | 官方白名单值【文档级 `llms-full.txt:9389-9390`】 |
| 热榜取全 | `HOT_LIST_PERIOD = "day"`、`HOT_LIST_LIMIT = 100` | `fuyao_adapter.py:148-149` | 官方上限【文档级 `llms-full.txt:8956,8982`】 |
| 凭证 | `API_KEY_ENV = "HITHINK_FINANCE_API_KEY"`；缺键或 `2003` = 配置错误、不发请求、不回退 | `fuyao_adapter.py:152,98-101` | ADR 0024:18 |
| 三池请求数/轮 | 每池按 `pagination.pages` 逐页；2026-12-19 实测三池 `size=200` **单页取全**（zt 57 / dt 20 / zb 17）→ 3 次请求 | `fuyao_adapter.py:627,660`；调研-1218:120-127 | 【既有实测 2026-12-19】 |
| 热榜请求数/轮 | 1 或 2 次（所选榜单数） | `fuyao_adapter.py:63`、ADR 0025:58 | 派生 |
| 每日一次守卫 | 三池 section 级：台账当日已有 ok/empty 即跳过上游 | `src/qstock_cli/tools_board.py:182,206` | ADR 0024:13,19 |
| 热榜**无**每日一次守卫 | 同日重跑用最新执行时刻覆盖当日快照 | ADR 0025:48-50 | 用户决策 |
| 失败语义 | 逐池/逐榜独立成败，全败才 error；`upstream_unreachable` 带 `retry_advice` | ADR 0024:19、ADR 0025:51-55 | 用户决策 |

### 5.3 「已验证」与「用户决策的未验证」分界（照抄这一句进 spec）

- **已验证（日期 + 条件）**：只有一条——**2026-12-18 12:57–13:30 CST 单机串行探针两轮约 90 次请求，加 2026-12-19 6 次 dt/zb 探针，在「串行、间隔 ≥0.5 秒、单页 `size=200`」的条件下，未触发 `4001`/429**（调研-1218:8,46,120-121）。**单轮样本，不外推长期容量。**
- **用户决策的未验证参数**：分钟间隔 0.5 秒、两份 `(1,2,4)` 秒退避、3 次重试上限、并发=0、`TIMEOUT_SEC=20`、`MAX_PAGES=50`（`fuyao_adapter.py:155-159`，ADR 0024:26「这组参数是 2026-12-19 用户决策的未验证缺省……不得写成已验证结论」）。
- **待验证（连方向都未定）**：秒限额与日额度数值、限流窗口与补充速率、REST 与 MCP 是否共用额度、并发上限、Key 数量上限、`1002` 在池接口上是「超年限」还是「日期格式」。

### 5.4 容量估算的分子（供 spec 用，不含额度分母）

| 场景 | 需发请求数 | 依据 |
| --- | --- | --- |
| 三池一天 | 3（实测单页取全）；最坏 3 × `MAX_PAGES` | §5.2 |
| 热榜一天 | 1–2 | §5.2 |
| 龙虎榜一天 | 1（固定全量、不分页） | `llms-full.txt:3577` |
| 全市场 10 年日 K 回补 | 1 次签名 + 1 次 S3 下载（`daily-k`） | §1 |
| 全市场近 10 交易日追赶 | 1 次签名 + 1 次 S3 下载（`daily-k-10d`） | §1 |
| 全市场复权事件 | 1 次签名 + 1 次 S3 下载（`adjustment-factors`） | §1 |
| 单只 10 年日 K（走 REST） | 1 次/10 年窗，需自行切窗 | `llms-full.txt:603` |
| 全市场 `prices/historical`（逐只） | 数千次（官方明写**不要**这么做） | `fin-api-308/docs/api/market-dumps.md:3` |

---

## 6. 对现役实现的一处事实性缺陷（本轮新发现）

- **官方 SDK/CLI 的 `daily_limited` 判定用「前缀 + 分号」**：
  - Python：`message.partition(";")[0] == "User quota exceeded: daily_limited"`（`fin-api-308/python/marketdb/quota.py:21-28`）；
  - Node：`/^User quota exceeded: daily_limited(?:;|$)/.test(message)`（`fin-api-308/hithink-finance-cli/src/infrastructure/fuyao/client.ts:141`）；
  - 测试样例写明两种形态：`429 + "User quota exceeded: daily_limited; 今日额度已达上限，请明日重试"` 与 `200 + "User quota exceeded: daily_limited"`（`fin-api-308/python/tests/test_quota_response.py:19-21,26-27`）。
- **本仓库用精确等值**：`msg = str(message or "").strip()` … `if msg == "daily_limited":`（`src/qstock_cli/adapters/fuyao_adapter.py:557-558`）。
- **后果（推断，标【待验证】）**：真实日额度响应的 `message` 按官方样例是 `User quota exceeded: daily_limited; …`，**不满足等值比较**，会掉进后面的「4001 未知 message」分支被当成限流退避重试 3 次，而不是立刻停轮。文档层面（`llms-full.txt:9,420,11951`、`docs/api/README.md:60`）写的是裸词 `daily_limited`，所以本仓库实现**符合文档原文**、但**与官方实现和测试样例不一致**。
- 建议（不在本票范围，交由 spec/后续票决定）：把判定改成「`code==4001` 且 `message` 包含 `daily_limited`（或前缀 `User quota exceeded: daily_limited`）」，并保留对裸 `daily_limited` 的兼容。**本轮未改任何代码。**

---

## 7. 取证失败 / 环境限制（如实记录）

| 项 | 结果 |
| --- | --- |
| `git clone --depth 1 https://github.com/Hithink-Tech-Org/Financial-API.git` | **失败**：`fatal: unable to access ... Recv failure: Operation timed out`（与 issue 描述的本机 40s 超时一致） |
| `gh repo clone Hithink-Tech-Org/Financial-API fin-api -- --depth 1` | **成功**（第一次落盘到 `fin-api`，随后该目录被并行进程/环境清除，见下条） |
| scratch 目录并发写 | 首次 clone 的 `$PI_SCRATCH_DIR/fin-api` 在两次工具调用之间消失（同目录出现同批并行 agent 的 `fin-api-tree.txt`、`triage.md` 等文件），**已重新 clone 到独立目录 `fin-api-308`**并把所有引用改指该目录。`llms-full.txt` 未受影响 |
| `https://fuyao.aicubes.cn/llms-full.txt` | **成功**：HTTP 200、588,214 B、16,567 行（2026-12-20 06:45 CST），与 issue 给的「约 588 KB」一致 |
| `/api/**` 真实请求 | **按要求未发**（本机无 `HITHINK_FINANCE_API_KEY`）。因此本文件中一切「线上行为」都来自 2026-12-18/19 的既有实测记录，未做本轮复核 |
| 站点「授权/使用条款」页面 | 未做站点爬取（只核 `llms-full.txt` + 官方仓库 `docs`/`README`/`skills`/`LICENSE`）。若站点存在非公开/独立页的条款，本轮**不覆盖** |

---

## 8. 待验证清单（交给 spec 的阻断项）

1. 秒限额、日额度、限流窗口、并发上限的**数值**（文档无；只能靠限定样本探针或官方答复）。
2. REST 与 MCP 是否共用同一份额度（MCP 响应头有 `X-RateLimit-*`，REST 头没有；均未见数值）。
3. `Retry-After` 线上是否真的出现（官方 SDK/CLI 都解析它，文档从未提及）。
4. 涨跌停三池、异动股票、营业部历史上榜、异动解读的**真实历史深度**（文档不写；ADR 0024 的一年窗口是实测推断）。
5. `A 股历史 K 线` 10 年切窗能否连到更早（10 年以前）——文档只写「单请求 ≤10 年」，没说数据起点。
6. 快讯/公告/个股分时新闻的**游标可翻多深**（文档未写）。
7. dump 的 T-1 滞后边界是否稳定（只采到 1 次：`generated-at=2026-12-17T16:00+08`）。
8. `daily_limited` 的真实 message 形态与 §6 的后果（需要一次真实日额度或官方答复）。
9. 数据落库/长期存储/再分发/商用的**书面授权**（§3.3 四点）。
10. API Key 数量上限的数值（`llms-full.txt:346` 提到有上限但未给数字）。
