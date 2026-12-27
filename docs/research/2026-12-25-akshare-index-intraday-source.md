# 2026-12-25 AKShare 指数日内分时/分笔源的一手来源研究（#431 Spec 步骤 2 / #438 后续 research）

- 研究日期/抓取时间：2026-12-26 07:18–07:35 +08:00（UTC 2026-12-25）；文件名沿用任务指定的 2026-12-25。
- 分支/基线：`research/akshare-index-intraday-source`（基于 `2d92a27`）。
- 问题：#431 Spec 的指数 60 分钟线原 baostock 源不可用（baostock 不提供指数分钟线）。用户提出两步方案：**（1）历史指数分钟 kline（新浪）**；（2）**日内分时数据-新浪 OR 分笔数据-腾讯**，用于让 `close` 获取复盘日 1 日的指数分时数据。前序研究 `docs/research/2026-12-25-akshare-index-minute-source.md` 已给出 AKShare 候选；主 agent 已完成授权 B1 只读探针（`stock_zh_a_hist_min_sina(symbol="sh000001", period="60", adjust="")` 1 次请求成功，1970 行，覆盖 20241216 14:00–20261225 15:00，20261224 4 根标准时刻，`volume`=股/`amount`=元、与 `index_daily` 对拍通过，B1 报告由主 agent 另提交）。本轮只做步骤 2 候选及对照接口的公开资料/源码研究。
- 边界声明：**本轮未发起任何真实行情 API 请求**（未调用 AKShare 任何接口，未请求新浪、腾讯、东财的行情端点；只读取本地安装包源码、GitHub `main` 源码/文档、AKShare 官方文档静态 HTML、公开 issue 与 changelog）。未安装/升级包；未改产品代码/DDL/ADR/Spec/业务库；B1 结论仅引用任务给定结果，不重复执行也不是本轮独立获得。
- 本地参考环境：工作树 `.venv` 已安装 `akshare==1.20.94`。GitHub `akfamily/akshare` `main` 在 2026-12-25 的提交 `444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e`（2026-12-25T15:58:27Z）；`stock_intraday_sina.py`、`stock_zh_a_tick_tx.py`、`stock_intraday_em.py` 与本地安装包逐字节一致（`diff` 为空），`stock_zh_a_sina.py` 的 `stock_zh_a_hist_min_sina` 函数体与本地一致（同文件前部 ETF 复权辅助函数有差异，不影响该函数）。下文源码链接/行号以该提交为准。

## 0. 结论先行

- **步骤 2 的两个候选都不能单独满足 `index_minute60` 的完整 OHLCV 事实要求，也不能替代步骤 1；若 `close` 20:30 时步骤 1 已含当日 4 根，则不必引入步骤 2。**
  - `stock_intraday_sina`（文档小节「日内分时数据-新浪」，`#stock-intraday-sina`）：文档定义为**带市场标识的股票代码**、**只能获取近期**、**仅返回大单（成交量≥400手）**；源码只透传 `symbol`、无指数分支；返回 7 列（`symbol/name/ticktime/price/volume/prev_price/kind`），`volume` 单位股，**没有 `amount` 列**；请求数为 `1 + ceil(count/60)`（文档示例 2212 行≈38 次 HTTP）；文档自身示例出现 18900–26200 股（189–262 手）行，与「≥400手」表述自相矛盾；与同 `sz000001` 的腾讯分笔示例（2212 行 vs 4679 行，开盘价量一致）对比表明它是**过滤后的子集，不是全量分笔**。→ 即使指数可返回，也无法还原完整 60m 的 `volume`/`high`/`low`/`amount`；**指数支持无证据、低可能、待验证，不建议优先探测**。
  - `stock_zh_a_tick_tx`（文档小节「分笔数据-腾讯」，`#stock-zh-a-tick-tx`）：文档定义为**指定股票最近一个交易日的全部分笔成交数据**，无日期参数；源码经**明文 HTTP** `stock.gtimg.cn` 从 `p=0` 翻页到空文本，字段 `成交时间/成交价格/价格变动/成交量/成交金额/性质`；单位可由文档示例算术证实为**手/元**（`4159 × 100 × 11.76 = 4,890,984`，与新浪示例 `415900` 股对应）；代码无分页上限、无节流、无重试、无重复页保护；上游历史回复（issue #4401）称「数据源只提供这些」（回应沪深 A 股无京 A）。**指数 `sh000001`/`sh000300` 支持无文档证据、待验证、高风险**。若将来实测指数可用，理论上可聚合出 4 根 60m（按时刻分桶、15:00 收盘计入末根、剔除 >15:00 盘后记录、Σ量×100 得股、Σ额÷10000 得万元），但仅能用于「最近交易日」当日，**不能补历史、不能自证交易日**；是步骤 2 中与 60m 结构最接近但仍依赖未验证前提的候选。
  - `stock_intraday_em`（文档小节「日内分时数据-东财」，`#stock-intraday-em`）：源码 `market_code = 1 if symbol.startswith("6") else 0`，没有指数字典（`000001` → `0.000001` 是深市股票，不是上证指数）；只返回最近交易日分时、含盘前、手数单位、无成交额。→ **不能用于指数，排除**。
  - `stock_zh_a_hist_min_sina(period="1")`（文档小节「分时数据-新浪」，`#stock-zh-a-hist-min-sina`，与步骤 1 是**同一函数/同一端点**，仅 `scale=1` vs `60`）：文档明确支持「沪深京 A 股股票或者指数」、1 分钟 1970 根≈8 个交易日、输出 7 列含 `amount`；比「日内分时数据-新浪/分笔数据-腾讯」更现实，可作为**同源兜底**（1 次请求/指数、有完整价量额可聚合成 4 根），但其「20:30 是否含当日 241 根」与步骤 1 的 60m 一样**文档无承诺、待验证**，且二者同端点，不太可能出现一个含当日而另一个不含当日。**请区分：用户所说的「日内分时数据-新浪」是 `stock_intraday_sina`（大单明细 `CN_Bill`）；`stock_zh_a_hist_min_sina` 在文档里叫「分时数据-新浪」（`CN_MarketDataService.getKLineData`）**。
