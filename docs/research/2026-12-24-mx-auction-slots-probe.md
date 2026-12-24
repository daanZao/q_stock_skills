# 妙想一致预期 / 主力资金流 / 09:25 竞价实时数据面 只读探针（Issue #420 研究票）

## 0. 测试条件、样本范围与局限

- **测试日期与时刻**：2026-12-24（周四，交易日）**15:29–15:34（UTC+8）**。注意：本次实测捕获时刻在 **15:00 收盘之后约 30 分钟**，不是盘中——任务里“盘中实测”的诉求没有在本票满足（见 §2.4 未验证项）。
- **网络条件**：所有探针进程 `NO_PROXY='*' no_proxy='*'` 且清空 `HTTP(S)_PROXY/ALL_PROXY`，**直连绕过本机系统代理 127.0.0.1:7897**；妙想 HTTPS 请求实测耗时 3.4–10.8 s/次。
- **妙想调用口径**：`qstock_core.runtime.mx_client.MxClient().query(tool_query)`（纯 HTTP 透传，`src/qstock_core/runtime/mx_client.py:15,35-37`，`POST https://mkapi2.dfcfs.com/finskillshub/api/claw/query`）。API Key 在 Python 进程内从主工作区 `.env` 逐行解析注入 `MX_APIKEY`，**未打印/未写盘/未入报告**。**未使用 `MxQuota`**，共享 `~/.qstock-mcp/quota.json` 未被读写。
- **实际调用次数：6 次**（硬上限 15，串行，相邻间隔 ≥8 s），全部 `code=0`；日志 `probe_log.jsonl`、原始响应 `raw_*.json` 只落在会话 scratch 目录（未入库）。未调用 `mx_search`/`MxClient.search`（不写 `news_items`）、未调 `save_conclusion`、未运行任何写库 CLI 子命令。
- **数据库**：只读 SQL（`PGOPTIONS='-c default_transaction_read_only=on'`，`psql -h /tmp -p 5432 -d qstock_prod`，会话内 `current_setting('default_transaction_read_only')=on`）；零写入。本机 `qstock_prod` 读于 2026-12-24 15:33–15:35（UTC+8）。
- **样本范围**：固定 15 只白名单（按 `stock_daily_qfq` 20261223 成交额降序选出，`amount` 单位万元）：300308 中际旭创、300502 新易盛、300750 宁德时代、688256 寒武纪、002463 沪电股份、600036 招商银行、600519 贵州茅台、002371 北方华创、688041 海光信息、600183 生益科技、300476 胜宏科技、601138 工业富联、002415 海康威视、603019 中科曙光、000977 浪潮信息。另有 2 个辅助样本（3 只银行、单只 300308）。
- **局限**：① 妙想口径是**自然语言问句 → 上游自行选指标**，同义问法可能返回不同 DTO 集合，本报告只对列出的 6 条问句原文负责；② `auction_snapshot` 上游 `stage=final` 实际可读时点、09:25–09:30 实盘行为未实测；③ 所有“市值/资金流数值对错”类判断未做外部真值比对（只做了内部一致性与库内财务量级交叉）。

---

## 1. 妙想 mx-data 探针台账（6 次，原始问句逐字）

| # | probe_id | 时刻(UTC+8) | 耗时 ms | 成败/code | 响应字节 | 问句原文 |
|---|---|---|---|---|---|---|
| 1 | `p1_consensus_2026` | 15:29:06 | 9613 | ok / 0 | 237216 | 中际旭创(300308)、新易盛(300502)、沪电股份(002463)、生益科技(600183)、北方华创(002371)、寒武纪(688256)、宁德时代(300750)、招商银行(600036)、贵州茅台(600519)、海光信息(688041)、胜宏科技(300476)、工业富联(601138)、海康威视(002415)、中科曙光(603019)、浪潮信息(000977)，这15只股票2026年度机构一致预测净利润（归母净利润）及同比增速 |
| 2 | `p2_flow_15` | 15:30:07 | 3452 | ok / 0 | 31221 | 中际旭创(300308)、新易盛(300502)、沪电股份(002463)、生益科技(600183)、北方华创(002371)、寒武纪(688256)、宁德时代(300750)、招商银行(600036)、贵州茅台(600519)、海光信息(688041)、胜宏科技(300476)、工业富联(601138)、海康威视(002415)、中科曙光(603019)、浪潮信息(000977)，这15只股票今日主力净流入与超大单净流入 |
| 3 | `p3_consensus_names15` | 15:30:32 | 10767 | ok / 0 | 236981 | 中际旭创、新易盛、沪电股份、生益科技、北方华创、寒武纪、宁德时代、招商银行、贵州茅台、海光信息、胜宏科技、工业富联、海康威视、中科曙光、浪潮信息这15只股票2026年度机构一致预测净利润（归母净利润）及同比增速 |
| 4 | `p4_flow_hist5` | 15:30:55 | 3680 | ok / 0 | 33718 | 中际旭创、新易盛、沪电股份、生益科技、北方华创 2026年12月15日至2026年12月24日每日主力净流入与超大单净流入 |
| 5 | `p5_banks_hk` | 15:31:17 | 4302 | ok / 0 | 21436 | 工商银行、农业银行、招商银行今日主力净流入 |
| 6 | `p6_fy_map` | 15:31:25 | 4565 | ok / 0 | 6108 | 中际旭创2025年度、2026年度、2027年度机构一致预测归母净利润 |

