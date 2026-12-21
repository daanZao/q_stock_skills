# baostock 60 分钟线 / 周线：上游一手事实调研

日期：2026-12-21（本机系统日）。范围：`query_history_k_data_plus(frequency="60"/"w")` 的上游字段、
时间语义、历史深度、复权支持、分页/额度、官方限制。**只读**：本轮**未**调用 `login()` /
`query_history_k_data_plus` 或任何 baostock 数据接口（零协议动作、零额度消耗），只做了官方站点
静态文档与本地 `baostock 0.9.3` 源码的读取。

## 0. 证据来源与取证方式（可复核）

| 代号 | 来源 | 说明 |
| --- | --- | --- |
| `SRC` | `.venv/lib/python3.12/site-packages/baostock/` | 本机安装的客户端 `0.9.3`（`contants.py` 版本常量 `00.9.30`，`contants.py:9`） |
| `DOC` | `https://www.baostock.com/helpdocs/api/markdown/<file>.md`，**POST** + JSON body `{}` | 官方文档 markdown 的**真实内容端点**。GitHub/SPA 里能看到的 `/api/markdown/...` 是错的：路由是 `/helpdocs/api/markdown/...`，且必须 POST（GET 返回 SPA HTML）。菜单：`POST https://www.baostock.com/helpdocs/api/menu` 返回 33 篇文档与文件名。本轮把菜单里的 **33 篇文档全部抓取**并镜像在本目录上一级的 `bsdocs/`（关键篇：`home.md` `stockKData.md` `pythonAPI.md` `dataExplain.md` `modifyRecord.md` `indexData.md` `DailyUpdates.md` `valuationDaily.md` `baostock_error_codes.md`；其中 9 篇提及「分钟」） |
| `REPO` | 仓库 `docs/research/`、`docs/adr/`、`src/` | 既有实测与现有实现 |
| `XLSX` | `https://www.baostock.com/helpdocs/csv/history_A_stock_k_data.xlsx`（HTTP 200，已存 `hist.xlsx`） | 官方示例数据：**只有日线**（380 行 `sh.600000` 2024-04-01 起，14 列）。尝试 `history_A_stock_5mk_data.xlsx` / `..._week.xlsx` / `..._month.xlsx` 均 404 → 官方没有分钟/周线示例数据 |

标注约定：**已证实（一手·官方文档）** = 官方站点原文；**已证实（一手·源码）** = 客户端源码；
**推算** = 由已证实事实做的计算，含未验证参数；**待验证** = 无一手证据，必须最小真实探针。

---

## 1. 结论先行