- **职责边界（建议）**：步骤 1（`stock_zh_a_hist_min_sina(period="60")`）是唯一拟纳入 `index_minute60` 的事实源候选（历史+每日滚动 1970 根，B1 已过 sh000001）；步骤 2 只用于「验证/兜底当天」且须先证明指数支持+全量完整性。20:30 优先用步骤 1 的单次 `period="60"` 请求验证当日 4 根是否已含；如不含，先在同端点测 `period="1"` 聚合成 4 根；再才考虑 `stock_zh_a_tick_tx` 单页预检；`stock_intraday_sina` 因「大单子集 + 无 amount + 高请求数」列最后。**不要在本轮把这几个接口写进 Spec/DDL/ADR**；Spec/ADR 0036 的「上游当日 60m 20:00 才齐」（baostock 事实）、复用 baostock 租约、`source` 默认 `'baostock'` 都需另开纠偏/决策（T11–T13 仍不得启动）。

## 1. 一手来源与抓取条件

| 来源 | URL / 定位 | 方式与时间 | 用途 |
| --- | --- | --- | --- |
| AKShare 官方文档（A 股行情页） | `https://akshare.akfamily.xyz/data/stock/stock_quote.html#stock-intraday-sina`、`#stock-zh-a-tick-tx`、`#stock-intraday-em`、`#stock-zh-a-hist-min-sina` | `curl -sL` 抓静态 HTML（约 493 KB），2026-12-26 07:18–07:22 +08:00 | 核对四个小节标题、限量、输入输出原文 |
| AKShare 文档源 Markdown（GitHub main） | `https://raw.githubusercontent.com/akfamily/akshare/main/docs/data/stock/stock_quote.md`，章节 L1872–1929（分时数据-新浪）、L2072–2124（日内-东财）、L2125–2181（日内-新浪）、L2182–2236（分笔-腾讯） | raw 读取，2026-12-26 07:20 +08:00 | 与 HTML 原文交叉核对、给出可复核行号 |
| AKShare 源码（GitHub main 一手） | 提交 `444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e` 下 `akshare/stock/quote/stock_intraday_sina.py`、`stock_zh_a_tick_tx.py`、`stock_intraday_em.py`、`stock_zh_a_sina.py` | raw 读取并 `diff`，2026-12-26 07:20–07:28 +08:00 | 上游端点、参数、分页、字段、单位、失败行为 |
| AKShare 安装包（本地） | `.venv/.../site-packages/akshare==1.20.94` 同四个文件及 `akshare/utils/http.py`、`akshare/utils/context.py` | 本地读取，2026-12-26 07:18–07:28 +08:00 | 行号、HTTP 超时/重试核对；与 main 对比一致 |
| AKShare 公开 issue / changelog | GitHub `akfamily/akshare` issues #4401、#1488、#4961、#6043；`docs/changelog.md`（1.20.44 / 1.20.47 / 1.20.51 / 1.20.78 条目） | GitHub API/raw 读取，2026-12-26 07:28–07:35 +08:00 | 指数/股票覆盖、日期/分页/失败的历史证据 |
| 前序研究与 B1 探针 | `docs/research/2026-12-25-akshare-index-minute-source.md`；主 agent 授权 B1 结果（报告待主 agent 提交） | 本地读取 + 任务给定 | 步骤 1 基线；不重复执行 B1 |

> 注：页面锚点在 HTML 中分别为 `id="stock-intraday-sina"`、`id="stock-zh-a-tick-tx"`、`id="stock-intraday-em"`、`id="stock-zh-a-hist-min-sina"`；文档抓取只访问了文档站与 GitHub，没有访问行情域名。

## 2. 官方文档原文摘录

### 2.1 日内分时数据-新浪（`stock_intraday_sina`）

- 接口：`stock_intraday_sina`；目标地址：`https://vip.stock.finance.sina.com.cn/quotes_service/view/cn_bill.php?symbol=sz000001`；描述：「新浪财经-日内分时数据」。
- **限量原文**：「单次返回指定交易日的分时数据；**只能获取近期的数据**，此处**仅返回大单数据（成交量大于等于：400手）**」。
- 输入：`symbol`：`symbol="sz000001"；带市场标识的股票代码`；`date`：`date="20261113"；交易日`。
- 输出：`symbol`、`name`、`ticktime`、`price`、`volume`（**注意单位：股**）、`prev_price`、`kind`（原文「D 表示卖盘，表示 是买盘」，漏写 U 的释义，示例出现 D/U）。
- 示例：`symbol="sz000001", date="20261113"` 返回 **2212 rows x 7 columns**，时间 `09:25:00`–`15:00:00`，首行 `volume=415900`（股）、末行 `volume=1388100`；尾部含 `26200`、`20500`、`18900` 股行（分别约 262/205/189 手，**低于文档所称 400 手**）。
- 文档未说明可查「近期」的精确天数/起止；无指数示例，也未声明支持指数。

