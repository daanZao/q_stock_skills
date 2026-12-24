# 海外收盘锚点篮子公开行情源与妙想 mx-data 供给只读探针（研究票 #419）

- **日期与测试时刻**：2026-12-24（周四）15:28–15:35 UTC+8（07:28–07:35 UTC）。当时美股 12-24 常规时段尚未开盘，**上一已收盘美股交易日 = 2026-12-23（周三）**（腾讯 `qt.market` 状态串自证：`US_close_未开盘`、`NEWUS_close_未开盘`，`SH_close_已收盘`；见 §1）。
- **网络条件**：macOS 本机**直连**（所有探针进程设 `NO_PROXY='*' no_proxy='*'`，绕过系统代理 `127.0.0.1:7897`）。实测公网请求耗时 0.31–2.66 s（新浪日 K 最大单请求 2.66 s、638 KB）；未使用代理做对照。
- **样本范围与局限**：单轮小样本、串行请求；**任何一次/一轮结果都不代表长期 TPS、限流阈值或全市场可用性**（AGENTS.md 数据源纪律）。腾讯 12 次 + 新浪 16 次公开 HTTP，妙想 `mx-data` 10 次（硬上限 15 次，串行、间隔 1.6–3 s）。**零业务库写入**；未调用 `mx_search`/`MxClient.search`/`save_conclusion`/`qstock-scheduler` 任何命令；未连任何数据库；未读写任何 API Key 值（只在进程内按 `.env` 补 `MX_APIKEY` 存在性 = True）。
- **一手材料**：本文件 + 同目录脱敏样本 `docs/research/2026-12-24-overseas-close-source-samples.json`（含 28 条公开请求明细、字段级样本、mx-data 10 次调用台账与结构片段；已剔除 requestId/questionId/密钥）。
- **分支**：`research/overseas-close-source`（调研分支，不开 PR、不合并、不动任何 Issue 状态）。
- **样本路径约定**：`qstock_core.runtime.mx_client`（`src/qstock_core/runtime/mx_client.py:15` `ENDPOINT = https://mkapi2.dfcfs.com/finskillshub/api/claw/query`，`:35-37` `query(tool_query)` 发 `{"toolQuery": ...}`）；本次显式设 `PYTHONPATH=<本 worktree>/src` 并自检 `mx_client.__file__` 指向本 worktree。

---

## 0. 结论摘要

### 0.1 可得性矩阵（2026-12-23 收益，全部为本次实测）

| 标的（建议内部 id） | 腾讯 `qt.gtimg.cn` 批量报价 | 腾讯日 K `fqkline` 历史 | 新浪 `hq.sinajs.cn` 报价 | 新浪 `US_MinKService.getDailyK` 历史 | 妙想 `mx-data`（`rawTable`） |
| --- | --- | --- | --- | --- | --- |
| **SOX 费城半导体** | ❌ `usSOX`、`us.SOX` 无返回行（`usHXC` 等同批有返回，说明是代码不存在而非请求失败） | ❌（同左） | ✅ `gb_sox`（=`gb_$sox`）9831.2648 / +1.75% | ✅ `symbol=.sox`，起始 **2014-01-16**，3,253 行，v/a 恒 0 | ✅ `SOX.GI`，9831.26 / +1.74507174% |
| **IXIC 纳斯达克综指** | ✅ `usIXIC`（`us.IXIC` 等价）25028.96 / +1.14% | ⚠️ 仅最后 1 行（见 §2.2） | ✅ `gb_ixic` / `gb_$ixic` 25028.9624 / +1.14% | ✅ `.ixic`，起始 2004-01-02，5,781 行 | ✅ `IXIC.GI`，25028.962 / +1.14354736% |
| **NVDA 英伟达** | ✅ `usNVDA` 140.81 / +4.36% | ⚠️ 仅 2 行（2011-06-02 + 最后 1 日） | ✅ `gb_nvda` 140.8100 / +4.36% | ✅ `nvda`，起始 1999-01-22，5,834 行 | ✅ `NVDA.O`，140.81 / +4.35781516% |
| **HXC 纳斯达克中国金龙** | ✅ `usHXC` 5490.88 / -0.02% | ⚠️ `day: []` | ⚠️ 必须 `gb_$hxc`；**`gb_hxc` 是另一只证券 HXC（23.85）会误命中** | ✅ `.hxc`，起始 **2019-05-21**，1,882 行，v/a 恒 0 | ✅ `HXC.GI`（名称「纳斯达克金龙指数」），5490.876 / -0.02214093% |
| TSM 台积电 ADR（扩展） | ✅ `usTSM` 349.85 / +0.80% | ⚠️ 仅 2 行 | ✅ `gb_tsm` 349.8500 / +0.80% | ✅ `tsm`，起始 2001-01-02，5,978 行 | ✅ `TSM.N`，349.85 / +0.79518281% |
| SPX 标普 500（扩展） | ✅ 代码是 **`usINX`**（`usSPX`/`us.SPX` 无返回行）7378.44 / +0.82% | 未测 | ✅ **`gb_inx` / `gb_$inx`**（`gb_spx` 空）7378.4399 / +0.82% | ✅ `.inx`，2004-01-02 起，5,784 行 | ✅ `SPX.GI`（标准普尔500指数）7378.44 / +0.82494428% |
| NDX 纳斯达克 100（备选） | ✅ `usNDX` 27865.04 / +1.22% | 未测 | ✅ `gb_ndx` / `gb_$ndx` 27865.0423 / +1.22% | ✅ `.ndx`，2014-02-18 起，3,232 行 | ✅ `NDX.GI`（entityTagDTO.secuCode=`NDX100`）27865.04 / +1.22339734% |
| 替代 ETF 候选（仅作备选） | ✅ `usSOXX` 143.13 / +1.79%、`usSMH` 451.68 / +1.76% | 未测 | ✅ `gb_soxx`、`gb_smh` 报价 | 未测 | 未测 |

**fuyao（同花顺官方 REST）无任何海外/美股端点**：官方仓库 `main` 的 `docs/api/page-map.json`（126 条端点）与 `docs/api/meta/tickers-list.md` 的 `asset_type` 枚举都没有美股/海外指数；本地 `src/qstock_cli/adapters/fuyao_adapter.py` 亦只接 A 股相关端点（见 §2.5）。

### 0.2 四问简明答案

1. **公开源（腾讯/新浪）**：新浪是本探针里**唯一同时具备「报价 + 多标的行级历史日 K」且带行级日期的公开源**；腾讯批量报价覆盖面好但 **SOX 缺失、SPX 要叫 `usINX`**，且 `fqkline` 对美股**不给历史日 K**（只回最后 1 个交易日，个股另附一条 2011-06-02 的锚点行）。新浪报价必须带 `Referer: https://finance.sina.com.cn`（不带实测 403）；指数与股票代码规则不同（`gb_$<I>` vs `gb_<t>`；日 K `.sox`/`.ixic`… vs `nvda`/`tsm`）。
2. **妙想 mx-data**：10 次调用全部 HTTP 成功（`code=0`）。点名 4 个核心标的（带代码）在「最近5个交易日收盘价和涨跌幅」与「最新价和最新涨跌幅」两种问法下**都 4/4 拿全、无多塞实体**；但存在**静默缺失**（3 标的批量问「收盘价和涨跌幅」时 3/3 日 K 表齐全、HQ「当前涨跌幅」只给 2 个，NDX 静默少给）、**单指标多实体会合并成 1 张宽表**（`dataTableDTOList` 只有 1 项、`code` 只填第一个实体，实体名在 `rawTable` 的键里）、**`entityTagDTO.secuCode` 不可作白名单键**（纳指综指实体 `IXIC.GI` 的 `secuCode` 写成 `NDX`，纳指 100 写成 `NDX100`）、**展示串 `table` 明显截断**（`2.503万`、`5491`），精确值必须读 `rawTable`（且 `rawTable` 值是**字符串**）。
3. **日期与时区**：三源在 2026-12-24 15:29 CST 均只给到 **2026-12-23** 这一美股交易日，且都能自证（新浪日 K `d` 字段、新浪 `gb_*` 的 `Dec 23 04:00PM EST`/`05:15PM EST` 字段、腾讯 `f30=2026-12-23 16:00:01`、妙想 `rawTable.headName=2026-12-23` 与 HQ `headName=2026-12-24 05:00`）。**注意任务书给的「夏令时 05:00 / 冬令时 06:00」与 UTC 换算不符**：应为**冬令时 05:00、夏令时 04:00（北京时间，次日）**，本次所有上游时间戳都与后者自洽（§4.1）。
4. **源角色（建议，不替决策票拍板）**：新浪「日 K + 报价」和腾讯「批量报价」适合做**主源候选**（零配额、行级日期自证、三源数值互相一致到 0.01）；妙想 `mx-data` 适合**对拍/补缺候选**，若让其参与落库必须带白名单 + `rawTable` 解析 + 完整性校验，并且**需决策票显式修订 ADR 0005 的「mx-data 不规格化、不落库」补记**。最终主源/白名单/落库契约由后续决策票拍板。

