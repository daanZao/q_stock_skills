# 主 Spec 蓝本（全文附件）05：数据缺口/待验证、验收标准与生产前置条件


---

## 7. 非目标、数据缺口、已推翻命题与待验证项清单

### 7.1 已证实事实、已推翻命题与待验证项分栏（Spec 纠偏纪律）

| 类别 | 命题 / 事实 | 证据与边界 | 对本 Spec 的约束 |
|---|---|---|---|
| **已推翻（隔离，禁再引用）** | 「报告 IR 公式为 `252*(f/d)/σ`、无根号；`TStat` 分母无 `√T`」 | #396 §3.1 Form XObject 矢量根号坐标（p17 `433.49<435.93<437.30`）+ Popoviciu 方差上界反证；#405/#402 已纠偏 | 本 Spec 唯一公式 `IR_report = √252·mean(f/d)/σ(f/d)`、`TStat = mean_IC/(σ_IC/√T)`；全仓禁再写无根号式 |
| **已推翻（隔离）** | 「RANK 切整数名次与 `(0,1]` 分位只是无损重标定 / 开平方或立方用 `^` 保护已足够」 | #413 实测在各自 `r/N_valid` 下 8 个 SV_PRES 偏离、32 个敏感，`Alpha108/115` 整数 `RANK^RANK` float64 溢出致非 NaN 塌至 97–114 只、0 天过 250 门禁；#402 采纳 `(0,1]` 使地图 `^` 幂保护迷雾自动作废 | `gtja191_v1` 锁 `RANK = average_rank/N_valid`（平局 average、`N_valid<30` 整截面 NaN），v1 无 int RANK 开关；40 敏感名单只作披露 |
| **已推翻（隔离）** | 「A149 固定 252 日历槽 `min_valid<=108` 可满足全个股截面 ≥99% 非 NaN」 | #413：固定槽 `min_valid=126` 个股非 NaN 均值仅 15.72%/20.55%；即使降到 90 也只有 80.63%/89.60%，测试网格 `[90,126]` 无 ≥99% 解 | 维持 C1 compact `min_valid=126, max_samples=252`；放宽测试只能在新 `formula_version` |
| **已推翻（隔离）** | 「比值化改写 VWAP 可作不改 `formula_version` 的退路」与「朴素 raw VWAP 混 qfq 价误差不大」 | #415：朴素 raw 混算落内率 0%（全市场 16.00%）；比值化改 AST 26/27 充分因子失真、非 RANK 4/4 严重失真 | 只准 `VWAP_qfq = VWAP_raw × m`；任何改 AST 比值化必须升 `formula_version`（且证据显示不值得） |
| **已推翻（隔离）** | 「默认 Tushare 单股 `balancesheet` 一把拉可拿全历史多 `f_ann_date` 版本且无截断」 | #450 实测：`000001.SZ` 恰 100 行截断（最早 `f_ann_date` 只到 `20100825`）；三组样本 `report_type` 全 `'1'`、多行同 `f_ann_date`（`n_end_dates_with_multiple_f_ann_date=0`），存在同键重复行 | 窄公告日分段 `<100` 行硬断言、确定性去重、P0 显式版本探针、`version_observation`/`restatement_bias` 诚实披露 |
| **已推翻（隔离）** | 「AP `PureExposures`/`PortfolioExposures` 可作 `f_k` 归因或 `corr_matrix` 作 `ξ` 输入」 | #453：收益方向反向 `P[u−N]/P[u]−1`、`Alpha` 实为等权均值复利、漏残差、斜率抹 0、`pinv` 病态、`corr_matrix` 换价后变化 0.0 | 首版准入白名单空集，Schema 禁 `exposure_attribution`；ξ 只用自研 `f_k` 时间序列 Pearson |
| **已证实（样本与条件内）** | `VWAP_qfq` 折算落内、Tushare 2000 积分核心接口起点与单位、`000905` `index_weight` 月末 500 行规律、`daily_basic` 2010-06 起点 | #415（5 股 20 事件 + 全市场 998 天只读统计）、#450（2026-12-26 11 次 Tushare 请求全部 `code=0`） | 预算档位与单位按已证实值写；长期 TPS/覆盖不外推，未覆盖项仍标待验证 |
| **已证实（本地资产）** | 非 Holdout 2,800 天面板与 FF3、IR 分布实测已完成并持久化到长期目录 | #413/#455 Resolution：长期根 `/Users/noasasme/Documents/qstock_research_data/issue-413`（staging 子目录含 `panel_full.npz` SHA `7af8c62a…`、`INPUT_SNAPSHOT_MANIFEST_FULL.json` `input_data_version = sha256:e6eaad2e…`、FF3 parquet SHA `965648c5…`、`DURABLE_ASSET_INDEX.json` 核验 9/9）；#455 `f_k` Parquet 2,321,605 行在 `research/455-alpha191-ir-distribution` 分支 commit `5440b84` | 下游非 Holdout 主研究/复算**优先零上游复用**这些已冻结资产（先跑 `verify_durable_assets_413.py` 复核）而非重烧 2 万次 baostock 请求；注意 #413/#455 残差为 39 行业列、价格主面板为固定公共锚 `P_common`、尾段 168 天 Tushare fill |
| **待验证（不得写成已验证结论）** | 印花税 2023-08-28 减半官方公告正文 URL 与生效日、主板 ST 2026-07-06 10% 官方文号、baostock `outDate` 与交易所摘牌生效日对齐 | #408 直连财政部/政府网/税务总局候选 URL 未取到正文；#397 库内实测幅度；#411 `outDate` 5/5 样本对齐交易所摘牌日但仍需 V1 全量确认 | 参数表可写代码，但 manifest 保持 `stamp_tax_official_text_verified=false`、`limit_rule_official_doc_verified=false`（及 outDate 对齐披露），P0 核官方原文后才改 true；**不得**伪标官方已核 |
| **待验证** | Tushare 财报非 `'1'` `report_type` 是否返回多 `f_ann_date` 版本、重复行全字段差异字段、`limit/offset` 分页可用性、按 `period` 全市场拉取行数上限、`income`/`cashflow` 长区间 100 行截断范围、`disclosure_date`/`index_member_all`/`stock_basic(list_status='D')`/`cashflow` 实测返回 | #450 §5 明示未在本轮 ≤15 预算内调用或未测显式参数 | 进 P0 受控只读探针（需用户确认 Tushare 请求预算，全部 ≤30 次探针内）；未探针前预算按已证实保守窄窗计，接口参数不擅自假定 |
| **待验证** | 其余 336 只未抽样退市股 `daily_basic` 存续期（尤其退市整理期）市值覆盖、退市股上游日线完备率、`query_stock_basic()` 全量页数与 `status=0`/`outDate` 全量分布 | #411/#450 只抽 `000018.SZ` 1 只 1 日有市值行；#411 5 只本地退市样本对齐摘牌日 | 全量 staging 后按 #411 官方退市 341 只 A 股名单做覆盖率审计并落 `universe_disclosure`；不为未抽样股编造完备率 |
| **待验证** | 一致预期 PIT 源、MSCI 官方完整 Handbook 参数（`3σ` 缩尾、`√ME` 权重、`CETOP`/`CMRA` 代理等均为平台惯例/代理）、东财 `stock_zh_a_gbjg_em` 退市覆盖与反爬阈值、`bond_china_yield` 历史深度与限流 | #401 §八/§十 | 标平台惯例/代理参数并披露残余暴露；外部探针失败走既定兜底链不硬刷（东财遇反爬停、中债 LOCF≤5 后 `rf=0`） |
| **待验证** | 上游长期性能与限流安全：Tushare 2000 积分官方标称 200 次/分、10 万次/接口/日的长期安全性，baostock 默认 50–888ms 随机节流长期安全性，fuyao 长期配额（本方案不依赖 fuyao），AP `quantile_html` 在全 A 真实面板上的单因子耗时/RSS（#403 的 ~26s 是 12.5M 合成随机面板 M5 单次样本） | AGENTS 数据源纪律；#399/#403 单轮合成样本实测 | 工程默认保守：Tushare 单实例串行间隔 `>=0.4s`（建议执行用 `>=0.5s`）、baostock 串行租约守 ADR 0019；真实小样本先验再放量；单次样本不外推长期结论 |