响应信封（6 次一致）：`body = {success, status, code, message, data, requestId}`，业务数据在
`body["data"]["data"]`（另有 `protocolType/id/refSeq/keyEntityList/entityName/message/stack/tableTruncated`），
表格列表真实路径 **`body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]`**（与底稿一致，外面多一层 `data.data`）。
`searchDataResultDTO` 另有 `questionId / condition / entityTagDTOList`。

---

## 2. 子问题 1：机构一致预期（mx-data，p1 / p3 / p6）

### 2.1 返回结构与“静默少给”（实测确认）

- **p1 请求 15 只 → `dataTableDTOList` 长度 10，覆盖 5 个实体**（每实体 2 张表：同比表 + 水平表，各 2 个指标列）。
  - `returned_codes`（`DTO.code` 去重）= `300308.SZ, 300502.SZ, 002463.SZ, 600183.SH, 002371.SZ`（= **请求列表的前 5 只**）。
  - `missing_codes` = `688256, 300750, 600036, 600519, 688041, 300476, 601138, 002415, 603019, 000977`（10 只）。
  - `unexpected_entities` = **空**（无 `.HK`/`.US`，5 只全在白名单内）。
  - `data.data.tableTruncated = False`、`message` 无任何截断提示 → **静默少给确认**，且该布尔标志**不能**用来发现截断。
- **截断发生在“问句实体解析”阶段**：`searchDataResultDTO.condition.search_data_task_0 = ["中际旭创新易盛沪电股份生益科技北方华创", "一致预测归属母公司净利润同比增长率(FY3)一致预测…(FY2)一致预测归属母公司净利润(FY3)一致预测归属母公司净利润(FY2)", "2026-01-01至2026-12-31"]` —— 上游只把**前 5 个名字**拼进 query task，后 10 只从未进入检索。
- **p3（去掉括号代码、纯中文名 15 只）**：同样只回 5 只（同 5 只、同值、10 个 DTO）→ 与“括号代码”写法无关，**单问句实体上限 = 5 只**（本次两次样本均如此；通用上限值未用 6/7 只穷举验证）。
- 实体→代码提取口径：`DTO.code` 已是 `300308.SZ` 格式；`DTO.entityName`/`entityTagDTOList[i].matchWord` 为 `中际旭创(300308.SZ)`/`中际旭创(300308)` 括号内代码；`entityTagDTOList[i].secuCode/marketChar` = `300308`/`.SZ`。三种途径都给得出 6 位码 + 交易所后缀。

### 2.2 `table` vs `rawTable`、`headName` 列头格式、精度

- **`headName` 不是 DTO 顶层字段**：它是 `DTO.table` 这个 dict 里的一个键（`table["headName"]`，list，与各指标 list 等长同序）；`DTO.rawTable["headName"]` 同样存在。顶层 `headNameMap` 恒为 `{}`（空字典，无用）。
- **同比表**（`一致预测归属母公司净利润同比增长率(FY3)/(FY2)`，returnCode `100000000045965`/`100000000042690`，returnSourceCode `NETPROFITYOYFY3`/`AVGNP_YOY`）：
  - `table["headName"]` = 242 个**纯日期**（`2026-12-31` → `2026-01-05`，日频降序）；`rawTable["headName"]` 同。
  - `table[code]` = 展示字符串 `"44.8631%"`（4 位小数）；`rawTable[code]` = `44.863130932689`（12 位小数）。
  - `field.unit="1"`, `unitName="%"`, `unitDesc="108:%:%"`, `dateGranularity="DAY"` → **单位由 `field.unitName` 明确给出 `%`**，rawTable 是百分数数值。
- **水平表**（`一致预测归属母公司净利润(FY3)/(FY2)`，returnCode `100000000031099`/`100000000031098`，`YZYCGSMGSJLRFY3`/`YZYCGSMGSJLRFY2`）：
  - `table["headName"]` = 12 个**带 `(月)` 后缀的月末 as-of 日期**：`2026-12-24(月)`、`2026-11-30(月)`、`2026-10-30(月)`、…、`2026-01-30(月)`；`rawTable["headName"]` = 同序纯日期（`2026-12-24`、`2026-11-30`、…）。
  - `table[code]` = `"1000.0550亿"`（亿/万后缀 + 4 位小数）；`rawTable[code]` = `100005501304.34782` → **rawTable 单位是元**（100,005,501,304.35 元 = 1000.0550 亿）。
  - **`field.unit="1"` 而 `unitName=null`、`unitDesc=null`、`dateGranularity="MONTH"`** → **水平表 `field` 不声明计量单位**，单位只能从 `table` 字符串后缀（亿/万）与 `rawTable` 数量级反推（本次以 `table↔rawTable` 对位确认=元）；实装若直接吃 `rawTable` 必须自带「元→万元/亿元」换算并自行校验。
- 两条 `fieldSet` 元素与 `field` 内容一致（`startDate/endDate/fixedParamValue` 略异，见下）。

### 2.3 `field.startDate/endDate`、时间戳含义、PIT 可回补性