### 2.2 分笔数据-腾讯（`stock_zh_a_tick_tx`）

- 接口：`stock_zh_a_tick_tx`；目标地址：`https://gu.qq.com/sz300494/gp/detail`；描述：「腾讯财经-指定股票最近一个交易日的分笔成交数据」。
- **限量原文**：「单次返回指定股票最近一个交易日的全部分笔数据」。
- 输入：`symbol`：`symbol="sz000001"；股票代码`（**无日期参数**）。
- 输出：`成交时间`、`成交价格`、`价格变动`、`成交量`、`成交金额`、`性质`（文档未标单位）。
- 示例：`symbol="sz000001"` 返回 **4679 rows x 6 columns**，时间 `09:25:00`–`15:15:00`（股票含 15:05–15:15 盘后记录）；首行 `09:25:00 11.76 -0.02 4159 4890984 卖盘`，与新浪示例首行 `09:25:00 11.76 volume=415900`（股）及开盘后续多笔时间/价格一一对应，可静态核验两示例为同一交易日同一股票。

### 2.3 日内分时数据-东财（`stock_intraday_em`）

- 接口：`stock_intraday_em`；描述：「东方财富-分时数据」；限量：「单次返回指定**股票**最近一个交易日的分时数据，包含盘前数据」。
- 输入：`symbol`：`symbol="000001"；股票代码`（无日期、无市场标识）；输出：`时间`、`成交价`、`手数`、`买卖盘性质`。
- 示例：`symbol="000001"` 返回 4401 行，`09:15:00`（盘前）–`15:00:00`，无价量额字段；未声明支持指数。

### 2.4 分时数据-新浪（`stock_zh_a_hist_min_sina`，对照 `period="1"`）

- 描述：「新浪财经-沪深京 A 股**股票或者指数**的分时数据，目前可以获取 1, 5, 15, 30, 60 分钟的数据频率，可以指定是否复权」；限量：「单次返回指定股票或指数的指定频率的最近交易日的历史分时行情数据；**注意调用频率**」。
- 输入：`symbol`（示例 `sh000300`）、`period`（1/5/15/30/60）、`adjust`（默认空=不复权）；输出：`day, open, high, low, close, volume, amount`。
- 示例：`symbol="sh600751", period="1", adjust="qfq"` 返回 1970 行，覆盖 `2026-02-05 13:53:00`–`2026-02-25 15:00:00`（1 分钟 1970 根≈8 个交易日）；`period="60"` 同样受 `datalen=1970` 上限约束（约 492 个交易日）。

## 3. AKShare 源码与上游端点证据

### 3.1 `stock_intraday_sina`（`CN_Bill` 大单明细）

文件：`akshare/stock/quote/stock_intraday_sina.py`（`444d5b03...` 下 L17–L63，本地 1.20.94 同）：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_intraday_sina.py#L17-L63`

- docstring L20–L29：`symbol: 股票代码`、`date: 交易日`；默认 `symbol="sz000001", date="20240321"`；docstring 目标页为 `cn_bill.php?symbol=sz000001`。
- **请求流程**：
  1. L30–L41、L47–L48：GET `https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_Bill.GetBillListCount`，params：`symbol`、`num=60`、`page=1`、`sort=ticktime`、`asc=0`、`volume=0`、`amount=0`、`type=0`、`day=YYYY-MM-DD`（由 `date` 的 `YYYYMMDD` 拼 hyphen 得到）。
  2. L49：`total_page = math.ceil(int(data_json) / 60)`；`data_json` 必须是数字字符串/整数；若上游返回空数组/HTML 会抛异常（issue #4961 记录过返回空数组、疑似反爬，维护者回复测试正常）。
  3. L50–L58：GET `.../CN_Bill.GetBillList` 同 params，`page` 从 1 到 `total_page` 逐页抓，每页 60 条，无 sleep/无重试；**请求数 = 1 + ceil(count/60)**（文档示例 2212 行 → 38 次）。
- 请求头 L42–L46：`Referer: https://vip.stock.finance.sina.com.cn/quotes_service/view/cn_bill.php?symbol={symbol}` + 固定 UA；请求头异常时历史上曾失败（#4961 返回空数组、#5724 指出 UA/头部问题），源码因此固定携带 Referer + UA。
- 返回处理 L59–L62：按 `ticktime` 排序；`price/volume/prev_price` 转 numeric；列取自上游 JSON 字段，文档列为 `symbol,name,ticktime,price,volume,prev_price,kind`，**无 `amount`**。空响应时 L59 `sort_values(by=["ticktime"])` 会 `KeyError`（#6043 用户传入无市场前缀 `symbol="600171"` / 无数据日期时复现）。
- 参数语义：`volume=0/amount=0/type=0` 由 AKShare 固定传入；文档声称「仅大单 ≥400 手」但文档示例尾部有 189/205/262 手行，**过滤阈值与是否需要 `type` 其它值完全未证实**；无论如何，示例 2212 行与腾讯全量 4679 行（同股同日）的差异证明它只是子集。
- 指数支持：源码**没有任何指数分支或白名单**，只是字符串拼 `symbol` 和 Referer；上游 `cn_bill.php` 是新浪个股「成交明细（大单）」页面，文档明确「带市场标识的股票代码」；**无指数支持证据**（待验证，低可能）。`sh000001` 是否会在 `CN_Bill.GetBillListCount` 返回 0/报错/空数组未知。
- 日期窗口：文档仅「只能获取近期的数据」；changelog 1.20.51 记载过文档示例日期过期被换新（`date="20261113"`），说明旧日期会查不到；无精确可查天数。