### 7.2 本地历史数据存量与幸存者偏差基线（#397/#410/#411 事实）

- 本机现役 `qstock_prod.stock_daily_qfq` 覆盖 `20120104` 起但属**非 PIT 可变 qfq 视图**（#397 实测 `K_i` 异锚、`is_st` 自 2026-12-02 因 `raw_identity` 硬编码 NULL 缺失——独立普通缺陷票 **#412 OPEN** 跟踪，不在本地图内修生产链）。`stock_daily_raw` 在现役库覆盖极短（#410 盘点 3,636 天中全市场 raw 仅 954 天 = `26.24%`）。退役旧库 `qstock.stock_daily_raw` 高质量段为 `20221230`–`20261117`（4,806,? ——#410 给精确值 **480 万行/5,375 股，0 缺日、自洽 100%**，另有 10 个 11 月末缺口日未覆盖），但**对 2012–2022 历史截面补退市/补窗前贡献为 0 行**（旧库内 151 只额外退市代码行全部在 `2022-12-30` 之后，且无 `is_st`）。
- **禁用数据源**：退役 `qstock.stock_daily`（18,047,778 行 legacy 表）存在 efinance `volume` 手/股混用（P50 比 `0.01`）、`close<=0` 非正价 **669,561 行**、差额法 qfq、除权假跌（`change_percent` 与真值仅 `38.16%` 相符）、`tradestatus` 全 NULL、7,959 行退市后幽灵行情（150 只对拍中 44 只存在）——**严禁**作为 raw、`m_t`、VWAP、退市或窗前来源。本地 fuyao 残片文件 `market-dump-daily-k-20261220.parquet`（61.9MB 断流残片非 `PAR1` 尾）已证实不可读，禁用。
- **退市幸存者偏差**：沪深交易所官方退市 A 股名单共 **341** 只（SSE 150 + SZSE 191；剔除 13+23 只 B 股行；SW 差集 353 中还含 3 只换码旧码与 12 只预分类残留，真实缺失于 qfq 的为 **338** 只，其中 **71 只** 2012 前已摘牌、**267 只**在 2012 后退市影响窗内截面）。2012 窗缺失 **649,017 stock-days**；真实 PIT 在市截面缺失率：**2012 末 `9.18%`、2015 末 `8.26%`、2020 末 `5.05%`、2024 末 `1.04%`**（非按 SW 无 `exit_date` 口径的 12.01% 虚高值）。方向非单向：纯多头反转/超跌 Top-N 超额与 IC/IR 偏乐观、回撤偏低估；动量多空 `Top−Bottom` 价差受 Bottom 输家缺失偏压缩。即便补退市名单，`非 ST` 过滤也不能免疫退市尾部（#411 样本 `600200` 最后 10 个活跃日 `isST=0` 仍 20 日跌 `-70.1%`，退市整理期无 ST 前缀但简称含「退」）。

### 7.3 实施前 P0 核验清单（不核完不得把对应 `verified` 标志置 true）

以下 P0 核验分两类：**官方公开网页原文核验（上游请求：仅公开 HTTP GET，不进 baostock/Tushare 配额；须记录日期/URL/HTTP 状态与原文摘录哈希）** 与 **受控接口探针（消耗对应源请求预算，须用户事前确认）**：