1. **周线与日线历史同深度，且字段少一半**：官方「数据范围说明」写「日、周、月K线数据，时间范围：1990-12-19至今」（`DOC home.md:73`）；周线可用字段 = `date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg`（11 列），**没有** `preclose` / `tradestatus` / `isST` / 任何估值字段（`DOC stockKData.md:108,332`）。→ 已证实（一手·官方文档）。
2. **60 分钟线不是 2015 年起，是 2020-01-03 起**：官方「数据范围说明」原文「5、15、30、60分钟K线数据，时间范围（近5年）：**2020-01-03**至今」（`DOC home.md:74`）。指数**无**分钟线（`DOC home.md:83`、`indexData.md:21,79`）。分钟线字段 = `date,time,code,open,high,low,close,volume,amount,adjustflag`（10 列），**没有** `preclose`/`turn`/`tradestatus`/`pctChg`（`DOC stockKData.md:334`）。→ 已证实（一手·官方文档）。
3. **分钟线与周线都支持前后复权**：官方原文「adjustflag：复权类型，默认不复权：3；1：后复权；2：前复权。**已支持分钟线、日线、周线、月线前后复权**」（`DOC stockKData.md:179`）；客户端 demo 也用 `frequency="5", adjustflag="2"`（`SRC demo/demo_A_stock_5mk-data.py:14-16`）。→ 已证实（一手）。但「分钟线 qfq 是否就等于 `不复权 × foreAdjustFactor`」**待验证**（ADR 0021 的重锚前提）。
4. **周线的可获取时点受限**：官方原文「周线每周最后一个交易日才可以获取，月线每月最后一个交易日才可以获取」（`DOC stockKData.md:178`）。→ 已证实（一手·文档）。这意味着**当周未收周的周线取不到**，周线增量只能在周五盘后/周末跑；`date` 值本身落周几、半周如何取值 → **待验证**。
5. **分钟线 / 周线没有全市场批量接口**：官方「每日更新」只有 `query_daily_history_k_AStock` / `query_daily_history_k_ETF` / `query_daily_adjust_factor`（`DOC DailyUpdates.md:6-8,13,103,185`）。分钟/周线只能**逐票** `query_history_k_data_plus`。→ 已证实（一手·文档）。**这是额度模型的决定性约束**。
6. **分页语义直接决定额度**：`BAOSTOCK_PER_PAGE_COUNT = 2000`（`SRC common/contants.py:187`），`ResultData.next()` 在**满页**（`len(data) >= 2000` 且当前页行已消费完）时才自动再发一次协议请求（`SRC data/resultset.py:66-91`）；不足 2000 行不发（`:67-68`）；>2000 行（`query_daily_*` 的 per_page=20000）直接不发（`:70-72`）。→ 已证实（一手·源码）。**含义：`requests = ceil(rows/2000)`，当 rows 恰为 2000 的整数倍时多打 1 次空页请求。** 本仓库 `baostock_api.py:591-599` 的 `_will_fetch_page` 已按同一规则预判并在翻页前计费。
7. **分钟线与日线在「停牌/退市」的行存在性上完全相反**（做完整性判定必须按频率分治）：官方「数据格式说明」原文「对于**分钟线，停牌时没有数据**」「对于日线，停牌时有数据…换手率为空」「对于周线、月线，停牌时有数据…换手率为0」「退市前分钟线/日线/周线/月线都有数据；**退市后都没有数据**」（`DOC dataExplain.md:858,864-866`）。→ 已证实（一手·官方文档）。**分钟线缺行是常态，不能拿「日线有行」的完整性判据直接用。**
8. **官方文档里找不到「分钟线不提供复权」或「分钟线只有最近 N 年（滚动）」的措辞**：复权已明确支持（第 3 条）；深度写的是固定起点 `2020-01-03` + 「近5年」标签。「是否随时间滚动裁切旧分钟数据」「传更早 `start_date` 是报 `10004013` 还是静默空集」→ **未找到一手证据，待验证**。
9. **每天几根 60 分钟 bar、`time` 落在 bar 起点还是终点，官方一个字都没写**（只有格式 `YYYYMMDDHHMMSSsss`，`DOC stockKData.md:314`）→ **未找到一手证据，待验证（需最小真实探针）**。4 根/天（4 小时交易）只是常识推断，不要当结论。

---

## 2. 逐条证据

### 2.1 frequency 取值与字段集

`DOC stockKData.md:178`／`pythonAPI.md:293` 原文逐字：

> frequency：数据类型，默认为d，日k线；d=日k线、w=周、m=月、5=5分钟、15=15分钟、30=30分钟、60=60分钟k线数据，不区分大小写；指数没有分钟线数据；周线每周最后一个交易日才可以获取，月线每月最后一个交易日才可以获取。

官方「频率与可用字段对照表」（`DOC stockKData.md:325-335`，逐行原文）：

| frequency | date | time | code | open | high | low | close | preclose | volume | amount | adjustflag | turn | tradestatus | pctChg | peTTM | psTTM | pcfNcfTTM | pbMRQ | isST |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| d | √ | × | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ |
| w | √ | × | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | √ | × | × | × | × |
| 5/15/30/60 | √ | √ | √ | √ | √ | √ | √ | × | √ | √ | √ | √ | × | × | × | × | × | × | × |

（上表按官方行还原：w 行 = `date √, time ×, code √, open √, high √, low √, close √, preclose ×, volume √, amount √, adjustflag √, turn √, tradestatus ×, pctChg √, peTTM ×, psTTM ×, pcfNcfTTM ×, pbMRQ ×, isST ×`；分钟行 = `date √, time √, code √, open √, high √, low √, close √, preclose ×, volume √, amount √, adjustflag √, turn ×, tradestatus ×, pctChg ×` + 5 个估值列 ×。）