### 3.2 `stock_zh_a_tick_tx`（腾讯 li tick/分笔）

文件：`akshare/stock/quote/stock_zh_a_tick_tx.py`（`444d5b03...` 下 L19–L85，本地同）：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_zh_a_tick_tx.py#L19-L85`

- 文件头注释 L3–L8：「Date: 2026/12/12 15:00」「Desc: 腾讯-股票-实时行情-成交明细」「**成交明细-每个交易日 16:00 提供当日数据**」「港股报价延时 15 分钟」（L7 为股票/港股语境；指数未提及）。docstring L19–L27：「腾讯财经-历史分笔数据」、`symbol: 股票代码`、目标页 `https://gu.qq.com/sz300494/gp/detail`。
- 上游端点 L28：`http://stock.gtimg.cn/data/index.php`（**明文 HTTP**；changelog 1.20.47 也记录 `stock_zh_a_tick_tx_js` 经明文 HTTP 取数、曾用 `eval` 解析，已改 `ast.literal_eval`）。
- **翻页方式** L30–L56：`params={appn: "detail", action: "data", c: symbol, p: page}`，`page` 从 0 起；每次 `http.get(url, params)` + `raise_for_status()`；`text_data = r.text.strip()`；**空文本才 break**（L42–L45，1.20.78 修复；此前任何异常都被当最后一页）；非空则 `ast.literal_eval` 取 `payload[1]`，按 `"|"` 切记录、按 `"/"` 拆列（L47–L55）。**没有总页数/上限/节流/重试，也没有「返回同一页」防死循环保护**；每页 HTTP 请求次数=1，总请求数=实际页数+终止空页（页大小与页数文档/源码均未给出，须探针测量并封顶）。
- 字段与单位 L57–L84：`iloc[:,1:]` 丢弃记录内序号列，列名 `成交时间`（HH:MM:SS，**无日期/无 symbol**）、`成交价格`（float）、`价格变动`（float）、`成交量`（int）、`成交金额`（int）、`性质`（`S/B/M`→`卖盘/买盘/中性盘`）。由文档示例算术：`09:25:00 成交量 4159`（手）对应新浪 `volume 415900`（股），且 `4159 × 100 × 11.76 = 4,890,984` 精确等于 `成交金额` 示例值 → **成交量=手、成交金额=元**（静态证据，非 live）。
- 时间覆盖：示例含 `09:25:00` 集合竞价、`09:30:00`–`15:00:00` 连续竞价、`15:12:00`–`15:15:00` 盘后（股票）；指数无盘后交易，若返回数据需剔除/确认是否存在 >15:00 记录。
- 指数支持：文档只说「股票代码」；维护者 2024 年对「为什么没有京 A 历史分笔」回复「**数据源只提供这些**」（issue #4401），表明源为沪深 A 股口径；源码对 `symbol` 无任何校验/分支，`c=sh000001` 完全取决于上游；**指数支持无证据、待验证、高风险**。历史 issue #1488（2021）记录用户尝试以 `trade_date` 取任意日期均无数据；当前源码已无日期入参，只能取「最近一个交易日」；若用于当日复盘，只能在交易日 T 的 16:00 之后到下一交易日之前取得 T 的分笔（具体边界未验证）。
- 失败特征：解析失败抛 `DataParsingError`；网络/HTTP 错误照常抛出；无数据返回空 DataFrame（无列）；中途失败不再返回残缺数据（1.20.78）。若上游返回 HTML 错误页也会抛 `DataParsingError`。

### 3.3 `stock_intraday_em`（东财分时，指数不适用）

文件：`akshare/stock/quote/stock_intraday_em.py`（`444d5b03...` 下 L30–L71，本地同）：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_intraday_em.py#L30-L71`

- L39：`market_code = 1 if symbol.startswith("6") else 0`；L40：`https://70.push2.eastmoney.com/api/qt/stock/details/sse`；L41–L50：`fields1=f1..f4`、`fields2=f51..f55`、`mpi=2000`、`fltt=2`、`pos=-0`、`secid=f"{market_code}.{symbol}"`、`fields2` 对应时间/成交价/手数/-/买卖盘性质；L54–L62 读取 SSE 流后 **break（只取首个事件）**；L64–L70 列名 `时间/成交价/手数/买卖盘性质`，`手数` 单位手，**无成交金额**。
- 对指数 `000001`（上证指数）会拼成 `0.000001`（深市平安银行），`000300` 拼成 `0.000300`，`sh000001` 无处理；无指数分支。文档描述也明确是「股票」。→ **排除**。
- 依赖 `http.get(..., stream=True)` 无重试，超时沿用默认 `(10,60)`；SSE 首事件若被截断不会二次读取（源码直接 break）。

### 3.4 `stock_zh_a_hist_min_sina`（`period="1"` 对照步骤 1）

文件：`akshare/stock/quote/stock_zh_a_sina.py`（`444d5b03...` 下 L467–L545；函数体与本地 1.20.94 逐字节一致）：
`https://github.com/akfamily/akshare/blob/444d5b03de80c4c5d8f73b5bf6d973ad1906ef7e/akshare/stock/quote/stock_zh_a_sina.py#L467-L545`