1. **印花税官方公告原文**：核验财政部/国家税务总局 2023 年第 39 号公告正式 URL 与原文正文，确认证券交易印花税减半（`0.001 → 0.0005`）自 `2023-08-28` 起执行；记录 URL、访问日期、原文快照 SHA256 到仓库文档，代码核验通过后才将默认运行 `stamp_tax_official_text_verified` 置 `true`（未核前 false，报告头部固定披露）。
2. **主板 ST 幅度调整官方文号**：核实主板风险警示股票（ST）涨跌幅限制自 `2026-07-06` 起由 `5%` 调整为 `10%` 的交易所官方公告文号与原文链接（#397 库内价格行为实测支持，文号待核）；核验 `limit_rule_official_doc_verified` 置位条件。同时确认创业板/科创板 ST 跟板块 `20%` 的官方规则依据（记录公告）。
3. **baostock `outDate` / 交易所摘牌生效日与 `delist_date`**：结合 #411 已核的交易所 `DELIST_DATE` 样本与含 `status="0"` 的 `query_stock_basic()` 全量名单（若授权拉取），核对 `outDate` 是摘牌生效日（最后交易日次日/下一交易日口径）还是最后交易日（#411 5/5 本地样本验证 `[list_date, delist_date)` 交易日数精确等于日线行数），确认后固定 staging 映射函数并在 manifest 写 `out_date_semantics_verified: true`（未核前 false，`delist_date` 优先用交易所官方摘牌日字段并在 `universe` staging 交叉验证）。
4. **Tushare 财报版本/分页/`period` 参数受控探针（需用户批准 Tushare 预算 ≤30 次，串行 `>=0.5s`）**：① 对 2 只有多次更正记录的样本股显式传 `report_type` 候选值（按官方文档枚举抽 `'1','4','5'` 等 ≤6 次）与全字段请求，核对是否出现不同 `f_ann_date` 版本、同键重复行的差异字段名；② 用 1–2 个样本测 `limit`/`offset` 分页参数是否生效与单次行数上限；③ 用 1–2 个报告期测按 `period`（如 `end_date` 报告期参数）全市场拉取的权限、行数与分页，以判断能否把全量财报 staging 请求从数万降到数百；④ 核对 `disclosure_date`/`stock_basic(list_status='D')`（各 ≤2 次）权限与 `delist_date` 字段。全部输出脱敏落 JSON（不含 token），结果写进 `factor_staging` 配置 manifest；未做该探针前代码不得依赖 `limit/offset` 或 `period` 全市场批量参数。
5. **积分有效期与凭证预检**：Tushare 2000 积分有效期官方为 **1 年**（#401 核实），执行大额财报 staging 前只检查 `TUSHARE_TOKEN` 环境变量非空并做 1 次最小权限调用确认积分档位仍有效（**不打印、不写 token 值**，日志/manifest 只出现变量名）。

---

## 8. 验收证据标准（任务流与下游实施票统一判据）

所有验收证据必须来自实际运行的命令输出与落盘工件哈希；超时/中断不算通过；提交或评审本身不触发重跑已通过的同一内容（AGENTS 评审与验证规则）。

### 8.1 因子定义库与算子层（`tests/factor` 零 PG 零网）

- **AST 与哈希金标**：191/191 `canonical_string` 经自建解析器 AST 往返序列化逐字相等、`sha256(utf8(canonical_string)) == definition_hash` 191/191 通过、`formula_set_hash` 对 `formula_set_hash_payload` 重算精确等于 `sha256:9c7ff72b…`；#402 stdlib 校验器逻辑等价检查通过；同 `formula_version` 不同哈希注册被拒。解析器禁 `eval` 由源码 AST 静态断言（`ast.Call` 中无 `eval`/`exec`）。
- **算子手算全集**：对 `operator_semantics` 每个键与 G 规则表逐项独立手算小样本断言，至少含：`RANK` 平局 average、NaN 不进 `N_valid`、`N_valid=29` 全 NaN / `30` 出值；`TSRANK` 平局与满 `n` 窗；`SMA` 首有效种子即输出、NaN 冻结状态与恢复；`CORR`/`COVIANCE` 固定 `n` 槽 `cnt=n−1` 输出 NaN（验满窗消歧）、`cnt=n` 出值、`COVIANCE` 分母 `n−1`、零方差 `CORR` 为 NaN 非 0；`WMA` `0.9^i` 归一、`DECAYLINEAR` `d..1` 权重；`REGBETA`/`REGRESI` 共线自变量下 `lstsq` 斜率/末端残差手算与 `inv` 爆炸对照、`REGRESI` 返回标量非向量、3 参以上可变参 `REGRESI(Y,X1..Xk,n)`；`HIGHDAY/LOWDAY` `0`=今天与并列取最近；`^` 正底任意指数/0 底正指数/负底整数与负指数 NaN/`1e200` 溢出 NaN/右结合；Kleene 三值（`False & NaN = False`、`True | NaN = True`、其他不确定 `NaN`、三元 `cond=NaN` 输出 NaN、掩码选择不被未选支 `inf` 污染）、`COUNT` 只数 `cond==True`、`SUMIF` 非破坏掩码且参数序 `(A,n,cond)`。`DELTA` 精确 27 因子列表由 AST 函数节点扫描得出并与 §3.4 27 编号集合相等（确认无 `DELAY` 误匹配）。
- **价格尺度/VWAP/SELF/FILTER 金标**：构造含除权跳变（如 `m_t` 从 `0.5` 变 `0.25`）与停牌日的 3–5 股小面板：`VWAP_qfq` 与同锚 qfq `[LOW,HIGH]` 落在允许舍入容差内、raw VWAP 混算被断言失败（或展示失真负面对照）；27 个 DELTA 因子逐日求值 `lag0 close` 相对 `raw_close` 误差 `<1e-12`，且同一次求值内所有价格叶子共享同一尺度（手算 1 个含 `CLOSE - DELAY(CLOSE,5)` 与 `VWAP-CLOSE` 小例精确验证）；`SELF` 从 `--start` 晚于锚起跑与从 `2010-12-22` 全跑的增量区间输出逐位相等（或误差 `0.0`）、检查点哈希篡改拒绝恢复；A149 compact 在构造条件序列下未满 126 输出 NaN、满 126 当日起非 NaN、随后大跌日攒样仍 ≥126 不回落；`m_t` 为 0/缺失或 `volume=0` 时 VWAP NaN 不填 0。

### 8.2 OLS、FWL 与病态矩阵反例（强制进验收）