文档对不支持字段的后果有明说：「传入不支持的字段时，该字段无法返回有效数据」（`DOC stockKData.md:327`）；指数页进一步给出实测口径：「请求这些字段会返回空字符串」「指数传入分钟周期（5/15/30/60）时不会返回数据，**error_code 仍为"0"**」（`DOC indexData.md:76,79`）。→ 「周线传 `preclose` 是空串还是报 `10004012`」对**指数**已证实为空串+`0`；对**个股周线** → 待验证（但极可能同为空串，探针时一并取）。

**回答 1 的两问**：
- 周线字段集**不等于**日线：少 `preclose`、`tradestatus`、`isST`、4 个估值列，多 `time` 之外无新增。已证实（一手·官方文档 `stockKData.md:332`）。
- 60 分钟线字段集**就是** `date,time,code,open,high,low,close,volume,amount,adjustflag`（10 列，与提问一致）。已证实（一手·官方文档 `stockKData.md:309-322,334` + 官方 demo `demo_A_stock_5mk-data.py:14`）。

**字段精度/单位（分钟线专用，官方原文 `stockKData.md:313-322`）**：`volume` 单位股且为「时间范围内的累计成交数量」；`amount` 单位人民币元、精度 4 位小数、也是「时间范围内的累计成交金额」；`high`/`low` 取「时间区间内所有最新价」的极值；`open/high/low/close` 精度 4 位小数。→ 已证实（一手）。注意与项目契约的换算：`amount` 上游是**元**，落库按项目纪律需 `/10000` 转万元；`volume` 已是股，不换算。

**周线 `pctChg` 是区间口径**（不同日线的单日口径）：「涨跌幅=[(区间最后交易日收盘价-区间首个交易日前收盘价)/区间首个交易日前收盘价]*100%」（`DOC stockKData.md:307`）。→ 已证实（一手·官方文档）。**不要**用日线 pctChg 累加比对这个字段。

### 2.2 time / date 语义

- 格式：`time | 交易所行情时间 | 格式：YYYYMMDDHHMMSSsss`（`DOC stockKData.md:314`）。→ 已证实（一手·官方文档），17 位、含毫秒 3 位（`sss` 是毫秒位，示例值未在文档中出现）。**20 位/17 位的位数与毫秒是否恒为 `000`** → 待验证（探针只需 1 根 bar 即可确认）。
- 每天几根 bar、时点是 bar 起点还是终点、午休如何处理（11:30 那根与 13:00 那根的归属）、集合竞价如何处理 → **未找到一手证据，待验证**。官方文档、官方 demo、官方示例 xlsx 都只给日线样本（`hist.xlsx` 14 列、380 行均为日线）。
- 客户端**不做任何 frequency / fields 取值校验**：`history.py:69-78` 只校验 `frequency`、`adjustflag` 非空，然后把原始字符串拼进协议体（`:89-93`）发给服务端。→ 已证实（一手·源码）。所以非法取值由服务端回 `10004006`/`10004012`。
- 周线 `date`：官方只写「周线每周最后一个交易日才可以获取」（`stockKData.md:178`）+ 「date 交易所行情日期，格式 YYYY-MM-DD」（`:297`）。→ 「可获取时点 = 该周最后一个交易日」已证实；**`date` 的具体取值（周五 vs 该周最后交易日 vs 周首日）、跨节假日/半周（如国庆周只有 2 个交易日）如何取值** → 待验证。

### 2.3 各频率历史起点（官方原文）

`DOC home.md:71-85`「数据范围说明」逐字：

| 品种 | 频率 | 官方原文范围 | 标注 |
| --- | --- | --- | --- |
| 股票 | 日、周、月 | 1990-12-19 至今（`home.md:73`） | 已证实（一手·官方文档） |
| 股票 | 5/15/30/60 分钟 | 「近5年」：**2020-01-03** 至今（`home.md:74`） | 已证实（一手·官方文档）；服务端实际是否滚动裁切 → 待验证 |
| ETF | 日、周、月 | 2005-02-23 至今（`home.md:78`） | 已证实（一手·官方文档） |
| ETF | 5/15/30/60 分钟 | 2026-01-05 至今（`home.md:79`） | 已证实（一手·官方文档） |
| 指数 | 日、周、月（**无分钟**） | 2006-01-01 至今（`home.md:83`） | 已证实（一手·官方文档） |