### 0.3 必须显式指出的口径纠正（供下游票复核）

- 任务书称「当前运行时刻大约在北京时间中午（美股尚未开盘，上一美股交易日 12-23 已收盘）」：实测运行时刻是 **2026-12-24 15:28–15:35 CST**（非中午），但「美股 12-24 尚未开盘、上一交易日 12-23 已收盘」成立。
- 任务书称「美股正常收盘对应北京时间（夏令时 05:00 / 冬令时 06:00）」：UTC 换算应为 **夏令时（EDT, UTC-4）16:00 ET = 20:00 UTC = 次日 04:00 CST；冬令时（EST, UTC-5）16:00 ET = 21:00 UTC = 次日 05:00 CST**。本次实测证据：妙想 HQ `headName="2026-12-24 05:00"` 对应 2026-12-23 16:00 EST 收盘；新浪 `Dec 23 04:00PM EST`；腾讯 `2026-12-23 16:00:01`；`zoneinfo` 换算 16:00 EST→21:00Z→05:00 CST、16:00 EDT→20:00Z→04:00 CST。**若沿用「夏令时 05:00 / 冬令时 06:00」，在夏令时会晚判 1 小时、冬令时会晚判 1 小时，直接影响盘前批「是否已收盘」的守卫**。

---

## 1. 探针时刻、市场状态与请求计数

| 项 | 实测事实 | 来源 |
| --- | --- | --- |
| 运行时刻 | 2026-12-24 15:28:36 – 15:35 CST（07:28–07:35 UTC），周四 | 各请求 `.meta.json` 的 `at`；样本 JSON `public_http_requests` |
| 美股状态 | 12-24 常规盘未开盘；美东当地 02:29 EST（12-24），处于盘前/延长时段 | 腾讯 kline `qt.market` 状态串 `US_close_未开盘\|NEWUS_close_未开盘\|USN_open_交易中`（15:29:05 CST 采集）；腾讯 `pandata.tag="after", season="EST", time="2026-12-24 02:29:01"`；新浪 NVDA `f24="Dec 24 02:29AM EST"` |
| 上一美股交易日 | **2026-12-23（周三）**，三源日线最后一行一致 | 新浪 `.ixic`/`.sox`/`nvda`…最后一行 `d="2026-12-23"`；妙想 `rawTable.headName[0]="2026-12-23"`；腾讯 `f30` 日期 2026-12-23 |
| 请求计数 | 腾讯 12 次、新浪 16 次、妙想 `mx-data` 10 次；fuyao 官方文档只读 4 次 `gh api`（未向 fuyao 发业务请求） | 本文件 §2/§3；样本 JSON |

**单请求耗时（实测，仅本轮串行直连）**：腾讯 `qt.gtimg.cn` 0.47 s（20 代码 1 次）；腾讯 `fqkline` 0.33–0.58 s（每次 1 代码）；新浪 `hq.sinajs.cn` 0.33 s（19 代码 1 次）；新浪日 K 0.31–2.66 s（0.17–0.64 MB/次，股票全历史 ~0.55 MB、指数 ~0.17–0.65 MB）；新浪无 Referer 探针 403 耗时 5.35 s（异常路径更慢）；妙想 `mx-data` 1.85–3.98 s/次。**以上只代表 2026-12-24 单轮样本，不代表长期 TPS**；建议实施期先按串行、单请求间隔 ≥1 s（对上游更友好可取 1.5 s）、单日全量篮子一次批量请求，待更多样本验证后再谈放量（标记「待验证」）。

---

## 2. 公开行情源实测（腾讯 / 新浪 / fuyao 文档）

### 2.1 腾讯批量报价 `qt.gtimg.cn`（`src/qstock_cli/adapters/tencent_adapter.py:87,93` 同名端点先例）

- 请求：`GET https://qt.gtimg.cn/q=usNVDA,usTSM,usAMD,usSOXX,usSMH,usIXIC,usNDX,usSPX,usINX,usDJI,usSOX,usHXC,us.IXIC,us.NDX,us.SPX,us.INX,us.DJI,us.SOX,us.HXC,usNVDA.OQ`，HTTP 200，GBK，4,854 B，0.47 s（15:28:36 CST）。
- 返回 15 行 `v_<code>="f0~f1~…~f72";`；**没数据的代码整行省略**（不是错误码）。
  - 有返回：`usNVDA`、`usTSM`、`usAMD`、`usSOXX`、`usSMH`、`usIXIC`、`usNDX`、`usINX`、`usDJI`、`usHXC`、`us.IXIC`、`us.NDX`、`us.INX`、`us.DJI`、`us.HXC`。
  - 无返回：**`usSPX`、`us.SPX`、`usSOX`、`us.SOX`、`usNVDA.OQ`**（即标普 500 用 `.INX`，SOX 在腾讯不存在；带 `us.` 前缀写法与不带前缀等价）。
  - `usHXC` 名称 `纳斯达克中国金龙指数`，代码字段 `.HXC`，值 5490.88 / -0.02%（与新浪 `gb_$hxc`、妙想 `HXC.GI` 一致）。
- 字段位（0 基，`~` 分隔）：`f0`=状态（本次 200）、`f1`=名称、`f2`=交易所代码（`NVDA.OQ` / `TSM.N` / `.IXIC` / `.HXC`）、`f3`=最新/收盘价、`f4`=昨收、`f5`=开盘、`f6`=成交量（股）、`f30`=**时间戳字符串**、`f31`=涨跌额、`f32`=涨跌幅（%）、`f33`=最高、`f34`=最低、`f35`=币种 `USD`、`f37`=成交额（美元）、`f46`=英文全称。样本（`usNVDA`）：`f3=140.81, f4=134.93, f5=133.91, f6=200505583, f30=2026-12-23 16:00:01, f31=5.88, f32=4.36, f33=141.33, f34=133.61, f37=27650044314`。
- **行级日期/时间戳**：`f30` 为带日期的字符串，日期部分 = 美股交易日，时刻为**美东时间**（依据：NVDA/TSM/AMD 为 `16:00:01`/`16:04:23`，指数为 `17:15:59`（IXIC/NDX/HXC）、`16:31:24`（INX）、`16:35:03`（DJI）；此时北京时间已是次日 15:29，故不可能是北京时间；与 ET 常规收盘 16:00 及指数收盘后定稿时点吻合）。**指数与个股的 `f30` 时刻不同**，不能假定恒为 `16:00`。
- **收盘值与盘中/盘后区分**：`f3`= 常规收盘价（本次 NVDA 140.81）；`qt.gtimg.cn` 这一行里未见独立的盘后价字段（`f9/f19` 等是否盘口/盘后未验证）。盘后/延长时段价只在 `fqkline` 响应的 `pandata` 中出现（§2.2）。
- 未验证：美股盘中/盘前时段 `f3`、`f30` 是否随盘中价变化（本次全部在美股闭市后采样）。

