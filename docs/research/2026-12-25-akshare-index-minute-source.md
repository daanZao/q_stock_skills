# 2026-12-25 AKShare 作为 `index_minute60` 替代源的一手来源研究（#431 Spec / #438 T10P）

- 研究日期/抓取时间：2026-12-26 07:03–07:08 +08:00（UTC 2026-12-25）；文件名沿用任务指定的 2026-12-25。
- 分支/基线：`research/akshare-index-minute-source`（基于 `a8c9486`）。
- 问题：#431 Spec 的 `index_minute60`（9 大指数 60 分钟不复权）原选 baostock，但 baostock 官方指数文档明确「指数未提供分钟线数据」，T10P #438 实测 9/9 查询成功但 0 行（见 `docs/research/2026-12-25-baostock-index-minute60-probe.md`）。本票只做公开资料研究：AKShare 能否作为替代源候选，哪些事实已由官方文档/源码证实、哪些必须实测。
- 边界声明：**本轮未发起任何真实行情 API 请求**（未调用 AKShare 接口、未请求东方财富/新浪行情端点、未运行 live 探针）；未安装或升级包；未改产品代码/DDL/ADR/Spec/业务库。live 只读探针必须另获用户确认并另记请求条件与预算。
- 本地参考环境：工作树 `.venv` 已安装 `akshare==1.20.94`（`akshare/index/index_zh_em.py` 与本报告引用的 GitHub `main` 版本逐字节一致，`diff` 为空）；GitHub `akfamily/akshare` `main` 在 2026-12-25 的提交 `444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e`（`__version__=1.20.95`）。下文源码行号/永久链接以该提交为准。

## 0. 结论先行

- **判定：候选，但未证实，不足以直接支撑 T11 实施。** AKShare 文档与源码确实给出了指数分钟线接口 `index_zh_hist_min_em`（东方财富上游，`period` 含 `"60"`）以及文档声称支持「股票或指数」的新浪分钟接口 `stock_zh_a_hist_min_sina`（`period` 含 `"60"`）。但 9 指数逐码覆盖、60m 实际返回、4 根标准收盘时刻、历史窗口覆盖 `20260101` 起、单位（手/元 vs 股/万元）、复权参数（源码硬编码 `fqt=1`）、上游限流/稳定性均**必须实测**，本轮不得写成已验证。
- **必须区分两条接口路径**：
  1. 任务给出的 `stock_quote.html#id25` 是**A 股股票**页的「历史行情数据」大节；其下的东财分时接口 `stock_zh_a_hist_min_em` **只面向沪深京 A 股股票，不支持指数**（源码用 `market_code = 1 if symbol.startswith("6") else 0` 推市场，无指数字典）。`#id25` 下唯一声称支持指数的是新浪接口 `stock_zh_a_hist_min_sina`（文档字段/示例）。
  2. 东方财富的**指数专用**分钟接口是另一个文档页 `data/index/index.html#index-zh-hist-min-em` 的 `index_zh_hist_min_em`；文档明确 `symbol` 为指数代码、`period` 含 `60`，但标注「只能返回近期的数据」「不能返回所有历史数据」。
- **关键工程风险（均已由文档/源码证实，非行情实测）**：
  - `index_zh_hist_min_em` 每次新进程调用都会先经 `_index_code_id_map()` 抓取东方财富 `clist` **翻页**（每页间隔随机 0.5–1.5 秒，页数未知）；AKShare 自己的 HTTP 代码注释记录 2026-10-30 起东方财富 `push2` 系「翻页约 5 页即被封，首次约 5 分钟恢复，反复触发可能 40 分钟以上」。该接口自身就可能触发上游限流，且不占 baostock 租约/额度。
  - 该函数对 `period != "1"` 硬编码 `fqt=1`（前复权参数）而不是不复权 `0`，且 `beg=0, end=20500000`，`start_date/end_date` 只在本地切片，不能向上游要指定历史窗口。
  - 返回时间列为 pandas datetime 字符串（`YYYY-MM-DD HH:MM:SS` 形态），不是 Spec 要求的 17 位 `bar_time` 原串；需适配层映射并另行验证 60m 时刻集合。
  - AKShare 只是东方财富/新浪公开网页接口的封装，无官方 SLA/配额承诺；本轮未见官方给出 TPS、最小间隔或长期可用性承诺，不能声称长期性能。
- **下一步**：如用户确认继续评估替代源，先按 §6 的**最小只读探针**（另行授权、串行低频、失败熔断）验证 1 个代表指数 + 1 个已知交易日，再决定是否扩到 9 指数/两接口；探针通过前不推进 T11。

## 1. 一手来源与抓取条件