补充时间线证据（`DOC home.md` 版本记录 + `modifyRecord.md`）：
- V0.5.1（2018-01-11）：「提供 2015-01-01 至今的 …5=5分钟、15=15分钟、30=30分钟、60=60分钟k线数据」——**这就是「分钟线从 2015 年起」这个旧传说的来源**；随后 V0.7.6.03(2018-06-01) 新增 2014 年、V0.8.1(2018-08-10) 新增 2012/2013 年、V0.8.5(2018-09-14) 新增 2011 年分钟线 → 分钟线深度历史上多次变动，**说明「近5年」这类窗口是可被平台调整的**。→ 已证实（一手·官方文档）。当前文档口径是 2020-01-03。
- V0.8.1（2018-08-10）：「增强…添加**周、月线前后复权**功能」；V0.7.5（2018-04-20）：「新增查询日K线、分钟线前后复权数据；**周K线、月K线暂不支持**」→ 复权能力的演进链完整，可解释为什么老博客说「周线不复权」。→ 已证实（一手·官方文档）。
- `modifyRecord.md:144`：「2019-03-14 补充 sh.600455，2018-08-16 缺失分钟线数据」→ 分钟线历史有**零星缺失被事后修补**的先例。→ 已证实（一手·官方文档）。做覆盖核验时应留容差/复核口。
- `modifyRecord.md:162-164`：「2018-03-26 补充 2018-02-14 缺失的部分周线数据」→ 周线同样有历史修补先例。→ 已证实（一手·官方文档）。
- 入库/更新时间（`DOC home.md:58-63`）：日K 当日 **17:30**、复权因子 **18:00**、**分钟K 当日 20:00**、**周K 周六 17:30**、月K 每月 1 号 17:30。→ 已证实（一手·官方文档）。**直接决定我们的调度窗口**：60 分钟线当天最早 20:00 后才全；周线周六 17:30 后才全（且按 `stockKData.md:178` 当周最后一个交易日才可获取）。

### 2.4 adjustflag 对分钟/周线的支持

- 原文（`DOC stockKData.md:179` / `pythonAPI.md:294`）：「adjustflag：**复权类型，默认不复权：3；1：后复权；2：前复权。已支持分钟线、日线、周线、月线前后复权。** BaoStock提供的是**涨跌幅复权算法**复权因子」。→ 已证实（一手·官方文档）。
- 客户端侧不设频率相关的 adjustflag 限制（`SRC security/history.py:74-78` 只校验非空）。→ 已证实（一手·源码）。
- 官方 demo 即用 `frequency="5", adjustflag="2"`（`SRC demo/demo_A_stock_5mk-data.py:14-16`），注释亦写「"2"前复权」。→ 已证实（一手·源码/官方 demo）。
- 复权因子定义（`DOC dataExplain.md:897-899`）：**后复权因子 = 前一天的收盘价/当天的前收**（上市首日后为 1）；**前复权因子 = 当天的前收/前一天的收盘价**（最近一次除权除息日后的交易日前复权因子为 1）。→ 已证实（一手·官方文档）。该因子只依赖「前收 vs 前一交易日收盘」，**与频率无关**，因此股票端周线/分钟线的前复权理论上可由同一因子派生。→ 这是**推断**（不是原文结论）；「分钟线/周线的 `adjustflag=2` 返回值是否严格等于 `adjustflag=3 × foreAdjustFactor`」→ **待验证**（ADR 0021 的重锚前提必须用探针钉死）。
- 官方**额外限制说明**：仅见「不同系统间采用复权方式可能不一致…与同花顺、通达信等存在不同」（`stockKData.md:193-198`），以及「估值字段仅日线提供，周线、月线、分钟线均不返回」（`valuationDaily.md:48`）。→ 已证实（一手）。未找到任何「分钟线不支持复权」的原文。