- L482–L490：GET `https://quotes.sina.cn/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData`，params：`symbol`、`scale=period`、`ma=no`、`datalen=1970`；无 `start_date/end_date`；L497–L506 失败时用带时间戳备用 URL 再请求一次。
- L493–L512：解析 JSONP，取前 7 列；空数据告警返回空 DataFrame；`adjust == ""` 直接返回不复权原始数据（不触发日线请求；指数应使用 `adjust=""`，否则会走 L518 日线复权并因指数无复权数据告警回退）。
- 输出列：`day, open, high, low, close, volume, amount`（L543）。`period="1"` 与 `period="60"` 唯一差异是 `scale` 参数与返回根数含义：`scale=1` 1970 根≈8 交易日（每日约 241 根），`scale=60` 1970 根≈492 交易日（每日约 4 根）；**同端点同源**，因此更新时点/限流/指数覆盖证据共享。
- B1 已确认 `period="60"`：1 次请求成功、1970 行、4 根标准时刻、`volume` 股/`amount` 元、与 `index_daily` 对拍通过（报告由主 agent 提交）；`period="1"` 的单位/时刻/当日可得性尚未实测。

### 3.5 共用 HTTP 行为与限流

- `akshare/utils/context.py` L10：`DEFAULT_TIMEOUT = (10, 60)`（连接 10s/读取 60s）；`akshare/utils/http.py` L128–L138 `get` 直接 `requests.get`，**不重试、不节流**；`request_with_retry`（L186 起）只被部分接口使用，上述四个接口都未使用。
- `akshare/utils/http.py` L26–L35 的限流注释只针对东方财富 `push2` 系（2026-10-30 样本：约 5 页被封、首次约 5 分钟恢复、反复触发可能 40 分钟以上）；本研究的东财 `stock_intraday_em` 走 `70.push2` SSE，`stock_intraday_sina`/`stock_zh_a_hist_min_sina` 走新浪 `vip.stock.finance.sina.com.cn`/`quotes.sina.cn`，`stock_zh_a_tick_tx` 走腾讯 `stock.gtimg.cn`。**没有任何官方 TPS/最小间隔/SLA 数字**；`stock_zh_a_hist_min_sina` 文档只写「注意调用频率」，同库指数日线注释称大量抓取容易封 IP（前序报告 §3.2 已引），均为保守风险提示、不能外推长期可用性。

## 4. 字段/单位/日期/分页/限流/指数支持对照

| 接口（文档小节） | 上游端点 | 日期参数/窗口 | 字段与单位 | 分页与请求数 | 指数支持证据状态 | 20:30 当日/历史能力（公开资料） |
| --- | --- | --- | --- | --- | --- | --- |
| `stock_zh_a_hist_min_sina`（分时数据-新浪，`period="60"` / `"1"`） | `quotes.sina.cn/.../CN_MarketDataService.getKLineData`，`scale=period,datalen=1970` | 无日期入参；仅最近 1970 根滚动窗口（60m≈492 交易日，1m≈8 交易日） | `day,open,high,low,close,volume,amount`；B1 实测 60m `volume` 股/`amount` 元 | 每次调用 1 次 GET（失败时 1 次备用 URL）；无翻页 | **文档明确支持股票或指数**，示例 `sh000300`；B1 已过 `sh000001`（9 代码覆盖待测） | 历史 60m B1 已过；**20:30 当日 4 根是否已含待验证**（1m 241 根同待验证） |
| `stock_intraday_sina`（**日内分时数据-新浪**） | `vip.stock.finance.sina.com.cn/.../CN_Bill.GetBillListCount` + `CN_Bill.GetBillList` | `date=YYYYMMDD`→`day=YYYY-MM-DD`；文档「只能获取近期」，精确窗口未知 | `symbol,name,ticktime,price,volume(股),prev_price,kind`；**无 amount** | 1 次 count + `ceil(count/60)` 页（示例 2212 行≈38 次）；无节流 | 文档「带市场标识的股票代码」，源码只透传；**无指数证据（低可能）** | 历史上限「近期」未知；20:30 当日未承诺；**大单子集无法还原完整 60m** |
| `stock_zh_a_tick_tx`（**分笔数据-腾讯**） | `http://stock.gtimg.cn/data/index.php?appn=detail&action=data&c=<sym>&p=<n>`（明文 HTTP） | **无日期参数**；仅最近一个交易日（源码注释：交易日 16:00 提供当日数据） | `成交时间,成交价格,价格变动,成交量(手),成交金额(元),性质`；无日期/代码列 | 从 p=0 循环到空文本；页大小/页数未知、无上限、无节流/重试 | 文档「股票代码」；issue #4401 维护者称源只提供沪深 A 股；**无指数证据（高风险）** | 只可能取 T 当日（16:00 后～次日）；无历史回补；若指数支持可聚合 4 根但未验证 |
| `stock_intraday_em`（日内分时数据-东财） | `70.push2.eastmoney.com/api/qt/stock/details/sse` | 无日期参数；最近一个交易日，含盘前 09:15 起 | `时间,成交价,手数(手),买卖盘性质`；无 amount | 1 次 SSE（只取首事件） | 源码 `market_code=1 if starts"6" else 0`；**无指数映射，指数错配** | 不可用于指数 |
| （步骤 1 基线）B1 结果 | `stock_zh_a_hist_min_sina(period="60", adjust="")` | 1970 根滚动，覆盖 20241216 14:00–20261225 15:00 | 同函数；4 根标准时刻；股/元→万元需 ÷10000 | 1 次请求/指数 | `sh000001` 已实测；其余 8 代码待测 | 历史已过；20:30 当日仍待定时探针 |