- p1 两条指标 `field.startDate="2026-01-01 00:00:00"`、`field.endDate="2026-12-31 00:00:00"` —— **这是问句“2026年度”被上游解析出的时间窗口（= 返回序列的日期轴范围），不是某条数据的观测日**；窗口内每个 `headName` 点才是 as-of 日期。
- **序列含未来日期点**：同比表 242 个 `headName` 里 **5 个晚于今天**（`2026-12-25/28/29/30/31`），值与 `2026-12-24` 点完全相同（`44.8631%` / `103.3844%`，前向填充）；`headName[0]` 就是未来日期 `2026-12-31`。**直接取 `headName[0]` 会把未来日当最新值**，消费方必须过滤 `headName <= 当日` 并用 `dataUpdate`（`{"2026-12-31": false}` / `{"2026-12-24(月)": false}`，本单样本恒 false）辅助。
- `field.fixedParamValue`：同比 FY3 = `EndDate={0}`、同比 FY2 = `TradeDate={0}`、水平表 = `StartDate={0},EndDate={1},Period={2}`（上游内部取数口径差异，不解释 FY 编号含义）。
- **回补/PIT**：响应里确实带回按 `headName` 的**历史 as-of 序列**（月度 12 点 / 日度 242 点；p6 窗口拉到 2025-01-01~2027-12-31 时给了 24 个月度点 `2025-01-27(月)` → `2026-12-24(月)`），表面上像“一致预期历史快照”。但：
  1. 上游**未声明**这些历史点是“当时保存的原值”还是“被后续修订重述后的值”（字段里没有任何 snapshot/version/修订标记）→ **不能直接当 PIT 因子**；
  2. **FY 编号是滚动标签**（见 2.4），跨自然年的历史段会混不同预测年度；
  3. 月度序列的末端只到今天所在月（p6 窗口止 2027-12-31 也止于 `2026-12-24(月)`），日度同比序列却多给了 5 个未来日（行为不一致）。

### 2.4 FY 编号语义（关键坑，数值互校推断）

- p6（单只 300308，点名 2025/2026/2027 三个年度）**只返回 1 个指标** `一致预测归属母公司净利润(FY1)`（returnCode `100000000031117`，`YZYCGSMGSJLRFY1`），24 个月度点：`2025-01-27(月)`=53.1251 亿 → `2026-12-24(月)`=**339.4285 亿**；`field` 窗口 `2025-01-01 ~ 2027-12-31`。
- **互校（同一 as-of 2026-12-24）**：p1 水平表 FY2 = `690.3447亿`、FY3 = `1000.0550亿`；p1 同比表在 `2026-12-24` 点：yoy(FY2)=`103.3844%`、yoy(FY3)=`44.8631%`。计算 `690.3447/339.4285−1 = +103.38%`、`1000.0550/690.3447−1 = +44.86%`，**精确吻合** → 在 2026-12-24 这个 as-of 点：**FY1=339.43 亿、FY2=690.34 亿、FY3=1000.06 亿**，且 FY1 = p6 的 FY1（同值）。
- 库内交叉（只读 SQL，`income_statement`，金额列万元）：`300308.SZ` 2025 年报 `parent_holder_net_profit=1,079,724.5 万元=107.97 亿`；2026Q3 累计 `2,223,794 万元=222.38 亿`（Q1 57.35 / Q2 136.51 / Q3 222.38 亿，累计口径）。与 FY1 序列 `2025-12` 点 103.51 亿、`2026-12` 点 339.43 亿量级相容。
- **结论（推断 + 数值证据，非官方文档）**：FY1/FY2/FY3 是**相对“当前年度”的滚动编号**（本日 FY1=2026E、FY2=2027E、FY3=2028E；跨年后会整体平移）。因此**问“2026年度”时上游返回的 `…(FY3)/(FY2)` 实际是 2028E/2027E，比所问年度晚两年，并未返回 2026E**。要取 2026E 必须用 p6 那类能命中 `FY1` 的问法（或直接用水平 FY1=339.43 亿 / 自行从 `FY2÷(1+yoyFY2)` 反解 339.43 亿）。FY 编号与自然年的对应关系**上游字段/文档没有任何说明**，上述映射靠 yoy 恒等式 + 本地年报量级两步互校得出，**待官方确认**。
- 注意 `p1` 的 yoy 序列在 2026 年 1 月…12 月间有 69 个不同取值（例如 300308 yoyFY2 从 `2026-01-05` 的 `87.5067%` 变到 `2026-12-24` 的 `103.3844%`）→ 说明序列是**逐日修订**的一致预期轨迹，不是静态回填的一列常数。

---

## 3. 子问题 2：主力资金流（mx-data，p2 / p4 / p5）

### 3.1 返回结构（p2，15 只带代码，15:30:07）

4 个 DTO，覆盖 **5 个实体**（300308.SZ / 300502.SZ / 002463.SZ / 600183.SH / 002371.SZ，= 白名单前 5 只），`missing_codes` 同为那 10 只，`unexpected_entities` = 空，`tableTruncated=False`。