### 2.2 腾讯日 K `fqkline`（两台宿主机均可用；对美股**不提供历史**）

- 两台域名本机 DNS 均解析成功、均 HTTP 200：`web.ifzq.gtimg.cn`（183.194.190.141）与 `proxy.finance.qq.com`（36.155.207.184）；返回体字节一致（1,768 B；本次不能复现「web.ifzq DNS 失败」的现象）。
- 请求与结果（全部 `code=0`）：
  - `GET https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=usNVDA,day,,,10,qfq`（15:29:04 CST，0.33 s）→ `data.usNVDA.day` **只有 2 行**：`["2011-06-02","19.020","19.020","19.280","18.840","19701450.000"]` 与 `["2026-12-23","133.91","140.81","141.33","133.61","200505583"]`。
  - `GET https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param=usNVDA,day,,,10,qfq` → 同样 2 行；`param=usNVDA,day,2026-12-10,2026-12-24,10,qfq`（显式日期区间）→ **只回 1 行 `2026-12-23`**；`param=usNVDA,day,,,10,`（不带 qfq）→ 仍 2 行；`param=usNVDA,day,,,640,qfq`（count=640）→ 仍 2 行（**与 count 无关**）；`param=usTSM,day,,,5,qfq` → 2 行（2011-06-02 + 2026-12-23）。
  - `param=usIXIC,day,,,10,qfq` 与显式区间版本 → 都只有 1 行 `2026-12-23`；`param=usHXC,day,,,10,qfq` → **`day: []`（空）**。
  - 替代 controller：`GET https://web.ifzq.gtimg.cn/appstock/app/usKline/get?param=usNVDA,day,,,10,qfq` → `{"code":11,"msg":"Can't load controller:UsKlineController"}`；`GET https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=usNVDA,day,,,10` → 仍 2 行。
  - 结论：**腾讯 `fqkline` 对美股只能当「最后一交易日收盘行」用（含 O/H/L/C/V 与日期），不能作历史回补**；SOX 未测（报价端已无 `usSOX`），HXC 返回空 `day`。
- **盘后/延长时段字段（重要）**：响应 `data.<code>.pandata` 对个股携带 `{"last":"140.46","volume":"2526364","pct":"-0.25","netchange":"-0.35","time":"2026-12-24 02:29:01","tag":"after","season":"EST"}`（15:29:05 CST 采样）。即：`pandata.last=140.46` 是延长时段价（≠官方收盘 140.81），`pandata.time` 是**美东时间**的延长时段快照时刻，`tag="after"`。指数（IXIC/HXC）的 `pandata` 为 `last=-1` 空壳。另有 `qt.market` 状态串（含 `US_close_未开盘` 等多市场状态）。
- 未验证：`pandata` 在美股常规时段（09:30–16:00 ET）的 `tag` 取值与是否等于实时价。

### 2.3 新浪实时报价 `hq.sinajs.cn`（必须带 Referer；指数需 `$` 前缀）

- 请求：`GET https://hq.sinajs.cn/list=gb_nvda,gb_tsm,gb_ixic,gb_$ixic,gb_ndx,gb_$ndx,gb_spx,gb_$spx,gb_inx,gb_$inx,gb_dji,gb_$dji,gb_sox,gb_$sox,gb_soxx,gb_smh,gb_hxc,gb_$hxc,gb_amd`，头 `Referer: https://finance.sina.com.cn`（`src/qstock_cli/adapters/sina_adapter.py:62,65` 同款约定），HTTP 200，charset GB18030，5,010 B，0.33 s（15:29:49 CST）。
- 对照探针：**不带 Referer** `GET https://hq.sinajs.cn/list=gb_nvda` → **HTTP 403 `Forbidden`**（9 B，5.35 s，15:34:43 CST）。与 `sina_adapter.py:65` 注释「上游校验，缺省 403」一致。
- 代码命中：
  - 命中：`gb_nvda`、`gb_tsm`、`gb_amd`、`gb_ixic`、`gb_$ixic`、`gb_ndx`、`gb_$ndx`、`gb_inx`、`gb_$inx`、`gb_dji`、`gb_$dji`、`gb_sox`、`gb_$sox`、`gb_soxx`、`gb_smh`、`gb_$hxc`。
  - 空/无行：`gb_spx`、`gb_$spx`。
  - **陷阱**：`gb_hxc` 有返回，但那是**名为 HXC 的另一只证券**（`23.8500`，`Dec 23 09:30AM EST`），**不是金龙指数**；金龙指数必须写 `gb_$hxc`（= `纳斯达克中国金龙指数 5490.8799 -0.02%`）。`gb_sox` 不带 `$` 也可用，但指数统一加 `$` 更稳。
- 字段位（0 基，逗号分隔；个股 38 字段、多数指数 38/30/31 字段）：
  - `f0` 名称、`f1` 最新/收盘价、`f2` 涨跌幅%、`f3` **更新时间字符串（北京时间近似）**、`f4` 涨跌额、`f5` 开盘、`f6` 最高、`f7` 最低、`f8` 52 周高、`f9` 52 周低、`f10` 成交量、`f11` 另一成交量字段、`f30` 成交额（NVDA `27630220920.4463`）。
  - 个股有**盘后字段**：`f21` 盘后价、`f22` 盘后涨跌额、`f23` 盘后涨跌幅%、`f24` 盘后时间（美东，`Dec 24 02:29AM EST`）、`f25` **常规收盘时间（美东）** `Dec 23 04:00PM EST`、`f26` 昨收（`134.9300`）。
  - 指数：`f25`=`Dec 23 05:15PM EST`（IXIC/SOX/NDX/HXC）、`Dec 23 04:31PM EST`（INX）、`Dec 23 04:35PM EST`（DJI）；`f26`=昨收；指数无盘后价（`f21-23` 为 0/`f24` 空）。
  - `f3` 性质实测：个股 `gb_nvda f3=2026-12-24 15:29:45`（≈请求时刻）、`gb_tsm f3=15:28:10`（滞后 80 s）、`gb_amd f3=15:29:40`；指数 `gb_$inx f3=05:31:44`（=ET `16:31` 换算到 CST，自洽）、`gb_$dji 05:35:25`、`gb_$hxc 06:17:00`（=ET 17:15 后 2 分钟）、但 **`gb_ixic f3=09:17:03`、`gb_sox 09:18:34`、`gb_ndx 09:17:11` 比 ET 收盘换算晚约 3 小时**（北京时间戳，具体上游刷新机制未验证）。
- **行级日期/时间戳与收盘 vs 盘中/盘后区分**：
  - 判断「行情归属哪一天」用 **`f25`（美东常规收盘时间）** 或（更稳）新浪日 K 的 `d` 字段；`f3` 只是北京时间刷新戳，**不能**当交易日依据（指数尤其不可靠）。
  - 收盘值 = `f1`（`140.8100`）；盘后/延长时段值 = `f21`（`140.4400`，`-0.37%`，`f24=Dec 24 02:29AM EST`）。两者明确分列，**不会把盘后价混进收盘价**。
  - 对照：腾讯 `pandata.last=140.46`、新浪 `f21=140.44`，两者盘后价差 0.02（供应方/时点不同），均与官方收盘 140.81 明显不同 → **盘后值不可当收盘值**。
- 未验证：新浪 `f3` 的刷新语义；盘中时段 `f1`/`f24`/`f25` 的更新行为。

### 2.4 新浪美股日 K `US_MinKService.getDailyK`（本次唯一可用的公开历史日 K）

- 端点（`src/qstock_cli/adapters/sina_adapter.py:51-56` 已使用同域 `vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/` 形态，但美股日 K 实为下列 URL）：
  - `GET https://stock.finance.sina.com.cn/usstock/api/json_v2.php/US_MinKService.getDailyK?symbol=<sym>`（JSON 数组，GBK；需 `Referer` 头，本次均带 `https://finance.sina.com.cn`）
  - `GET https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20t=/US_MinKService.getDailyK?symbol=nvda`（JSONP 包装，同一 payload；仅对 nvda 实测 1 次，553,664 B，1.33 s）