| 来源 | URL / 定位 | 方式与时间 | 用途 |
| --- | --- | --- | --- |
| AKShare 官方文档（A 股行情） | `https://akshare.akfamily.xyz/data/stock/stock_quote.html#id25` | `curl -sL` 抓静态 HTML（约 493 KB，Sphinx 静态渲染，锚点在 HTML 中），2026-12-26 07:03 +08:00 | 核对任务给的 `#id25` 实际对应小节与接口 |
| AKShare 官方文档（指数） | `https://akshare.akfamily.xyz/data/index/index.html#index-zh-hist-min-em` | 同上（约 393 KB），2026-12-26 07:04 +08:00 | 核对 `index_zh_hist_min_em` 文档 |
| AKShare 源码（安装包） | `.venv/.../akshare/index/index_zh_em.py`（`akshare==1.20.94`） | 本地读取，2026-12-26 07:05 +08:00 | 核对函数实现、上游端点、字段 |
| AKShare 源码（GitHub 一手） | `https://github.com/akfamily/akshare`，提交 `444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e`（`main`，2026-12-25T15:58:27Z） | raw 文件读取，2026-12-26 07:05–07:07 +08:00 | 给出可复核行号链接、核对多版本差异、HTTP 限流注释 |
| GitHub API | `https://api.github.com/repos/akfamily/akshare`、`/commits/main` | 2026-12-26 07:06 +08:00 | 确认默认分支 `main`、最新提交与推送时间 |

> 注：页面 `#id25` 在 HTML 中是 `<section id="id25">` + `<h3>历史行情数据<a ... href="#id25">`；`#index-zh-hist-min-em` 在指数页是 `<section id="index-zh-hist-min-em">` + `<h4>分时行情数据`。两次抓取均未修改任何文件到工作树。

## 2. 官方文档节选

### 2.1 `stock_quote.html#id25`（A 股股票页）实际包含什么

`#id25` = **历史行情数据**（A 股股票页），其下小节/接口依次为：

| 小节标题（同页 h4 锚点） | 接口名 | 频率/范围 |
| --- | --- | --- |
| 历史行情数据-东财 (`#stock-zh-a-hist-em`) | `stock_zh_a_hist_em` | `period` 仅 `daily/weekly/monthly`；无分钟 |
| 历史行情数据-新浪 (`#stock-zh-a-hist-sina`) | `stock_zh_a_hist_sina` | 日线 |
| 历史行情数据-腾讯 (`#stock-zh-a-hist-tx`) | `stock_zh_a_hist_tx` | 日线 |
| **分时数据-新浪** (`#stock-zh-a-hist-min-sina`) | **`stock_zh_a_hist_min_sina`** | `period` ∈ {1,5,15,30,60}；文档称支持股票或指数 |
| **分时数据-东财** (`#stock-zh-a-hist-min-em`) | **`stock_zh_a_hist_min_em`** | `period` ∈ {1,5,15,30,60}；仅沪深京 A 股股票 |
| 日内分时数据-东财/新浪、分笔数据-腾讯、盘前数据 | 其他 | 非目标 |

**摘录：`stock_zh_a_hist_min_sina`（新浪，`#stock-zh-a-hist-min-sina`）**
- 描述原文：「新浪财经-沪深京 A 股股票或者指数的分时数据，目前可以获取 1, 5, 15, 30, 60 分钟的数据频率，可以指定是否复权」。
- 限量原文：「单次返回指定股票或指数的指定频率的最近交易日的历史分时行情数据；注意调用频率」。
- 输入：`symbol`（示例 `symbol='sh000300'`；同日频率数据接口）、`period`（`period='1'`；获取 1, 5, 15, 30, 60 分钟的数据频率）、`adjust`（默认空：不复权；`qfq`/`hfq`）。
- 输出：`day`、`open`、`high`、`low`、`close`、`volume`、`amount`（未逐列标单位）。
- 示例调用 `symbol='sh600751', period='1', adjust="qfq"`，返回 `1970 rows x 7 columns`（`day` 如 `2026-02-05 13:53:00`），说明单次最多约 1970 根（上游 `datalen` 上限，见 §3.2）。

**摘录：`stock_zh_a_hist_min_em`（东财，`#stock-zh-a-hist-min-em`）**
- 描述：「东方财富网-行情首页-沪深京 A 股-每日分时行情；该接口只能获取近期的分时数据，注意时间周期的设置」。
- 限量：「单次返回指定股票、频率、复权调整和时间区间的分时数据，其中 1 分钟数据只返回近 5 个交易日数据且不复权」。
- 输入：`symbol`（股票代码，示例 `'000300'`）；`start_date`/`end_date`（日期时间，默认 `1979-09-01 09:32:00`/`2222-01-01 09:32:00`）；`period` ∈ {1,5,15,30,60}；`adjust` ∈ {'', qfq, hfq}。
- 输出（1 分钟）：时间、开盘、收盘、最高、最低、成交量（**注意单位：手**）、成交额、均价；示例注释：「该接口返回的数据只有最近一个交易日的有开盘价，其他日期开盘价为 0」。其他周期输出另有 涨跌幅/涨跌额/成交量（手）/成交额/振幅/换手率。
- **该接口不是指数接口**：源码 `stock_zh_a_hist_min_em` 只用 `market_code = 1 if symbol.startswith("6") else 0` 组装 `secid`，没有指数代码→市场映射；对指数代码会按股票市场规则错配（例如 `000001` 映射为 `0.000001`，即深市股票代码而非上证指数）。因此不能把 `#id25` 下的 `stock_zh_a_hist_min_em` 当作 9 指数 60m 的替代。