| DTO | `entityName` / `returnName` | `returnSourceCode` | `headName` 格式与值 | `field.startDate/endDate` | `unitName` | `table` 示例 | `rawTable` 示例 |
|---|---|---|---|---|---|---|---|
| [0] | `(区间)主力净流入资金` | `PERIODMFDINFLOW` (100000000006404) | 短日期单点 `2026-12-24`；**实体作列头**：`中际旭创(300308.SZ)`…（5 列） | `2026-12-24 00:00:00` ~ 同日 | `元` | `5.0009亿元` / `5678.9024万元`（亿/万自动切换，4 位小数） | `500087680` |
| [1] | `超大单净流入资金` | `SUPERDEAL_NETQ` (327678) | `2026-12-24(日)`；实体作列头（同 5 列） | `2026-12-24` ~ 同日 | `元` | `5.04亿元` / `1964.41万元`（**2 位小数**） | `504164848` |
| [2] | `2026-12-24 15:30`（title）/ `CDDJE_f66_3`、`ZLJE_f62_3`（`f66` 超大单、`f62` 主力） | `f66` / `f62`，tableType `2`，classCode `007001` | **实体作行名**：`headName=['中际旭创(300308.SZ)','新易盛(300502.SZ)','沪电股份(002463.SZ)','北方华创(002371.SZ)']`（**只有 4 只**） | `2026-12-24` ~ 同日 | `元` | `5.042亿元` / `-2.418亿元` / `1964万元` / `-3.945亿元`（3 位小数） | `504164848.00` |
| [3] | `生益科技(600183.SH)` 实时块（同 f66/f62） | `f66`/`f62` | **`headName=['2026-12-24 15:29']`（分钟级时间戳）** | `2026-12-24` ~ 同日 | `元` | `-3508万元` / `-7387万元` | `-35079602.00` / `-73869026.00` |

- **同一轮响应里出现了三种完全不同的 `headName` 形态**（单日期 / 带 `(日)` 日期 / 实体名 或 分钟时间戳），DTO 的解码器不能假设统一形状。
- **数值一致性**：DTO[0]/[1]/[2]/[3] 四块 rawTable 逐位相等（`504164848`、`-35079602`、`-73869026` 等）→ 同一 as-of 的同一数值，只是排版（区间/实时、4 位/2 位/3 位小数、亿/万后缀）不同。**展示串精度不统一（2/3/4 位小数 + 亿/万后缀自动切换），不可当精确值；rawTable 才是元整数。**

### 3.2 时间归属与单位（核心结论）

- **日期轴 = 查询当日 2026-12-24**：`condition.search_data_task_0 = ["中际旭创新易盛沪电股份生益科技北方华创", "(区间)主力净流入资金超大单净流入资金主力净流入资金", "2026-12-24至2026-12-24"]`；`field.startDate=endDate="2026-12-24 00:00:00"`；`dateGranularity="DAY"`。
- **单位 = 元**（`field.unitName="元"` / `unitDesc="101:元:元"` / `"元"`），rawTable 就是以元为单位的数值（`500087680` 元 = 5.0009 亿元）；`table` 字符串自动用亿元/万元后缀（4/2/3 位小数）。
- **实时块带 as-of 分钟戳**：DTO[3] 生益科技 `headName = 2026-12-24 15:29`（查询时刻 15:30 的前一分钟）；DTO[2] 的 title 直接是 `2026-12-24 15:30`。p5 的港股行更能证明“时间戳 = 该标的自己的最新更新时刻”：A 股 3 行 `headName=2026-12-24 15:31`，而同批 01398.HK 行 `headName=2026-12-24 12:08`（港股午间休市时刻）。
- **历史日系列可读（p4，窗口 12-15~12-24）**：返回 8 个交易日（`2026-12-24, 12-23, 12-22, 12-21, 12-18, 12-17, 12-16, 12-15`，跳过周末），`headName` 降序；`2026-12-24` 点 rawTable 与 p2 完全一致（`500087680`、`-555452656`、`56789024`、`-73869026`、`-273556032`）。前一日 `2026-12-23` 主力净流入：中际旭创 `-26.2331亿`、新易盛 `-23.4617亿`、沪电股份 `-7.6709亿`、生益科技 `-4.6548亿`、北方华创 `-1.5187亿` → **与今日（12-24）数值完全不同，佐证 15:30 返回的确实是“当日 12-24”而不是上一交易日**。
- **本次实测落在 15:30（收盘后 30 分钟）**，因此只能回答“**查询当日截至查询分钟**”这一层：返回 = 2026-12-24 的当日累计主力/超大单净流入，as-of 时刻 = 查询分钟（15:29–15:30）。**“09:30–15:00 盘中是否返回当日截至当前的实时累计（而非昨收全量或 T-1）”未在本票实测**——从实时块 headName 为分钟戳（15:29/15:30/12:08）与 title「当前」推断为真，但仍需下一交易日盘中复核（见 §5）。
- 单位另注意：p5 的 `01398.HK` 行 `field.unitName` 同样写 `"元"`，但 `table` 字符串是 `4935.8695万港元` / `4347万港元`、rawTable `49358695` / `43471060` → **rawTable 实为港元，`unitName` 谎报为元**（跨市场实体的单位口径必须按 `entityTagDTOList.marketChar` 另行处理，或按白名单剔除 `.HK`）。

### 3.3 “多塞实体”复核（p5）

问句「工商银行、农业银行、招商银行今日主力净流入」→ 返回 **4 个实体**：601398.SH、601288.SH、600036.SH **+ 01398.HK（工商银行 H 股）**（`entityTagDTOList` 第 4 项 `fullName=工商银行, secuCode=01398, marketChar=.HK, entityTypeName=H股`）。与底稿描述的“多塞港股”**复现成立**。同一个名字在两个交易所各有一行，且港股块的 `headName` 为 `2026-12-23`（区间块，比 A 股当日慢一天）与 `2026-12-24 12:08`（实时块）→ 混入后既污染实体集合又污染日期轴。

### 3.4 对“收盘后批采当日资金流”的时点要求（工程含义）