- 符号映射（实测）：**个股=小写裸代码**（`nvda`、`tsm`），**指数=点前缀**（`.sox`、`.ixic`、`.hxc`、`.ndx`、`.inx`、`.dji`）。错误写法返回 `[]`：`symbol=$ixic`、`$sox`、`$hxc`、`$ndx`、`$inx`、`ixic`（均 HTTP 200、2 字节 `[]`）；`https://stock.finance.sina.com.cn/global/api/json_v2.php/GlobalService.getDailyK?symbol=$ixic|$sox|.sox` → **HTTP 404**（3 次，均 16 B `File not found.`）。
- 行结构：`{"d":"YYYY-MM-DD","o","h","l","c","v","a"}`（全部为**字符串**）；**`d` 即行级美股交易日**。最后一行与报价/妙想逐项一致（见 §3.7）。
- 覆盖与深度（实测返回，不代表更早数据不存在）：
  | sym | 行数 | 首行 | 末行 | 备注 |
  | --- | --- | --- | --- | --- |
  | `nvda` | 5,834 | 1999-01-22 | 2026-12-23 | `a`（成交额）2017-07-11 前恒 0 |
  | `tsm` | 5,978 | 2001-01-02 | 2026-12-23 | `a` 2017-07-11 前恒 0 |
  | `.sox` | 3,253 | **2014-01-16** | 2026-12-23 | `v`、`a` 恒 0 |
  | `.hxc` | 1,882 | **2019-05-21** | 2026-12-23 | `v`、`a` 恒 0 |
  | `.ixic` | 5,781 | 2004-01-02 | 2026-12-23 | 有 `v`，`a` 恒 0 |
  | `.inx` | 5,784 | 2004-01-02 | 2026-12-23 | 有 `v`，`a` 恒 0 |
  | `.dji` | 5,783 | 2004-01-02 | 2026-12-23 | 有 `v`，`a` 恒 0 |
  | `.ndx` | 3,232 | 2014-02-18 | 2026-12-23 | 有 `v`，`a` 恒 0 |
- **量额精度/一致性问题（实测）**：
  - 个股 `v` 与报价一致（NVDA `200505556`，`tsm 8184784`），但腾讯 `f6=200505583` 与新浪差 27 股；成交额 `a` 被截断：NVDA `a=27630200000` vs 新浪 `f30=27630220920.4463`（差 20,920.45 美元）、TSM `a=2831350000` vs `2831354243.9638`（差 4,243.96）。
  - **指数 `v` 与快照不一致**：`.ixic` 末行 `v=6137567305` vs 新浪 `f10`/腾讯 `f6=6637260686`（差约 7.5%）；`.ndx` 末行 `v=1142218571` vs 新浪 `f10=1229321328`；`.inx` 则完全一致（`2125244772`）。→ 指数日 K 的 `v` 暂不可直接当事实，需决策/验证。
- 未验证：ETF 代码（`soxx`、`smh`）是否同样可取；`.sox`/`.hxc` 是否有更早历史；更深的历史最大跨度与分页（该端点一次返回全量，是否有截断未验证）。

### 2.5 fuyao 官方 REST 无海外行情端点（文档 + 代码证据）

- 官方仓库 `Hithink-Tech-Org/Financial-API`（`main`，2026-12-24 经 `gh api repos/Hithink-Tech-Org/Financial-API/contents/...` 只读拉取）：
  - `docs/api/README.md`（https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/README.md）业务域仅：公共基础数据（meta）、A 股、港股（仅新股/IPO）、指数与板块（`a-share-index`）、公募基金、期货、期权、资讯事件、全市场 dump；「时区：日期和交易日窗口按 `Asia/Shanghai` 解释」。
  - `docs/api/page-map.json`（同仓）：共 126 条端点，逐条 id 均为 `/api/a-share/**`、`/api/a-share-index/**`、`/api/fund/**`、`/api/futures/**`、`/api/options/**`、`/api/hk-share/ipo/**`、`/api/meta/**`、`/api/news/**`，**没有美股/海外指数/海外个股端点**。
  - `docs/api/meta/tickers-list.md`（https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/meta/tickers-list.md）：`asset_type` 可选值仅 `a-share`、`a-share-index`、`fund-otc`、`fund-etf`、`fund-lof`、`fund-reits`、`forex`、`futures`、`futures-commodity-index`、`options`；非法值 `code=1003`。**无 us/overseas 资产类型**。
- 本地适配器：`src/qstock_core/runtime/fuyao.py:93` `BASE_URL=https://fuyao.aicubes.cn`；`src/qstock_cli/adapters/fuyao_adapter.py:186-353` 端点均为 A 股三池/热榜/龙虎榜/打新/竞价/公告/标的列表；仓库全局搜索 `HXC|SOX|IXIC|NVDA|纳斯达克|费城|金龙` 在 `src/`、`docs/`、`skills/` 0 命中（`docs/research/2026-12-24-multi-dimension-review-research.md` 是主工作区未跟踪底稿，引用其结论时已标注）。→ 结论：**fuyao 当前不可作海外篮子来源**；此结论为文档+代码事实，未向 fuyao 发任何 HTTP 请求。

---

## 3. 妙想 `mx-data` 实测（10 次，≤15 上限）

调用方式：`qstock_core.runtime.mx_client.MxClient().query(q)` 纯 HTTP POST `https://mkapi2.dfcfs.com/finskillshub/api/claw/query`，body `{"toolQuery": q}`，`apikey` 从主仓 `.env` 进程内注入（不落盘、不打印；存在性 True）。未设置 `MX_QUOTA_FILE` 指向共享账本（未走 `MxQuota`，仅在临时目录记自有台账），共享 `~/.qstock-mcp/quota.json` 未被读写。

### 3.1 调用台账（全部 HTTP 成功、外层 `code=0`、`tableTruncated=false`）

| # | 时刻（UTC+8） | 问句（原文） | 耗时 | `dataTableDTOList` 形态 |
| --- | --- | --- | --- | --- |
| 1 | 15:31:59 | 费城半导体指数SOX、纳斯达克综合指数IXIC、英伟达NVDA、纳斯达克中国金龙指数HXC 最近5个交易日收盘价和涨跌幅 | 3.98 s | 8 项=4 张日K表（SOX.GI/IXIC.GI/NVDA.O/HXC.GI，各 5 行）+4 张 HQ「当前涨跌幅」表（顺序 SOX/HXC/IXIC/NVDA） |
| 2 | 15:32:43 | 费城半导体指数SOX 最近5个交易日历史收盘价（日K收盘价） | 3.05 s | 1 项 SOX.GI 日K（5 行 12-17..12-23） |
| 3 | 15:32:48 | 费城半导体指数SOX最新价和最新涨跌幅 | 1.86 s | 2 项：SOX.GI 日K（**6 行** 12-16..12-23）+ SOX.GI HQ（最新价 9831.26 / 涨跌幅 1.75%，`headName="2026-12-24 05:00"`） |
| 4 | 15:33:05 | 纳斯达克综合指数IXIC 最近5个交易日历史收盘价（日K收盘价） | 2.83 s | 1 项 IXIC.GI 日K（5 行） |
| 5 | 15:33:09 | 纳斯达克综合指数IXIC最新价和最新涨跌幅 | 2.12 s | 2 项：IXIC.GI 日K（6 行）+ HQ（`table` 最新价 **「2.503万」**，`rawTable` `25028.963`；涨跌幅 1.14%） |
| 6 | 15:33:22 | 英伟达NVDA最新价和最新涨跌幅 | 1.85 s | 2 项：NVDA.O 日K（6 行）+ HQ（140.81 / 4.36%） |
| 7 | 15:33:26 | 台积电TSM、标普500指数、纳斯达克100指数NDX 最近5个交易日收盘价和涨跌幅 | 3.42 s | 5 项：TSM.N / SPX.GI / NDX.GI 日K（各 5 行）+ **HQ 只有 TSM.N、SPX.GI（NDX.GI 的 HQ 静默缺失）** |
| 8 | 15:33:44 | 费城半导体指数SOX、纳斯达克综合指数IXIC、英伟达NVDA、纳斯达克中国金龙指数HXC 最新价和最新涨跌幅 | 3.51 s | 8 项=4 张日K表（**每张 6 行** 12-16..12-23）+4 张 HQ（最新价+涨跌幅齐全） |
| 9 | 15:34:07 | 费城半导体指数SOX、纳斯达克综合指数IXIC、英伟达NVDA、纳斯达克中国金龙指数HXC 最近5个交易日收盘价 | 3.60 s | **1 项：合并宽表**（`code="SOX.GI"`、`title="费城半导体指数(SOX.GI)(指数)等的收盘价"`；`rawTable` 的键是 4 个实体显示名） |
| 10 | 15:34:13 | 纳斯达克指数最近5个交易日收盘价 | 2.40 s | 1 项 IXIC.GI 日K（5 行）→ 消歧到**纳斯达克综合指数**（entityId 1000163978） |

