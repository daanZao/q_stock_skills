# 同花顺热榜（fuyao hot-list）接口调研与 `hot_pool` 落表提案

日期：2026-12-19。对象：fuyao（同花顺官方金融数据服务 `https://fuyao.aicubes.cn`）热榜系列
4 个 REST 端点 —— 飙升榜、A 股热股榜单、历史热股排行、个股排名走势。用途：为用户拟建的
`hot_pool` 表（类似 `zt_pool`）提供事实底稿。**只读调研**：未改代码、配置、schema、ADR、
issue、git 状态；未连库、未写库。凭据 `HITHINK_FINANCE_API_KEY` 仅由探针脚本从仓库根
`.env` 读取后用于拼 `X-api-key` 请求头，**未回显、未写入任何文件/日志/笔记**。

## 0. 证据口径

- **文档原文（一手，线上页）**：`https://fuyao.aicubes.cn/docs/api-reference/hot-list-data/`，
  2026-12-19 21:16:46 CST 本机 `curl` GET，HTTP 200、80,955 bytes、`Last-Modified: Fri, 18 Dec
  2026 08:00:26 GMT`、`Server: Stargate`；Docusaurus 3.10.1 静态页，正文整段在 HTML 内
  （剥标签后 637 行文本），四个端点全部字段表/参数表/约束均读自该页。**无需 JS 渲染**。
- **文档源文件（一手，官方仓库 HEAD）**：`https://github.com/Hithink-Tech-Org/Financial-API`
  `git clone --depth 1 --filter=blob:none`（2026-12-19 21:17 CST），HEAD = `ebf0d04`
  （2026-12-18 17:17:57 +0800，「快照 2026.12.18.2：优化账户限额提示并更新期权期货 K 线周期」；
  既有笔记开篇（第 3 行）引用的 `c9ab78f`/`2026.12.18.1` 之后又前进了 1 个提交）。用
  `raw.githubusercontent.com/.../main/...` 只读拉取下列文件到会话临时目录核对：
  `docs/api/a-share/hot-list-data.md`（即热榜文档页源文件，10,421 bytes）、`docs/api/README.md`
  （通用协议/错误码表）、`docs/mcp/a-share/get_a_share_special_data_{skyrocket_list,
  hot_stock_list,hot_stock_list_history,hot_stock_rank_trend}.md`、
  `python/toolkit/fuyao/scripts/fuyao_client.py`、`python/tests/test_fuyao_hot_lists.py`、
  `hithink-finance-cli/src/infrastructure/fuyao/{client.ts,retry.ts}`；克隆根目录
  `CHANGELOG.md`/`README.md`。
- **线上实测（一手，本机探针）**：2026-12-19 21:31:37–21:34:32 CST（**周六收盘后**），串行、
  相邻请求间隔 ≥ 0.8 秒、**共 12 次尝试、不并发、无重试自动补发**；命中速率/日额度限制则停止
  （**未撞 4001/429**）。12 次中 **5 次拿到 HTTP 响应、7 次传输层失败**（SSL EOF ×5、25 s 读超时
  ×1、RemoteDisconnected ×1）。原始响应与探针脚本只在会话临时目录（`probes/*.raw.json`），
  随会话删除。**单轮样本，只代表当次，不外推为长期容量结论**。
- **本地仓库只读对照**：`docs/research/2026-12-18-fuyao-hithink-finance-api.md`（§5/§6 引用标
  「见该笔记 §5」）、`docs/adr/0024-...md`、`docs/database-dictionary.md`、
  `src/qstock_cli/sql/005_zt_pool.sql`、`025_zt_pool_fuyao_columns.sql`、
  `src/qstock_cli/adapters/fuyao_adapter.py`、`scripts/qstock_schema.sql`、
  `src/qstock_core/domain/fields.py`。

## 1. 结论

1. **热榜不是 1 个端点而是 4 个**（同一页、同一 `X-api-key` 与统一信封）：`skyrocket-list`（飙升榜）、
   `hot-stock-list`（A股热股榜单）、`hot-stock-list-history`（历史热股排行）、
   `hot-stock-rank-trend`（个股排名走势）。全部 `GET`，无分页（无 `page`/`size`/`pagination`），
   只有 `limit`（1..100，默认 30）或 `date` 参数。**与 `zt_pool` 三池接口不同：没有 `date_ms`
   长整型入参、没有 `sort_field/sort_dir`、没有 `pagination` 块。**
2. **只有 `hot-stock-list-history` 有按自然日的历史**（`date=yyyy-MM-dd` 必填，**固定最多 30 条**，
   `item[]` 只有 4 个字段 `thscode/ticker/name/rank`）。实测 2026-12-18 与 **2025-12-19（整整一年
   前）** 均 `code=0` 返回 30 条；`2025-12-01` → **HTTP 200 + `code=1003` `message="date must be within one year"`**、
   `data=null`。滚动「今日 −1 年」窗口，与 `zt_pool` 池一致（见该笔记 §5），但**热榜 history 超窗回
   `1003` 且文档也写 `1003`**（池接口当年实测是 `1002`，那个差异是池侧未解问题，不套用到热榜）。
3. **飙升榜没有历史端点**；**历史热股排行没有 `limit` 参数、固定 Top 30**；**个股排名走势**是
   单只股票、按自然日窗口的 `rank` 点位（文档称"与上游日线序列对齐"、**不做 Top30 截断**）——
   适合单票查询，不适合全市场回填（全市场 = 每只 1 请求）。
4. **当前榜（`hot-stock-list`/`skyrocket-list`）的 `period=day` 是「24 小时级别」滚动榜，不是
   自然日历史榜**：2026-12-19（周六）21:31 CST `period=day&limit=100` 仍返回满 100 条、带
   `rank_change/rank_trend` 的实时榜单，`data.timestamp=1797687097672`（2026-12-19 21:31:37.672
   CST，几乎等于请求开始时刻 21:31:37.228）；它与 `date=2026-12-18` 的 history 排行**不是同一份**
   —— Top30 只重叠 21/30，Top1 当前榜是江淮汽车(600418)、history 是常山北明(000158)（history 30
   只全部落在当前榜前 100 内，位置 2..61）。⇒ **不能把 current 榜当"当日日榜"落库**；按日口径走
   history，current 只能作为"带采集时点的快照"。
5. **返回条数上限**：current 两端点 `limit` 1..100、默认 30（实测 `limit=100` 得 100 条、rank 连续
   1..100；`limit=101` 的错码请求传输失败未核；文档只对 `period` 写了错码）。history 固定 30 条
   （实测两日均 30 条、rank 1..30 连续）。rank-trend 未做 Top30 截断（文档原文），未实测。
6. **字段极简、无金额/成交量/价格**：current 7 字段（`thscode/ticker/name/rank/heat/rank_change/
   rank_trend`），history 4 字段，rank-trend 5 字段（多了 `date/date_ms`）。因此 `hot_pool` **没有
   万元/股换算问题**；唯一"数值型"的 `heat` 上游给的是**字符串**（文档明示"保留上游原始字符串"，
   实测 100 条全为 6–7 位纯数字字符串 `654632`..`5592066`），建议按 text 落库、不转数值。
7. **更新时点/频率文档一个字都没写**：没有"何时刷新、小时榜是否整点更新、day 榜多久滚一次、
   是否盘中实时"的任何口径；`data.timestamp` 文档只说"榜单时间戳"，实测≈请求时刻（1 次样本），
   **不能当刷新时点或日切**。采集节奏只能由我方定义并标「未验证」。
8. **限流/错误码可直接复用 ADR 0024 既有结论**（同一账户、同一 `429 + 4001`、`rate_limited` /
   `daily_limited` 语义、`1xxx`/`2xxx` 不重试、`5xxx`/网络可有界退避），但：**数值仍全无**；
   官方 TS CLI 的 `daily_limited` 判定是正则 `^User quota exceeded: daily_limited(?:;|$)`（注释称
   "Both the old HTTP 200 and new HTTP 429 envelopes use this quota marker"），与本仓库适配器
   `message == "daily_limited"` 的精确匹配**不一致**（见 §6 疑点 13）。业务错误（1002/1003）实测
   回 **HTTP 200 + `data=null`**，成功判定必须走「HTTP 200 且 `code == 0`」，适配器口径正确。