补充：`stock_zh_a_hist_min_sina(period="60")` 的 1970 根是滚动窗口，`20260101` 起点目前覆盖（约 240 交易日×4≈960 根）但未来会滑出；无法按 `start_date/end_date` 拉更早历史，必须落库固化。`index_minute60` 要求的 `bar_time` 17 位原串（`YYYYMMDDHHMMSSsss`）与 Sina 返回的 `day`（`YYYY-MM-DD HH:MM:SS` 形态）之间需要适配层映射，B1 报告/downstream 仍需核对原始 `day` 字符串格式（前序研究 §4 已列为待验证）。

## 5. 与 `close` 复盘日 20:30 需求的分工与可行性判断

### 5.1 需求约束（来自 Spec #431 §3.4/§4.3、ADR 0036）

- `index_minute60`：9 大指数、不复权、`20260101` 起窗口；每交易日恒 4 根标准收盘时刻 `10:30/11:30/14:00/15:00`（指数无停牌豁免）；`volume` 股、`amount` 万元；`bar_time` 17 位原串；与 `index_daily` 对拍（首根 open/末根 close 0 差，Σ4 volume/amount 容差相对 0.1% + 绝对 1 手，工程阈值待验证）。
- `close` 在 20:30 批跑，指数层是**非核心 section**：失败只记 `data_gaps`，不进核心中止线。当前 Spec/ADR 0036 写的是 baostock 的上游「20:00 才齐」与租约复用；baostock 已证不提供指数分钟线，这些表述需要 Spec 纠偏；本轮不改。
- 需要的是「复盘日 T 当日」4 根 60m（或可由 T 当日完整 1 分钟/分笔聚合出），且须可换到股/万元、不复权、能自证交易日、失败不静默降级；AKShare 只是第三方网页接口封装，无官方 SLA/配额承诺。

### 5.2 分工判断

- **步骤 1 优先承担历史与每日主取数**：`stock_zh_a_hist_min_sina(period="60", adjust="")` B1 已过 sh000001 历史/4 根/单位/对拍；每指数每次 1 个 HTTP 请求、无翻页；`datalen=1970` 覆盖当前 `20260101` 起窗口。**未知点只有 20:30 当日是否已含 T 的 4 根**（及 9 码覆盖、长期限流）。如果 20:30 已含 T，则 `close` 只需 9 次请求（或复用同日一次结果），**步骤 2 无需引入**。
- **步骤 2 仅在步骤 1 20:30 不含 T 时才有意义**；且需要先解决「指数支持 + 全量 + 当日可得」三项：
  - `stock_intraday_sina`：**不适合**承担 `index_minute60`。原因是文档只给股票、仅大单子集、无 `amount`、单次 1+ceil(count/60) 请求（文档示例 38 次）、日期仅近期；即便指数能返回，也无法算完整 OHLCV/amount。最多可作为「大单/资金特征」的后续可选研究，不属于本 Spec。
  - `stock_zh_a_tick_tx`：**结构上最接近（若有指数且完整）**：全量分笔可聚合出完整 4 根 OHLCV/量额，16:00 提供当日数据早于 20:30；但**指数无证据、无日期（只能当日）、明文 HTTP、页数/页大小/限流未知、无重复页保护**，只适合当「当日兜底/交叉验证」，不适合作为历史或唯一事实源；在探针证明指数支持+完整性前不得依赖。
  - `stock_intraday_em`：**不支持指数**（映射错误），排除。
  - `stock_zh_a_hist_min_sina(period="1")`：**同源兜底优先于 tick_tx**：文档支持指数、1 次请求、完整价量额、可聚合 4 根；若 60m 在 20:30 不含 T，先看 1m 是否含 T 的约 241 根。但同一上游端点，若 60m 尚未更新，1m 也大概率同样不含 T（待验证，不能推断）；若可用，单位/时刻/聚合边界仍需与 `index_daily` 对拍。
- **日期/交易日自证风险**：`stock_intraday_sina` 与 `stock_zh_a_tick_tx` 的返回行只有 `HH:MM:SS`，不含日期；`trade_date` 只能由调用日/请求参数推断（停牌/周末/节假日边界未验证），而 `index_minute60.trade_date` 要由 `bar_time` 前 8 位派生。使用它们引入「日期归因」新风险。
- **不可静默替换/接入**：AKShare 无 baostock 式租约与 45k/50k 日预算；若采纳，需另立 ADR 决定 `source` 值（现 Spec `source` 默认 `'baostock'`）、请求节奏/熔断（保守起点可参考前序研究 §6.2 的串行 ≥3 秒、连续 3 次失败停止，属于未验证工程假设）、是否允许第三方网页源；未获授权前不写 Spec/DDL/承诺长期可用性。

### 5.3 逐要求对照（公开资料结论；实测项标「待验证」）