- 构造共线哑变量（两行业列完全相同/全 0 行业列 + `UNKNOWN` 混合）、近共线病态矩阵（条件数 `~1e12`–`1e16`）截面：自研 Step1/Step2 用 `lstsq` 残差唯一且相对误差 `<1e-9`（与高精度独立 SVD/QR 参考对比），同时测试演示旧式 `inv(X'X)` 残差显著失真作为**负面对照**（测试里可以计算 `inv` 仅作反例对比，但生产 `src/qstock_factor` AST 扫描 `np.linalg.inv` / `numpy.linalg.inv` / `np.linalg.solve` / `scipy.linalg.solve` 调用点必须为 **0**）。
- FWL 自洽断言：同一截面 `S` 上 `[Z_1, U]` 联合 `lstsq` 系数块与分步投影残差 `lstsq` 系数差 `<1e-10`；单因子 `[Z_1, u_k]` 系数与 `R ~ Z_1 + X_k` 系数差 `<1e-10`；研究窗口 `T+K_max` 函数在 `research` 与 `apply` 中 import **同一函数对象**（模块路径断言唯一）。

### 8.3 Schema、Manifest、注册表与 Holdout 账本测试

- 本蓝本 `test_validate_blueprint.py` 的 10 项契约测试（当前已实测 10/10 通过）迁移/纳入实施仓库正式测试（`tests/factor/test_factor_schemas.py`），并补 `report190_no_a30_dev` 合法示例 Manifest 与 `broken` 下占位分支测试。原型兼容负例：`prototype`/`not_in_run_factors` 额外键、`external_input_status="partial_prototype_missing_vwap_and_ff3"`、任何嵌套 `sign` 键、`warmup_max_missing_slots` 缺失、改 `approval.approved_at` 前后 `manifest_hash` 不变断言全部自动化。
- 注册表并发/原子性测试：两个进程同时尝试把不同清单设为默认（模拟锁）最终只有 1 个指针且无半写 JSON；同 `factor_set_version` 不同内容写第二次报冲突不覆盖；审计 JSONL 行数与状态迁移一一对应。
- **Holdout 状态机穷举测试矩阵**（至少覆盖 §4.13.2 优先级 1–5 全部条件与交叉）：① ≥2 grant、② 同 `unseal_id` 哈希不一致或 ≥2 completed、③ `partial=true` 失败后 completed、④ 无 grant 的 completed、⑤ 账本外含 Holdout 指标文件（放 `.tmp` 或已发布目录分别测）→ 全判 `broken` 且常规请求拒出 Holdout 指标；0 grant → `sealed`；1 grant 未消费不带 `unseal_id` / 错哈希 `unseal_id` 拒绝执行，带对 `unseal_id` 执行一次成功 → 账本追加 `unseal_completed` 后状态转 `unsealed_once`；1 grant 未消费但 `partial=true` 失败 → `broken`；`partial=false` 失败 → 状态仍 `sealed` 可沿用同 `U` 重试；`unseal_once` 后原清单原封引用（路径与 SHA 匹配）允许展示且 `holdout_metrics_included=true`，其他清单或改哈希引用为 null + `global_holdout_state_note`，任何重算请求被拒；把窗口起点从 `2022-01-04` 改成 `2022-06-01` 不绕过 overlap（仍判同域状态）。`apply --mode backtest` 与 `research` 用同一账本互锁（research 消费后 apply 重跑被拒）。账本行篡改/断 `event_seq` 拒绝运行。

### 8.4 LP 手算金标与自研双回测独立模拟器审计（#408/#409 强制）

- **LP 手算小例（含精确 `Fraction` 目标系数）**：① 单一/两只股票满仓预算下手算 `λ_b b + λ_s s` 与 `λ_opt·(1/2)Σ|Δw|` 完全相等，确认 `/2` 与 `lambda_leg_split` 不双算不少算；② 四类开盘锁 bounds：停牌双向 0、开盘涨停只禁买可卖（验证持仓未 `w=0` 强卖）、开盘跌停只禁卖可买、新买非候选禁买但旧持仓可卖；③ `w_fixed` 池外固定持仓从预算与行业/风格 RHS 扣除的正确性（手算 3 股小例，含池外股缺 `X_style` 行场景与 `UNKNOWN` 不进 38 行带场景），`w_fixed_sum` 超界抛错不 clip；④ **B_lex Stage 1 / Stage 2**：构造行业带与交易锁冲突小例，用 `scipy.optimize.linprog` 解基础 `status=2` → 手算或穷举可行域验证 Stage 1 得最小归一总松弛 `S*`，Stage 2 约束 `S <= S*·(1+1e-6)+1e-7` 内最大化原目标，且交易锁 bounds 违约 `<1e-9`；再构造强制清出冲突使首轮 B_lex 无解 → 触发 `forced_exit_deferred=true` 成功或最终 `hard_infeasible_hold_prev` 两条分支都测到；⑤ A 阶梯（0.5 → 0.15）与 C 保持原仓对照仅设 `comparison_arm=true`，状态码/`skip_reason` 六对四枚举映射逐一枚举相等断言（如 `optimal` 的 `skip_reason is None`）。
- **精确限价与费率手算**：`Decimal` `ROUND_HALF_UP` 分/角边界（如 `preclose=10.005` 类临界舍入与 `10.00*1.05` 等分板块切点 `<2020-08-24`/`>=2020-08-24`、`<2026-07-06`/`>=` 主板 ST、创业/科创 ST 不套 5%）；印花税 `2023-08-27` 费率 `0.001` vs `2023-08-28` `0.0005` 仅卖出计收；滑点 `p_buy_raw=min(open*(1+s), limit_up)` 封顶封底核验。
- **纯 Python `fractions.Fraction` / `Decimal` 独立模拟器逐日对账（写入回测实施票完成证据，沿用 #399/#453 方法资产）**：实现一个完全**不 import `qstock_factor` 计算代码**、只用 Python 标准库 `fractions.Fraction`（必要时 `Decimal`）的逐日独立账本模拟器，与 `tradable_sim`/`report_sim` 主实现对多组固定手算场景逐日核对：**份额（数量）与现金守恒、不可卖强制持有漂移、次日 `open` 执行零未来函数（信号只用 `<=t` 收盘数据，成交在 `t+1` open，成交日不引用未来标签）**；覆盖正常双边成交、部分不可买留现金/计划外不动、连续多日跌停不可卖漂移后开板、停牌锁定、长期停牌零收益估值、ST 中途戴帽只禁买不强平、退市整理期可卖强制清出与跌停顺延、摘牌零回收与非零回收（回收现金在非调仓日不合成再投资）、固定点滑点账本（现金残差 `<1e-12` 且净值闭合）、`report_sim` 理想化剔除对照。独立模拟器与主实现的关键日现金/净值误差 `<1e-8` 元（浮点路径）或在 Fraction 精确滑点配置下 `0.0` 闭合；该对账结果作为 `recompute_check` 与测试报告的完成证据。
- **绩效/容量/主验收金标**：手算 5 日小净值序列验证 `IR = annual_excess_arithmetic / tracking_error_ann`（非退化）、几何超额、超额最大回撤峰/谷/修复日期（含未修复 `null`）；容量手算 `cap_i` 与 `np.quantile(..., 0.05, method="linear")`（构造非整数分位位置验证 linear 插值，防止误用 nearest 分位）。`recompute_check` 篡改测试：分别改 `daily_nav` 一行、改一笔费用、让非放宽期越界 `>=1e-9`、改产物 manifest SHA → 全部 `passed=false`、不 rename 且 `exit 1` `recompute_check_failed`。`main_acceptance_passed` 七条件逐条破坏测试确认 `acceptance_block_reasons` 对应非空，默认全过时 true；`--require-main-acceptance` 下 false 退出 1，未传退出 0；`severe_warnings` 三条件阈值边界（0.95 vs 0.9499、连续 20 天 vs 21 天、0.10 vs 0.1001 比例、行业 excess 0.10 vs 0.1001、风格 excess 0.20 vs 0.2001）逐点测。17 情景矩阵测试（小规模合成数据）验证 `tradable_sim` 9 个与 `report_sim` 8 个参数与标签正确，只有主默认臂可能 `main_acceptance_passed=true`。