### 2.5 分页、单次返回上限与额度

源码事实（`SRC`，全部**已证实（一手·源码）**）：

| 事实 | 位置 |
| --- | --- |
| 默认每页 2000：`BAOSTOCK_PER_PAGE_COUNT = 2000` | `common/contants.py:187` |
| `query_history_k_data_plus(code, fields, start_date=None, end_date=None, frequency='d', adjustflag='3')`，**没有 per_page 参数**，固定按第 1 页 / 2000 发出首个请求 | `security/history.py:20-24` |
| 默认起止：`start_date` 空 → `2015-01-01`（`contants.py:123`），`end_date` 空 → 当天 | `security/history.py:50-53` |
| `next()` 翻页触发条件：当前页已消费完 **且** `len(data) >= 2000`；`< 2000` 结束、`> 2000`（`query_daily_*` 的 20000）结束 | `data/resultset.py:66-72` |
| 翻页是**真实的第二次 socket 请求**（重拼 `msg_body` 改页码 → `sock.send_msg`） | `data/resultset.py:74-91` |
| 翻页失败（recv 空 / error_code≠0）时 `next()` 只返回 `False`，**不改 `error_code`** → 静默截断 | `data/resultset.py:93-94,119-120` |
| `get_data()` 便利方法内部走同一个 `while next()` 循环，但用了 `df.append`（`resultset.py:146`）——本仓 pandas 为 3.0.5，`DataFrame.append` 已移除，调用必然抛 `AttributeError`，生产**只能**用 `next()/get_row_data()` | `data/resultset.py:141-148` |
| 全市场日线/ETF/因子接口写死 `per_page_count='20000'`、不翻页 | `security/history.py:199-200,263-264`、`data/resultset.py:70-72` |
| 客户端**无读超时**（`sock.recv` 死循环，全文无 `settimeout`） | 既有实测：`docs/research/2026-10-31-baostock-adjust-factor.md:§1.3`、`§7 客户端无读超时`；本仓库用 `_request_deadline` 外层兜底（`baostock_api.py:326`） |

**额度公式（推算）**：单次逻辑查询的协议动作 = `1（首请求） + ceil(rows/2000) - 1（翻页）`，当 `rows > 0 且 rows % 2000 == 0` 时再 `+1`（末页空请求）。等价：`actions = ceil(rows/2000)`，唯独整除时 `actions = rows/2000 + 1`。本仓库已按此实现计费与上限保护（`src/qstock_core/runtime/baostock_api.py:341-366,591-599`；预算 45,000 警告 / 50,000 停止，见 `baostock_api.py:10`、`docs/adr/0019`）。

**错误码（`DOC baostock_error_codes.md` + `SRC common/contants.py:141-181`，已证实一手）**：与本能力相关的几个——

| 码 | 常量 | 官方说明 | 官方建议 | 位置 |
| --- | --- | --- | --- | --- |
| `0` | `BSERR_SUCCESS` | 成功 | — | `contants.py:141` |
| `10001005` | `BSERR_LOGIN_COUNT_LIMIT` | 登录数达上限 | 等会话过期或先 `logout()` | `baostock_error_codes.md:190,273` |
| `10001011` | `BSERR_BLACKLIST_USER` | IP 被加入黑名单 | 见黑名单页（日额度 5 万/禁并发；`docs/research/2026-11-05-baostock-session-and-quota.md §1.1`） | `baostock_error_codes.md:192,279` |
| `10002007` | `BSERR_RECVSOCK_FAIL` | 网络接收错误（**客户端自造**，不是黑名单） | 重登确认 | `baostock_error_codes.md:210,304` |
| `10004006` | `BSERR_PARAM_ERR` | 参数错误 | 检查格式与值 | `:328` |
| `10004011` | `BSERR_CODE_INVALIED` | 无效证券代码 | — | `:333` |
| `10004012` | `BSERR_INDICATOR_INVALIED` | **无效的指标**（fields 写了该频率不支持的字段时可能命中） | 检查指标名 | `:334` |
| `10004013` | `BSERR_BEYOND_DATE_SUPPORT` | **超出日期支持范围**（分钟线早于可用起点时的预期码） | 调整日期范围 | `:335` |
| `10004016` | `BSERR_ORDER_TO_UPPER_LIMIT` | **交易条数超过上限** | 减少查询条数 | `:338` |
| `10005001` | `BSERR_SYSTEM_ERROR` | 系统级错误 | — | `contants.py:181` |