9. **实测受限提示**：本轮 12 次尝试里 7 次传输层失败（同期 GitHub raw 也多次超时/重置，不能据此
   推断上游稳定性），成功 5 次的墙钟耗时约 2.4–10.8 秒。既有适配器 `TIMEOUT_SEC=20` 在这种慢响
   应下偏紧；`hour` 榜、`skyrocket-list`、`limit=101` 错码、`date=今天/非交易日`、rank-trend 五类
   未在线上验证（§7 待验证 1–6）。
10. **`hot_pool` 提案要点（详见 §8）**：建议先明确「日频事实」还是「实时快照」二选一或多表；
    若做日频事实 → 唯一来源是 `hot-stock-list-history`，日期轴是**自然日**（建议列名用
    `list_date`/`snap_date` 而非 `trade_date` 以免与交易日混淆），键 `(list_date, list_type,
    stock_code)`，Top30 固定，`heat/rank_change/rank_trend` 无源一律 NULL 不伪造，可按 `list_date`
    整日整榜 DELETE+INSERT 原子替换、滚动一年可回填、更早不可得；若做实时快照 → 键必须带
    **我方定义的快照时点**（`snap_date + snap_slot + period + list_type + stock_code`），不能只按
    日期，`data.timestamp` 另存为审计列，采集频率未验证、需用户拍板。

## 2. 接口事实表

### 2.1 端点与 query 参数（文档原文，2026-12-19 抓取）

Base URL `https://fuyao.aicubes.cn`；方法全部 `GET`；必需请求头 `X-api-key`；时区 `Asia/Shanghai`；
时间戳字段为毫秒级 Unix 时间戳。表内「MCP 工具」列为官方页声明的一一对应工具名。

| API | 方法与路径 | query 参数（类型 / 默认 / 约束） | 响应 `data` | 条数 | 约束与错误（文档原文） | MCP 工具 |
| --- | --- | --- | --- | --- | --- | --- |
| 飙升榜 | `/api/a-share/special-data/skyrocket-list` | `period` enum 否 默认 `day`（`day` 日榜 / `hour` 小时榜）；`limit` int 否 默认 `30`（1..100，不足按实际） | `{timestamp, item[HotListItem]}` | 默认 30、最多 100 | `period` 仅 `day`/`hour`，否则 `1002`；`limit` 越界错码未写 | `get_a_share_special_data_skyrocket_list` |
| A股热股榜单 | `/api/a-share/special-data/hot-stock-list` | `period` enum 否 默认 `day`（`day` **24 小时级别** / `hour` 小时级别）；`limit` int 否 默认 `30`（1..100） | 与飙升榜结构一致 `{timestamp, item[HotListItem]}` | 默认 30、最多 100 | 同上 | `get_a_share_special_data_hot_stock_list` |
| 历史热股排行 | `/api/a-share/special-data/hot-stock-list-history` | `date` string **是**，`yyyy-MM-dd`，按北京时间自然日；只支持一年内数据 | `{date, date_ms, item[HotListHistoryItem]}` | **最多 30 条（无 `limit` 参数）** | `date` 非 `yyyy-MM-dd` → `1002`；`date` 不在一年内 → `1003` | `get_a_share_special_data_hot_stock_list_history` |
| 个股排名走势 | `/api/a-share/special-data/hot-stock-rank-trend` | `thscode` string **是**（单只、含交易所后缀，如 `300034.SZ`，不接受逗号）；`start_date` string **是**（`yyyy-MM-dd`）；`end_date` string **是**（`yyyy-MM-dd`，≥ `start_date`） | `{timestamp, item[HotListRankTrendItem]}` | 不做 Top30 截断（点位=窗口内自然日） | 日期格式 → `1002`；日期不在一年内或窗口超一年 → `1003`；`start_date > end_date` → `1004`；`thscode` 无法映射到上游代码"返回业务错误"（未写码） | `get_a_share_special_data_hot_stock_rank_trend` |

其他通用约定（`docs/api/README.md` 与热榜页同文）：`null` 表示未披露或上游无值"不得自动补零"；
`data` 始终存在、业务错误时为 `null`；`thscode` 无法确定时可为 `null`。**热榜 4 个端点均无
`page`/`size`/`pagination`/`sort_field`/`sort_dir`/`date_ms` 入参**——与 `zt_pool` 三池页的参数形状不同。

### 2.2 认证头、响应信封、成功判定

- 请求头：`X-api-key: <API_KEY>`；热榜页通用约定写「必需请求头：`X-api-key`，**缺失或无效返回
  `code=2001`**」；`docs/api/README.md` 错误码表同时列 `2001`（未认证：检查 Key 是否存在且格式正确）
  与 `2003`（无权限或 Key 无效）。既有实测（2026-12-18，涨停池接口）缺 Key/错 Key 都回 `2003`
  （见该笔记 §1）；**热榜端点未实测缺/错 Key**。
- 响应信封：`{code, message, request_id, data}`；成功 = **HTTP 200 且 `code == 0`**。
- 业务错误实测形态（热榜端点，2 个样本）：**HTTP 200**、`code=1002/1003`、`message` 为英文短句、
  `data=null`、`request_id` 有值。不是 4xx。
- 429 + `4001`：热榜页页首同样声明「账户秒限额或日限额触发时返回 HTTP 429，请按 `message` 提示
  调整请求」（语义与数值见 §6）。
- 响应头：实测 5 个成功响应只有 `content-type: application/json`、`date`、`server: Stargate`；
  **无 `Retry-After`、无 `X-RateLimit-*` 等任何限流头**。

### 2.3 参数约束与错码：文档 ↔ 实测对照

| 项 | 文档 | 实测 | 结论 |
| --- | --- | --- | --- |
| `hot-stock-list?period=week` | `1002` | HTTP 200、`code=1002`、`message="Invalid parameter format: period must be day or hour"`、`data=null`、`request_id` 有值 | **一致**（且给了可落日志的英文文案） |
| `hot-stock-list?period=day&limit=100` | 1..100 有效 | HTTP 200、`code=0`、100 条、rank 1..100 连续、100 个 ticker 互不重复 | 一致 |
| `hot-stock-list?period=day&limit=101` | 越界未写（通用表 `1003` 参数超出范围） | **传输失败，未取到** | 待验证（§7-4） |
| `hot-stock-list-history?date=2026-12-18` | 一年内有效 | `code=0`、30 条、`data={date:"2026-12-18", date_ms:1797523200000, item:[30]}`，`date_ms` = 2026-12-18 00:00:00 CST | 一致 |
| `hot-stock-list-history?date=2025-12-19` | 一年内 | `code=0`、30 条、`date_ms=1766073600000` = 2025-12-19 00:00:00 CST | **恰满一年仍可取**（今天是 2026-12-19） |
| `hot-stock-list-history?date=2025-12-01` | 不在一年内 → `1003` | HTTP 200、`code=1003`、`message="date must be within one year"`、`data=null` | **一致**（不是 `1002`） |
| `hot-stock-list-history?date=2026-12-18&limit=100` | 无 `limit` 参数 | **传输失败，未取到** | 待验证（§7-4） |
| `hot-stock-list-history?date=2026-12-19`（今天，周六） | 未写非交易日/当日行为 | **传输失败，未取到** | 待验证（§7-1） |
| `hot-stock-rank-trend`（`thscode=600418.SH`，`2026-12-01..12-18`） | 见 2.1 | **传输失败，未取到** | 待验证（§7-3） |
| `skyrocket-list`（无参 / `period=hour&limit=100`） | 默认 day、默认 30 | **传输失败，未取到** | 待验证（§7-2） |
| `hot-stock-list?period=hour&limit=100` | 小时榜 | **传输失败，未取到** | 待验证（§7-2） |