1. **批采必须在收盘后 ≥15:00 且以“校验实时块时间戳”为前提**：实时块 `headName` 是 as-of 分钟戳，**盘中采到的“当日累计”不是终值**；收盘后（15:00 之后）应当校验每个实体的分钟戳 ≥ 当日 15:00:00（本次 15:30 观测为 15:29/15:30 ✓），否则该行的“当日”可能是早盘残值或上一交易日（港股指 12-23 就是这样）。
2. **单批实体上限 5 只**（15 只只回 5 只，静默）：15 只白名单需 **拆 3 批**（每批 ≤5 只），并对每批做 `returned_codes/missing_codes/unexpected_entities` 校验；`tableTruncated=False` 不可信。
3. **精度**：落库取 `rawTable`（元）再 ÷10000 转万元；不要解析 `table` 的 `亿/万` 字符串（2/3/4 位小数不统一）。
4. **Today 身份校验**：必须核对 `field.startDate == 目标交易日` 且 `condition` 的时间窗口 == 当日，并核对实时块 as-of 分钟戳已过 15:00；三处任一不符即拒收。
5. **回补**：p4 证明同一端点可按日期区间问句回读历史日序列（8 个交易日一次取回），可用于收盘后补采/校验，但仅本单样本、未验证更早区间深度与是否重述。

---

## 4. 子问题 3：09:25 竞价过滤器数据面（源码 + 只读 SQL）

### 4.1 `auction_snapshot` 业务池精确构成

源：`src/qstock_cli/auction_pool.py:29-33,61-121`；`src/qstock_core/read_model/repository.py:168-184`；`src/qstock_cli/tools_auction.py:35-41,286-300,342`。

- 池 = **当日 `zt_pool` 三池（`pool_type ANY ('zt','dt','zb')`，`SELECT DISTINCT stock_code … trade_date=池日`，`auction_pool.py:86-91`）∪ 当日成交额前 75**。
- 成交额前 75 = `select_amount_rank(conn, pool_date, 75)`：`stock_daily_qfq` 当日 `amount` **非 NULL**、`ORDER BY amount DESC, stock_code ASC LIMIT 75`（`repository.py:176-180`；`AUCTION_AMOUNT_TOP_N=75`，`auction_pool.py:33`）。**`stock_daily_raw` 不参与**（`auction_pool.py:10`）。
- 并集去重（set of `stock_code`），`code_to_thscode` 映射不到的 code 跳过并计入 `unmapped`（不伪造后缀；`auction_pool.py:51-58,78-83`）；输出 `codes` 按 `stock_code` 升序（确定性）。**不含指数**（上游对指数返回 `3001 Target not found`，`auction_pool.py:11-14`）。
- 缺源策略：按已有源照落、`missing_sources` 披露；**全源无池才落 error**（`tools_auction.py:301-332`）。
- 分批：`AUCTION_BATCH_MAX = 100`（`src/qstock_cli/adapters/fuyao_adapter.py:337`，官方 `thscodes ≤100` token）；`_chunks(thscodes, 100)`（`tools_auction.py:342`）。

**本机只读 SQL（2026-12-24 15:34 CST，`qstock_prod`）实测池大小**：

| 池日 | `zt_pool` zt / dt / zb 行数（=去重码数） | zt_pool 三池去重 | 成交额前 75 | **并集去重后池大小** | 分批数(≤100) |
|---|---|---|---|---|---|
| 20261222 | 36 / 27 / 28 = 91 | 91 | 75 | **160** | 2 |
| 20261223 | 35 / 18 / 35 = 88 | 88 | 75 | **160** | 2 |

（`stock_daily_qfq` 20261223 共 5224 行，其中 `amount IS NULL` 9 行——即 top75 从 5215 个非空额里取前 75。20261224 当日 `zt_pool` 与 `stock_daily_qfq` 尚无行（未跑 close）。）

### 4.2 `stage=final` 门与 09:25 门（精确条件）

`src/qstock_cli/tools_auction.py:73-75,88-114`：

```python
AUCTION_FINAL_READY = (9, 25)                       # line 75
def _auction_gate(now=None, trade_date=None):       # line 93
    current = (now if now is not None else _local_now()).astimezone(_TZ8)   # 104
    today = today_str(current)                      # 105
    effective = trade_date or today                 # 106
    if not is_trading_day(effective):               # 106
        return effective, "非交易日（…）无开盘集合竞价…"   # 107
    hour, minute = AUCTION_FINAL_READY              # 108
    if effective == today and (current.hour, current.minute) < (hour, minute):  # 109
        return effective, "交易日 … 尚未定盘（09:25 前…）…"  # 110-113
    return effective, None                          # 114
```

- 门在**发请求之前**判（`tools_auction.py:259-281` 命中即落 `planned_absent` 占位台账、零请求、退出码 0；`scheduler.py:1445` 把 `planned_absent` 计成功）。
- **比较粒度是分钟**：`(hour, minute) < (9, 25)` → **09:24:59 拒绝，09:25:00–09:25:59 放行**（没有秒级判断）。
- `effective != today`（历史/未来日期）时不施加 09:25 门，只判交易日历（`tools_auction.py:109` 的 `effective == today` 条件）；历史日期防线在 `tools_board.py:1902-1926`，future 在 `tools_board.py:620-639`（CLI 独立命令 `scheduler.py:1417-1445` 直接调 `fetch_auction_snapshot`，不经过这两个 board 门）。
- 上游 `stage=final` 的**实际可读时点（09:25 还是更晚）标为待验证**（源码注释 `tools_auction.py:28,73-75`：“`final` 实际可读时点（09:25 还是更晚）待验证”；本票未实测上游）。