### 8.5 AP 桥与双口径对拍验收

- fork F1–F4 等价 `verify_minimal_fork_patches.py` 全绿：`price_col="open", fac_shift=1, rebalance_periods=(2,)` 手算误差 `0.0`；三组 100% 胜率样本 `run()` 不崩且 `P/L` 为 `NaN`；末行标签无 `NaT` 且行数不变；NaN 因子不进顶分位。
- 桥端到端：双端 `fill_nan(None)` 单测（构造大量 NaN 的因子列，写桥读回后 `nan_count==0`，AP `ic_only` RankIC 与自研 RankIC 在共同日期差在可解释容差内；用 #454 Alpha1 同型面板或合成含 NaN 面板验证不会出现 NaN 未转 null 导致的几倍虚增）；pin commit 不符拒绝正式运行，`PYTHONPATH` 调试覆盖必须写 `ap_source_override`；超时测试（worker 故意 sleep 超预算）确认整个进程组被杀、无残留 loky worker 进程；`returns_dict` 与 `agg_dfs_dict` 分开文件存在且标签元数据正确；`quantile_html` 4 子 sheet HTML 文件存在且外部脚本无 CDN 依赖（注意 #454 原型 AP HTML 走 CDN plotly.js，#403 正式契约要求本地 `fig.write_html` 可离线自包含——**本 Spec 固定：`fig.write_html(path, include_plotlyjs=True)` 内联 plotly.js 保证离线自包含**，体积增大可接受，报告仅索引链接）。
- `mismatch_flag`/`discrepancy_reason`/`ap_consistency_status` 测试：构造 AP 与自研 RankIC 差 `>1e-6` 且原因 `"unexplained"` → 报告与 `metrics.json` 头部标 `"warning_unexplained"` 但主裁决列与无 AP 时数值完全相同。

### 8.6 集成测试、外部契约与测试库纪律（AGENTS 数据库纪律）

- **因子域产品测试零 PG、零网络**：`tests/factor/` 为第七测试套件，`conftest.py` 不注入 `PG_DSN`/`MCP_PG_DSN`（并主动删除环境变量或断言代码未读），fixture 全部用 `tmp_path` 本地 Parquet/JSON 与手工矩阵；测试通过运行时 socket 禁用守卫验证 `qstock_factor` 运行期零外网连接。新增静态测试断言 `qstock_factor` 源码无 `psycopg2`/`sqlalchemy`/证券 URL 客户端 import。
- **外部数据获取侧 D0 测试若触 PG**：必须遵守 AGENTS 两级隔离测试库——task 级开发用 `QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_<specId>_<taskId>` 与独立维护库 `QSTOCK_TEST_MAINT_DSN=postgresql://localhost/qstock_maint_<specId>_<taskId>`（防止并行 pytest 互相阻塞 runner 咨询锁）；**禁止**在本地图或实施开发会话中对共享 `qstock_test` 跑会清空表的 pytest（地图 Notes 红线），绝不触碰 `qstock_prod` 与 `qstock_test_qfq`（除显式授权的只读快照导出）。单次触库测试写行数遵守 ≤100 行纪律（测试库重置由 runner 管），不写任何永久改动到业务库。
- **Spec 级集成收口**：spec 分支全部 task 合并完后，在 `qstock_test_<specId>` 上跑最终集成测试（`QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_<specId>`，维护库默认 `postgres`，主要覆盖 D0 外部导出/快照集成测试及全套静态/核心测试；因子域本身测试仍零 PG）。全绿结果与工件留 `qstock_test_<specId>` 供查看复验。最终集成测试通过后删除全部 `qstock_test_<specId>_<taskId>` 与配套 `qstock_maint_<specId>_<taskId>`，完成判据：`SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_<specId>_%'` 返回空；`qstock_test_<specId>` 保留（不需时经用户确认后删）。
- **外部契约与静态门禁**：`scripts/qstock_external_contract.py verify` 与 `tests/integration/test_external_contract.py` 原样通过（证明 `qstock-scheduler` 命令数与 MCP 工具数零变化）；`scripts/qstock_factor_contract.py verify` 与新增契约黑盒测试通过；`tests/infra/test_core_import_boundaries.py`、`tests/infra/test_test_suites.py` 全绿（四包、三 script、`SUITES` 含 `factor`）；全包 mypy 零错误（含 `qstock_factor`，为 scipy/numpy/polars 配置类型检查环境在 `factor` extra 内运行）；`skills/factor-selection` 脚本离线测试全绿。