## 3. 字段表

### 3.1 current 端点的 `item[]`（`hot-stock-list`、`skyrocket-list` 同构；文档 `HotListItem`）

实测样本：`hot-stock-list?period=day&limit=100`，2026-12-19 21:31:37 CST，100 条，字段并集恰
= 文档 7 字段、**逐字段无缺键、无 null**。`skyrocket-list` 未实测（只核了文档同构声明）。

| 字段 | 类型（文档 / 实测） | 单位 | 语义 | 实测空值 | 文档↔实测出入 |
| --- | --- | --- | --- | --- | --- |
| `thscode` | string / str | — | 带交易所后缀标准代码，如 `603822.SH` | 0/100 | 无；实测 100 条 `thscode` 以自身 `ticker` 开头、无重复 |
| `ticker` | string / str | — | 6 位股票代码 | 0/100 | 无；实测均 6 位；前缀分布 00:52、30:8、60:38、68:2（无 `92`/`8`/`4` 开头，即本样本无北交所） |
| `name` | string / str | — | 股票简称 | 0/100 | 无；实测含 1 只 ST 名称 `ST国晟`（rank 74），说明**热榜不做 ST 过滤**（不返回 `is_st` 字段） |
| `rank` | integer / int | 名次（1 起） | 当前排名 | 0/100 | 无；实测 `limit=100` 时恰为 1..100 连续 |
| `heat` | string / str | **未说明**（"热度值"） | 保留上游原始字符串 | 0/100 | 实测 100 条全为纯数字字符串、长度 6–7 位、范围 654,632..5,592,066；**不能当数值列或做算术** |
| `rank_change` | integer \| null / int | 名次差 | 排名变化，正数升、负数降；上游缺失为 `null` | **0/100（无 null）** | 实测范围 −12..+4；未出现 `null`（文档允许 `null`，适配层必须允许） |
| `rank_trend` | string / str | — | `up` / `down` / `flat` / `unknown` | 0/100 | 实测仅 `down` 23、`flat` 47、`up` 30，**未见 `unknown`**；与 `rank_change` 完全自洽（`flat`⇔0、`up`⇒>0、`down`⇒<0，0 例反例） |

`data` 元数据（current）：`timestamp` long，文档"榜单时间戳，毫秒级"；实测 `1797687097672` =
2026-12-19 21:31:37.672 CST，与本次请求开始时刻 21:31:37.228 CST 差 0.44 秒——**像请求/组装时刻
而不是固定刷新点**（1 次样本，不外推）。

### 3.2 history 端点的 `item[]`（`hot-stock-list-history`，文档 `HotListHistoryItem`）

实测样本：`date=2026-12-18` 与 `date=2025-12-19` 各 1 次，均 30 条、字段并集恰为 4 字段、无 null。

| 字段 | 类型（文档 / 实测） | 单位 | 语义 | 实测空值 | 文档↔实测出入 |
| --- | --- | --- | --- | --- | --- |
| `thscode` | string / str | — | 带交易所后缀，如 `000725.SZ` | 0/60 | 无 |
| `ticker` | string / str | — | 6 位代码 | 0/60 | 无 |
| `name` | string / str | — | 简称 | 0/60 | 无 |
| `rank` | integer / int | 名次（1 起） | **当日**热榜排名 | 0/60 | 两日均恰为 1..30 连续；`2026-12-18` 含 `688825` 长鑫科技（rank 29），前缀 00/30/60/68；`2025-12-19` 仅 00/30/60 |

`data` 元数据：`date` string（回显入参 `yyyy-MM-dd`）；`date_ms` long = 该自然日 Asia/Shanghai
00:00 的毫秒戳（实测 `1797523200000`→2026-12-18 00:00 CST、`1766073600000`→2025-12-19 00:00 CST）。
**无 `timestamp`、无 `heat`、无 `rank_change`、无 `rank_trend`、无分页块。** 两日名单交集 0 只。

### 3.3 rank-trend 端点的 `item[]`（`hot-stock-rank-trend`，文档 `HotListRankTrendItem`）

**未实测**（请求传输失败），仅文档字段：

| 字段 | 类型（文档） | 单位 | 语义 |
| --- | --- | --- | --- |
| `thscode` | string | — | 入参标准代码（回显） |
| `ticker` | string | — | 6 位代码 |
| `date` | string | — | 自然日 `yyyy-MM-dd` |
| `date_ms` | long | ms | 该自然日 Asia/Shanghai 00:00 毫秒戳 |
| `rank` | integer | 名次 | 当日热榜排名（不做 Top30 截断，示例 `rank: 1740`） |

`data` 元数据：`timestamp` long = **起始自然日** Asia/Shanghai 00:00 毫秒戳（注意：与 current 端点
的 `timestamp` 语义不同，一个是榜单时刻、一个是起始日零点）。

### 3.4 单位疑点汇总

- 唯一无数值单位的字段是 `heat`（文档不写单位/量纲，只说是热度值且保留原始字符串）。
- `rank` / `rank_change` 是名次与名次差（无量纲）；`rank_trend` 是枚举字符串。
- **没有**价格、成交量、成交额、封单额、换手率、时间点（`HH:MM`）、`is_st`、`is_new`、行业、
  连板数、涨停原因等 `zt_pool` 类字段 → `hot_pool` 不需要元→万元、股、`HHMMSS` 换算。

## 4. 历史深度 / 更新时点与频率 / 返回条数上限

### 4.1 历史深度

| 项 | 文档口径 | 实测（2026-12-19，样本日期注明） | 结论 |
| --- | --- | --- | --- |
| `hot-stock-list-history` 端点日期 | 「只支持一年内数据」；`date` 不在一年内 → `1003` | `2026-12-18` 可取（30 条）；`2025-12-19`（恰满 365 天前）可取（30 条）；`2025-12-01`（约 383 天前）→ `1003` `date must be within one year` | 滚动「今日 −1 年」，与池接口同量级；更早不可得 |
| rank-trend 日期与窗口 | 「窗口和日期都限制在一年内」；否则 `1003` | 未实测（传输失败） | 文档口径待核 |
| current 端点 | 无历史能力（仅当前） | — | 只能即时取 |
| 非交易日 / 当日 date | 文档未写 | 未实测（传输失败，见 §7-1） | **未知**：周末/节假日/今日的 `date` 是空 `item`、回退上一交易日还是错误，直接影响「日期轴是自然日还是交易日」 |

### 4.2 更新时点与频率

文档（线上热榜页 + 源文件 + MCP 四页 + 官方仓库 CHANGELOG）**均未写任何刷新时点/频率**：
`day` 被描述为「日榜 / 24 小时级别榜单」，`hour` 为「小时榜 / 小时级别榜单」，历史「按自然日」，
rank-trend「与上游日线序列对齐」；官方 CHANGELOG 只记录了能力上线（2026-07-02「热榜与龙虎榜能力」）
与 2026-10-14「当前热榜新增 `limit`，默认 30、最大 100」，无更新节奏描述。

实测仅能确认两点（单轮样本）：
- 2026-12-19 **周六 21:31 CST**，`hot-stock-list?period=day&limit=100` 仍返回满 100 条实时榜单
  （有 `rank_change`/`rank_trend`），说明该端点不是"交易日收盘后生成一次"的静态日表，而是请求时
  组装/滚动的最新榜（"24 小时级别"更接近**滚动 24 小时**）。
- 该当前榜与 `date=2026-12-18` 的 history 排行**不是同一份**：Top30 重叠 21/30，Top1 不同；
  history 的 30 只在当前榜 100 内排位 2..61。⇒ 至少周六晚这个时点，"当前 day 榜"≠"前一交易日日榜"。
  **交易日盘后（如 15:30）两者是否相等，未实测**（§7-1）。

### 4.3 返回条数上限