### 4.3 `auction_opportunity` 的 09:25 门与历史日期门

- 当日路径 `fetch_auction_opportunity(trade_date=None)`（`tools_opportunity.py:67-239`）：
  - 未来日期直接拒收（`99-110`：`trade_date > today_str(now)` → error `unsupported`，零请求）；
  - 调同一个 `_auction_gate(now, trade_date=trade_date)`（`tools_opportunity.py:111`，`from .tools_auction import _auction_gate` 在 `87`）→ 非交易日或当日 09:25 前 → `planned_absent`（`113-133`）。
- 历史路径 `backfill_auction_opportunity(start, end)`（`tools_opportunity.py:266-343`）：按本地交易日历逐日调 `fetch_auction_opportunity(now=now, trade_date=day)`（`317`）；此时 `_auction_gate` 的 `effective != today` → **不再受 09:25 门约束**（模块头注 `24-31,79-81` 明写“历史日不走 09:25 定盘点门”）。已 `ok`/`empty` 日跳过、`--force` 重跑（`314-316`）；`daily_limited`/`config_error` 或连续 3 日失败熔断（`243,334-341`）。
- CLI 入口 `scheduler.py:1448-1516`：无参 → `fetch_auction_opportunity()`（当日，走 09:25 门）；`--date` / `--start/--end` → `backfill_auction_opportunity`（历史，不走 09:25 门）；`_ensure_schema_for_write(tool)`（`scheduler.py:877-892`）只做建表保障，**不含任何时段判断**。
- **历史日期门（board 层）**：`tools_board.py:171-183` 定义
  - `REALTIME_SECTIONS = ("indices","boards","auction_snapshot","auction_opportunity","snapshot","index_daily","stock_daily")`（`175-178`）
  - `CLOSE_EOD_HISTORY_SECTIONS = ("indices","boards")`（`182`）
  - 拒绝条件（`1902-1926`）：`effective < today and name in REALTIME_SECTIONS and not (close_eod and name in CLOSE_EOD_HISTORY_SECTIONS)` → 落 `unsupported` + `detail="realtime_section_no_backfill"`、零请求零业务行。**竞价两段不在 `CLOSE_EOD_HISTORY_SECTIONS` 内** → 在 `close`/`close_eod` 路径下历史日期一律拒收；独立 CLI `auction-opportunity --date/--start/--end` 走的是 `tools_opportunity` 回补链，**绕开 board 门**（这就是历史竞价机会能回补、而 `close` 不能的原因）。
- `tools_board.py:592-762` 两个 section 包装：`auction_snapshot` 生产路径固定 `pool=True`（`640-642`）、`auction_opportunity` 生产路径不带日期（`729`）。

### 4.4 盘中禁写守卫：`is_trading_time` 精确起止与竞价两段的实际行为（关键）

**`is_trading_time` 定义（`src/qstock_core/utils/dates.py:114-122`）**：

```python
_SESSION_OPEN = time(9, 30)     # line 115
_SESSION_CLOSE = time(15, 0)    # line 116
def is_trading_time(now=None) -> bool:   # line 119
    now = (now or datetime.now(_TZ8)).astimezone(_TZ8)   # 121
    return is_trading_day(now.strftime("%Y%m%d")) and _SESSION_OPEN <= now.time() <= _SESSION_CLOSE  # 122
```

- **起止 = 交易日 `09:30:00`（含）~ `15:00:00`（含）**，东八区；**不包含 09:25–09:30**（09:25:00–09:29:59 一律 False；恰好 15:00:00 为 True，15:00:00.001 起 False）。
- **调用方只有 4 处**（对 `src` 全量 grep `is_trading_time`）：
  - `src/qstock_cli/tools_morning.py:373`（当日且交易时段 → 报错拒采）
  - `src/qstock_cli/tools_init.py:126`（`defer_today = today if is_trading_time(now) else None`，盘中当日行延后不落）
  - `src/qstock_cli/tools_index.py:116`（同样的 defer）
  - `src/qstock_cli/tools_backfill.py:123`（`end_d == today and is_trading_time(now)` → error 拒回补）
  - `src/qstock_core/utils/dates.py:125-138` `last_closed_trading_day`（`close` 收盘门禁用）。
- **`auction_snapshot` 与 `auction_opportunity` 两条链路（`scheduler.py:1417-1516` → `tools_auction.py` / `tools_opportunity.py` / `tools_board.py:592-762`）不调用 `is_trading_time`，也没有任何等价的时间段拦截**：
  - 独立 CLI `qstock-scheduler auction-snapshot …` / `auction-opportunity`（当日）: 唯一时间门是 `_auction_gate` 的 **09:25 下限**。→ **09:25:00–09:30:00 运行会放行（真发上游请求并落库）**；甚至 09:30–15:00 盘中运行也**不会被盘中禁写拦**（对这两段不存在盘中禁写防线）。
  - `close`（`close_eod=True`，`scheduler.py:300-325`）**会拦**：`tools_board.py:1850-1881` 收盘门禁要求“目标日为交易日且 ≤ `last_closed_trading_day()`”，`last_closed_trading_day`（`dates.py:125-138`）= 交易日 15:00 起才算当日、否则取前一交易日 → **09:25–09:30（以及整个 15:00 前）跑 `close` 缺省当天会被整体拒绝**（`close_target_not_closed`，所有段零上游零业务写，exit 1）。launchd 的 `close` 挂在交易日 **20:30**（`docs/scheduler-launchd.md:12`）→ 生产线里 `auction_snapshot` 其实是晚间 20:30 close 顺带抓的“当日竞价快照”。