### 2.2 `data/index/index.html#index-zh-hist-min-em`（指数页）的 `index_zh_hist_min_em`

- 小节标题：**分时行情数据**；接口：**`index_zh_hist_min_em`**；目标地址：`https://quote.eastmoney.com/center/hszs.html`。
- 描述原文：「东方财富网-指数数据-分时行情」。
- 限量原文：「单次返回具体指数指定 period 从 start_date 到 end_date 的之间的近期数据，**该接口不能返回所有历史数据**」。
- 输入：
  - `symbol`：指数代码，**此处不用市场标识**（示例 `symbol="399006"`；示例调用用 `symbol="000001"` 返回上证指数示例值）。
  - `period`：`period="1"`；可选 `{'1','5','15','30','60'}`，其中「1 分钟数据只能返回当前的，其余只能返回近期的数据」。
  - `start_date`/`end_date`：字符串，默认 `"1979-09-01 09:32:00"`/`"2222-01-01 09:32:00"`。
- 文档输出（仅列出 1 分钟示例字段）：时间、开盘、收盘、最高、最低、成交量（**注意单位：手**）、成交额（**注意单位：元**）、均价。
- 文档示例：`symbol="000001", period="1", start_date="2023-12-11 09:30:00", end_date="2023-12-11 19:00:00"` 返回 241 行（09:30–15:00），首行 时间 `2023-12-11 09:30:00`、成交量 `3198631`、成交额 `3.394971e+09`。
- 同页相邻接口 `index_code_id_map_em` 文档称「东方财富-沪深京 A 股的股票代码与市场代码的对照……请求东方财富的行情服务器，短时间内多次调用会被临时限流」「单次返回全部 A 股，需翻页获取，耗时较长」（**注意：该文字与源码实际 `fs` 指数分组不一致，见 §3.1**）。
- 该页未见独立免责声明、服务等级或 TPS 数值承诺；只有各接口的「限量」描述。

## 3. AKShare 源码证据（上游、参数、字段、单位）

### 3.1 `index_zh_hist_min_em`（首选指数接口）

文件：`akshare/index/index_zh_em.py`；永久链接：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/index/index_zh_em.py#L191-L374`

- **符号→市场映射 `_index_code_id_map()`**（同文件 L16–L39）：
  - 请求 `https://80.push2.eastmoney.com/api/qt/clist/get`，参数含公开的 `ut` 常量（见源码，不复写）、`pz=100`、`po=1`、`fid=f3`、`fields=f3,f12,f13`、`fs=b:MK0010,m:1+t:1,m:0 t:5,m:1+s:3,m:0+t:5,m:2`。
  - 该 `fs` 是 5 组并集：`b:MK0010`（同库 `index_stock_zh.py` L137–L177 用于「沪深重要指数」）、`m:1+t:1`（上证系列指数）、`m:0 t:5`（深证系列指数）、`m:1+s:3,m:0+t:5`（指数成份）、`m:2`（中证系列指数）——即**指数列表集合**，不是 A 股股票列表；`index_code_id_map_em` 的文档描述「股票代码/全部 A 股」与源码不一致，不能据文档文字推断成员。
  - `fetch_paginated_data`（`akshare/utils/func.py` L30–L97）**翻页**取全部记录，每页请求之间 `time.sleep(random.uniform(0.5, 1.5))`；`_get_page` 使用 `http.request_with_retry(..., fresh_session=True)`（最多 3 次尝试，push2 限流错误不重试）。
  - 返回 `dict(zip(temp_df["f12"], temp_df["f13"]))`：若同一 6 位指数代码在多组 `fs` 中出现且 `f13` 市场码不同，字典中**后出现者覆盖前者**；传入列表按 `po=1, fid=f3`（涨跌幅降序）返回，顺序/重复覆盖结果未在本地验证。
  - 函数带 `@lru_cache()`：同一 Python 进程内只请求一次；新进程（如每次 CLI 调用）都会重新抓一轮分页。