| 端点 | 文档 | 实测 |
| --- | --- | --- |
| `hot-stock-list` | `limit` 默认 30，最多 100，不足按实际 | `limit=100` → 100 条（rank 1..100）；默认 30 未单独实测；`limit=101` 未取到 |
| `skyrocket-list` | 同上 | 未实测 |
| `hot-stock-list-history` | 固定「最多 30 条」，无 `limit` 参数 | 两个日期均 30 条、rank 1..30 |
| `hot-stock-rank-trend` | 不做 Top30 截断（点位=窗口内自然日） | 未实测 |

### 4.4 本轮逐次实测记录（12 次尝试，串行、≥0.8 s、无并发）

| # | 端点 + 参数 | 时刻 (CST) | HTTP | 信封 | 行数 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `hot-stock-list?period=day&limit=100` | 21:31:37 | 200 | `0 success` | 100 | timestamp 1797687097672；7 字段、无 null；rank 1..100 连续；ST国晟 rank 74；前缀 00/30/60/68；wall≈10.8 s |
| 2 | `hot-stock-list?period=hour&limit=100` | 21:31:49 | — | 传输层失败 | — | `SSL: UNEXPECTED_EOF_WHILE_READING` |
| 3 | `skyrocket-list`（无参） | 21:32:07 | — | 传输层失败 | — | `SSL: UNEXPECTED_EOF_WHILE_READING` |
| 4 | `skyrocket-list?period=hour&limit=100` | 21:32:23 | — | 传输层失败 | — | 25 s 读超时（socket timeout） |
| 5 | `hot-stock-list?period=day&limit=101` | 21:33:09 | — | 传输层失败 | — | `SSL: UNEXPECTED_EOF_WHILE_READING` |
| 6 | `hot-stock-list?period=week` | 21:33:26 | 200 | `1002` | 0 | `message="Invalid parameter format: period must be day or hour"`，`data=null`；wall≈2.4 s |
| 7 | `hot-stock-list-history?date=2026-12-18` | 21:33:30 | 200 | `0 success` | 30 | `data={date,date_ms,item}`，`date_ms=1797523200000`；4 字段无 null；rank 1..30；Top1 常山北明(000158)；wall≈3.1 s |
| 8 | `hot-stock-list-history?date=2026-12-18&limit=100` | 21:33:35 | — | 传输层失败 | — | `SSL: UNEXPECTED_EOF_WHILE_READING` |
| 9 | `hot-stock-list-history?date=2025-12-19` | 21:33:49 | 200 | `0 success` | 30 | `date_ms=1766073600000`；4 字段无 null；rank 1..30；Top1 平潭发展(000592)；wall≈5.8 s |
| 10 | `hot-stock-list-history?date=2025-12-01` | 21:33:57 | 200 | `1003` | 0 | `message="date must be within one year"`，`data=null`；wall≈3.0 s |
| 11 | `hot-stock-list-history?date=2026-12-19`（今天/周六） | 21:34:02 | — | 传输层失败 | — | `RemoteDisconnected`（远端关闭连接无响应） |
| 12 | `hot-stock-rank-trend?thscode=600418.SH&start_date=2026-12-01&end_date=2026-12-18` | 21:34:15 | — | 传输层失败 | — | `SSL: UNEXPECTED_EOF_WHILE_READING` |

汇总：尝试 12 次（= 本轮预算上限，**不再补发**）；HTTP 响应 5 次（`code=0` ×3、`code=1002` ×1、
`code=1003` ×1），传输失败 7 次（SSL EOF 5、读超时 1、RemoteDisconnected 1）；**未出现
429/4001、未触发任何限流提示**；成功 5 次的墙钟耗时约 2.4–10.8 秒（按相邻请求时间戳减 0.8 s
睡眠推算，含本地网络），失败请求耗时 12.9–45 秒不等。同一时段对 `raw.githubusercontent.com` 的
拉取也出现多次超时/连接重置，因此 **不能把本轮 7 次失败归因于 fuyao 上游**，但可提示：20 秒级
单请求超时在这种响应延迟下并不宽裕。

## 5. 限流与错误码（热榜相关）

### 5.1 热榜端点相关错误码（`docs/api/README.md` 通用表 + 热榜页约束）

| code | 含义（文档） | 调用方处理（文档） | 热榜场景 | 实测 |
| --- | --- | --- | --- | --- |
| `0` | 成功 | 使用 `data` | — | 3 次样本 |
| `1001` | 缺少必填参数 | 补齐参数，不重试 | `hot-stock-list-history` 缺 `date`；rank-trend 缺 `thscode/start_date/end_date` | 未实测 |
| `1002` | 参数格式无效 | 规范化代码、枚举、日期或时间戳 | `period` 非 `day/hour`；`date` 非 `yyyy-MM-dd`；rank-trend 日期格式 | **实测**：`period=week` → `1002` + 英文 message，HTTP 200、`data=null` |
| `1003` | 参数超出范围 | 缩小分页或拆分允许拆分的时间窗口 | history `date` 不在一年内；rank-trend 日期不在一年内/窗口超一年；`limit` 越界（通用表推断，热榜页未写） | **实测**：`date=2025-12-01` → `1003` `date must be within one year`，HTTP 200、`data=null` |
| `1004` | 参数冲突 | 按端点互斥规则重组参数 | rank-trend `start_date > end_date` | 未实测 |
| `2001` | 未认证 | 检查 `X-api-key` 是否存在且格式正确 | 热榜页写「缺失或无效返回 `code=2001`」 | 未实测；既有池实测缺/错 Key 回 `2003`（见该笔记 §1） |
| `2003` | 无权限或 Key 无效 | 先核对现有凭据与接口权限 | 可能同 2001 | 热榜未实测 |
| `2004` | 当前凭据未获该能力授权 | 按接口使用范围选择可用能力 | 热榜不在"端内专用"清单内（该笔记 §1 列出的是资金流/高频/筹码等） | — |
| `3001`/`3002`/`3004` | 标的不存在 / 数据尚未准备 / 目标类型不支持 | 不重试 / 稍后再查 / 换端点 | rank-trend 的 `thscode` 可能命中；3xxx 未在热榜页列 | 未实测 |
| `4001` | 限流 | 秒限时降频退避，日限时明日重试 | 全部端点；`429 + 4001`，`message` = `rate_limited`（降频退避重试）/ `daily_limited`（停止自动重试，明日再试） | **本轮未触达** |
| `5001`/`5002`/`5003` | 服务端或上游异常 | 退避重试；保留 `request_id` | 全部端点 | 未触达 |

规则原文：「`1xxx` 和 `2xxx` 属于调用方可修复错误，不应无条件重试。网络错误和 `5xxx` 可在有界
次数内退避重试。」

### 5.2 能否复用 ADR 0024 的既有结论：**能，且只差一处 message 匹配疑点**

- **同一账户/同一 Key/同一机制**：热榜页页首与 `README` 的限流段落和涨停池页同文（「账户触发秒
  限额或日限额时返回 HTTP 429 和 `code=4001`」），官方仍**一个数值都不公布**（秒限额、日额度、
  并发上限、窗口均无）→ 容量参数继续按「未验证」；`daily_limited` 说明日额度确实存在（同该笔记
  §5）。
- **错误分派形状完全可复用**：热榜会返回的 `1001/1002/1003/1004` 全在 `1xxx`、`2001/2003/2004`
  在 `2xxx`、限流 `4001`、服务端 `5xxx`——正是 `fuyao_adapter.py` 既有的四档分派
  （`1xxx/2xxx` 不重试、`2003` 配置错误、`4001` 按 `message` 分两种、`5xxx`/网络走独立预算；
  常量 `MIN_INTERVAL_S=0.5`、`RATE_LIMIT_BACKOFF_S=(1,2,4)`、`NETWORK_BACKOFF_S=(1,2,4)` 在
  `fuyao_adapter.py:103,118-122`，`4001` 分派在 `:470-517`）。**不需要为热榜新造一套错误码表**。