- 对比：真正被盘中禁写拦截的是行情类当日行（morning/index/backfill/init）；竞价两段因为天然是时点事实（09:25 定盘后不变）没有加这道防线，**这不是 bug 而是设计空白**，本票只陈述事实不修改代码。

**在 09:25:00–09:30:00 做竞价红绿灯过滤的可行/不可行边界**：

| 操作 | 09:25:00–09:30:00 行为 | 依据 |
|---|---|---|
| `qstock-scheduler auction-opportunity`（当日无参） | **放行**（09:25:00 起；会发约 42 页请求，单日 840 条 ÷20；本机实测历史日 37–83 页） | `tools_opportunity.py:111`、`tools_auction.py:109`；`COST_DISCLOSURE` `tools_opportunity.py:60-64` |
| `qstock-scheduler auction-snapshot --codes …` | **放行**（09:25:00 起；会真发请求并落 `auction_snapshot`） | `tools_auction.py:109, 245-300`；`scheduler.py:1417-1445` |
| `qstock-scheduler auction-snapshot --pool` | **放行但池为空/缺源**：`--pool` 依赖当日 `zt_pool` 与 `stock_daily_qfq` 的当日行，而这两张表是晚间 20:30 `close` 才产出 → 09:25 时 `zt_pool`/`amount_top75` 两源皆空 → 走 `error`（“全源无池 → 零请求零写行”），除非前一晚数据被当成目标日。**09:25 想抓只能 `--codes` 显式代码** | `auction_pool.py:86-97`；`tools_auction.py:287-332`；`scheduler.py` 20:30（`docs/scheduler-launchd.md:12`） |
| `qstock-scheduler close` | **被拒**（整体收盘门禁 `close_target_not_closed`，含 auction 两段零请求） | `tools_board.py:1850-1881`；`dates.py:125-138` |
| 09:25–09:30 之后（如 09:25:03 起）再跑 `auction-opportunity` | 可覆盖全部信号（本机 12-22/23 最晚 `warn_timestamp` 09:25:02；全表最晚亦 09:25:02） | SQL 见 §4.5 |
| `stage=final` 是否 09:25:00 就能读到定盘值 | **未知/待验证**（源码自标“待验证”） | `tools_auction.py:28,73-75` |

### 4.5 只读 SQL 结果（本机 `qstock_prod`，2026-12-24 15:33–15:35 CST）

**（1）`auction_opportunity` 20261222 / 20261223 与 09:25:00 边界**

`warn_timestamp` 是 **epoch 毫秒 bigint**（`1797902700000` ↔ `2026-12-22 09:25:00` UTC+8）。边界按 `to_timestamp` 换算的当日 09:25:00 毫秒值比较：

| trade_date | 总行数 | `> 09:25:00` 行数 (占比) | `= 09:25:00` 整 | `< 09:25:00` | 最早–最晚 `warn_timestamp`（CST） | 按 (trade_date, ticker) 去重行数 | 每票 `warn_type` 数 |
|---|---|---|---|---|---|---|---|
| 20261222 | **537** | **79 (14.71%)** | 195 (36.31%) | 263 (48.98%) | 09:15:00 – 09:25:02 | 537 | max 1 |
| 20261223 | **623** | **71 (11.40%)** | 206 (33.07%) | 346 (55.54%) | 09:15:00 – 09:25:02 | 623 | max 1 |

- **去重口径不改变结论**：`ticker` 去重后仍是 537 / 623（每票每日恰 1 行、1 个 `warn_type`），`>09:25:00` 的 ticker 数 = 行数（79 / 71）。
- **全表（20260105–20261223，236 个交易日，193,772 行）**：`>09:25:00` = **34,081 行 = 17.59%** → 底稿的 “17.6% 在 09:25:00 之后触发” **是全表均值口径**；**这 2 天（14.71% / 11.40%）低于全表均值**。若只看这两天，09:25 后触发占比更小（约 1/7~1/9），09:25:00 及之前已触发 85.3% / 88.6%。其他日样本（只读 SQL）：20261218 = 13.08%、20261221 = 11.59%。
- `warn_type` 分布（行数 / 其中 >09:25:00）：

| trade_date | top warn_type (warn_name) 行数 / after |
|---|---|
| 20261222 | 68713 竞价抢筹 161 / **53**；68711 跌停试盘 109 / 0；68717 急速上涨 67 / 6；68714 竞价砸盘 57 / **12**；68710 涨停试盘 43 / 0；68718 急速下跌 38 / 1；68727 大卖单试盘 18 / 0；68716 大幅低开 15 / 3；68726 大买单试盘 13 / 0；68715 大幅高开 10 / 2；68721 买一剩余大 3 / 2；68712 涨停撤单 3 / 0 |
| 20261223 | 68713 竞价抢筹 168 / **48**；68711 跌停试盘 157 / 0；68717 急速上涨 103 / 4；68718 急速下跌 52 / 0；68714 竞价砸盘 46 / **13**；68710 涨停试盘 40 / 0；68716 大幅低开 22 / 5；68727 大卖单试盘 15 / 0；68726 大买单试盘 9 / 0；68715 大幅高开 5 / 0；68712 涨停撤单 5 / 0；68721 买一剩余大 1 / 1 |

  → 09:25 后的增量几乎全部来自 `68713 竞价抢筹`（53 / 48）与 `68714 竞价砸盘`（12 / 13），即“09:25 定盘后才被打上的竞价类标签”；试盘类（68710/68711/68726/68727）全在 09:25 前。