- **分钟请求分支**（L211–L327）：
  - `period == "1"`：`https://push2his.eastmoney.com/api/qt/stock/trends2/get`，`iscr=0`、`ndays=5`、`secid=f"{code_id_dict[symbol]}.{symbol}"`（首次取 map；`try/except KeyError` 时依次尝试 `1.{symbol}`→`0.{symbol}`→`47.{symbol}`，仅当上一响应 `data is None` 才继续）。`fields2=f51..f58`，列重命名为 时间/开盘/收盘/最高/最低/成交量/成交额/均价。
  - `period != "1"`（含 `"60"`）：`https://push2his.eastmoney.com/api/qt/stock/kline/get`，参数：
    - `secid = f"{code_id_dict[symbol]}.{symbol}"`（若构造阶段抛异常则依次尝试 `0.`/`1.`/`47.` 前缀）；**注意**：若 `symbol` 在 map 中存在但对应 `f13` 前缀不被上游接受、响应 `data is None`，该分支没有对已存在 symbol 的二次回退，会继续走到 `data_json["data"]["klines"]` 抛出异常。
    - `ut` 为源码固定公开常量；`fields1=f1,f2,f3,f4,f5,f6`、`fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61`。
    - `klt=period`（直接传 `"60"`）；**`fqt="1"`（硬编码，前复权口径参数；函数没有 `adjust` 入参）**；`beg="0"`、`end="20500000"`（不把调用者 `start_date`/`end_date` 传给上游）。
  - 返回解析：把 `data["klines"]` 每条按逗号拆列，先命名 11 列：
    `时间, 开盘, 收盘, 最高, 最低, 成交量, 成交额, 振幅, 涨跌幅, 涨跌额, 换手率`（L332–L344）；时间经 `pd.to_datetime` 转为 DatetimeIndex，按 `start_date:end_date` **本地切片**后再 `reset_index(drop=True)`，最后 `时间` 列 `pd.to_datetime(...).astype(str)`，并重排为：
    `时间, 开盘, 收盘, 最高, 最低, 涨跌幅, 涨跌额, 成交量, 成交额, 振幅, 换手率`（L359–L373）。
  - **文档/源码差异**：文档「输出参数」只列出 1 分钟口径的 8 列（含 `均价`），而源码 `period != "1"` 返回 11 列、**没有 `均价`**、多出涨跌幅/涨跌额/振幅/换手率。字段以源码为准仍需实测核对原始响应。

- **HTTP/超时/限流**：
  - `akshare/utils/http.py`：`default timeout=(10, 60)`（`utils/context.py` L10，连接 10s/读取 60s）；`index_zh_hist_min_em` 与 map 分页都走 `http.get`/`request_with_retry`（`requests`），**未使用 `curl_cffi`**（库内虽有 `curl_get`/`CurlSession`，本接口未调用）。
  - `akshare/utils/http.py` L26–L35 注释（AKShare 源码自述实测）：
    - 「东方财富 push2 系行情服务器（push2、push2his、push2ex、push2delay 及 82.push2 等编号子域）在短时间内请求较多时直接断开连接，表现为 RemoteDisconnected。实测 2026-10-30：翻页约 5 页即被封，首次约 5 分钟恢复；解封后再请求一两次又会被封，冷却 7 分钟仍未恢复。此时重试只会延长封禁，因此识别出来后立即报错，不再重试」。
    - 该注释是 AKShare 在 2026-10-30 的有限样本观察，不能外推为当前/长期限流阈值；但直接说明 `_index_code_id_map()` 的翻页本身存在触发限流的现实风险（页数未知，可能 >5 页）。

### 3.2 `stock_zh_a_hist_min_sina`（`#id25` 下声称支持指数的接口）

文件：`akshare/stock/quote/stock_zh_a_sina.py`；永久链接：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_zh_a_sina.py#L467-L548`
- docstring：「股票及股票指数历史行情数据-分钟数据」；参数示例 `:param symbol: sh000300`；`period: 1, 5, 15, 30, 60 分钟的数据`；`adjust` 默认空返回不复权。
- 请求：`https://quotes.sina.cn/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData`，参数 `symbol`（带 `sh`/`sz` 前缀，如 `sh000300`）、`scale=period`、`ma=no`、**`datalen=1970`**（固定上限，无 `start_date`/`end_date` 入参）；失败时换含固定时间戳的备用 URL 再请求一次（无通用重试循环）。
- 解析：把 JSONP 文本按 `=(` 和 `);` 截取后 `pd.DataFrame(data_json).iloc[:, :7]`；列名取上游 JSON 字段（文档示例为 `day, open, high, low, close, volume, amount`）。
- `adjust == ""` 直接返回原始 `temp_df`（不复权）；非空时调用新浪日线复权（`stock_zh_a_hist_sina(symbol, adjust=...)`）再换算分钟价格；源码异常分支注释明确「指数等没有复权数据的品种取不到复权日线，此时照旧返回不复权的分钟数据」并告警。指数场景应使用 `adjust=""` 避免额外请求。
- 无 `curl_cffi`、无内置请求间隔、无重试退避；复用 `http.get`（`requests`，默认 `(10, 60)` 超时）。
- 文档/源码风险提示：文档「注意调用频率」；同文件相邻函数 `index_zh_daily_sina` docstring 写「新浪财经-指数-历史行情数据，大量抓取容易封 IP」（属新浪指数日线接口的源码注释，可作为同一上游的保守风险提示，不等价于分钟接口的实测限流值）。
- **历史深度**：`datalen=1970` 是硬上限；对 60 分钟（每交易日约 4 根）理论上约 492 个交易日，是滚动最近窗口，无法指定日期补全更早历史；是否真返回 1970 根、是否覆盖 20260101 起、9 指数是否都有，全部待实测。