### 3.2 响应结构与字段路径（真实路径；本次响应**无** `data.timestamp` 字段）

- 外层：`{success, status, code, message, data: {requestId, message, status, code, data: {...}}, stack, requestId}`。
- 明细在 **`data.data.searchDataResultDTO`**：
  - `dataTableDTOList[]`：数据表数组（见下）。
  - `condition`：解析后的任务（键 `search_data_task_0..N`，值 `[实体名, 指标串, "YYYY-MM-DD至YYYY-MM-DD"]`）；可用于核对问题被如何切分（Q1 4 个任务；Q9 4 个任务但输出合并成 1 表）。
  - `entityTagDTOList[]`：本次请求涉及的全部实体 `{entityId, fullName, shortName, secuCode, market, entityType, className, matchWord, …}`。
  - 其余：`questionId`（不引用）、`data.data.tableTruncated=false`（**静默缺失时也为 false，不能当完整性凭据**）、`protocolType="SEARCH_DATA"`。
  - 本次所有响应中**未找到 `timestamp` 类型的键**（全键遍历仅命中 `dataTableDTOList` 里含 `Date` 的键）；以上为扫描结论，若上游存在其它问题类型会带 timestamp，未验证。
- 单表 `dataTableDTOList[i]` 关键键：
  - `code`（如 `SOX.GI`/`IXIC.GI`/`NVDA.O`/`HXC.GI`/`TSM.N`/`SPX.GI`/`NDX.GI`）、`entityName`（如 `费城半导体指数(SOX.GI)(指数)`；合并宽表时被写成 `收盘价` 这类异常值）、`title`。
  - `dataType` / `dataTypeEnum` / `dataTableType`：**日 K 表 = `数据浏览器` / `DATA_BROWSER` / `NORM_TABLE`**；**实时/最新块 = `行情数据` / `HQ` / `NORM_TABLE`**。区分两者只能靠 `dataTypeEnum`/`dataType`。
  - `table`（展示串，带单位与截断）与 **`rawTable`（原始数值字符串，全精度）**：同构键=指标 returnCode 数组 + `headName` 数组。
  - `nameMap`：`{returnCode: 中文指标名, "headNameSub":"数据来源"}`（如 `325898=收盘价`、`326865=涨跌幅`、`ZXJ_f2_3=最新价`、`ZDF_f3_3=涨跌幅`、`8002=最新价`、`8004=涨跌幅`）。
  - `field`：只反映**该表第一个指标**的元数据（`returnCode/returnName/startDate/endDate/dateGranularity/apiCode/unit/unitName/tableType`）；**完整指标列表与单位在 `fieldSet[]`**（如 `fieldSet[0]={returnCode:325898, returnName:收盘价, unit:"2", unitName:"点"}`，`涨跌幅 unitName="100%"`）。`field.endDate` 为日期分钟 `YYYY-MM-DD 00:00:00`。
  - `dataUpdate`：`{"2026-12-23(日)": false}`（日 K 表）或 `{"2026-12-24 05:00": false}`（HQ 表）；布尔含义文档未定义（未验证，不要依赖）。
  - `indicatorOrder`、`dataPositionEnum="MetricLeftTimeTop"`、`jumpUrlList`（含 `indicatorId` 与日期，如 `…|121:2026-12-23`）、`fieldParameterStr`（如 `所查指标入参：涨跌幅：[复权方式]不复权；`）。
- **两种表形态（必须都兼容）**：
  1. **按实体分表（多指标）**：每实体一个 item，`rawTable` 键=`指标 returnCode`（如 `{"325898":[…], "326865":[…], "headName":[…]}`）。Q1/Q2/Q3/Q4/Q5/Q6/Q7/Q8 的后端日 K 是这种。
  2. **合并宽表（单指标 + 多实体）**：整个响应的 `dataTableDTOList` 只有 1 项，其 `code` 只等于**第一个实体**（Q9 是 `SOX.GI`），`entityName` 被错填成 `收盘价`；实体区分在 **`rawTable` 的键（实体显示名，含代码）**：`rawTable = {"费城半导体指数(SOX.GI)(指数)":[…], "纳斯达克(IXIC.GI)(指数)":[…], "英伟达(NVDA.O)":[…], "纳斯达克金龙指数(HXC.GI)(指数)":[…], "headName":[…]}`，`table` 键同构但值带单位。**只读 `dataTableDTOList[].code` 会漏掉 3 个标的**。
- **精度/展示差异（实测样例）**：
  - 日 K：`table.325898=["25028.96点",…]` vs `rawTable.325898=["25028.962","24745.98",…]`（指数 2–3 位小数保留不同：IXIC/HXC 3 位、SOX 2 位、NVDA/TSM/SPX/NDX 2 位）；`rawTable.326865` 为长小数（如 `1.745071740228351700` 表示 1.745…%），`table.326865="1.75%"` 四舍五入到 2 位。
  - HQ：`table` 会严重截断——IXIC 最新价 `"2.503万"` vs `rawTable "25028.963"`；HXC `table "5491"` vs `rawTable "5490.876"`；SOX `table "9831.26"`=`rawTable "9831.26"`。**一切精确值读 `rawTable`，拒绝 `table`**。
  - 同一交易日 IVX 类小差：HQ `rawTable` IXIC=25028.963 vs 日 K `rawTable`=25028.962（0.001 差）；HXC HQ=5490.876、日 K=5490.876；NVDA 140.81 一致。
- `table.headName` vs `rawTable.headName`：日 K 表 `table.headName="2026-12-23(日)"`（带星期），`rawTable.headName="2026-12-23"`（纯日期，**行级交易日**）；HQ 表两者都是 `"2026-12-24 05:00"`（**北京时间戳**，见 §3.5）。

### 3.3 实体映射与白名单陷阱（实测）

| 请求词 | `dataTableDTOList[].code` | `entityName` | `entityTagDTO.entityId` | `entityTagDTO.secuCode` | `className` / `entityType` | 判定 |
| --- | --- | --- | --- | --- | --- | --- |
| 费城半导体指数SOX | `SOX.GI` | 费城半导体指数(SOX.GI)(指数) | 1003396563 | `SOX` | 全球指数 / INDEX | 正确 |
| 纳斯达克综合指数IXIC（或单独「纳斯达克指数」Q10） | `IXIC.GI` | 纳斯达克(IXIC.GI)(指数) | 1000163978 | **`NDX`（错标）** | 全球指数 / INDEX | 值正确（25028.962=纳指综指），但 `secuCode` 与纳指 100 混名，**白名单勿用 secuCode** |
| 英伟达NVDA | `NVDA.O` | 英伟达(NVDA.O) | 1000200018 | `NVDA` | 美股 / SEC | 正确（`market=105`） |
| 纳斯达克中国金龙指数HXC | `HXC.GI` | 纳斯达克金龙指数(HXC.GI)(指数) | 1002991506 | `HXC` | 全球指数 / INDEX | 正确（上游名称是「纳斯达克金龙指数」） |
| 台积电TSM | `TSM.N` | 台积电(TSM.N) | 1000196415 | `TSM` | 美股 / SEC | 正确（`market=106`） |
| 标普500指数（未写 SPX） | `SPX.GI` | 标普500(SPX.GI)(指数) | 1000163992 | `SPX` | 全球指数 / INDEX | 正确（condition 里解析为「标准普尔500指数」） |
| 纳斯达克100指数NDX | `NDX.GI` | 纳斯达克100(NDX.GI)(指数) | 1000386329 | **`NDX100`** | 全球指数 / INDEX | 值正确（27865.04），但 secuCode≠code 后缀 |