> 「分钟线传 `start_date=2015-01-01` 到底回 `10004013`、还是静默只回 2020-01-03 之后、还是回 `0` + 空集」→ **待验证**。这是回填边界必须钉死的一条。

**基于已证实参数的额度推算（推算，非实测）**：沪深 A 股可进 baostock 的代码数取既有实测口径 **5,575** 只（`docs/research/2026-11-05-baostock-session-and-quota.md §0.5`）。
- 周线全深度（1990-12-19→今，约 1,878 周）→ 单票 1 页（1,878 < 2,000）→ **≈5,575 次 query 动作**（+1 login +1 logout）。
- 60 分钟线全窗口（2020-01-03→今，约 1,687 个交易日）。**若** 4 根/天（待验证）→ 单票 ≈6,750 行 → `ceil(6750/2000)=4` 次 → **≈22,300 次 query 动作**。若实际 5 根/天（含集合竞价那根）→ 8,435 行 → 5 次 → ≈27,900 次。
- 两项合计 ≈28k–33k 动作，**单日 5 万额度内但要串行且不能与 daily/因子批并发**（`docs/adr/0019`）。按默认节流 50–888ms/动作（`AGENTS.md`「#225」）估算净耗时 ≈4–8 小时；这是**推算**，实际还受单响应字节数与 `_request_deadline` 影响（60 分钟线一页 2000 行 × 10 列的响应体明显大于周线）。
- **更好的可选路径（设计建议，非事实）**：周线的 11 个字段中 10 个可从本地 `stock_daily_raw`/`stock_daily_qfq` 聚合（`open`=首日 open、`high`=max、`low`=min、`close`=末日 close、`volume`/`amount`=求和、`turn`=求和 或 按官方口径另算、`pctChg`=官方区间公式、`adjustflag`= 与来源一致）。**唯一无法本地复现的是「周线由平台产生的口径细节」**（停牌周 `turn=0`、`pctChg` 首日前收口径、半周合并规则 — `dataExplain.md:866`、`stockKData.md:307`）。若走本地聚合，分钟线才是唯一需要新增上游采集的部分，额度压力只剩 22k–28k。**是否走本地聚合 vs 直接取上游周线，是设计取舍，不是事实问题。**

### 2.6 官方限制清单（逐条一手）

| 限制 | 原文 | 位置 | 标注 |
| --- | --- | --- | --- |
| 复权支持范围 | 「已支持分钟线、日线、周线、月线前后复权」 | `stockKData.md:179` | 已证实 |
| 指数无分钟线 | 「指数没有分钟线数据」/「指数未提供分钟线数据」/「指数传入分钟周期（5/15/30/60）时不会返回数据，error_code 仍为"0"」 | `stockKData.md:178`、`indexData.md:21,79` | 已证实 |
| 分钟线无估值/换手/交易状态 | 对照表 ×；「估值字段仅日线提供，周线、月线、分钟线均不返回」 | `stockKData.md:334`、`valuationDaily.md:48` | 已证实 |
| 周线可获取时点 | 「周线每周最后一个交易日才可以获取」 | `stockKData.md:178` | 已证实 |
| 分钟线停牌无行 | 「对于分钟线，停牌时没有数据」 | `dataExplain.md:864` | 已证实 |
| 周线停牌有行、`turn=0` | 「对于周线、月线，停牌时有数据…换手率为0」 | `dataExplain.md:866` | 已证实 |
| 退市后各频率都无数据 | 「退市后，分钟线、日线、周线、月线都没有数据」 | `dataExplain.md:858` | 已证实 |
| 分钟线深度 | 「5、15、30、60分钟K线数据，时间范围（近5年）：2020-01-03至今」 | `home.md:74` | 文档已证实；是否**滚动**裁切 → 待验证 |
| 分钟线入库时点 | 「当前交易日 20:00，完成分钟K线数据入库」 | `home.md:60` | 已证实 |
| 周线入库时点 | 「周六 17:30，完成周K线数据入库」 | `home.md:62` | 已证实 |
| 日额度/禁并发 | 「每日API请求不能超过5万次，超过后进入黑名单控制。并且不能并发连接访问。」 | 黑名单页，转引 `docs/research/2026-11-05-baostock-session-and-quota.md §1.1`（原文在 SPA bundle） | 已证实（一手·官方页面，已在既有研究中逐字取证） |
| 无全市场分钟/周线批量接口 | 每日更新只有 3 个日频接口 | `DailyUpdates.md:6-8` | 已证实 |
| 「分钟线不提供复权」 | — | 全 33 篇 `DOC` 已全部抓取到 `bsdocs/` 并 grep「分钟」（命中 9 篇），无一篇有此措辞；`baostock_error_codes.md` 亦无 | **未找到一手证据**（且与 `stockKData.md:179` 相反） |
| 「分钟线只有最近 N 年（滚动）」的滚动规则 | — | 未找到 | **未找到一手证据，待验证** |