### 3.3 `stock_zh_a_hist_min_em`（`#id25` 下东财接口，不适用于指数）

文件：`akshare/stock/quote/stock_hist_em.py`（`main` L1039–L1165）：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_hist_em.py#L1039-L1165`
- `market_code = 1 if symbol.startswith("6") else 0`（L1062），`secid` 只按此规则拼；没有指数专用映射。对 `000001`/`000300`/`000688` 等指数代码会错配/无数据。故**排除**作为 `index_minute60` 的数据源接口（若未来仅借鉴其字段映射也不应直接调用它）。

## 4. 与 #431 Spec `index_minute60` 要求逐项对照

Spec 依据：`docs/specs/2026-12-24-review-data-enhancement.md` §3.4（L116–L129）、§4.3（L154–L160）、§4.5（L168–L177）、§2（L46–L54）；窗口 `20260101` 起、9 大指数、60m 不复权、每交易日恒 4 根标准收盘时刻 `10:30/11:30/14:00/15:00`、`bar_time` 17 位原串、`volume` 股 / `amount` 万元、与 `index_daily` 对拍（容差相对 0.1% + 绝对 1 手）、`source` 列及采集契约。

| 要求 | 文档/源码已证实（仅公开资料） | 仍须实测（**待验证**） | 判断 |
| --- | --- | --- | --- |
| 接口是否存在于 AKShare | 指数专用 `index_zh_hist_min_em`（东财）与 `stock_zh_a_hist_min_sina`（新浪）均有官方文档和源码；`#id25` 下的 `stock_zh_a_hist_min_em` 是股票接口 | — | 已证实（接口存在，不等价于可得） |
| `period=60` 支持 | 两接口文档/源码 `period`/`scale` 均含 `'60'`；`index_zh_hist_min_em` 直接把 `klt="60"` 传东财 | 60m 对指数是否真的有返回行、返回多少行 | 参数支持已证实；数据可得待验证 |
| 9 大指数覆盖 | `index_zh_hist_min_em` 的 map `fs` 合并了沪深重要指数/上证/深证/中证系列；`stock_zh_a_hist_min_sina` 文档称支持股票或指数并示例 `sh000300` | 逐码是否在 map 中、`f13` 市场前缀（尤其 000300/000905/000852/000688/000680 是否 `1.` 或 `2.`，多组 `fs` 重复时 `dict(zip)` 后写覆盖造成哪些结果）；新浪 `sh000680` 等 9 个代码是否都有 60m | 待验证（源码只证明「设计上覆盖指数系列」，不证明 9/9） |
| 不复权 | `stock_zh_a_hist_min_sina(adjust="")` 文档+源码为原始不复权，指数复权异常时也回退不复权；`index_zh_hist_min_em` 无 `adjust` 入参但 `period!=1` 源码硬编码 **`fqt="1"`** | `fqt=1` 对指数 60m 与 `fqt=0`/`index_daily` 是否有差异；Sina 指数 60m 原始价是否等于指数点位 | `index_zh_hist_min_em` 口径与 Spec 不一致风险（硬编码 1）；必须实测；Sina 路径文档口径为不复权 |
| 时间字段/`bar_time` | 返回为 `pd.to_datetime` 后的字符串（文档例 `2023-12-11 09:30:00`；源码 `astype(str)`），**不是** 17 位 `YYYYMMDDHHMMSSsss` | 60m 原始时间形态（是否 `YYYY-MM-DD HH:MM`/带秒）、转换后如何得到 17 位、是否有重复/缺根 | 需适配层映射；格式待验证 |
| 4 根标准时刻 10:30/11:30/14:00/15:00 | 无 60m 示例；文档只有 1 分钟示例（241 根 09:30–15:00） | 60m 每日是否恰 4 根且时刻为该四值（指数无停牌豁免），首根是否含开盘集合竞价成交、末根是否 15:00 | 待验证 |
| 字段 open/high/low/close | 源码明确映射 `开盘/收盘/最高/最低`；`index_zh_hist_min_em` period≠1 额外返回涨跌幅/涨跌额/振幅/换手率、无均价；Sina 文档只列 `day/open/high/low/close/volume/amount` | 实际响应中字段是否齐全、是否含空值/字符串/除权价差异 | 字段大致已证实；实际值待验证 |
| `volume` / `amount` 单位 | 文档：`index_zh_hist_min_em` 成交量「手」、成交额「元」；Sina 分钟文档未标单位（示例 `20900` 股/额 `81593` 与价格约 3.9 算术上像「股/元」，仅文档样本推断，不能当结论） | 用 `20261224` 4 根之和与 `index_daily`（库内股/万元）对拍：若东财确为手→×100；若 Sina 为股→×1、额元→÷10000；确认无 100 倍/1 万倍错位 | 待验证（单位换算是硬门禁） |
| 历史窗口覆盖 `20260101` 起 | 文档明确「只能返回近期」「不能返回所有历史数据」，源码 `beg=0/end=20500000` 不让上游按日期取数；Sina `datalen=1970` 固定上限 | 60m 实际最早可返回到哪一天；能否覆盖 `20260101`（约 240 交易日 ≈ 960 根）；长窗口是否被截断；补全历史是否可行 | 高风险，待验证。若只能返回近几十/百根，则不满足 Spec 窗口与回补 |
| 每日 20:00/20:30 可得性 | 无任何文档/源码说明东财/新浪 60m 完成时刻 | 20:30 批执行时当日 4 根是否齐全（需盘中/盘后观察，不能在历史只读探针完全验证） | 待验证 |
| 与 `index_daily` 对拍 | Spec 要求首根 open/末根 close 0 差、Σ4 volume/amount 容差 0.1%+1 手 | 必须实际取到 4 根后与 `qstock_prod.index_daily`（或指定只读库）对拍；本轮未执行 | 待验证 |
| 请求节奏/限流/并发 | AKShare 文档对东财 map 称短时间多次调用会限流；新浪分钟称「注意调用频率」；源码 `http.py` L26–L35 记录东财 push2 2026-10-30 翻页约 5 页被封、恢复可能 5 分钟/40+ 分钟；均**无**官方 TPS/最小间隔数字 | 真实请求数（`index_zh_hist_min_em` 每个新进程先触发的 clist 页数、每指数 1 次 kline、失败重试）、连续失败熔断行为、长期稳定性 | 无官方量化承诺；只能按串行低频保守探针验证 |
| 租约/预算/接入形态 | AKShare 是本地库，不占 baostock 租约/日预算；但需自建串行节流、失败熔断、来源标识（Spec `source` 默认 `'baostock'`，改源需改契约/DDL 默认值或新值）。`index_zh_hist_min_em` 每次新进程会先翻页抓 map（额外多请求、0.5–1.5s/页） | 如何复用单进程/缓存 map、是否允许改 `source` 默认、是否接受第三方非官方源 | 需决策/ADR；不能沿用 Spec 现有 baostock 契约直接实施 |
| 上游性质/ToS/稳定性 | 两者都是第三方公开网页接口封装：东财 `push2his.eastmoney.com`/`push2.eastmoney.com`，新浪 `quotes.sina.cn`；非交易所/官方行情 API，无 SLA；未见官方长期可用性承诺 | 上游页面条款与反爬策略变化、IP 封禁、接口字段变更；是否需要 `curl_cffi`（当前两接口均不需要，用 `requests`） | 风险已识别但未获授权评估法律/长期 SLA |