建议（供决策票）：白名单键用 **`dataTableDTOList[].code`**（或合并宽表时从 `rawTable` 键解析括注的 `<SYM>.<EXCH>`，再校验）+ `entityTagDTO.entityId`（全局唯一）；**不要**用 `secuCode` 或 `entityName` 做白名单。

### 3.4 数值对拍（2026-12-23 收盘；三源一致到 0.01）

| 标的 | 新浪 hq `f1` | 新浪日K `c` | 腾讯 qt `f3` | 妙想日K `rawTable` | 妙想 HQ `rawTable` | 妙想 `pct`(raw) | 新浪 `f2` | 腾讯 `f32` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SOX | 9831.2648 | 9831.26 | ❌ 无 | 9831.26 | 9831.26 | 1.74507174% | 1.75 | — |
| IXIC | 25028.9624 | 25028.96 | 25028.96 | 25028.962 | 25028.963 | 1.14354736% | 1.14 | 1.14 |
| NVDA | 140.8100 | 140.81 | 140.81 | 140.81 | 140.81 | 4.35781516% | 4.36 | 4.36 |
| HXC | 5490.8799 | 5490.88 | 5490.88 | 5490.876 | 5490.876 | -0.02214093% | -0.02 | -0.02 |
| TSM | 349.8500 | 349.85 | 349.85 | 349.85（Q7） | — | 0.79518281% | 0.80 | 0.80 |
| SPX | 7378.4399 | 7378.44 | 7378.44（usINX） | 7378.44（Q7） | — | 0.82494428% | 0.82 | 0.82 |
| NDX | 27865.0423 | 27865.04 | 27865.04 | 27865.04（Q7） | **HQ 静默缺失** | 1.22339734% | 1.22 | 1.22 |

12-22（前一交易日）也对齐：SOX 9662.6352/9662.63/9662.64（新浪日K 9662.63 vs 妙想 9662.64，四舍五入边界差 0.01）；IXIC 24745.9796/24745.98/24745.98；NVDA 134.93/134.93/134.93；HXC 5492.0898/5492.09/5492.092；TSM 347.09；SPX 7318.07；NDX 27528.26。
与主工作区未跟踪底稿 `docs/research/2026-12-24-multi-dimension-review-research.md` 中的 12-23 观察值一致（纳指 +1.14%、SOX +1.75%、NVDA +4.36%、中国金龙指数 -0.02%）。

### 3.5 日期与时间戳语义（关键）

- 日 K 表：`rawTable.headName[0]="2026-12-23"` 是**行级美股交易日**，对应 `field.startDate="2026-12-17 00:00:00"`→`field.endDate="2026-12-23 00:00:00"`（虽然 `condition` 请求区间写 `2026-12-17至2026-12-24`，含当日 12-24；上游把 `endDate` 收敛到最近已收盘日 12-23）。**`field.endDate` 在「最近5交易日」问法下与行级日期一致，可以当"上游自证最近收盘日"的辅证**；但见下一坑。
- **`field` 日期在 "最新" 问法下不可信**：Q8（4 标的「最新价和最新涨跌幅」）里 IXIC.GI 与 NVDA.O 的日 K 表 `field.startDate=endDate="2026-12-23 00:00:00"`，实际 `rawTable.headName` 有 6 行（12-16..12-23）；另 Q3/Q5/Q6/Q8 的日 K 表统一 6 行（比请求的 5 日多 1 行）。→ 只以 `rawTable.headName` 为行级判据，`field` 仅作辅证/校验。
- **HQ 块 `headName="2026-12-24 05:00"` 是北京时间刷新戳**，对应 2026-12-23 16:00 EST 常规收盘（冬令时）= 12-23 21:00 UTC = 12-24 05:00 CST；`field.startDate=endDate="2026-12-24 00:00:00"`（按请求日构造，非交易日）；`dataUpdate={"2026-12-24 05:00": false}`。Q7 的 SPX.GI HQ `headName="2026-12-24 04:59"`（比同事晚 1 分钟的上游刷新差）。→ **HQ `headName` 不能直接当 `trade_date`，必须 `America/New_York` 转换后取日期**。
- 本次测试时刻（12-24 15:29 CST = 02:29 EST，美股 12-24 未开盘）下，HQ 返回的最新价=12-23 收盘价，**没有**看到 12-24 盘前的延长时段价（与腾讯 `pandata`/新浪 `f21` 给出 140.46/140.44 盘后价不同）→ 本次**不能判断** mx-data HQ 在美股盘中或盘前是否会给盘中值；**盘中/盘前语义标「待验证」**（底稿曾观察到盘中 HQ 时间戳如 `2026-12-23 23:35`，本次未复现）。
- `data.timestamp`：本次 10 次响应中不存在该键（见 §3.2）。
- Q1 4 标的 5 日行日期完整序列：`["2026-12-23","2026-12-22","2026-12-21","2026-12-18","2026-12-17"]`（4 个实体完全一致，无缺日）；Q3/5/6/8 的 6 日多出 `2026-12-16`。周末已剔除。

### 3.6 多实体问句的覆盖/缺失/多塞（实测边界）

- **4 核心一次问全（带代码、双指标）**：Q1（5 日收盘价+涨跌幅）8 项、4 实体齐；Q8（最新价+涨跌幅）8 项、4 实体齐。**无静默少给、无多塞无关实体**（两问的 `entityTagDTOList` 都只有这 4 个）。
- **3 扩展一次问全（双指标）**：Q7 日 K 表 3/3 齐（TSM/SPX/NDX），但 HQ「当前涨跌幅」块**只给了 TSM、SPX，缺 NDX**（`tableTruncated=false` 且无任何报错）。→ **静默少给复现 1 例**（落在 HQ 块，不在日 K 块）。下游若需要 HQ，必须逐实体核对 `dataTableDTOList` 是否含该实体 HQ 项，缺了要显式报 `missing`。
- **单指标多实体合并宽表**：Q9 只问「收盘价」→ 4 实体合并 1 表（§3.2 形态 2）。下游不能假定 item 数=实体数。
- **名称消歧（1 样本）**：「纳斯达克指数」解析为「纳斯达克综合指数」IXIC（Q10），与本次带 `IXIC` 代码的结果一致；但单样本不外推，实施期仍建议问句显式带中文全名+代码。
- 未验证：15 只以上批量是否会静默截断（底稿记过 8 只个股资金流只回 5 只）；本轮最多 4 只/句。

---

## 4. 日期与时区/节假日规则与可落地判据

### 4.1 美股常规收盘对应的北京时间（UTC 换算 + 实测自洽）

| 美国东部时段 | UTC 偏移 | 16:00 ET 对应 UTC | 对应北京时间（UTC+8） |
| --- | --- | --- | --- |
| 夏令时 EDT（2026-03-08 至 2026-11-01） | UTC-4 | 20:00 UTC | **次日 04:00** |
| 冬令时 EST（2026-11-01 至 2027-03-14） | UTC-5 | 21:00 UTC | **次日 05:00** |

实测自洽证据：妙想 HQ `headName="2026-12-24 05:00"`（冬令时 12-23 收盘）；新浪 NVDA `f25="Dec 23 04:00PM EST"`、SOX `Dec 23 05:15PM EST`；腾讯 `f30="2026-12-23 16:00:01"`。**任务书所写「夏令时 05:00 / 冬令时 06:00」与此不符，应按上表修正**（否则盘前批守卫会整体晚 1 小时）。