| 需求/约束 | `stock_zh_a_hist_min_sina(60m)`（步骤 1） | `stock_zh_a_hist_min_sina(1m)`（同源兜底） | `stock_zh_a_tick_tx`（分笔-腾讯） | `stock_intraday_sina`（日内-新浪） |
| --- | --- | --- | --- | --- |
| 指数支持 | 文档明确「股票或指数」，B1 `sh000001` 实测通过（其余 8 码待测） | 同函数/同文档，指数实测待验证 | 文档只称股票；issue #4401 称源为沪深 A 股；指数**待验证（高风险）** | 文档只称带市场标识股票；指数**待验证（低可能）** |
| 历史/日期范围 | 1970 根≈492 交易日；B1 覆盖 20241216 14:00–20261225 15:00；无日期入参、滚动窗口 | 1970 根≈8 交易日；同上无日期入参 | **无日期入参**，仅最近交易日（16:00 后当日） | `date` 入参，但文档仅「近期」；天数/边界未验证 |
| 完整 OHLCV/amount | 有 `open/high/low/close/volume/amount` | 有（可聚合成 4 根） | 若指数返回全量分笔则可聚合 | 仅大单子集、**无 `amount`** → 不可完整还原 |
| 单位换算 | B1：股/元；适配层 amount ÷10000→万元 | 同端点，待测（预期同 60m） | 手/元（示例算术证实）；×100→股、÷10000→万元 | 股；无 amount |
| 不复权 | `adjust=""` 原始不复权；指数无复权 | 同左 | 原始成交价（无复权概念） | 原始成交价 |
| 4 根标准时刻 | B1 20261224 为 4 根标准时刻 | 待验证（需按边界聚合） | 待验证（需按边界聚合、剔除 >15:00 盘后） | 无法（子集缺失） |
| 20:30 当日可得 | 历史/次日早可得已见 B1；**20:30 当日待定时探针** | 与 60m 同端点，**待验证** | 源码注释称 16:00 提供当日数据（股票）；指数未证 | 未承诺；`date=当日` 待测 |
| 请求量/分页 | 1 次/指数/调用（9 指数 9 次） | 1 次/指数/调用 | 1 次/页到空文本；页大小/页数未给、无上限 | `1+ceil(count/60)`；文档示例 2212 行≈38 次/股 |
| 失败/限流 | 默认 `(10,60)` 超时、不重试、无节流；文档仅「注意调用频率」 | 失败有 1 次备用 URL 重试；其余同左 | 明文 HTTP；空文本才停；无重试/节流/页数上限/重复页保护 | Referer+UA；空响应 `KeyError`；无重试/节流 |
| 日期自证 | `day` 含完整时间戳，可派生 `trade_date` | 同左 | 仅 `HH:MM:SS`、无日期 → 不能自证 | 仅 `ticktime`、无日期（依赖 `date` 入参） |
| 结论 | **唯一主候选**（待 20:30/8 码/长期限流验证） | **同源兜底首选** | 仅当日兜底备选（指数未证） | 不适合 `index_minute60` |

> 四个接口均为第三方网页公开接口封装，无官方 SLA、配额或长期稳定性承诺；表中所有「已证实」仅指文档/源码/示例静态证据或明确标注的 B1 单次实测。

## 6. 下一轮最小只读探针方案（**未执行，需用户另行授权**）

- 通用前置：记录授权端点/样本/日期/请求上限；**串行**、相邻请求 ≥3 s（保守、未验证无官方最小值）、连续 3 次连接级失败立即停止；只读输出到脱敏工件（状态码、URL 参数、行数、首尾行、字段、单位算术、时刻、请求计数），不写业务库；无并发/无自动重试；不访问生产库。所有「指数支持」仅以实际探针为准。
- **阶段 0（最高优先，1 次 HTTP；决定是否需要步骤 2）**：在下一个 A 股交易日 T（当前本地 2026-12-26 周六，下一交易日 2026-12-28 周一）北京时间 **20:30 左右**，调用一次 `ak.stock_zh_a_hist_min_sina(symbol="sh000001", period="60", adjust="")`（1 次请求；与 B1 同接口但时点不同）。验收：返回最新 bar 的 `day` 是否等于 T 且恰有 4 根 `10:30/11:30/14:00/15:00`、末根收盘=15:00；与库内 `index_daily` T 的 open/close/volume/amount 对拍（若 T 的日线已产出另行确认，只读）；记录原始 `day` 形态与行数/最早日期。若 T 齐全→步骤 1 可直接满足 `close` 20:30，**无需步骤 2 探针**；若 T 缺失/只有部分 bar→进入阶段 1。
- **阶段 1（仅阶段 0 失败；1 次 HTTP，同端点兜底）**：同一时点调用 `ak.stock_zh_a_hist_min_sina(symbol="sh000001", period="1", adjust="")`（1 次请求）。验收：是否包含 T 的分钟序列（约 241 根或 240 根，记录起始/结束时刻与根数）；检查 `volume/amount` 单位；按边界 `[09:30,10:30]、(10:30,11:30]、(11:30,14:00]、(14:00,15:00]`（首根集合竞价归属需与步骤 1 的 4 根对比确认）聚合 4 根，与 `index_daily` T 的首开/末收/Σ量/Σ额对拍；若与步骤 1 `period="60"` 对同一历史日的 4 根一致，则说明 1m 可作同源兜底。
- **阶段 2（仅阶段 0、1 均失败；先做静态单请求预检，不自动翻页）**：
  - 2a `stock_zh_a_tick_tx` 指数支持预检：直接受控 GET `http://stock.gtimg.cn/data/index.php?appn=detail&action=data&c=sh000001&p=0`（1 次 HTTP；**不要直接调 AKShare 函数**，避免无上限翻页）。验收：HTTP 200、正文非空且可解析出记录；记录首/末时间、前几条的成交量/成交金额与手/元算术、是否存在 >15:00 盘后记录；若为空/HTML/解析失败→指数不支持，停止。若非空，再经单独批准做封顶翻页（总页数 ≤8，即 p=0..7 且含终止空页共 ≤9 次请求），按时间聚合成 4 根并与 `index_daily` T 对拍（Σ成交量×100 得股、Σ成交金额÷10000 得万元）；若到上限仍未遇空页→判为不完整/不可用，不记为通过；可选加测 `sh000300` 仅在 `sh000001` 通过后另批。
  - 2b `stock_intraday_sina` 指数支持计数预检：直接受控 GET `.../CN_Bill.GetBillListCount`，params 同源码（`symbol=sh000001`、`num=60`、`page=1`、`sort=ticktime`、`asc=0`、`volume=0`、`amount=0`、`type=0`、`day=T`）+ Referer/UA（1 次 HTTP；**不要直接调 AKShare 函数**，因为 count 后它会立刻拉全部页）。验收：JSON 数字是否 ≥0；0/异常/HTML→无数据/不支持，停止；>0 记录 count 与预计请求数 `1+ceil(count/60)`，仅在用户另批且上限 ≤10 页（不含 count）时翻页；即使有数据，需与 `index_daily` T 的成交量/步骤 1 的 4 根对照并检查是否仅大单/金额缺失→预计不能通过完整 OHLCV 门禁。