## 5. 9 大指数逐项（公开资料静态推断 + 待验证项）

| # | 指数代码 | 名称 | `index_zh_hist_min_em` 调用 `symbol` | 预期东财 `secid`（待验证） | Sina 分钟 `symbol` 形态（待验证） | 证据/风险 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | `000001` | 上证指数 | `"000001"` | `1.000001` | `sh000001` | 官方文档 `index_zh_hist_min_em` 示例 `symbol="000001"` 返回上证指数点位（2023-12-11）；map `fs` 含上证系列/重要指数；需实测 60m 与 4 根时刻 |
| 2 | `399001` | 深证成指 | `"399001"` | `0.399001` | `sz399001` | `m:0 t:5` 深证系列；文档 `index_zh_daily_sina` 列出 `sz399001`；60m 待验证 |
| 3 | `399006` | 创业板指 | `"399006"` | `0.399006` | `sz399006` | 文档 `index_zh_hist_min_em` 默认/示例 `symbol="399006"`；`index_zh_daily_sina` 列出；60m 待验证 |
| 4 | `000300` | 沪深300 | `"000300"` | `1.000300` 或 map 的 `f13`（若中证组为 `2`，重复覆盖不确定） | `sh000300` | Sina 文档 `stock_zh_a_hist_min_sina` 明确示例 `sh000300`；东财 map 同时含重要指数/中证/成份组，`dict(zip)` 覆盖顺序未验证；60m 待验证 |
| 5 | `000016` | 上证50 | `"000016"` | `1.000016` | `sh000016` | 上证系列/重要指数；文档 `index_zh_hist_em` 日线示例 `000016` 有数据（不代表分钟）；60m 待验证 |
| 6 | `000905` | 中证500 | `"000905"` | `1.000905` 或 `2.000905`（待验证） | `sh000905` | 中证系列/重要指数重复风险；`index_zh_daily_sina` 文档列 `sh000905`；60m 待验证 |
| 7 | `000688` | 科创50 | `"000688"` | `1.000688`（待验证） | `sh000688`（待验证） | 上证/科创系列；公开文档无该码分钟示例；60m/映射待验证 |
| 8 | `000852` | 中证1000 | `"000852"` | `1.000852` 或 `2.000852`（待验证） | `sh000852`（待验证） | 中证系列/重要指数重复风险；60m 待验证 |
| 9 | `000680` | 科创综指 | `"000680"` | `1.000680`（待验证） | `sh000680`（待验证） | 较新指数；文档无分钟示例；上游是否提供 60m/覆盖窗口均待验证（最高风险） |