### 8.7 独立抽样审计与报告证据（正式验收时）

- 正式非 Holdout 验收报告交付物须附：测试命令与精确通过数（不 skip 项数或说明 skip 原因仅限环境 PG）、`recompute_check` JSON、独立 `Fraction` 模拟器对账报告、Schema 文件与四个契约快照 SHA256、`git rev-parse HEAD` 与分支名、`verify_durable_assets_413.py`（若用 #413 资产）输出或输入快照 manifest 哈希清单。
- 在 `dev_repro` 报告并排展示本地计算值与原报告表 7/8（`[6.85%, 8.08%, 6.09%, 5.42%, 4.78%]`、`[2.57, 2.11, 1.73, 1.26, 1.05]`）、表 9（`0.057 / 18.23 / 88.7%`）、表 10、图 20（`-0.0057 / 94%`）、表 11/13 参考值的差异列，并标注样本区间缩短、起点顺延、Universe/退市覆盖、价格尺度、残差尺度与「不承诺复刻 50.2% 超额」。

---

## 9. 生产前置条件（地图外执行；本地图与纯本地计算上游请求数 = 0）

**AGENTS 第 5 步要求**：代码完成不等于可以执行生产迁移/回补。以下所有外部数据补齐、只读大导出和正式验收运行都在**地图外**、经用户另行明确批准后，走固定 CLI/脚本工件执行。下表给出预检要素模板与基于现有实测的预算估算；执行前必须在对应执行任务 issue 记录**目标位置/库、窗口、当前最大日期、预计断点命中数、上游请求数、写入表（或文件目录）、耗时上限、备份/恢复方式**，预检不符即停止。**纯本地部分上游请求数恒为 `0`**。

### 9.1 执行动作分层与上游请求数总表