- **优先顺序**：阶段 0 → 阶段 1 → 2a → 2b。理由：阶段 0/1 各 1 次请求即可判定「步骤 2 是否必要」和「同源 1m 是否可兜底」；2a（腾讯分笔）结构最接近但指数支持最不确定且需页数；2b（新浪大单）文档已显示子集+无 amount+38 次量级请求，最不可能用于 `index_minute60`；`stock_intraday_em` 不做探针（源码静态已排除指数）。
- **建议授权上限**：首轮（阶段 0+1+2a 单页+2b count）**≤4 次真实 HTTP 请求**，全串行 ≥3 s，任一失败即停在当前阶段，不自动进入页循环；翻页作为第二轮另批：仅 2a 时 ≤9 次（p=0..7 + 可能终止空页 1），若再加 2b 翻页则 ≤11 次（count 1 + ≤10 页）并须再次向用户确认，前提是首轮预检非空；首轮 4 次与第二轮 2a 9 次合计建议单轮总上限 ≤13 次（2b 的 10 页另计）。若用户选择只授权阶段 0 定时探针，则最小为 1 次 HTTP。
- **待验证清单（逐条落工件，未通过前不改 `source`/Spec/DDL/不写库/不启动 T11–T13）**：
  1. 阶段 0：`stock_zh_a_hist_min_sina(period="60")` 20:30 是否含 T 的 4 根及与 `index_daily` T 对拍；原始 `day` 串形态/17 位映射。
  2. 阶段 1：`period="1"` 是否含 T 的完整分钟序列、根数/时刻、单位、4 根聚合与 `index_daily` 对拍、与 `period="60"` 同日 4 根是否一致。
  3. 步骤 2：`stock_zh_a_tick_tx` 对 `sh000001`/`sh000300` 是否返回数据、页大小/总页数、字段单位、盘后/集合竞价、数据完整性、重复页/无日期风险；`stock_intraday_sina` 对 `sh000001` 的 count、可查日期窗口、大单阈值矛盾、无 `amount`、请求数与是否仅子集。
  4. 步骤 1 其余 8 指数（`sz399001/sz399006/sh000300/sh000016/sh000905/sh000688/sh000852/sh000680`）的 `period="60"` 覆盖、4 根时刻、单位与 `index_daily` 对拍（前序报告 §5/§6.2 B2 仍未做）。
  5. 限流/长期稳定性：新浪/腾讯的最小间隔、连续失败/封禁、`stock_zh_a_hist_min_sina` 在 9 指数连续调用下的表现；本轮/前序只有单次样本，不得外推长期可用性或 TPS。
  6. Spec/ADR 纠偏与工程决策：`source` 非 `'baostock'` 值、`index_minute60` 数据源变更后 20:00 事实/租约预算/对拍口径、`bar_time` 格式适配、回补窗口滚动窗口滑出风险；均需另立决策/ADR，本轮不改任何产品文件。

## 7. 明确不支持/高风险与边界声明

- **已由公开文档/源码证实（非行情实测）**：四接口存在及所属文档小节；`stock_intraday_sina` 的 `CN_Bill` count+60 条翻页流程、7 列无 `amount`、Referer、日期仅「近期」、文档大单≥400手限制与示例矛盾；`stock_zh_a_tick_tx` 的明文 HTTP 端点、`p=0` 到空文本翻页、无日期参数、字段与手/元单位（由两文档示例算术）、16:00 当日数据注释、无页数上限/无重试；`stock_intraday_em` 的 `market_code` 不支持指数；`stock_zh_a_hist_min_sina` 的 `scale=period/datalen=1970` 与 `day` 输出 7 列、文档称支持指数；`http.get` 默认 `(10,60)` 且这些接口不重试。
- **待验证（必须探针）**：指数对两个步骤 2 候选的支持与返回内容；20:30 当日可得性（步骤 1 60m 与 1m）；9 指数覆盖；真实页数/限流/封禁；`stock_zh_a_tick_tx` 是否能完整覆盖指数当日且无重复页；单位在真实响应的再次确认（B1 已过 60m 历史）；日期/时刻边界。
- **不支持/排除**：`stock_intraday_em` 用于指数（映射错配）；`stock_intraday_sina` 作为完整 OHLCV 事实源（大单子集 + 无 amount，且指数无证据）；把未验证的 AKShare 接口直接写入生产契约或默认源；把未验证的限流/长期可用性写成已验证结论。
- **范围声明**：本轮只新增本文件（无产品代码/DDL/ADR/Spec/数据库改动）；未发起任何行情 API 请求；所有 URL/文件/行号均来自上述公开一手来源与本地安装包；B1 结论归主 agent 报告，本文件不复制其未提交原始数据。