- **没有分页块**：适配器 `fetch_pool` 依赖 `data.pagination.pages/total` 并做 `MAX_PAGES` 守卫
  （`fuyao_adapter.py:524-571`）；热榜响应没有 `pagination`，`limit` 单请求取全（≤100 条），
  分页循环与 `MAX_PAGES` 不适用。**没有 `date_ms` 入参**（`date_ms()` 工厂 `:134-137` 在热榜
  history 不可用——它要 `yyyy-MM-dd` 字符串）；**没有 `sort_field/sort_dir`**（`SORT_FIELD`
  `:127-128` 不适用，传了会怎样未实测）。
- **一处疑点（只记录，不改代码）**：官方 TS CLI `client.ts`（HEAD `ebf0d04`）把 `daily_limited` 判为
  `code === 4001 && /^User quota exceeded: daily_limited(?:;|$)/.test(message)`，注释写
  "Both the old HTTP 200 and new HTTP 429 envelopes use this quota marker"——即线上的 `message` 可能
  形如 `User quota exceeded: daily_limited`（带前缀/后缀）。而本仓库适配器是
  `message == "daily_limited"` 精确匹配（`fuyao_adapter.py:472`）：若线上真带前缀，`daily_limited`
  会被当成 `rate_limited` 走 3 次 `(1,2,4)` 秒退避重试（多打 3 次请求、约 7 秒后仍报错不写库）。
  本轮未触达限流，无法裁定；见 §6 疑点 13、§7-5。

## 6. 文档模糊点与疑点表

| # | 疑点 | 现状 | 影响 |
| --- | --- | --- | --- |
| 1 | `period=day` 的语义 | `hot-stock-list` 叫「24 小时级别榜单」、`skyrocket-list` 叫「日榜」，两者同名枚举不同措辞；文档不说是滚动 24h 还是自然日；实测周六 21:31 仍实时返回且 ≠ 前一交易日 history 榜 | **当前 day 榜不能当"交易日日榜"**；日频口径必须走 history，或者把 current 明确标为"带采集时点的快照" |
| 2 | 更新时点与频率 | 全文档、CHANGELOG、MCP 页均无（何时刷新、小时榜是否整点、day 榜多久滚一次、是否盘中实时） | 采集节奏只能我方定义并标「未验证」；`hour` 榜要不要采、一天采几次无法从上游契约推导 |
| 3 | `data.timestamp` 语义 | 文档只说「榜单时间戳，毫秒级」；实测 1797687097672 ≈ 请求开始时刻（2026-12-19 21:31:37.672 vs 21:31:37.228，1 次样本） | 不能当刷新时点/日切；若要用它做快照键会每次请求都变、不幂等 |
| 4 | 非交易日/当日 `date` 的 history 行为 | 文档只写「只支持一年内」；今天恰是周六，探测传输失败 | 决定 `hot_pool` 的日期轴是自然日（可能周末有行/空行）还是交易日（只喂交易日历）；也决定「当日」能否提前取 |
| 5 | history 固定 30 条与无 `limit`/分页 | 文档写「最多 30 条」，无参数可扩；`limit=100` 是否被忽略未取到样本 | 历史只能拿 Top30；要 Top30 之外的历史个股排名只能用 rank-trend（单只/次，全市场不可行） |
| 6 | `limit` 越界/非法错码 | 热榜页只对 `period` 写了 `1002`；README 通用表 `1003`="参数超出范围"；`limit=101` 探测传输失败 | 适配层应本地先校验 1..100，不依赖上游报错 |
| 7 | 缺/错 Key 是 `2001` 还是 `2003` | 热榜页明写「缺失或无效返回 `code=2001`」；README 同时列 2001（未认证）与 2003（无权限或 Key 无效）；2026-12-18 池接口实测缺/错 Key 都是 `2003`（该笔记 §1） | 两者都在 `2xxx` 桶里 → 本仓库既可致命也不重试；只需文案上别假定必为 2003 |
| 8 | `heat` 无单位/量纲 | 文档只写「热度值，保留上游原始字符串」；实测 100 条全 6–7 位纯数字字符串 | 存 text 不转数值；是否可能含非数字/超长未验证 → 不能假设可转 `bigint` |
| 9 | `rank_change` 可为 `null`、`rank_trend` 含 `unknown` | 文档允许；实测 100 条没有出现 | 适配层必须允许 null 与 unknown，不伪造 0/flat |
| 10 | rank-trend 是否覆盖窗口内每个自然日（含非交易日） | 文档说「点位与上游日线序列对齐」「日线排名走势点位」，暗示交易日序列；未实测 | 若用它补单票历史，日期轴/空点语义未知 |
| 11 | rank-trend 的 `timestamp` 与 current 的 `timestamp` 同名不同义 | 文档：前者是「起始自然日 00:00 毫秒戳」，后者是「榜单时间戳」 | 消费侧不能同名复用 |
| 12 | 业务错误的 HTTP 状态 | 实测 `1002`/`1003` 都是 **HTTP 200** + `data=null` | 只看 HTTP 状态会误判成功；必须按「HTTP 200 且 `code==0`」判定（适配器已如此） |
| 13 | `daily_limited` 的 `message` 形态 | README「`daily_limited` 表示今日额度已达上限」；官方 TS CLI 以正则 `^User quota exceeded: daily_limited(?:;|$)` 识别并称旧 HTTP 200/新 429 信封都用该标记；本仓库适配器用 `message == "daily_limited"` 精确匹配（`fuyao_adapter.py:472`） | 若线上带前缀，会把 `daily_limited` 误当 `rate_limited` 多退避重试 3 次（最终仍报错、不写库；但违背「日限时立即停」） |
| 14 | 历史深度「一年」的边界含义 | 文档只说「一年内」「超过一年」；实测恰 365 天前（2025-12-19）可取、383 天前（2025-12-01）`1003` | 回填起点用「今天 − 365 天」附近从新往旧扫、遇 `1003` 即停 |
| 15 | 文档仓库入口 | 热榜页页脚 GitHub 链接是 `https://github.com/HiThink-Tech/Financial-API`；本次克隆用的是 `Hithink-Tech-Org/Financial-API`（HEAD `ebf0d04`，快照 2026.12.18.2，比该笔记的 `c9ab78f`/2026.12.18.1 晚 1 个提交）；页源 `docs/api/a-share/hot-list-data.md` 与线上页正文一致（抽字段/约束逐条对齐） | 引用提交哈希时要写清版本；`2026.12.18.2` 的「优化账户限额提示」可能与疑点 13 相关 |

## 7. 待验证项

1. **非交易日 / 当日 / 未来日期**的 `hot-stock-list-history`：周六周日、国庆类节假日、当日（交易日盘中与盘后）、
   未来日期的 `date` 各返回什么（空 `item`、回退上一交易日、`1003`、"数据尚未准备" `3002`？）。决定日期轴与
   `hot_pool` 是否按交易日历喂日期。
2. **`hour` 榜与 `skyrocket-list` 的实测**：`hot-stock-list?period=hour` 的字段/条数/`timestamp`；`skyrocket-list`
   无参（默认 day+limit 30 是否真回 30 条）、`period=hour&limit=100`；两次相邻时刻请求 `timestamp` 是否变化、
   小时榜何时滚动（整点？）。本轮这 3 个请求全部传输失败。
3. **rank-trend 实测**：`thscode=600418.SH`、`2026-12-01..2026-12-18` 的条数、是否只给交易日、rank 是否含 >30、
   非交易日空点、窗口超一年 `1003`、`start>end` `1004`、非法 `thscode` 业务错误码。
4. **`limit` 边界**：`limit=101`/`limit=0` 的错码（`1003`？）；history 传 `limit=100` 是否被忽略仍 30 条；
   未知参数（`page`/`size`）是否被忽略。
5. **`4001`/`daily_limited` 的线上 `message` 形态**：是否带 `User quota exceeded:` 前缀（决定适配器
   `message == "daily_limited"` 是否需放宽为前缀/包含匹配，以及 ADR 0024 参数注释）。