补充静态证据边界：
- `_index_code_id_map()` 的 `fs` 合并的是**指数列表**（同库 `index_stock_zh.py` L137–L227 的 `index_zh_spot_em` symbol_map 证明 `b:MK0010`=沪深重要指数、`m:1+t:1`=上证系列、`m:0 t:5`=深证系列、`m:1+s:3,m:0+t:5`=指数成份、`m:2`=中证系列）；但本轮未读取该 clist 响应，无法断言 9 个代码是否全部在返回集合、各自 `f13` 值以及分页顺序/覆盖结果。
- 对 `index_zh_hist_min_em`，`symbol` 在 map 中但 `f13` 与上游不匹配时无兜底回退（见 §3.1），因此即使 `000905`/`000852`/`000300` 在列表中，仍可能因市场前缀问题失败——必须逐码实测。
- 对 `stock_zh_a_hist_min_sina`，文档只举例 `sh000300`，没有 9 码全部证据；且其 `datalen=1970` 为固定滚动窗口。

## 6. 可行性判断与建议的最小只读探针方案

### 6.1 判断

- **可作为候选源继续验证，不能直接判定通过。**
  - **首选候选**：`ak.index_zh_hist_min_em(symbol=<指数代码>, period="60", start_date=..., end_date=...)`（东财指数专用；官方文档列明 60m、字段含价/量/额，直接对应指数）。
  - **备选候选**：`ak.stock_zh_a_hist_min_sina(symbol="sh/sz"+代码, period="60", adjust="")`（文档明确支持指数 60m、默认不复权、无东财 map 翻页）；但固定 `datalen=1970`、字段少、单位未标注、9 码覆盖未知。
  - **排除**：`stock_zh_a_hist_min_em`（`#id25` 下的东财 A 股股票分时）不能用于指数。
- **不建议**在无探针、无 ADR/用户决策前把 AKShare 写进 Spec/DDL/生产采集；其上游非官方、无 SLA，且 `index_zh_hist_min_em` 的 map 翻页 + `fqt=1` + 历史窗口/时间格式/单位都可能与 Spec 冲突。即便探针通过，还需单独决策：是否允许第三方抓取源、`source` 字段值、节流/熔断参数（AGENTS 数据源纪律）、失败是否允许 fallback（当前纪律倾向不静默换源）。

### 6.2 建议的最小只读探针（**未执行，需另行明确授权**）

- 授权前置：记录探针目标上游（东财/新浪公开端点）、样本指数/日期、请求数上限、串行节奏、失败熔断与不写库声明；AKShare 路径不占 baostock 租约/日预算，但会真实消耗外部 HTTP 请求与 IP 限流额度；建议相邻请求间隔 ≥3 秒（保守、无官方最小值，待验证），连续 3 次连接级失败立即停止，保留原始响应到脱敏工件。先选 20261224（与 #438 同基线日；本地 `qstock_prod.index_daily` 已有 9 指数行可对拍），再选 `20260105` 附近一日检查窗口起点覆盖。
- **阶段 A（首选，东财 `index_zh_hist_min_em`）**：
  1. A1（最小可行性，约 1 次 kline + 1 轮 clist 分页）：单进程调用 `index_zh_hist_min_em(symbol="000001", period="60", start_date="2026-01-01 00:00:00", end_date="2026-12-25 23:59:59")`。注意函数内部第一次触发 `_index_code_id_map()` 会请求 clist 多页（页数观察后记录，0.5–1.5s/页），应把该隐式请求计入预算与限流风险；返回后检查：行数、是否覆盖 `20260101` 附近至 `20261224`、`20261224` 是否 4 根及时刻、字段名、`时间` 格式；与 `index_daily` 000001 对拍首开/末收/Σ量/Σ额。
  2. A2（仅 A1 通过后，剩余 8 指数，8 次 kline，复用同进程 map 缓存）：逐指数 `period="60"` 同上，核对 9/9 是否都有行、4 根时刻是否一致、映射 `secid` 是否全部正常；检查返回数据最早交易日是否 ≤ `20260101`（验证窗口起点覆盖；同一进程可只请求一次大范围并本地观察最早日期；若需按指数更早日期验证，另作预算评估）。
  3. A3（可选，1 次直接上游对照）：对东财 `kline/get` 用 `secid=1.000001&klt=60&fqt=0` 与 `fqt=1` 各 1 次（或仅 `fqt=0` 1 次与 A1 值比对），验证 Spec 要求的不复权口径是否受 `fqt=1` 影响。若授权范围不允许直接绕开 AKShare，则 A3 不做并明确标为未验证。