**（2）`auction_snapshot` 与 `collection_log`**

- `SELECT count(*) FROM auction_snapshot` → **0 行**（表结构存在；本机 `qstock_prod` 尚无任何竞价快照）。底稿所说“2026-12-23 一天 160 行”是另一份环境/更早时刻的观测，**本机当前为 0**。
- `collection_log` 中 `section='auction_snapshot'` → **0 行**（从未尝试记录）。
- `collection_log` 中 `section='auction_opportunity'` → **237 行**（236 ok + 1 error：`20260105` `fetch_failed` “业务键缺失/非法（item #1: thscode=None…）整批拒绝”，`started_at` 2026-12-22 15:57 CST）；写于 `mode=history`，最大 `trade_date=20261223`。
- 最近两日（本次只读查询直接看到）：`20261223` `detail="date=20261223 mode=history requests=40 rows_fetched=796 written=623 upstream_total=796 duplicates=173"`（started 2026-12-24 10:52:44 CST）；`20261222` `requests=37 rows_fetched=733 written=537 upstream_total=733 duplicates=196`（10:52:16 CST）。→ 历史单日实际翻页 37–83 页（`auction_opportunity` 的回补成本），不是约 42 页的当日体量；这两日 `rows_fetched` 733/796 < 840 也低于 20261221 的 840。
- 本机 `auction_snapshot` 无历史台账/行 → **“每天落多少行”本机不可证**，只能由池大小推：按 §4.1 池 160 只、`auction_snapshot` 主键 `(trade_date, thscode)`，预期每日 ≤160 行、2 批请求（与底稿 12-23 的 160 行数吻合，作为间接一致证据）。

---

## 5. 未验证项 / 待下一交易日实测清单

1. **盘中（09:30–15:00）与盘前（09:25 前）的 mx-data 资金流语义**：本次只在 15:30 抓到（已收盘后）。需在下一交易日 09:24、09:26、10:00、14:57 各 1 次问同一句（5 只批次），核对：实时块 `headName` 分钟戳是否随查询分钟走；`field.startDate` 是否仍为当日；09:25 前是否回上一交易日值；盘中值是否 < 收盘终值（当日累计）。
2. **`auction/snapshot` 上游 `stage=final` 的真实可读时点**（09:25:00 还是更晚）与 09:25–09:30 实际返回（源码 `tools_auction.py:73-75` 自标待验证；本票未发该上游请求，避免跨源 DDL/上游探针）。
3. **09:25–09:30 之间运行 `qstock-scheduler auction-snapshot --codes` / `auction-opportunity` 的真实上游响应与落库**（本票只做静态链路判定 + 历史台账核对，未在该时间窗实跑）。
4. **妙想单问句实体上限是否恒为 5**（仅 15 只、两次；未测 6/7/8 只的边界；底稿“8 只回 5 只”与本票一致）以及长 batch 拆分后是否每批都稳定。
5. **FY1/FY2/FY3 与自然年的官方映射**（靠 yoy 恒等式 + 本地年报量级互校推断；上游 `field`/`nameMap` 无说明字段）；以及历史 as-of 序列是否被重述（能否当 PIT）。
6. **主力/超大单净流入的绝对值正确性**（本票未做第三方真值比对；仅验证跨 DTO/跨问句一致性）。
7. **`stock_daily_qfq` 从 09:25 时点是否可能已有“当日”行**（本票只确认本机 20261224 暂无行；若未来某流程盘前写入当日行，`--pool` 在 09:25 可能得到带昨收/缺额的池，未验证）。

---

## 6. 复现要点

- 妙想：`MxClient().query(问句)`，`NO_PROXY='*'`，`MX_APIKEY` 进程内注入；6 条问句原文见 §1；解析路径 `body["data"]["data"]["searchDataResultDTO"]["dataTableDTOList"]`；`headName` 在 `DTO.table["headName"]` / `DTO.rawTable["headName"]`；数值取 `rawTable`，单位优先看 `field.unitName`（水平表为 null 时按元/字符串后缀反推；港股行 `unitName=元` 实际是港元）。
- 只读 SQL：`PGOPTIONS='-c default_transaction_read_only=on' psql -h /tmp -p 5432 -d qstock_prod`；`warn_timestamp` 毫秒 epoch 与当日 09:25:00 比较用 `extract(epoch FROM (trade_date||' 09:25:00')::timestamp AT TIME ZONE 'Asia/Shanghai')*1000`。
- 代码引用：`src/qstock_core/utils/dates.py:114-122,125-138`；`src/qstock_cli/tools_auction.py:73-75,93-114,259-332,342`；`src/qstock_cli/tools_opportunity.py:99-133,243,266-343`；`src/qstock_cli/tools_board.py:171-183,1850-1881,1902-1926,1960-1979,620-642,709-729`；`src/qstock_cli/auction_pool.py:29-33,61-121`；`src/qstock_core/read_model/repository.py:168-184`；`src/qstock_cli/scheduler.py:300-325,877-892,1417-1516`；`src/qstock_cli/adapters/fuyao_adapter.py:337`；`docs/scheduler-launchd.md:12`。