| 阶段 | 目标位置 / 库 | 窗口与当前最大日期基准 | 断点 / 幂等机制 | 预计上游请求数（区分协议动作 / HTTP） | 写入表 / 文件 | 耗时上限建议 | 备份与恢复 / 回滚 |
|---|---|---|---|---|---|---|---|
| **纯本地因子计算、研究、回测、筛选（`qstock-factor` 四命令）** | 本地 `<store_root>`（仓库外）；输入为只读冻结 Parquet 快照 | 非 Holdout 默认 `2010-12-22`（预热）–`2021-12-31`；Holdout 未授权不读 | `materialization_key` 封板快照 SHA 核验幂等命中（`reused=true` 0 重算）；研究/回测每次新 `run_id` 不覆盖旧产物 | **上游请求数 = 0**（baostock 0 协议动作、Tushare 0、其他 HTTP 0、PG 连接 0） | PG 写入表 **0 张 / 0 行**；只写 `<store_root>` 文件 | 单次 `materialize` 建议 `--max-runtime-seconds 3600`（191 全因子实测参考：#454 154 因子 53.2s、#413 191 四组研究分析 2,042.91s/RSS 5.1GB——单因子物化与全分析量级不同，执行前小样测后设上限） | 无 PG 需备份；快照不可变，失败只删 `.tmp`/staging，旧快照与旧报告原样保留 |
| **P0-a 官方公开网页原文核验**（印花税、ST 幅度文号、交易所摘牌日对照页面） | 本地文档/manifest（记录 URL、日期、SHA） | 2023-08-28 公告、2026-07-06 公告、交易所名单页 | 本地已存原文快照 SHA 命中则 0 重抓 | 免费公开 HTTP GET 预计 **5–15 次**（串行间隔 `>=2s`；遇 403/反爬停止记录不伪造） | PG 0；写本地核验记录文件 | 30 分钟 | 纯本地新增文件，不覆盖历史证据 |
| **P0-b Tushare 参数与版本受控探针（需用户先批预算）** | 内存/临时脱敏 JSON（不落业务库） | 抽样 2 股 + 1–2 报告期 | 单次脚本内顺序执行不 resume 重刷 | Tushare HTTP **≤30 次**（硬上限；串行 `>=0.5s`） | PG 0 | 10 分钟（超时即停） | 只读 API 不写库；脱敏结果直接存证 |
| **D0-e1 本地旧库/现役库只读冻结导出（零上游预防性保护，可选先跑）** | 只读源：退役 `qstock.stock_daily_raw`（480 万行 20221230–20261117）、`qstock_test_qfq`/`qstock_prod` 参考字典/`index_daily`；目标：本地 Parquet staging 目录 | 旧库 raw `20221230`–`20261117`（执行前刷新 max 日期并标 10 个缺口日）；行业/指数按快照窗口 | `repeatable read` 事务内分片导出（或 `COPY TO STDOUT`），每分片 SHA 落 receipt，`--resume` 核哈希跳过已完成片 | **上游证券请求 = 0、PG 写入 = 0**（只读 `SELECT`；连接串 `default_transaction_read_only=on` + `default_transaction_isolation='repeatable read'` + 合理 `statement_timeout`） | 只写本地 Parquet（**绝不写 `qstock.stock_daily_raw` 或任何 PG 表**） | 导出预算上限 `7200s`（分片控制单次 SQL `<15s` 或显式调大只读导出 statement_timeout 并记录） | 目标是新建不可变目录，不影响源库；若导出中断删临时分片重跑，源库零变更无需回滚 |
| **D1-a 小型外源补齐与派生输入就绪执行**（① Tushare `index_weight` 历史月末；② 风险模型 RSTR 满窗所需 `2009-11`–`2010-06` 行情段（若复用 #413 面板缺口段）；③ 中债 1Y `bond_china_yield` 缺段补齐；④ 东方财富 `stock_zh_a_gbjg_em` 仅对缺失股定向股本兜底——可选且遇反爬即停） | 本地 Parquet staging（外部侧目录） | `index_weight` 从 `2010-06`（或需覆盖形成锚期）起至目标快照非 Holdout 截止日；RSTR 补 `2009-11-01`–`2010-06-29`（约 160 交易日；以预检日历算精确起点 `<= idx(t0)-524`）；中债按缺口段 `<1 年` | 按接口×窗口分段 receipt（SHA256 核验通过才跳过） | 估算：`index_weight` 按季度区间拉（单季 ~1,500 行已证可行；2010-06 起至 2021 底约 47 季 ≈ **50–60 HTTP 次**，若覆盖至 2026 另加 ~22 季）；补 RSTR 段若用 Tushare `daily` 按日全市场约 **160 HTTP 次**（或用 baostock 则走租约预算另算）；中债 `<1 年` 窗口约 **12–18 GET 次**（含小样预检）；东财股本兜底仅在 `daily_basic` 缺失股存在时按股计（先探针 3–5 股，预计 0–几十次，遇反爬停）。合计常态预估 **Tushare ~220–250 HTTP 次、中债 ~20 GET** | PG 0；写本地 staging Parquet + manifest | `--max-runtime-seconds 3600`（串行间隔 Tushare `>=0.4s`（建议 `0.5s`）、中债 `>=2s`） | 不可变 staging 分片目录原子落位；不覆盖 #413 已核验原分片（新增段单独目录由面板加载器按 manifest 显式路由，像 #413 的 `tushare_raw_daily_fill` 一样独立命名）；回滚 = 停用新输入快照 manifest 指回旧快照 |
| **D1-b 大额 Tushare 财报窄窗 staging 执行**（`income`、`cashflow` 全量 + `balancesheet` 被截断早期段补缺，用于 `X_style` 9 风格全量载荷） | 本地 Parquet staging（外部侧目录） | 公告日 `20050101` 起至目标快照截止日；标的池为在市 + 官方退市 A 股（约 `5,800–6,500` 代码，先用名单快照冻结代码清单哈希） | 按 `(接口, ts_code, 公告日窄窗段)` 逐段落 Parquet + receipt（含行数 `<100` 断言与首尾日期审计）；`--resume` 跳过本地哈希与审计通过的段；响应校验失败与传输失败分开状态，不盲目重刷 | **Tushare HTTP 保守预算（未做 `period`/`limit` 优化前）**：单股 2005 起按 ≤4 自然年分段约 **6 段**（若细分截断段会更多）：`income` ≈ `5,800–6,500 × 6 ≈ 34,800–39,000` 次（预留 `30,000–45,000`），`cashflow` 同量级 `30,000–45,000`；`balancesheet` 只补审计发现缺失/截断段（若 #413 `tushare_balancesheet` 4,752 股已按窄窗完整采集且覆盖标的清单外补 ~1,100 股 × 6 段 ≈ **6,600** 次；若 #413 分段不全则补段另算，须先跑审计确定断点命中数再定精确预算）。三接口日配额按官方 100,000 次/接口/日（常规接口文档值）不超限，但**必须分批跨日或分批轮次执行**，每批核对当批/当日已发请求台账远低于上限。**若 P0-b 证实 `period` 全市场拉取 + `limit/offset` 分页可用**，预算可大幅降为按报告期约百–千级请求，但必须在执行任务 issue 写明「采用 P0 实测验证后的批量参数与实测上限」并附探针证据，不能未验证先写成低成本结论 | PG 0；写本地 Parquet 分片 + receipt + 全量审计 manifest | 每批 `--max-runtime-seconds` 建议 `3600–5400s`（如每轮处理 600–1,000 股 × 6 段 ≈ 3,600–6,000 请求，在间隔 `0.5s` 下纯等待约 30–50 分钟加响应耗时约 1–1.5h/轮）；多轮累计墙钟保守估 **数十小时串行量级**（标估算非 SLA）；Tushare 积分有效期（1 年）执行前确认覆盖窗口 | 不覆盖已核验分片：每段文件名含参数哈希，原子落位；如某接口 schema 解析 bug 导致已拉分片需作废，按任务 manifest 的精确分片哈希清单只读移入隔离归档目录再重拉（可还原、不徒手删库；PG 始终 0 写） |
| **D1-c 若需统一源替换 168 天 Tushare fill（可选生产前置，默认非阻塞）** | 本地 baostock raw staging 新目录（或 `raw` 补段） | `20210427`–`20211231` 共 168 个交易日（现 #413 面板该段为 Tushare `daily` fill） | 按日分片 receipt SHA256，覆盖前核对 | 若走 baostock 按日全市场 raw：约 **168 次逻辑查询 + 少量翻页**（按 `PAGE_SIZE` 2,000 每交易日 4,000–4,800 行约 3 页/日估 `168×3 ≈ 500` query/page 协议动作，加 1–2 次 login/logout ≈ **~510 协议动作** 量级；若以逐股补则大得多不推荐——预检必须先小样测单日返回行数与页数再定精确值）。须 baostock 实例租约 + ADR 0019 预算纪律 | PG 0；写本地独立 Parquet 分片 | 单批上限 `3600s`（不与 morning/close/daily 并发；守 45,000 警告/50,000 停止与 50–888ms 节流/60s 超时/3 连败熔断） | 独立目录不覆盖 Tushare fill 分片；新面板加载器配置 `fill_source` 切换即回滚 |
| **地图外正式非 Holdout 主验收运行**（输入 staging 全 ready、`report191` 完成 `approved_default` 审批后） | `<store_root>`（仓库外） | 非 Holdout：`dev_repro` + `selection`（收益实现终点严格 `<2022-01-04`）；请求带 `--require-main-acceptance` 与 `--scenario-matrix default17` | 新 `group_run_id` 不可变发布；`recompute_check` 失败自动拒绝 rename | **上游请求 = 0、PG = 0** | 写 `<store_root>/applications/<group_run_id>/` 与 `runs/` | 预检先跑小子集测速后设 `--max-runtime-seconds`（建议上限 `14400s` 量级按实测校准） | 不覆盖任何已发布产物；`approved_default.json` 切换前自动备份旧指针于审计记录并可凭旧指针 JSON 原子恢复 |
| **地图外可选一次性 Holdout 验收（最高纪律，默认不执行）** | `<store_root>` + `ledgers/holdout_ledger.jsonl` | `holdout`（`>=2022-01-04` 至用户指定 `as_of_trade_date`） | 账本 `unseal_id` 唯一授权；部分指标落盘保守判 `broken` | **上游请求 = 0、PG = 0**（所有输入分片须事先在地图外准备好；若 staging 物理含 2022+ 数据，`unseal_granted` 之前四命令加载层硬截断不读） | 只写账本 + 唯一授权产物目录 | 单独 runbook 限定墙钟并预留充足不中断窗口（严禁中途杀进程导致 partial 落盘判破封） | 不可撤销一次性动作：必须由用户单独 HITL 明确授权签发 `unseal_granted` 后才执行；账本不可删行回滚 |