- **阶段 B（备选，仅当 A 失败或需交叉证据；新浪 `stock_zh_a_hist_min_sina`）**：
  1. B1（1 次）：`stock_zh_a_hist_min_sina(symbol="sh000001", period="60", adjust="")`，检查字段/时刻/覆盖范围；用分钟样本的价格×成交量≈成交额判断单位线索，再与 `index_daily` 对拍。
  2. B2（仅 B1 通过后，8 次）：其余 8 个 `sh/sz` 代码各 1 次，验证 9/9 覆盖与 4 根标准时刻（约共 9 次 HTTP，无 map 翻页）。
- **建议授权上限**：首轮只批 A1（1 次 kline + 1 轮 clist 分页，页面数需以实际/预检估计记录）或 B1（1 次）；确认通过后再批余下 8 指数（A2 ≤8 次 kline 或 B2 ≤8 次）；如做 A3 再加 ≤2 次。总上限建议首轮 ≤12 次真实 HTTP（不含 clist 分页实际页数；若 clist 分页 >5 页，受 AKShare 注释提示的 push2 限流风险，应停止而不是重试/并发）。
- **验证项清单（逐条落工件）**：每指数/日期的 `status`、HTTP、请求 URL/参数（脱敏）、原始行数、每行 `时间` 原值、`开盘/收盘/最高/最低/成交量/成交额`、是否 4 根且时刻集合 `{10:30,11:30,14:00,15:00}`、与 `index_daily` 的 `open/close/volume/amount` 差值和换算系数（手→股 ×100？元→万元 ÷10000？）、最早可返回交易日、`fqt=1` vs `fqt=0` 价差、9 指数覆盖缺口。**未通过前不改 `source`、不写库、不进 T11。**

### 6.3 不建议/风险

- **不建议**把 `stock_zh_a_hist_min_em`（`#id25` 下）当指数源；`symbol="000001"` 等会错配为深市股票/无数据。
- **不建议**依赖 `index_zh_hist_min_em` 的「近期数据」做 `20260101` 起整窗回补，除非探针证明最早日期 ≤ `20260101` 且 9 码都有足够根数；其源码 `beg=0/end=20500000` 不能按日期向上游要更早窗口。
- **不建议**忽略 `fqt=1` 硬编码：Spec 要求不复权指数事实；即使指数理论上无除权，也必须以对拍证明 `fqt=1` 与 `index_daily`/`fqt=0` 一致，否则需另决策（例如自定义适配器直接调上游 `fqt=0`，但那属于绕过 AKShare 的独立源决策，不在本票授权）。
- **不建议**把「文档有 60 参数」当成「9 指数 60m 可得」：本报告只证明接口参数与源码存在；所有行情行、时刻、单位、窗口、20:30 可得性均仍待验证，不得写入已验证结论。
- **上游 ToS/稳定性**：东财/新浪公开网页接口非正式开放 API；AKShare 自身源码已记录东财 push2 限流与断连、Sina 同库注释称大量抓取易封 IP；无官方 SLA/请求节奏凭证。本报告不外推长期可用性、TPS、并发或全市场性能。
- **工程形态**：接入 AKShare 会打破 Spec 当前「baostock 租约 + 9 逻辑查询/日 + `source='baostock'`」的契约假设（AKShare 无租约/日预算、每次新进程可能重复 clist 翻页、`source` 默认值与文档/契约快照需另议）；需用户决策与 ADR，不在本轮改动范围。

## 7. 仍未解决/需要下一轮的问题

1. `index_zh_hist_min_em` 的 `_index_code_id_map()` 在真实网络下返回多少页、9 个目标代码是否全部在 map、各 `f13` 市场码及最终 `secid` 是什么；是否触发东财 push2 限流（2026-10-30 注释仅历史样本）。
2. 9 指数 `period="60"` 是否 9/9 有行、每交易日是否恰 4 根 `10:30/11:30/14:00/15:00`、`时间` 原始格式、`fqt=1` 与不复权差异、60m 最早可返回日期是否覆盖 `20260101`。
3. `volume`/`amount` 实际单位（文档称手/元；Sina 未标）与 `index_daily`（股/万元）的换算和对拍容差。
4. 新浪 `stock_zh_a_hist_min_sina` 是否 9/9 支持 `period="60"`、是否被 `datalen=1970` 截断、指数 `volume/amount` 单位、是否真正不复权。
5. 20:30 批次当日 60m 数据是否已齐（盘中/盘后时序验证，超出历史只读探针）及长期限流/稳定性；这些需另行授权与更长时间观察。