### 4.2 `trade_date` 取值与自证判据（建议方案，供决策票拍板）

- 定义：`trade_date` = **美股交易日（America/New_York 日历日）**；`quote_time` = 该日收盘时点（ET 当地时刻，或等价的 UTC/北京时间），**不固定假设 16:00**（提前收盘日不同）。
- 建议判据优先级（自证强度从高到低）：
  1. **行级日 K 日期**：新浪 `US_MinKService.getDailyK` 最后一行的 `d`；妙想日 K `rawTable.headName[0]`（`YYYY-MM-DD`）。两者互相校验 + 与请求时点比较（该日期必须 ≤ `run_date_ET`，且当 `run_at_CST` 早于该日收盘时点时不得等于 `run_date_ET`）。
  2. **报价时间戳（需时区换算）**：新浪 `gb_*` `f25`（`Dec 23 04:00PM EST`/`05:15PM EST`，美东时间、含 EST/EDT 标记）；腾讯 `qt` `f30`（`YYYY-MM-DD HH:MM:SS`，按美东解释）；妙想 HQ `headName`（北京时间戳，换算到 `America/New_York` 后取日期）。
  3. **市场状态串**（只作辅证，不单独定日期）：腾讯 `fqkline` 响应 `qt.market`（如 `US_close_未开盘`、`HK_close_圣诞节休市`）。
- 落库前硬校验（建议）：`trade_date` 必须等于三源（或主源+对拍源）日 K 末行日期；且 `run_at` 必须晚于 `trade_date` 的收盘时点（按美东日历 + 实际收盘时刻，含提前收盘）；不满足 → 不落库/标 pending，**禁止用 A 股 `trade_date` 填美股日期**。

### 4.3 节假日 / 周末 / 提前收盘 / 盘前批早于美股收盘的规则建议

1. **周末（周五收盘后到下周一 A 股开盘前）**：常态下最近已收盘美股交易日 = 上周五。但当周五美股休市（如 2026-12-25 圣诞）时，最近已收盘会退到更早的周四甚至周三（本例 2026-12-28 周一早盘采集时应取 **2026-12-24**，见下）。判据：日 K 末行日期 + 上游没有任何休市日行。
2. **美股节假日而 A 股正常开盘**：`trade_date` = **最近一个实际有收盘的美股交易日**（不是 A 股交易日，也不是「昨天」）。上游自证：日 K 末行 `d` 会**跳过**休市日；新浪 `f25` 仍是上一个交易日的 ET 时间；腾讯 `qt.market` 会显示 `未开盘/休市`。→ **规则：以「上游行级日期」为准，绝不按 `A股trade_date - 1 自然日` 推算**。
3. **提前收盘日（13:00 ET 常规）**：`trade_date` 仍为当日，但 `quote_time` 必须取上游实际时间（新浪 `f25`、腾讯 `f30` 会显示 13:00 附近；日 K 无时刻列，需由报价字段或市场日历补），**不要用 16:00 硬编码**。
4. **A 股早盘批早于美股收盘（例如 09:00–09:25 CST 采集，前一日美股收盘发生在 04:00–05:00 CST）**：正常情况前一日美股已收盘，可直接取「前一日 ET 交易日」；若采集时点跨越美股收盘时点（如 04:30 CST 夏令时/05:30 CST 冬令时前后）或 A 股有夜盘/跨时区任务，**必须**用 §4.2 的「`run_at` 晚于收盘时点」校验；不满足时取**再上一个**已收盘交易日并标 `stale=true`，或整批拒写。
5. **2026 年这次探针临近的实测边界（重要）**：2026-12-24（周四）是美股圣诞前夜（按交易所常规：**13:00 ET 提前收盘**，对应冬令时 **2026-12-25 02:00 CST**）；2026-12-25（周五）美股**休市**，而 A 股 12-25 为周五正常交易日。因此：
   - 2026-12-24 A 股日：最近已收盘美股日 = **2026-12-23**（本次实测已复核，三源一致）。
   - 2026-12-25 A 股日（周五）：若采集发生在 **12-25 02:00 CST 之前**（12-24 提前收盘尚未发生），最近已收盘美股日仍是 **2026-12-23**；发生在 **12-25 02:00 CST 之后**，最近已收盘变为 **2026-12-24（提前收盘 13:00 ET）**，`quote_time` 应取上游实际时间戳（约 13:00 ET），不是 16:00。
   - 2026-12-26/12-27（周末）与 2026-12-28（周一）A 股全天：最近已收盘美股日仍是 **2026-12-24**（12-25 休市、12-28 美股收盘在北京时间 12-29 05:00）；12-29 05:00 CST 之后才出现 `2026-12-28` 的收盘。
   - **上述「12-24 提前收盘 / 12-25 休市」为按交易所惯例推断**：本机 `www.nyse.com` 连接超时、`www.nasdaqtrader.com` 重定向到 `www.nasdaq.com` 后 HTTP/2 断流，**官方日历页未能一手核验（待验证）**；下游若依赖提前收盘时刻，请先取官方日历或直接以上游 `f25`/`f30` 的实际时间戳为准。

---

## 5. 结论与建议边界（建议供决策票，不替代拍板）

### 5.1 各源角色建议

| 源 | 建议角色 | 依据（均见上文） | 主要风险/限制 |
| --- | --- | --- | --- |
| **新浪 `US_MinKService.getDailyK` + `hq.sinajs.cn`** | **主源首选候选**（历史日 K + 收盘报价） | 四核心 + TSM/SPX/NDX 全部可得；行级 `d` 自证交易日；与腾讯/妙想 12-23、12-22 数值一致到 0.01；零配额 | 必须带 Referer（否则 403）；GBK；指数需 `$`/`.` 前缀，`gb_hxc` 误命中风险；`.sox` 仅 2014-01-16 起、`.hxc` 仅 2019-05-21 起；指数 `v` 与快照不一致；`a` 精度截断；非官方 API（无 SLA） |
| **腾讯 `qt.gtimg.cn` 批量报价** | **主源报价 / 对拍源**（实时/收盘快照） | 一次批量多代码、0.47 s、字段含时间戳；NVDA/TSM/IXIC/NDX/INX/DJI/HXC 正常；与新浪一致 | **SOX 缺失**（`usSOX`/`us.SOX` 无）；SPX 要叫 `usINX`；`f30` 对指数/个股时刻不统一；无独立盘后字段（盘后在 `fqkline.pandata`）；美股日 K 历史不可用（`fqkline` 仅 1 行） |
| **腾讯 `fqkline`** | 只作**当日收盘快照/应急**，**不可作历史源** | 美股只回最后 1 交易日（个股多 2011-06-02 锚点），显式区间/大 count 无效；HXC `day=[]`；`pandata` 可给出延长时段价与美东时间 | 只给 1 行、SOX 无 |
| **妙想 `mx-data`** | **对拍/补缺候选**（不建议作为唯一主源）；若参与落库须按下方「硬约束」 | 4 核心带代码问句两问都 4/4；日 K `rawTable.headName` 行级日期自证；数据与公开源一致；1 次调用可拿多标的（3–4 s/次） | **静默缺失**（Q7 HQ 缺 NDX）；**合并宽表**（Q9）；`entityTagDTO.secuCode` 错标（IXIC→NDX、NDX→NDX100）；`table` 截断（`2.503万`/`5491`）；`field.endDate` 在 "最新" 问法下失真；`field` 只带首指标（看 `fieldSet`）；HQ `headName` 是北京时间；无 `data.timestamp`；**ADR 0005 补记「mx-data 不规格化、不落库」需决策票显式裁决/修订**；配额外呼会占 500/日额度（`mx_quota.py:15`），实施期应复用 `MxClient` + `MxQuota` |
| **fuyao** | **不可用**（无海外端点） | 官方 126 端点清单 + `asset_type` 枚举 + 本地适配器均无美股/海外指数 | 若未来官方新增需重新评估 |