6. **更新时点与频率**：交易日内 `period=day` 与 `period=hour` 的榜单是否变化、变化节奏；收盘后（如 15:30）
   `period=day` 当前榜是否等于该交易日 history 榜（本轮只在周六晚测了 1 次，不相等）。
7. **限流数值**：秒限额、日额度、并发上限、窗口仍全未知；热榜与涨停池三池是否共用同一账户额度（文档说
   「账户」，推断是共用但未实测）；0.5 s 间隔是否足够（本轮 0.8 s×12 次未撞限，但 7 次传输失败）。
8. **稳定性/时延**：本轮成功请求 2.4–10.8 秒、7/12 传输失败且同会话 GitHub 也抖动；单请求超时（现有
   `TIMEOUT_SEC=20`）与重试预算是否适配热榜的慢响应，需在链路正常时重测。
9. **缺/错 Key** 对热榜端点回 `2001` 还是 `2003`。
10. **北交所/ST 是否进入热榜**：本轮 100 条当前榜无 `92`/`8`/`4` 开头、无北交所；含 1 只 ST 名称；
    history 两日均无 ST；样本所限，不能推断覆盖范围。
11. **官方 `skills/hithink-finance/references/api/a-share/hot-list-data.md` 与 `docs/api` 源文件是否逐字一致**
    （未单独拉取核对，推测为同步镜像）、`docs/api/page-map.json` 是否登记热榜路由（未核）。

## 8. 与 `zt_pool` 对照 + `hot_pool` 落表映射建议（仅提案）

### 8.1 与 `zt_pool` 的既有对照

| 维度 | `zt_pool`（现役，fuyao 三池） | 热榜（本调研） |
| --- | --- | --- |
| 端点 | `special-data/limit-up-pool` / `limit-down-pool` / `limit-break-pool` | `special-data/skyrocket-list` / `hot-stock-list` / `hot-stock-list-history` / `hot-stock-rank-trend` |
| 认证/信封/成功判定 | `X-api-key`；`{code,message,request_id,data}`；HTTP 200 且 `code==0` | **相同** |
| 入参 | `date_ms`（交易日上海零点毫秒戳，省略回退服务端当前自然日）、`page>=1`、`size 1..200`、`sort_field`/`sort_dir`（白名单） | `period`（`day`/`hour`）、`limit 1..100`（默认 30）；或 `date=yyyy-MM-dd`；或 `thscode`+`start_date`+`end_date`。**无分页、无排序、无 `date_ms`** |
| 响应结构 | `data = {timestamp, pagination:{total,pages,size,page}, item[]}` | current：`data = {timestamp, item[]}`；history：`data = {date, date_ms, item[]}`；trend：`data = {timestamp, item[]}`。**无 `pagination`** |
| 池内/榜内条数 | 全市场该池全部（可分页，通常 ≤200/页；实测 20261218 zt 57/dt 20/zb 17） | current 默认 30、最多 100；history 固定 30；trend 不截断（单只） |
| 字段 | 三池并集 13+（`thscode`/`ticker`/`name`/`is_st`/…/`seal_money`/`turnover` 元等） | current 7（含 `heat` 字符串、`rank_change`、`rank_trend`）；history 4；无金额/量/价 |
| 时间语义 | 日期轴 = 交易日（`date_ms` 交易日零点）；`HH:MM` 时间点字段；收盘后一次采集 | 日期轴 = **自然日**（`date`/`date_ms` 为上海自然日零点）；**无时分时间点**；年窗口滚动 |
| 历史深度 | 滚动「今日 −1 年」；超窗当年实测 `1002`（ADR 0024 决策 6 记 2025-12-18 可取、2025-12-01 `1002`） | 滚动一年；超窗 **`1003`**（实测 2025-12-19 可取、2025-12-01 `1003`，文档也写 1003） |
| 写入语义 | `(trade_date, pool_type)` 事务内 DELETE+INSERT 整日整池原子替换（`replace_zt_pool_day`） | 提案见 §8.5 |
| 表形状 | `zt_pool` 22 数据列（`005_zt_pool.sql:5-24` + `025_zt_pool_fuyao_columns.sql:31-36`；白名单 `ZT_POOL_FIELDS` 见 `src/qstock_core/domain/fields.py:86-109`；schema 快照 `scripts/qstock_schema.sql:411-437`）：`created_at timestamp DEFAULT CURRENT_TIMESTAMP`、`id bigserial`、`trade_date text`（`yyyymmdd`）、唯一键 `(trade_date, pool_type, stock_code)`、`stock_name/latest_price(real)/change_percent(real)/... /continue_day_text/last_limit_time`（`HHMMSS`） | 拟议见 §8.3–8.4；数值列极少、无单位换算 |
| 来源标记/凭证/失败语义 | `HITHINK_FINANCE_API_KEY`（`.env` 或环境变量）；缺键或 `2003` = 配置错误；逐池独立成败 | 同 Key、同仓库根 `.env`；建议同语义（缺 Key 不写行、不回退） |
| 限流参数 | 串行、`MIN_INTERVAL_S=0.5`、`RATE_LIMIT_BACKOFF_S`/`NETWORK_BACKOFF_S` `(1,2,4)` 各 3 次、`PAGE_SIZE=200`、`MAX_PAGES=50`，注释标「待验证」（`fuyao_adapter.py:103,118-122`；ADR 0024 第 26 行） | 可复用同一组**未验证**参数；`PAGE_SIZE`/`MAX_PAGES` 不适用；热榜新增流量计入**同一账户额度**（推断，未实测） |

（`zt_pool` 的字段来源、ST 口径、原子替换等详见 `docs/database-dictionary.md:178-188` 与 ADR 0024，
此处不复述。）

### 8.2 三种口径方案（供拍板，本篇只提案不实施）

热榜 4 个端点的「粒度」互不相同：current 是**请求时点的实时榜**（带 `heat/rank_change/rank_trend`，
`period=day|hour`，最多 100 条）；history 是**按自然日的固定 Top30 排行**（仅 `rank`，滚动一年）；
rank-trend 是**单只个股**的按自然日 `rank` 序列。三者不能混成同一行事实。故建议的候选形态：

- **方案 A（日频事实，推荐作为 `hot_pool` 主表）**：来源只用 `hot-stock-list-history`，粒度 = 自然日 ×
  Top30 × 个股 × `rank`。可回填滚动一年、每日 1 请求、口径稳定；缺 `heat/rank_change/rank_trend`（恒 NULL）。
- **方案 B（实时快照，独立表或独立 `snapshot_kind` 段）**：来源 `hot-stock-list` / `skyrocket-list`，
  粒度 = 我方定义的快照时点 × `list_type` ∈ {`hot`,`skyrocket`} × `period` ∈ {`day`,`hour`} × Top N × 个股，
  带 `heat/rank_change/rank_trend` 与 `data.timestamp` 审计列。**必须引入"快照时点"进键**（见 §8.4）；
  采集频率/时点全由我方定义、参数未验证。
- **方案 C（不落表）**：热榜是当前快照型数据、历史只有一年；若用途只是 agent 对话式查询（"今天热榜前
  10"），可只接 MCP/REST 实时查询、不建表（省一份自定节奏的采集与一份口径解释）。仅当明确要对齐
  日频复盘/回测（如 daily-review、limit-up-analysis 类消费）才落表（方案 A）。

**不建议**：把 current 端点当"当日日榜"直接存进方案 A 的同一张表同一键——实测周六晚的当前 day 榜与
前一交易日 history 榜 Top30 只重叠 21/30、Top1 不同（§1 结论 4），两套口径混表会造出不可解释的历史。

### 8.3 建议列与映射（方案 A 主表 `hot_pool`，仅提案）