### 9.2 可直接复用的 #413/#455 本地资产与复用边界（防重复烧预算）

- #413 长期 staging 与面板已包含（按 #413 Resolution §5/C8 登记清单）：`baostock_raw_daily`（2,632 天分片）、`tushare_raw_daily_fill`（168 天）、`tushare_daily_basic`（2,800 天）、`tushare_adj_factor`（2,800 天）、`tushare_balancesheet`（4,752 代码）、`tushare_namechange`、`rf_chinabond_1y`、`ch3_reference`、`stock_basic_ref`、`local_pg`（非 Holdout PG qfq 快照）与 `ff3_formal`（FF3 序列与 manifest）。#413 `DURABLE_ASSET_INDEX.json` 与 `verify_durable_assets_413.py` 在 `research/413-alpha191-real-panel` 分支 commit `96497061d84393457cd185eedebf0e65f40405cf`。
- **本会话核查限制如实披露**：本 #409 会话 shell 直接 `ls /Users/noasasme/Documents/qstock_research_data/issue-413/staging` 返回 macOS 权限错误 `Operation not permitted`，未能逐目录独立清点；上列目录构成引自 #413 已核验 Resolution 交接。D1 执行任务**第一步必须在有权限访问该目录的终端/Python 环境运行 `verify_durable_assets_413.py` 与只读目录审计**，确认每个目录文件数、最早/最晚日期、单文件行数与 `<100` 截断情况，再计算实际断点缺口数与增量请求数，不得盲信「看起来有目录」。
- **明确仍需补齐的数据族（按 C8 登记清单未列出项）**：`income`（利润表全历史，`ETOP/SGRO` 必需）、`cashflow`（现金流量表，`CETOP` 必需）、`index_weight`（`b` 的 L1 月末权重）、`2009-11-01`–`2010-06-29` 风险模型 RSTR 窗前行情段（`panel_full.npz` 起点为 `2010-06-30`，对 `2012-01-04` 满窗 `RSTR`（回看至 `s−520`/`s−524`）不足）。此外 `tushare_balancesheet` 4,752 股与全池（含退市约 5,800–6,500 股）之间的差额股需审计后补缺。
- **重要解耦收益（来自 ADR 0043 39 列主口径统一）**：上述 D1-b 大额财报回补**只影响 `X_style` 9 风格载荷（用于 LP 风格约束）与 AP `multiOLS` 辅助**，**完全不阻塞** `materialize`（191 因子原值）、`research` 主报告（行业 39 列正交 `f_k`/IR/IC/Top-N）与 `local_screen_abs_ir_v1` 候选重算！因此下游可以先用 #413 现有 staging 零上游跑通 191 物化 + 主研究与本地筛选，再并行/按用户排期做财报 staging 和 LP 全量验收。`apply` 单元/集成测试用手工金标 `X_style` 与 `b` 输入快照即可全量覆盖代码逻辑，不依赖真实财报先补完。

### 9.3 数据获取侧限流、并发与纪律汇总（写进客户端代码注释与手册）

- **baostock（仅在 D0 外部侧，需用户租约授权）**：ADR 0019 实例租约（CLI 自动 acquire/finally release；冲突返回 `baostock_locked` 不重试不换源）；单会话复用禁止每请求 login/logout；协议动作 `login/logout/query/page` 计入自然日预算，**45,000 警告 / 50,000 停止**；默认 `ThrottlePolicy` 随机 50–888ms（长期安全性待验证）、单请求 60s 超时、`10001001` 重登一次重试、`10001011` 致命零重试、连续 3 个逻辑查询连接失败熔断；大回补不与 `morning/close/daily` 并发；`query_stock_basic()` 映射须新写保留 `status="0"` 退市代码与 `ipoDate/outDate/type/status` 的映射函数，**不改生产 `baostock_adapter.map_stock_basic_rows` 的现役行为**（避免顺手改坏 `stock_list`）。
- **Tushare（仅在 D0 外部侧）**：`TUSHARE_TOKEN` 环境变量读取（绝不写代码/issue/manifest/日志）；单实例串行、相邻请求启动间隔工程默认 **`>=0.4s`**（建议默认配 `0.5s`，#450 实测 `0.5012s` 全过、#413 `0.35s` 跑了上万次未报错但均只代表当次样本）；官方文档标称 `200 次/分`、常规接口 `100,000 次/日` 只作参考上限，长期并发/配额安全性标「待验证」；连续失败熔断（如连续 5 次限频/权限/网络错误停止本轮写失败 receipt，权限/积分错误 `code != 0` 立即停止该接口不盲目换参猛刷）。源限流参数旁注释写明已验证条件与日期（引用 #450 2026-12-26 小样实测、#413 2026-12-26/27 客户端台账）。
- **中债/巨潮/东财公开 HTTP**：中债单次窗口 `<1 年`、串行间隔 `>=2s`、失败每段最多重试 1 次后走 LOCF/`0` 披露；巨潮 `getPrbookInfo` 串行间隔 `>=2s`；东财股本兜底只对缺失清单定向串行 `>=2s`，遇 403/WAF/反爬立即停止不重试绕过。

---