### 5.2 若选公开源方案（实施前需要在决策票拍板的点）

- 主源二选一：新浪日 K 单端点（`symbol` 按 `.sox`/`.nvda` 规则）做历史与收盘；报价用新浪 `hq.sinajs.cn` 或腾讯 `qt.gtimg.cn`（腾讯对 SOX 不可用，若统一批量则新浪更齐：`gb_sox`/`gb_$ixic`/`gb_nvda`/`gb_$hxc` 同一次请求全中）。
- 若用腾讯作报价，必须单独为 SOX 走新浪（混合源）或接受 SOX 缺失；且需定义「收盘价 vs 延长时段价」（腾讯 `f3` 收盘 / 新浪 `f1` 收盘，盘后 `f21`/`pandata.last` 一律不入收盘字段）。
- 历史深度：SOX 自 2014-01-16、HXC 自 2019-05-21（新浪实测起点），是否满足你的回填窗口需决策票确认；更早历史是否另有源未验证。
- 节流：本轮实测串行单请求 0.31–2.66 s，无法推断上限；建议初始 1 请求/秒、篮子合并到 1–2 次批量请求/日、失败退避、不并发（未验证参数，需实测记录）。

### 5.3 若选妙想落库（实施前硬约束，供决策票）

1. 用 `qstock_core.runtime.mx_client.MxClient` + `mx_quota.MxQuota`（`MX_QUOTA_FILE` 指向约定账本），单日固定槽位（建议 4 核心 1 次调用，不要按标的逐次调）。
2. 解析两类表形态（分实体表 + 合并宽表），白名单键用 `code`（或 `rawTable` 键括注代码）+ `entityId`，**禁用 `secuCode`/`entityName`**；未返回的实体记 `missing_entities`，多出的实体记 `unexpected_entities` 并拒绝入库。
3. 精确值只读 `rawTable`（字符串转 Decimal）；单位看 `fieldSet[].unitName`；`table` 只作人读展示。
4. 行级交易日取 `rawTable.headName`；HQ 的 `headName` 按 `America/New_York` 换算并与日 K 末行对齐；`field.endDate` 只作校验不作依据。
5. 必须显式修订/补记 ADR 0005（mx-data 不落库）与可能的 `CONTEXT.md` 术语；否则违反地图已声明的硬约束。

---

## 6. 已实测事实 / 代码或文档推断 / 待验证（三分清单）

**A. 已实测事实（2026-12-24 15:28–15:35 CST，直连；单轮样本）**
- 上述三源对 12-23 收益的全部数值、字段、状态见表；腾讯 `usSOX`/`us.SOX`/`usSPX` 无返回；新浪 `gb_hxc` 非金龙指数、无 Referer 403；新浪日 K 符号规则与各标的覆盖起点/行数；腾讯 `fqkline` 对美股只回 1 交易日；`pandata` 延长时段值与时间；妙想 10 次调用的 8 项/1 项形态、静默缺 HQ、secuCode 错标、`table` 截断、HQ `headName=2026-12-24 05:00`、无 `data.timestamp`；fuyao 文档无海外端点（`gh api` 只读）。

**B. 代码/文档/时区推算**
- 16:00 ET = 20:00 UTC = 04:00 CST（EDT）/ 21:00 UTC = 05:00 CST（EST）；任务书「05:00/06:00」错 1 小时。
- 2026 年美股 DST：3 月 8 日开始、11 月 1 日结束（美国现行规则推算）。
- 2026-12-24 圣诞前夜 13:00 ET 提前收盘、12-25 休市（交易所惯例推断，官方页本机不可达）。
- 本地代码：`tencent_adapter.py:86-93`、`sina_adapter.py:51-65`、`mx_client.py:15,35-37`、`mx_quota.py:15`、`fuyao.py:93`、`fuyao_adapter.py:186-353`。
- ADR 0005 补记与地图硬约束来自 issue #418 正文（未读 ADR 原文，引用时以地图文本为限，决策票需核原文）。

**C. 待验证（本次未测/不能断言）**
1. 所有源的长期 TPS/限流阈值/可用性；本轮只 28 次公开请求、10 次妙想。
2. 腾讯/新浪/妙想在美国常规时段（09:30–16:00 ET）、盘前（04:00 ET 起）、盘后（20:00 ET 后）的实时字段行为（本次采样在 02:29 EST，常规盘未开）。
3. 新浪 `f3` 北京时间戳对指数（09:17 vs 05:31）的刷新机制。
4. 新浪日 K 是否可取 ETF（`soxx`/`smh`）、是否有更早历史/截断上限；`.ixic`/`.ndx` 的 `v` 与快照不一致的原因归属。
5. 妙想 `mx-data`：历史最大深度（本轮只测 5–6 日）、盘中 HQ 时间戳语义（底稿 23:35 未复现）、`dataUpdate` 布尔语义、`tableTruncated` 之外是否有其它截断信号、>4 实体批量的静默截断阈值、是否可指定返回「收盘价 vs 盘前价」字段、`data.timestamp` 在其它问法是否出现。
6. 2026-12-24 提前收盘与 12-25 休市的官方日历一手核验（nyse.com 超时；nasdaqtrader 302→nasdaq.com HTTP/2 `INTERNAL_ERROR`）。
7. 妙想 HQ 在 12-24 收盘（提前闭市）后 `headName` 是否为北京时间 02:00 左右（而非 05:00）——需在 12-25 02:00 CST 后采样验证。
8. 腾讯 `f9/f19` 是否盘口/盘后字段；腾讯 `qt.market` 状态串完整取值表。

---

## 7. 未做/限制声明

- 未接业务库、未执行 `qstock-scheduler`、未调用 `mx_search`/`search`/`save_conclusion`、未开 PR/合并/改 Issue 标签、未修改主工作区任何文件（只读）。
- 未向 fuyao 发业务请求（官方文档经 `gh api` 只读 4 次）。
- 未做代理 vs 直连对照测速（本机已知系统代理 `127.0.0.1:7897` 会卡慢 HTTPS，本次统一 `NO_PROXY='*'` 直连）。
- 所有数值只对本轮样本负责；**单轮小样本不得写成长期结论**。

## 8. 证据 URL / 文件索引

- 样本：`docs/research/2026-12-24-overseas-close-source-samples.json`（28 次公开请求明细 `public_http_requests`；腾讯/新浪/mx-data 字段样本与结构；已脱敏）。
- 腾讯：`https://qt.gtimg.cn/q=<codes>`；`https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=<code>,day,<start>,<end>,<count>,qfq`；`https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?...`；`https://web.ifzq.gtimg.cn/appstock/app/usKline/get?...`；`https://web.ifzq.gtimg.cn/appstock/app/kline/kline?...`。
- 新浪：`https://hq.sinajs.cn/list=<codes>`（`Referer: https://finance.sina.com.cn`）；`https://stock.finance.sina.com.cn/usstock/api/json_v2.php/US_MinKService.getDailyK?symbol=<sym>`；`https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20t=/US_MinKService.getDailyK?symbol=nvda`；`https://stock.finance.sina.com.cn/global/api/json_v2.php/GlobalService.getDailyK?symbol=$ixic`（404）。
- 妙想：`POST https://mkapi2.dfcfs.com/finskillshub/api/claw/query`（`MxClient.query`）。
- 同花顺官方文档：https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/README.md ；https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/page-map.json ；https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/meta/tickers-list.md 。
- 本地代码：`src/qstock_core/runtime/mx_client.py:15,35-37`；`src/qstock_core/runtime/mx_quota.py:15`；`src/qstock_cli/adapters/tencent_adapter.py:86-93`；`src/qstock_cli/adapters/sina_adapter.py:51-65`；`src/qstock_core/runtime/fuyao.py:93`；`src/qstock_cli/adapters/fuyao_adapter.py:186-353`。
- 只读参考底稿（主工作区未跟踪，未提交、未修改）：`/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/docs/research/2026-12-24-multi-dimension-review-research.md`。