先给命名提醒：`zt_pool.trade_date` 是**交易日** `yyyymmdd`；热榜 history 的日期是**自然日**（`date`
`yyyy-MM-dd`、`date_ms` 上海自然日零点）。若沿用 `trade_date` 列名会暗含"交易日"语义，容易在周末/节假日
行上被下游误读 → 建议列名用 `list_date`（或 `snap_date`），并在数据字典里写明是自然日；是否仅对交易日
落库见 §8.7 开放问题 3。

| 建议列 | 类型 | 方案 A 来源（`hot-stock-list-history`） | 单位 / 换算 / 说明 |
| --- | --- | --- | --- |
| `id` | `bigserial PRIMARY KEY` | — | 与 `zt_pool` 一致 |
| `list_date` | `text NOT NULL` | 入参 `date`（`yyyy-MM-dd`）→ 去连字符存 `yyyymmdd`（与库内既有 `yyyymmdd` 文本日期风格一致；若要留 `date_ms` 可另加 `date_ms bigint`） | **自然日**；`date_ms` 若存 = `data.date_ms` 原值（上海零点毫秒戳），可作审计 |
| `list_type` | `text NOT NULL` | 固定 `'hot'`（热股榜）；预留 `'skyrocket'`（飙升榜无历史端点，方案 A 不会出现） | 与 `zt_pool.pool_type` 同构的区分列 |
| `stock_code` | `text NOT NULL` | `ticker`（6 位纯代码，非 `thscode`） | 与库内一致；缺失/空白 → 整日拒绝不伪造（照 `zt_pool`「业务键不可伪造」先例） |
| `stock_name` | `text` | `name` | 原值 |
| `rank` | `integer` | `rank` | 1..30（Top30 固定）；1 起 |
| `heat` | `text` | **无源 → NULL** | 不伪造；history 不返回 heat（要 heat 只能取 current 快照，属方案 B 口径，不能拼进同一行） |
| `rank_change` | `integer` | **无源 → NULL** | 同上 |
| `rank_trend` | `text` | **无源 → NULL** | 同上（current 枚举 `up/down/flat/unknown`） |
| `source` | `text`（可选） | 固定 `'fuyao'` | 可选；既有 `zt_pool` 无此列，可省 |
| `created_at` | `timestamp DEFAULT CURRENT_TIMESTAMP` | — | 与 `zt_pool` 一致 |

建议业务键/唯一键：`UNIQUE (list_date, list_type, stock_code)`；索引 `(stock_code)`、`(list_type)`、`(list_date)`
（比照 `005_zt_pool.sql:23-27` 的 `zt_pool_date_type_code_key` 与三个二级索引）。**没有需要的单位换算**：
`heat` 原样 text（不转数值）、`rank/rank_change` 无量纲整数、不存 `thscode`（与 `zt_pool` 一致，
`thscode` 可回推：`ticker` + 交易所后缀，故不落库）。

方案 B（若拍板要实时快照，另表或另段）列集：在上表基础上 `stock_code`/`stock_name`/`rank`/`heat`(text)/
`rank_change`(int, 可 NULL，不伪造)/`rank_trend`(text)/`snap_ts`(bigint，`data.timestamp` 原值，审计用)，
并把键换成 §8.4 的形状；无源列（若某端点不给）一律 NULL。

### 8.4 若取 current 快照：快照时点怎么进键

- `data.timestamp` **不能**直接当键：它≈请求时刻（实测 1 次：21:31:37.672 vs 请求开始 21:31:37.228），
  每次请求都变 → 同一时点重跑会插出两套行、不可幂等、也说不清"这份快照代表几点"。
- 建议由**采集端本地定义快照槽位**并进键：`UNIQUE (snap_date, snap_slot, list_type, period, stock_code)`，
  其中 `snap_date` = 采集时的上海自然日（`yyyymmdd`，自然日）、`snap_slot` = 我方定义的槽位标签（如
  `'1030'`/`'1130'`/`'1430'`/`'1530'` 这类 `HHMM`，或 `'t1'..'tN'` 轮次编号；由采集时刻舍入得到，
  不由上游给）、`list_type` ∈ {`hot`,`skyrocket`}、`period` ∈ {`day`,`hour`}；`snap_ts bigint` 另列存
  `data.timestamp` 原值做审计。这样「同槽位重跑」= 按 `(snap_date, snap_slot, list_type, period)`
  整槽位 DELETE+INSERT 原子替换（同 `zt_pool` 的整日整池思路），跨槽位互不覆盖。
- `period=hour` 若一天采多次，槽位必须细到"每次采集"，否则同一天同一 hour 榜的多次快照会互相覆盖；
  采样节奏（几点、几次、隔多久）**官方无任何口径、我方也未验证**（§7-6），建议在用户明确接受未验证参数前
  不启用 `hour` 榜采集（AGENTS.md 数据源纪律：未验证参数默认先串行低频、经限定样本验证后再放量）。
- 若只打算像 `zt_pool` 那样"交易日收盘后采一次"，也要先验证「交易日盘后 current day 榜 == 当日 history 榜」
  （目前只在周六晚测了不相等，§7-6），否则两份日期相同、数字不同的数据同时入库。

### 8.5 历史深度与「整日整池原子替换」的适用性

- **历史深度**：滚动「今日 −1 年」——方案 A 只能抢救当前一年窗口；更早历史**不可得**（`1003`），
  不补、不做假。首次回填从最近自然日倒推到约 365 天前，遇 `1003` 即停（边界为滚动、距今天数，不是固定
  财年；实测 365 天前可取、383 天前 `1003`）。回填是否按交易日历只喂交易日，取决于 §7-1 的非交易日
  行为（若周末查询返回空 `item:[]`，需用逐日台账区分「空榜」与「未采集」，同 `strong_stocks` 对
  `zt_pool` 无行的处理）。
- **「整日整池原子替换」对方案 A 适用**：`hot-stock-list-history` 无分页、单次响应即该日全量（30 条），
  按 `list_date` 事务内 `DELETE ... WHERE list_date=? AND list_type=?` + `INSERT`，重跑幂等、同日半截数据
  不残留；空结果要有专门语义（"确认空榜"才删除旧行，采集失败保留旧行并报错——照 `replace_zt_pool_day`
  的 `rows is None` 约定）。
- **对方案 B 适用但键换成整槽位**：按 `(snap_date, snap_slot, list_type, period)` 替换（不是按
  `trade_date`），理由同上（§8.4）。
- **rank-trend 不建议落表**：它是单只查询型端点（全市场回填 = 每只 1 请求、5000+ 请求量级，日额度未
  公布），只适合按需查单票历史；若将来要"Top30 之外的个股日排名"，应走按需查询而不是批量落库。

### 8.6 请求节奏/容量（提案，全部标注验证状态）

| 项 | 建议值 / 判断 | 状态 |
| --- | --- | --- |
| 并发 | 串行、单线程、无并发（官方未公布并发上限；文案建议「降低并发量」） | 沿用 ADR 0024 决策；**未验证** |
| 最短请求间隔 | 复用 `MIN_INTERVAL_S = 0.5` 秒（本轮探针实测用的是 0.8 秒） | **未验证**（用户 2026-12-19 决策缺省） |
| 限流/网络退避 | 复用 `RATE_LIMIT_BACKOFF_S = (1,2,4)`、`NETWORK_BACKOFF_S = (1,2,4)` 各最多 3 次；`1xxx`/`2xxx`（含 `1002/1003/1004`）不重试，`daily_limited` 立即停 | 沿用 ADR 0024；**未验证**；`daily_limited` 匹配见 §6-13 |
| 秒限额/日额度/窗口数值 | **未知**（官方只写机制）；热榜与三池共用同一账户额度（文档「账户」措辞，推断共用） | **未验证** |
| 单请求超时 | 既有 `TIMEOUT_SEC=20`；本轮成功样本 2.4–10.8 秒、1 次 >25 秒读超时 → 20 秒不宽裕，建议实施时评估是否上调（如 30 秒，与官方 SDK `DEFAULT_TIMEOUT_SECONDS=30`/TS `timeoutMs=30_000` 对齐） | **未验证**（本轮受本地链路抖动影响，不能定量） |
| 方案 A 每日采集量 | 1 请求/自然日（一次响应即全量 Top30，无分页）；首次一年回填 ≤366 请求（365–366 个自然日；若只喂交易日则约 243，取决于 §7-1） | 请求数按本轮样本推算 |
| 方案 B 每轮采集量 | 只要一个榜一个 period：1 请求/轮；`hot-stock-list`+`skyrocket-list` × `day`+`hour` 全要：4 请求/轮；再乘每日轮数（节奏未定义） | 频率未定义/未验证 |
| 本次探针自身 | 12 次尝试、串行、间隔 ≥0.8 秒、5 成功 7 传输失败、未撞 4001/429 | 本轮样本 |