---

## 3. 必须用最小真实探针验证的项（供人工授权后执行）

> 建议总预算：**1 次 login + ≤12 次 query + 1 次 logout ≈ 14 个协议动作**（每探针 1 页内可完结，尽量选小窗口使 rows < 2000 以规避翻页）。串行、间隔 ≥1.5s、持有显式租约、当日无其他 baostock 并发任务。

| # | 探针 | 具体调用（建议） | 想钉死的事实 | 结果分类 |
| --- | --- | --- | --- | --- |
| P1 | 60 分钟线的 `time` 格式与每日 bar 数 | `code="sh.600000", fields="date,time,code,open,high,low,close,volume,amount,adjustflag", start_date='2026-12-14', end_date='2026-12-18', frequency="60", adjustflag="3"` | `time` 位数/毫秒位；一天几根（4 还是 5）；时点是 bar 起还是 bar 终；午休归属；首根是否含竞价 | 次日起即可跑（分钟数据 20:00 入库） |
| P2 | 周线 `date` 取值与列数 | `code="sh.600000", fields="date,code,open,high,low,close,volume,amount,adjustflag,turn,pctChg", start_date='2026-11-01', end_date='2026-12-18', frequency="w", adjustflag="3"` | `date` 是周五还是该周最后交易日；半周/假期周如何取；是否包含未收周；`rs.fields` 实际列数 | 同上；建议跨一个含假期周 |
| P3 | 周线/分钟线传不支持字段的真实后果 | 周线传 `...,preclose,tradestatus,isST`；分钟线传 `...,turn,pctChg`（各 1 次，小窗口） | 回空字符串列 + `error_code=0`，还是 `10004012` | 决定字段校验放客户端还是适配层 |
| P4 | 分钟线可用起点与越界行为 | `frequency="60", start_date='2015-01-05', end_date='2015-01-09'`（1 次） | 回 `10004013`、还是 `0`+空集、还是真的给 2015 数据 | **最关键**：决定回填下界与「近 5 年是否滚动」 |
| P5 | 分钟线最早实际交易日 | `frequency="60", start_date='2020-01-01', end_date='2020-01-10'` | 首个 60 分钟行落在 2020-01-03 与否 | 验证 `home.md:74` 原文 |
| P6 | 分钟线 qfq 口径 | 同一票取除权日附近的 `frequency="60"` `adjustflag="2"` 与 `"3"` 两份（小窗口）+ 前一日 `query_adjust_factor` 的 `foreAdjustFactor` | `adjustflag=2` 是否 ≡ `不复权 × foreAdjustFactor`（ADR 0021 重锚前提） | 决定分钟线能否复用 `stock_qfq_event` 重锚 |
| P7 | 周线 qfq 口径 | 同上换成 `frequency="w"` | 周线 qfq 是否同因子派生；跨除权周如何缩放 | 同上 |
| P8 | 分钟线停牌日是否真的无行 | 已知停牌日的票，`frequency="60"` 覆盖该日 | 无行 vs 空串占位行 | 决定分钟线完整性判据（不能用日线那套） |
| P9 | 单票 60 分钟线全窗口行数与页数 | `frequency="60", start_date='2020-01-03', end_date='2026-12-18'`，记录 `rs.per_page_count`、`rs.cur_page_num` 与总行数 | 实际 rows 与 actions 数，替换 §2.5 的 4 根/天假设 | 校准额度估算；**高成本探针，可放最后** |
| P10 | 周一早/盘中取周线 | 收盘时间外（如周五 20:00 前）取当周周线 | 是否真有「每周最后一个交易日才可获取」的服务端拦截，以及未收周的行为 | 决定周线调度窗口 |
| P11 | 指数传分钟周期 | `code="sh.000001", frequency="60"` 小窗口 | 复核 `indexData.md:79` 的「不返回数据、error_code=0」 | 复核文档而非探索新事实，可选 |
| P12 | `10004016 交易条数超过上限` 的真实阈值 | 单票超长窗口（如 60 分钟线 2020→今）是否命中 | 服务端是否另有条数硬上限（> 分页 2000） | 与 P9 合并跑一次即可 |