### 8.7 需要用户拍板的开放问题

1. `hot_pool` 要的是**日频事实**（方案 A：`hot-stock-list-history`，自然日 × Top30 × 仅 `rank`，可回填
   一年）还是**实时快照**（方案 B：current 两边点带 `heat/rank_change/rank_trend`，需自定快照时点与频率），
   还是两者各一张表/两段？——实测两者不是同一份数据（§1 结论 4）。
2. 若取方案 B：快照时点/槽位怎么定义（只交易日盘后一次？盘中每隔多久？）；`period` 取 `day`、`hour`
   还是都要；是否接受"采集频率与更新节奏全是我方未验证缺省"。
3. 日期轴：`list_date` 用**自然日**还是只对**交易日**落库（等 §7-1 于非交易日行为验证后定）；列名是否
   接受 `list_date`/`snap_date`（避免与交易日 `trade_date` 混淆）。
4. 是否纳入 `skyrocket-list`（飙升榜）：它**没有历史端点**、只有当前快照，且无历史可回填——纳入就意味着
   必须走方案 B 口径；是否在方案 A 表里预留 `list_type`（本提案建议预留列、但方案 A 只写 `'hot'`）。
5. 是否明确**不**把 `hot-stock-rank-trend` 落库（只做按需查询）；以及"历史 Top30 之外的个股日排名"是否
   就此放弃全市场落库。
6. `heat` 以 text 原串落库（文档明示保留上游原始字符串，不能当数值聚合/比较）是否接受。
7. 是否接受"历史只有滚动一年、更早不可得"作为 `hot_pool` 的能力边界（与 `zt_pool` 同量级）。
8. `daily_limited` 的 `message` 匹配口径（§6-13）是否要在后续实施票里一并核对/放宽（本调研不改代码）。
9. 后续实施范围（是否含 `collection_log` section、MCP 查询、skill 文档、schema 快照/恢复验收）由用户另立票；
   本笔记不含任何实施代码或 DDL。

## 9. 来源列表

| # | 来源 | 读取方式与时间（CST） | 一手/二手 |
| --- | --- | --- | --- |
| 1 | `https://fuyao.aicubes.cn/docs/api-reference/hot-list-data/` | `curl -sS` GET（带桌面 UA），2026-12-19 21:16:46，HTTP 200、80,955 bytes、`Last-Modified: Fri, 18 Dec 2026 08:00:26 GMT`、Docusaurus 3.10.1、`Server: Stargate`；HTML 存会话临时目录 `hotlist-doc-20261219.html`，`<article>` 剥标签文本 637 行 | 一手（官方线上文档页） |
| 2 | `https://github.com/Hithink-Tech-Org/Financial-API`（HEAD `ebf0d04`，2026-12-18 17:17:57 +0800，「快照 2026.12.18.2」） | `git clone --depth 1 --filter=blob:none`，2026-12-19 21:17–21:18（仅树与根目录文件，日志 `git log -1`）；根 `CHANGELOG.md`、`README.md` 本地读 | 一手（官方仓库） |
| 3 | `…/docs/api/a-share/hot-list-data.md`（热榜文档页源文件，与 #1 正文一致） | `raw.githubusercontent.com/.../main/…` GET，2026-12-19 21:23，HTTP 200、10,421 bytes | 一手（官方仓库文档源） |
| 4 | `…/docs/api/README.md`（通用协议、错误码表、错误处理段） | raw GET，2026-12-19 21:21，HTTP 200、5,761 bytes | 一手 |
| 5 | `…/docs/mcp/a-share/get_a_share_special_data_{skyrocket_list,hot_stock_list,hot_stock_list_history,hot_stock_rank_trend}.md` | raw GET，2026-12-19 21:22–21:23，各 HTTP 200（1,286–1,443 bytes） | 一手 |
| 6 | `…/python/toolkit/fuyao/scripts/fuyao_client.py`（官方 Python toolkit 客户端：`RETRY_CODES={4001,5001,5002,5003}`、`MAX_RETRIES=3`、`RETRY_BASE_SECONDS=1.0`、`TEN_YEARS_MS`、热榜函数 `special_data_*` 与 `period`/`limit` 校验、**无最短请求间隔常量**） | raw GET，2026-12-19 21:23，HTTP 200、81,822 bytes；只读 grep/片段 | 一手 |
| 7 | `…/python/tests/test_fuyao_hot_lists.py`（离线契约测试：默认 `period=day`/`limit=30`、`limit` 1..100、`date` ISO 校验、rank-trend 一年窗口与 `start<=end` 本地校验、CLI 参数映射） | raw GET，2026-12-19 21:24，HTTP 200、7,649 bytes | 一手 |
| 8 | `…/hithink-finance-cli/src/infrastructure/fuyao/client.ts`（官方 TS CLI：错误码分段、`daily_limited` 正则 `^User quota exceeded: daily_limited(?:;|$)`、注释「old HTTP 200 and new HTTP 429 envelopes use this quota marker」、HTTP 429+4001 特判） | raw GET，2026-12-19 21:24，HTTP 200、13,963 bytes | 一手 |
| 9 | `…/hithink-finance-cli/src/infrastructure/fuyao/retry.ts`（`RETRYABLE_BUSINESS_CODES={4001,5001,5002,5003}`、`RETRYABLE_HTTP_STATUS_CODES={429,502,503,504}`、指数退避 1/2/4/8 s ±20% jitter、优先 `Retry-After`、**无最短请求间隔/节流常量**） | raw GET，2026-12-19 21:37 左右，HTTP 200、4,211 bytes | 一手 |
| 10 | 线上探针 12 次（端点/参数/时刻见 §4.4） | 2026-12-19 21:31:37–21:34:32，串行、≥0.8 s、无并发；原始响应 `probes/*.raw.json` + `probes/summary.json` 在会话临时目录（随会话删除，不落仓库）；凭据未落任何输出 | 一手（本机实测，单轮样本） |
| 11 | `docs/research/2026-12-18-fuyao-hithink-finance-api.md`（§5/§6：限流语义与三池字段、跌停/炸板首探；§1：缺/错 Key=`2003`、限流未触、单位、3652 天等）、`docs/adr/0024-zt-pool-fuyao-official-rest-and-unadjusted-price.md`、`docs/database-dictionary.md:86,178-188`、`src/qstock_cli/sql/005_zt_pool.sql:5-27`、`src/qstock_cli/sql/025_zt_pool_fuyao_columns.sql:1-36`、`src/qstock_cli/adapters/fuyao_adapter.py:96-137,177-302,420-571,605-639`、`src/qstock_core/domain/fields.py:86-109`、`scripts/qstock_schema.sql:411-437` | 本机只读（Read/Grep），2026-12-19 | 二手/本地仓库既有只读文件（引用处已标「见该笔记 §x」） |

> 说明：raw.githubusercontent.com 在 21:21–21:24 期间对本机多次超时/连接重置（3 个文件分别 1 次超时或
> reset 后重试成功）；`docs/api/page-map.json` 与 `skills/hithink-finance/references/api/a-share/
> hot-list-data.md` 未单独拉取核对（§7-11）。探针原始响应与脚本只在会话临时目录，不落本仓库、不含凭据。