**已可从文档/源码结案、无需探针**：frequency 取值集合；各频率字段集；周线/分钟线停牌与退市的行存在性；复权能力的三档取值；复权因子定义；分页 2000 与 `next()` 翻页语义；入库时点（17:30/18:00/20:00/周六 17:30）；无全市场分钟/周线批量接口；数据深度文档口径（1990-12-19 / 2020-01-03）。

---

## 4. 对 ADR 0021 模型的直接含义（事实→设计映射，非结论）

- **周线可以照搬 `stock_daily_raw` / `stock_daily_qfq` / `stock_qfq_event` 三件套**：周线有 `adjustflag`、有 `turn`、有 `pctChg`，只是缺 `preclose`/`tradestatus`/`isST` → raw 表需**按频率分列（可空）**，`isST`/`tradestatus`/`preclose` 在周线行为 NULL。停牌周有行且 `turn=0`（`dataExplain.md:866`），与日线停牌行的语义（`turn` 空串）**不一致**，落库前需归一。
- **分钟线不能复用同一组列**：缺 `preclose`（ADR 0021 的重锚依赖前收？须复核）、缺 `turn`/`pctChg`/`tradestatus`/`isST`，多 `time`（17 位字符串）。业务键至少是 `(code, trading_date, bar_time)`；`amount` 上游元→万元、`volume` 已是股。
- **分钟线停牌无行**（`dataExplain.md:864`）意味着「分钟线 240 分钟/日 的完整性」不能按「每个交易日一行」判定，只能按「有交易的 bar 才计入」，需要单独的覆盖率判据。
- **分钟线 qfq 能否由 `stock_qfq_event` 重锚取决于 P6**：若官方分钟 qfq ≠ 不复权 × foreAdjustFactor，分钟线只能「按官方 adj=2 现取现用 + 事件日重抓窗口」，不能做本地重锚。
- **调度**：分钟线当日 20:00 后才齐（`home.md:60`），周线周六 17:30 后才齐且当周最后一个交易日前取不到（`home.md:62` + `stockKData.md:178`）→ 周线增量应在周六 17:30 之后或周一开盘前跑。
- **额度**：逐票请求 + 2000 行分页 → 新增约 2.2 万–3.3 万动作（推算），必须串行、独占租约、不与 daily/因子并发（ADR 0019）。

---

## 5. 本轮未做的事

- 未调用任何 baostock 接口（`login`/`query_*` 均未执行），零额度消耗；未改仓库任何文件、未动 git、未写 `docs/`。
- 本轮抓到的官方文档镜像与官方示例 xlsx 留在 scratch（`../bsdocs/`、`../hist.xlsx`、`../menu.json`），可复核；需要落库长期留档请另开票处理。
- 未核 ADR 0021 里「重锚依赖 preclose」这一具体实现细节（属仓库内设计问题，不在本次上游事实范围）。
