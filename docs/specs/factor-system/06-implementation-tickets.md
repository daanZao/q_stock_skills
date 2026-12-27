# 主 Spec 蓝本（全文附件）06：下游实施票拆分建议与一手证据索引

## 10. 下游实施票拆分建议（AGENTS 任务流第 2 步）

### 10.1 拆分原则与流程约束

1. **按「事实产物与变换阶段」拆票**：每票写明输入产物、输出产物、非目标、`blocking` 边与完成证据。两张票若输入、上游调用和输出相同、仅按管线内部派生标签区分，必须合并。本拆分将「纯计算核心」与「不可变工件持久化」「外部上游取数与冻结快照」「跨仓 AP 补丁」「skill 与验收收口」分开，因为它们的输入产物、外部副作用与验收证据确实不同。
2. **HITL 门禁**：下列 GitHub issue **现在不自动创建**（本地图仍在规划阶段）。用户在本 Spec 下明确回复确认可交付实施后，由协调 session 按以下结构一次性建票、配置 GitHub 原生 `Blocked by` 并挂为 `spec/<specId>` 主 Spec issue 的原生子 issue（跨仓 `daanZao/AlphaPurify` 的票开在该仓，用 issue URL 链接跨仓阻塞）。纯代码实施票标签按仓库实施先例（不照搬地图 `wayfinder:*`）；地图子票 #409 自身保持仅 `wayfinder:task`。
3. **分支与两级合并**：主 Spec 终审后从最新 `main` 切 spec 分支 `spec/<specId>-factor-system`；主仓每张代码 task 从该 spec 分支切 `<type>/<taskIssueId>-<slug>`（`<type>` ∈ `feat`/`fix`/`test`/`docs`/`refactor`），完成后直接 merge 回 spec 分支，`main` 只接 spec 完成的 PR（全部 task 关闭且 spec 级集成测试全绿后一次 PR）。跨仓票 `X1` 在 `daanZao/AlphaPurify` 单独 issue + 分支 + 该仓 PR/维护分支流程，绝不推送本地图 fork 工作区脏状态。
4. **代码完成 ≠ 生产数据执行完成**：下表区分**代码票**（产出可重复、可还原的工具与逻辑，合并进 spec 分支）与**执行票**（HITL 数据建设/正式运行，需用户另行确认数据源、积分有效期、baostock 租约或预算；执行票不改产品代码或只做参数配置与执行证据回填）。执行票在生产预检不符时停止，不把数据缺口转为静默换源。

### 10.2 任务依赖总图（DAG）

```text
主 Spec 终审通过（#409 / 地图确认）
 ├─► [跨仓] X1（daanZao/AlphaPurify：F1–F4 + 推荐 E2/E1/E3） ──────────────┐
 │                                                                       ▼
 ├─► D0（外部 staging/只读导出工具代码） ─► [HITL 执行] D1-a（小批外源：index_weight/RSTR 窗/利率） ─┐
 │        ├───────────────────────────► [HITL 执行] D1-b（大额财报窄窗 staging） ────────────────┼───────────┤
 │        └───────────────────────────► [HITL 执行] D1-r（含退市 raw 定向补采，baostock 租约） ──┘           │
 │                                                                                                │           │
 └─► T1（包骨架/Schema/四包与七套件门禁/CONTEXT+ADR+KG 文档）                                        │           │
      ├─► T2（gtja191_v1 AST 引擎 + input_base_400_v1 + Universe/行业）                             │           │
      │    └─► T3（不可变 Parquet 值库/materialization_key/Run Manifest + materialize CLI）        │           │
      │         ├─► T5（Factor Set 注册表/默认指针锁/Holdout 状态机/local_screen 规则）            │           │
      │         └─► T7 前置之一 ◄── T4（AP 隔离桥客户端与 ic_only；merge 前需 X1 SHA）◄────────────┘（T4 代码联调阻塞 X1）
      │                   │                                                                       │
      │                   └─► T7（自研主口径研究/Top-N/相关/HAC-BH/报告 v2 与 recompute） ◄── T5    │
      │                            │                                                              │
      │                            └─► T8（strategy_params_v1 + LP/bounds/B_lex + signal 三层产物）│
      │                                  └─► T9（tradable_sim/report_sim 账本回测/绩效/17 情景/回测审计）◄── T6
      │                                                                                         │
      ├─► T6（派生输入预计算：CNE5 双预设/X_style 物化、FF3、基准 b）──（接口供 T8/T9；真实全量载荷物化验收在 P1 依赖 D1-a/D1-b）
      └─► T10（skills/factor-selection 与 CLI/审批/清理 runbook 手册） ◄── T9
                 └─► T11（Spec 代码级集成验收、隔离测试库收口与全门禁验证） ◄── T1–T10 全部

地图外生产执行任务（不在代码 Spec 完成判据内强行捆绑上游大回补）：
  [P1] 全量派生输入物化与 report191 默认审批准备 ◄── D1-a、D1-b、D1-r、T3、T6、T7、T9（及 P0 原文核验完成）
  [P2] 正式非 Holdout 17 情景主验收（--require-main-acceptance，纯本地 0 上游） ◄── P1（含 D1-r 含退市 raw 就绪）
  [P3]（可选、另需用户单独 HITL）一次性 Holdout 验收 ◄── P2 + 用户显式签发 unseal_granted（默认不排期）
```

说明：D0 代码开发与 T1/T2 完全可并行（D0 只写 Parquet 快照 manifest 接口，与 T3 用冻结 JSON Schema/契约文件对齐字段名；建议在 D0 任务正文固定输入快照 `manifest.json` 字段契约如下：`schema_version="factor_input_snapshot_manifest/v1"`, `snapshot_version`, `files[]`, `row_counts`, `date_start`, `date_end`, `universe_rule_version`, `m_t_source`, `price_common_anchor_date`, `m_common_sha256`, `version_observation_mode` 等——T1 在 `docs/contracts/` 或 Spec 文档中冻结该 JSON 字段清单，D0 与 T3/T6 都以它为准）。T7 主研究只阻塞 T3/T4/T5，**不阻塞 T6 和 D1-b**，所以 191 主研究可以先于财报大回补完成。

### 10.3 逐票规格（输入 / 输出 / 非目标 / Blocking / 完成证据 / 授权标记）

以下 `<specId>` 为终审后创建的主 Spec 实施 issue 号（注意与地图 #394 区分：本地图是规划地图，下游实施另起正式实施 Spec issue——**本 Spec issue 终审确认后可作为实施主 Spec issue**，则 `<specId>` 即本 Spec issue 号；若仓库惯例把 `Spec（待核实）` 核实后改标题去前缀再建 task，则直接用本 issue 号作 `<specId>`。本蓝本按**本 Spec issue 终审后即为实施主 Spec（标题可去 `（待核实）` 或保留审计），`<specId>` = 本 Spec issue 号** 执行，避免多一层重复 Spec）。实施 task 标题前缀不带 `wayfinder:`。

#### 跨仓票 X1（开在 `daanZao/AlphaPurify` 仓，单独 issue + 分支 + PR/维护分支验收，不属于本地图子树，跨仓链接到主 Spec）

- **建议标题**：`因子研究桥最小补丁与公开批量 IC 入口（GTJA191 研究契约 F1–F4 + 可选 E1/E2/E3）`
- **是否需用户另行确认**：代码提交本身按地图 Notes 第 6 条用户已预授权「地图外实施阶段在 `daanZao/AlphaPurify` 单独建 issue/分支修小 bug」；**推送/开 PR 到远端 `daanZao/AlphaPurify`** 按该预授权执行（只在 `daanZao/AlphaPurify` 远端仓操作，不改/不推本地 sibling 工作区脏文件），合入维护分支前跑通该仓测试；不购买权限、不调证券上游。
- **输入产物**：上游基线 `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`（或 merge 上游后的明确 `base_commit_sha`）、#399 报告与 `files/research-399/verify_minimal_fork_patches.py`（固定 commit `541a465213e261b72bce9b7b56fc3025f40c2ebb`）、`requirements-lock-pl1.35.txt`（`polars==1.35.2` 组合、Python 3.11）、#403/#406/#454/#453 边界（本 Spec §4.1 与 ADR 0045）。
- **变更与输出产物**：只改 `alphapurify/FactorAnalyzer.py`（F1–F4 与可选 E1/E2；E3 若涉及 `APr_utils.py` 须单列文件清单）加对应测试文件：① **必做 F1–F4**（去配置尾随逗号/标量兼容、`PL`/`ann_ret` 除零保护、末行 `replace_strict` 真实交易日映射保行数、分位前 null+NaN 过滤）；② **推荐同批 E2**（公开批量 IC 入口方法：原生纯 IC 批跑多 horizon，内部循环 `calc_stats_for_horizon`，默认参数不改变既有 API 行为）与 **E1**（`calc_stats_for_horizon` 因子列 null/NaN 过滤与 F4 对齐，保持无 NaN 输入时数值逐位不变）；③ **推荐可选 E3**（`neutralize` 可选保持行集行序对齐参数，默认关闭保持上游默认行为）。输出远端分支/合入维护分支可达的 **40 位 commit SHA**、变更文件清单、`patch_ids` 与测试运行日志。
- **非目标**：不打 F5/F6；不修或启用 `DataBase`；不改 `Exposures.py`/`PureExposures`/`PortfolioExposures` 默认行为；不写 GTJA191 DSL、CNE5、`f_k`、LP 或 `tradable_sim`；不 force-push 任何已被 pin 的提交。
- **Blocking**：无（可在 T1 同时启动）。
- **完成证据**：在按 `factor-research.lock` 新建的干净 Python 3.11 venv 中以 non-editable git 安装该 commit 后：#399 `verify_minimal_fork_patches.py` 等价测试全过（`fac_shift=1` 手算误差 `0.0`、三组 100% 胜率不崩且 `P/L` NaN、末行无 NaT 且行数不变、NaN 不进顶分位）；若含 E1：含大量 NaN 输入的 `calc_stats_for_horizon` RankIC 与先 `fill_nan(None)` 手工参考一致（可用 #454 报告的面板构造或合成 NaN 面板）；若含 E2：批量入口各 horizon `ics`/`stats` 与逐 horizon 直接调 `calc_stats_for_horizon` 结果完全相等，且空 `rebalance_periods` 下无需调用 `run()`；若含 E3：参数默认关闭时输出与原函数逐位一致，开启时 `_row_id` 回连行数/行序断言全过；本地原 AP checkout `git status`/`HEAD` 前后不变；issue 完成摘要评论列出 commit SHA 与验证命令。

#### D0（主仓代码票）外部数据获取侧 Parquet staging 采集/只读导出与冻结工具

- **建议标题**：`feat: 因子域外部数据获取侧冻结 Parquet staging 采集与 PG 只读导出工具`
- **输入产物**：主 Spec §3.6/§5.1.4/§5.2/§9 快照 manifest 契约与预算/限流表；ADR 0019（baostock 租约/预算/节流）；#450 Tushare 实测约束；#410/#411 raw/退市盘点（含保留 `status=0` 映射要求）；#412（PG `is_st` 现状参考，不阻塞）。
- **输出产物**：`src/qstock_cli/factor_staging_cli.py`（`python -m qstock_cli.factor_staging_cli` 入口，**不进 `qstock-scheduler` 子命令树、不新增 console script、不改 `qstock-external-contract.json`**）及 `src/qstock_cli/factor_staging/` 模块：
  1. `export-pg-snapshot`：只读事务（`default_transaction_read_only=on`、显式 `statement_timeout`、`repeatable read`）导出交易日历、`index_daily`（`000905`/`000300` 等声明指数）、`sw_industry_class`（`source_system='sw'`）与 `sw_industry_meta` 字典到不可变 Parquet 分片；可选按显式参数只读导出退役 `qstock.stock_daily_raw`（用户确认源库连接串）为冻结快照。
  2. `fetch-tushare-staging`：`daily_basic`、`adj_factor`、`index_weight`、`income`/`balancesheet`/`cashflow`（窄公告日分段默认 ≤4 年、段内行数 `<100` 硬断言与自动二分细分、显式 `report_type_priority` 与重复行 canonical 去重审计统计）、`namechange`/`stock_basic`（如探针验证后启用），串行间隔默认 `>=0.5s`（下限锁 `>=0.4s`）、连续失败/权限错误熔断、token 只从 `TUSHARE_TOKEN` 读取且日志脱敏；逐 `(接口, ts_code/窗口, 分段)` receipt 断点 resume（本地哈希核验通过才 0 请求跳过），区分「传输失败可 resume」与「内容校验失败待人工核查」。
  3. `fetch-baostock-raw-staging`（若 D1 需要补 baostock 段时使用）：ADR 0019 租约（复用 `qstock_core` 租约 API 与 `BaostockApi` 单会话节流）、保留 `status=0` 退市名单独立映射函数（不改生产 `map_stock_basic_rows`）、`adjustflag=3` raw 14 字段（含 `isST`/`preclose`/`turn`）或授权按日接口直写本地 Parquet，预算预检与 45k/50k 守卫，失败熔断与 receipt resume。
  4. `freeze-input-snapshot`：将多个已核验 staging 目录组合封成不可变「因子输入快照」（组合引用或硬拷贝/链接策略固定并记源 manifest SHA256，优先引用清单+硬链接同卷避免重复占盘，但每个文件仍按快照内相对路径核 SHA256），生成 `factor_input_snapshot_manifest/v1`（字段含 §3.6.2 `input_data_version` 全部输入、文件 SHA256、行数、窗口、Universe 规则、`m_t_source`/`price_common_anchor_date`、财报 `version_observation_mode`/`restatement_bias`/`report_type_priority`、源构成 `panel_source_mix`（如 baostock 天数 / Tushare fill 天数 / 重叠对拍差 0）与 `partial_test_mode` 标记），原子 rename 落盘。提供 `--verify` 只读重算全部 SHA256 与 `input_data_version`。
  5. 操作手册 `docs/factor-input-staging-cli.md`（用法、预检清单、回滚方式、限流参数实测依据注释）。
- **非目标**：不写 `qstock_prod`/`qstock_test_qfq` 或任何 PG 业务表、不建 PG DDL、不改 `stock_list`、不把退市股塞生产 `qfq-backfill`、不用 `qstock.stock_daily` 脏表当数据源、不在因子域内调用本工具（本工具只供用户在地图外执行）、不自动开新付费权限。
- **Blocking**：无（主 Spec 终审后直接开工，与 T1/T2 并行）。
- **完成证据**：在隔离测试库 `qstock_test_<specId>_<taskId>`（配独立 maint 库）测试 PG 导出只读性（会话默认只读断言、拒绝任何 INSERT/DDL、源表行数前后不变）；用 fake Tushare/baostock client（不触网）测试：100 行截断二分细分（构造每段请求按宽度返回 100 行的假源，断言最终所有分段 `<100` 且公告日无缺口）、同键重复行确定性选择与冲突计数、baostock `status=0` 映射不丢退市代码、receipt resume 第二次对已完成段 0 调用（用计数 fake client 断言）、`TUSHARE_TOKEN` 不出现在日志与 JSON 序列化输出、限流间隔配置下限 `<0.4s` 拒绝；`freeze-input-snapshot --verify` 两次 `input_data_version` 相同、改任一分片 1 字节后 `--verify` 失败；`qstock-external-contract.json` 快照 verify 与三 script 断言全绿；本票触库测试通过后在 spec 收口前清理其 task 级测试库。

#### D1-a（地图外 HITL 执行票 · 小额外部 staging 数据建设执行）

- **是否需用户另行确认**：**是（数据源/请求预算确认）**：Tushare HTTP（估 ~220–250 次，若含更多月份按预检）与中债 GET（~20 次）、可选东财股本探针；确认积分有效期覆盖执行日。若选择 baostock 补 RSTR 段则另需用户确认 baostock 租约（默认优先 Tushare `daily` 或既有授权快照，预检写明）。
- **输入产物**：D0 CLI 与手册已 merge 进 main（或 spec 分支验收环境可用——生产数据建设按仓库纪律走 main 或经用户批准固定 CLI commit）；#413 长期资产复核报告（`verify_durable_assets_413.py` 结果）。
- **输出产物**：补齐的 `index_weight` 历史月末 staging、RSTR 窗前段（`2009-11` 至面板起点前）行情 staging、中债缺段及必要 `stock_zh_a_gbjg_em` 定向股本兜底 staging；经 `D0 freeze-input-snapshot` 生成可供派生输入预计算的「非 Holdout 基础增强输入快照」（含 #413 既有已核验 raw/`daily_basic`/`adj_factor`/`namechange` 分片引用与新分片，源构成显式记录）；执行报告（请求数台账、窗口、行数、覆盖率、断点命中数 vs 预计差异）。
- **非目标**：不重抓已通过哈希核验的 #413 raw/`daily_basic` 分片、不写 PG、不碰 Holdout、不拉财报 `income`/`cashflow`（归 D1-b）。
- **Blocking**：D0；D1-a 开始前用户回复授权预算。
- **完成证据**：预检表与实际执行对账（目标目录、窗口、当前最大日期、断点命中数、实际上游请求数 vs 估算、写入文件数、耗时、回滚快照指针）；`--verify` 全文件 SHA256 与 `input_data_version` 复核通过；`index_weight` 每期行数（`>=475` 合格期数/总期数）、权重和分布与月末日期统计报告；RSTR 窗前段起点交易日偏移满足 `idx(2012-01-04) − 起点 >= 524`（对 full 余量）断言；中债缺口填补或 LOCF 段计数披露。

#### D1-b（地图外 HITL 执行票 · 大额财报窄窗 staging 数据建设执行）

- **是否需用户另行确认**：**是（数据源、Tushare 请求规模与多轮耗时单独拍板）**：用户须在 D0 合入且 P0-b 探针（§7.3 #4）完成后，根据实测请求规模（保守数万至十万级窄窗分段 vs P0 实测可优化批量模式）与积分有效期决定是否执行及分批排期。
- **输入产物**：D0 CLI、P0-b 脱敏探针报告（确定 `report_type_priority`、`limit/offset` 或 `period` 参数策略与单段行数规则）、官方退市名单与在市代码清单（冻结代码清单 SHA256）、D1-a 或基础输入快照已就绪（或独立财报 staging 目录）。
- **输出产物**：`income`、`cashflow` 全历史公告日窄窗 Parquet staging 与 `balancesheet` 补缺段（含审计回执）；更新进完整因子输入快照的新不可变版本（`factor_input_snapshot_manifest/v1` 封板 + 全量审计 JSON：财报窗口连续性、每段 `<100`、重复行去重计数、`version_observation_mode`/`restatement_bias`、字段非空率与银行 `total_ncl` NULL 分布、`daily_basic` 市值覆盖、退市名单覆盖年报）。
- **非目标**：不用东财错位预测列或当前快照预期填历史、不用 `report_date_ms` 做门控、不写 PG 业务表、不擅自超预算换接口刷量（接口权限报错即停）。
- **Blocking**：D0、P0-b（可在 D0 票内完成的受控探针或单列小步骤，票内先决条件写明探针结果已回填）+ 用户预算批准；**不阻塞 T1–T10 代码开发**（只阻塞 P1 全量派生输入与正式主验收数据就绪）。
- **完成证据**：`--verify` 全分片 SHA 与 `input_data_version` 通过；分段审计 0 段 `>=100` 行未解释、分段边界首尾相接；退市股样本与各年度在市缺失率报告；实际 Tushare 请求数对账（按接口与日汇总，未超 100k/接口/日上限且限流间隔合规）；抽 20 只股票人工核对 `f_ann_date` 与巨潮/已知公告日一致性（允许按预先说明差异分析，结果入报告）。

#### D1-r（地图外 HITL 执行票 · 含退市股 raw 日线定向补采执行）

- **输入产物**：D0 CLI（`fetch-baostock-raw-staging` 与 `freeze-input-snapshot`）；#400 A5 定向名单（2012 窗内曾在市的 **267 只**已退市 A 股；`query_stock_basic` 无参含退市全量名单 receipt）；用户批准的 baostock 实例租约（ADR 0019）与协议动作预算；#413 现有非 Holdout 输入快照（在其上增量合并，不重抓已核分片）。
- **输出产物**：267 只退市股自 `20090105`（或预检核定的满窗精确起点）起的 baostock `raw` 14 字段分片（含 `isST`/`preclose`/`turn`/`tradestatus`，保留 `status=0` 退市证券映射）与 `query_adjust_factor` 分片（本地 Parquet staging 新目录 + 逐股 receipt 断点 + 全量含退市名单快照）；合并封板生成新 `input_data_version` 的不可变输入快照（含非空 `delisted_staging_ref`、逐日真实在市覆盖对拍审计、`universe_includes_delisted` 实测值与剩余缺口统计）及可选 15 个年末 `query_all_stock` 对拍 receipt。
- **非目标**：不写 PG `stock_daily_qfq`/`stock_basic` 或任何业务表、不改生产 `map_stock_basic_rows`、不拉全市场 3,636 天 `query_all_stock`（7,272–14,544 动作非必要）、不在因子域未授权时放开 Holdout 读取、不把旧库 2022-12-30 后退市股当 2012 退市覆盖。
- **Blocking**：D0 + 用户批准 baostock 租约与协议动作预算；**不阻塞 T1–T10 代码开发**；**阻塞 P1 全量输入快照就绪与 P2 正式 `main_acceptance_passed=true` 主验收**（主验收第 ③ 条要求实测 `universe_includes_delisted=true` 且含退市 raw/`isST`/`preclose` 校验通过）。
- **完成证据**：预检记录（目标窗口、断点命中股数、预计协议动作数、日预算占用、备份/回滚方式）与实耗台账对账；267 只分片与 `query_adjust_factor` receipt 齐全、节流/租约/熔断纪律合规（单会话 50–888ms、60s、`10001001` 重登一次、`10001011` 零重试、45k 警 50k 停、3 连败熔断、不与 morning/close/daily 并发）；新快照 `--verify` 全文件 SHA 与 `input_data_version` 通过；2012–2021 真实截面含退市覆盖实测报告与剩余缺失率披露支撑主验收第 ③ 条。
- **是否需用户另行确认**：**是（baostock 实例租约与协议动作预算单独拍板）**：默认推荐 #400 路线 A5 定向 267 只（约 **~820–870 协议动作**、串行估 1.0–2.0 小时，含名单与可选对拍）；若用户改选全市场 pre-2023 raw 补采（约 **1.2万–2万协议动作**）须另行拍板。

#### T1（代码票）`qstock_factor` 包骨架、契约 Schema 落盘、四包/七套件门禁与文档同步

- **输入产物**：本主 Spec 终审版、4 份 JSON Schema、3 份冻结 JSON（`formula_set_payload`、`canonical_formulas`、`frozen_config`）、`context-md-draft.patch`、ADR 0040–0047 草案、`knowledge-graph-updates.md`、蓝本 10 项契约测试代码。
- **输出产物**：`src/qstock_factor/` 包骨架（`__init__.py`、`domain/`、`store/`、`risk/`、`research/`、`apply/` 子包及纯类型/常量模块，**不建返回桩实现的 CLI 命令**）；包数据全部平铺于 `src/qstock_factor/data/`（3 份 `gtja191_v1_*.json` 冻结 JSON 与 4 份 `*.schema.json` 从本蓝本 Schema 原样复制到 `data/`，`pyproject.toml` `package-data` 配 `"qstock_factor" = ["data/*.json"]`，代码经 `importlib.resources.files("qstock_factor")` 读取，不另建 `schemas/` 目录，但**本票暂不注册 `qstock-factor` console script**，避免未实现命令暴露或三 script 断言反复改动）；`pyproject.toml` 加 `factor` optional-dependencies extra（numpy/scipy/polars/pyarrow/jsonschema 等锁定范围）；`tests/factor/` 目录与 `__init__.py`、`conftest.py`（不注入 PG DSN，提供固定日期常量）；`tests/infra/test_test_suites.py` 更新 `SUITES` 为 7 套件且把 `factor` 纳入禁墙钟与禁 `qstock_cli`/`qstock_mcp` import 规则；`tests/infra/test_core_import_boundaries.py` 增加 `qstock_factor` 不 import `qstock_cli`/`qstock_mcp`、不含 DB/网络写依赖静态断言（`package_data`/`scripts` 三 script 断言留 T3 注册 script 时改）；10 项蓝本契约测试迁入 `tests/factor/test_factor_schemas.py`（**改为 `from qstock_factor...` 绝对包导入、删除 `sys.path` 注入**，共享行构造器放 `tests/support` 禁止测试文件互导，Schema/JSON 经包数据加载器读取）全绿；`CONTEXT.md` 套用 patch（`git apply`）、ADR 0040–0047 从 `adr-drafts/` 原样复制到 `docs/adr/0040-*.md`–`0047-*.md`（草案已预置 `Status: Accepted`/`Baseline: 0.1.0rc1` 紧邻行与无 40 位 SHA 正文，`Spec:` 行已填主 Spec `#459`，落盘时核对一致，核对编号未被新 main 占用，若占用顺延全部编号并替换词条引用）、`docs/knowledge-graph.md` 按清单做**骨架阶段准确表述**（未实现模块写「骨架/未交付」不冒充已上线）、`docs/database-dictionary.md` 补「因子域不写 PG 表」边界段。
- **非目标**：不改 `src/qstock_cli`/`src/qstock_mcp` 产品代码，不改 `docs/contracts/qstock-external-contract.json`，不建 PG 表/DDL，不注册未实现 console script，不实现 DSL/物化/研究/LP 算法。
- **Blocking**：主 Spec 终审（无其他 task 阻塞）。
- **完成证据**：`tests/factor` 与 `tests/infra/test_core_import_boundaries.py`、`tests/infra/test_test_suites.py`、`tests/infra/test_adr_baseline.py` 全绿（factor 套件内不读墙钟）；Schema `Draft202012Validator.check_schema` 全过与 10 项测试绿；冻结 JSON `formula_set_hash` 重算断言通过；`CONTEXT.md` 无重名词条且 `_Avoid_` 行齐全；ADR 链接/编号与 `docs/knowledge-graph.md` 表述状态机检；`qstock-external-contract.json` git diff 为空。task 测试库隔离（本票零 PG）。

#### T2（代码票）`ops_v1` DSL 求值引擎、`gtja191_v1` 注册校验与 `input_base_400_v1` 价格尺度/Universe 核心

- **输入产物**：T1 包骨架与冻结 JSON；#402 算子表与验证器解析逻辑参考（`verify_alpha191_decision_402.py` 的 `format_node`/AST 规则可读作语义参照，正式代码自研干净实现于 `qstock_factor` 不依赖研究分支路径）；#400/#404/#415/#413 尺度与 Universe 规则（本 Spec §3.2–3.5）。
- **输出产物**：`src/qstock_factor/domain/` 下：AST 节点与自建递归下降解析器 + canonical 序列化器（`ast_parser.py`）、`ops_v1` 算子求值引擎（`ops.py` / `engine.py`：矩阵化 numpy 实现，NaN 网格与布尔掩码，`SELF` 状态递推接口与检查点结构、`FILTER` compact 抽取与回归掩码）、`formula_registry.py`（`definition_hash`/`formula_set_hash` 校验与 `gtja191_v1` 不可变映射）、`price_scale.py`（`input_base_400_v1`：固定公共锚 `P_qfq` 与 27 DELTA 因子的逐 `t` as-of-t 价格视图、`VWAP_qfq`、`RET`、内置序列与宏）、`universe.py`（Universe 掩码、停牌剔除计数、39 列 `X_industry` 构造含 `801890→640000`/`board_code DESC`/`UNKNOWN`/字典外 fail fast），以及纯函数批量因子计算 API `compute_factors(input_arrays, factor_ids, start_idx, end_idx, recursion_state) -> FactorPanelResult`（输入 numpy/Polars 数组，零 IO、零 PG、零网络；支持从锚点顺序物化区间）。
- **非目标**：不写 Parquet/Run Manifest（归 T3）、不做行业残差 `u_k`/IC/LP（归 T7）、不读数据库或上游、不修改任一冻结 canonical string。
- **Blocking**：T1。
- **完成证据**：§8.1 全部单测与金标通过（191 AST/哈希 100%、算子全集手算含 `cnt==n` CORR 消歧、27 DELTA 精确集合与 as-of-t `lag0=raw` `<1e-12`、VWAP 单位与 NaN 规则、A143 锚点与检查点一致、A149 126 单调不回落、A34/B12 代表因子手算值）；合成小面板与 #413 冻结研究分支引擎在同输入 `P_common`（非 DELTA 部分）抽样因子值对拍一致性测试可作额外交叉核对但**不作为唯一真值**（真值仍手算独立参考）；代码静态无 `eval`、无 PG/网络 import。

#### T3（代码票）不可变因子值 Parquet 库、`materialization_key` 幂等、Run Manifest 与 `materialize` CLI 上线

- **输入产物**：T2 纯函数因子计算 API；T1 Schema 与包数据；`factor_input_snapshot` 契约（D0 同步使用的格式，测试用手工构造 Parquet 快照 fixture）。
- **输出产物**：`src/qstock_factor/store/snapshots.py`（6 分片×年宽表 Polars 读写、排序/列序/Parquet metadata 与类型断言、快照 `manifest.json` 生成与封板、SHA256 核验幂等与 `snapshot_id` 碰撞全键检查、`.tmp` 原子 rename、staging receipt 续跑）、`src/qstock_factor/store/runs.py`（`runs/<run_id>/run_manifest.json` 启动冻结写后不改、`receipt.json`、`input_data_version`/`materialization_key` canonical 计算、`<store_root>` 优先级解析与「不在 git 工作区内」校验）；`src/qstock_factor/cli.py`（`argparse` 基座：stdout 唯一 JSON/stderr 日志、错误 JSON 捕获、`exit 0/1/2`、参数错误转 `invalid_arguments` JSON）；**本票正式注册 `qstock-factor = "qstock_factor.cli:main"`** 并先挂 `materialize` 与 `inspect`（`inspect` 实现快照/磁盘/引用基础视图；后续 T5/T9 扩充其余子命令与视图时同步更新独立契约快照，spec 分支内允许契约演进）——挂接真实子命令入口时未挂载的子命令在 parser 中**暂不添加**（契约快照如实记录当前已交付命令列表，到 T9 全部四命令齐后 `command_count=4`；杜绝 `not_implemented` 桩命令）；同步改 `test_console_scripts_and_package_data_follow_the_packages`（scripts 恰 3 个、`qstock_factor` package_data 断言）；新建 `docs/contracts/qstock-factor-contract.json` 初版、`scripts/qstock_factor_contract.py`（capture/verify）与契约测试。
- **非目标**：不跨快照拼列、不覆盖封板快照、不加自动 `prune`、不写 PG、不挂 `qstock-scheduler` 或 MCP。
- **Blocking**：T2。
- **完成证据**：同 `materialization_key` 二次运行 `reused=true` 且文件 mtime/字节不变；改输入快照 `input_data_version` 产生新 `snapshot_id` 且旧快照哈希不变；文件篡改 1 字节后加载报 `snapshot_integrity_mismatch` 且不覆盖；`SELF` 从锚点与中途 `--start` 物化重叠段逐位一致；6 分片列名/排序/空分片规则与 Polars lazy 投影测试通过；`partial_test_mode=true` 快照在正式读取模式下被拒；三 script 断言、`qstock_factor_contract.py verify` 与原 `qstock_external_contract.py verify` 全绿；`tests/factor` 全套绿。

#### T4（代码票）AlphaPurify 隔离环境契约与批处理子进程桥客户端（`ic_only` 主链）

- **输入产物**：T1；X1 产出的远端 40 位 commit SHA（merge 本票进 spec 分支前必须就位；开发期可先用 X1 PR 分支 commit 联调，合入前 pin 更新为远端可达最终 SHA）；#399 lock 文件与脚本验证方法。
- **输出产物**：`requirements/factor-research.lock`（精确复制 #399 锁定组合并注明来源 SHA）、`requirements/alphapurify.lock.json`（填真实 `commit_sha`、`base_commit_sha`、`patch_ids` 与 `requirements_lock_sha256`）、`scripts/setup_factor_research_env.py` 或手册命令脚本（创建仓库外 `~/.venvs/qstock-factor-research` Python 3.11、uv non-editable git 安装、自检脚本，绝不写主 `.venv`）；`src/qstock_factor/research/ap_bridge.py`：桥任务清单 JSON Schema 校验、完整交易日网格面板构造（停牌补占位 `factor=null`、预留 `fac_shift` 缓冲行、裁缓冲标签）、双端 `fill_nan(None)` 与 `nan_count==0` 断言、落盘 `.py` worker（含 `ic_only` 模式调公开批量入口 E2（若 lock `capabilities` 支持）或 `calc_stats_for_horizon` 循环回退、`FactorAnalyzer` 输入 Polars 直传、`fill_nan(None)` 防御、输出 IC 与 stats 分开 Parquet/JSON、写 `t_stat_method`/`ir_definition`/`std_ddof`/`bridge_ic_entry_mode` 元数据；worker 由主仓作为字符串模板写到桥任务临时目录执行，不进 AP 仓库）与主进程 runner（`subprocess.run` 落盘脚本、`start_new_session=True`、批次超时 `os.killpg`、逐因子/批 `gc` 由 worker 执行、非零退出捕获 stderr 摘要）；启动 `direct_url.json` commit 核对与 `requirements_lock_sha256` 核对（不符抛 `ap_commit_mismatch`/`ap_lock_invalid`；显式调试 `PYTHONPATH` 覆盖模式返回 `ap_source_override` 非空标记）；AP IC 与自研 RankIC 的日期标签映射与 `common_dates`/`max_abs_rank_ic_diff`/`discrepancy_reason` 比对工具。
- **非目标**：不在主进程正式路径 `import alphapurify`（静态门禁断言 `qstock_factor` 包源码中 `import alphapurify` 只许出现在独立 worker 字符串或标注 `ISOLATED_WORKER` 的脚本模板中，主包 import 图干净子进程测试断言 `import qstock_factor` 后 `sys.modules` 无 `alphapurify`）；不装 PG 驱动进 AP venv；不启用 `DataBase`/`Exposures`/`trace`/`syn_price`。
- **Blocking**：T1（代码开发）；最终 merge 验收阻塞于 X1（即 GitHub 原生 `Blocked by` 设 `T1, X1` 或正文注明合入前必须 X1 远端 SHA——按仓库「blocking 边必须反映实际信息可得性」，本票完成证据包含真实 X1 环境对拍，故 `Blocked by: T1, X1`，但任务拆分允许在 X1 完成前先并行起草代码、X1 关闭后才执行验收合并）。
- **完成证据**：干净隔离 venv 安装脚本在测试临时 HOME 下构建环境成功并记录 lock SHA；pin 篡改负例测试拒绝正式运行；合成大 NaN 面板 `ic_only` 结果与自研 RankIC 在共同非 NaN 日交集的差在规则阈值内（且对照「故意去掉 fill_nan(None)」负面对照证明防线有效）；超时子进程（sleep）整组回收测试 `psutil`/进程组查询无残留孤儿；`open`+`fac_shift=0` 拒绝；桥输出标签映射测试通过（信号日 `t` 与收益起点 `t+1` 不错位）。

#### T5（代码票）Factor Set Manifest 注册表、默认指针原子锁、Holdout 账本状态机与 `local_screen_abs_ir_v1`

- **输入产物**：T1 Manifest/gate Schema 与 10 项契约测试；T3 `store` 文件锁/原子写工具；#456 规则参数与 #455 实测参考。
- **输出产物**：`src/qstock_factor/domain/selection_rules.py`（`SELECTION_RULES` 常量表含 `local_screen_abs_ir_v1` 与 `external_input_exclusion_v1`；贪心两两非冗余筛选纯函数 `run_local_screen(f_matrices_by_d, corr_matrices, overlap_counts, config)`：输入各 `d` 的单因子 `f_k` 矩阵（用于算 IR 与 d=1..5 `p_hac_nw` 族校正）及窗口元数据 → 独立计算 IR/相关/BH → 执行 §4.12.2 算法 → 输出完整 `local_screen_abs_ir_gate_snapshot/v1` 对象；不依赖 IR 由外部传入覆盖）；`src/qstock_factor/store/manifests.py`（Factor Set Manifest JSON Schema + 跨字段不变量 + `research_config_hash`/`manifest_hash` 重算加载器，支持本蓝本全部规则，含 `style_snapshot_ref` 文件核验 `check_files`）；`src/qstock_factor/store/registry.py`（`factor_sets/<id>/<ver>.json` 不可变配方与版本冲突保护、`approval` 原子迁移 + `approval_audit.jsonl`、`approved_default.json` 排他锁门禁后原子替换与指针 Schema）；`src/qstock_factor/store/holdout.py`（`holdout_ledger.jsonl` 排他锁 append+fsync、`event_seq` 连续性校验、`unseal_granted` 管理追加接口（供 `scripts/qstock_holdout_admin.py` 调用，运行器自身不调 grant）、`unseal_completed`/`unseal_failed` 追加、overlap 分组、§4.13.2 优先级 1–5 纯函数 `derive_holdout_state` 与 `output_index.jsonl` 追加及 `.tmp` 目录扫描对账）；`scripts/qstock_holdout_admin.py`（运维 `grant`/`status` 脚本，不进 `qstock-factor` 四命令树）；`inspect` 补齐注册表、默认指针、引用计数与 Holdout 状态视图（同步更新独立契约快照）；`research`/`apply` 共享的 Holdout 门禁装饰器/上下文函数（供 T7/T9 调用，管理锁与账本读写）。另外**补齐 §4.11 规则要求**：写 `selection_rules.py` 测试覆盖 `report190_no_a30_dev` 示例 Manifest 通过加载校验（验证 `external_input_exclusion_v1` 常量定义）。
- **非目标**：不实现 `research`/`apply` 指标主逻辑（归 T7/T9）、不自动切默认、不写 `unseal_granted` 自动授权、不删账本历史行。
- **Blocking**：T3。
- **完成证据**：本蓝本 10 项 Schema 测试在正式包加载器中全绿 + 新增跨字段不变量测试（如 `report191` 精确 191 集合、删一个 `factor_id` 后 `manifest_hash` 改变而 Schema `minItems` 对非 report191 由跨字段捕获）；§8.3 注册表并发/版本冲突/审计日志测试与 **Holdout 状态机全矩阵测试**（覆盖优先级 1 五种 `broken` 分支、2/3/4/5 全路径、`unsealed_once` 原封引用路径与 SHA 校验、窗口后移 overlap 洗白拦截、`partial=true` 保守判断、跨 `research`/`apply` 调用同一 `derive_holdout_state`）；贪心筛选在构造小矩阵上手算金标（正负镜像只留高优先级一只、并列编号小者优先、`|corr|=0.5` 严格不小于被去重而 `0.4999` 保留、`n_overlap=119` 对不触发去重）；离线用 #455 落盘 `factor_returns_primary_matrices.npz`（若执行环境可读该 git 分支文件，可用 `git show` 导出临时 Parquet 在验收时运行一次，不入 main 大文件）重放 `local_screen_abs_ir_v1` 断言选出与 §4.12.3 完全相同的 32 只集合（该验收命令与输出附票评论；常规 CI 测试用小合成金标保证快且自包含）。

#### T6（代码票）派生输入预计算：CNE5 双预设描述符引擎、`X_style` 物化、FF3 与中证500 `b`

- **输入产物**：T1 包骨架；D0 冻结输入快照契约（用手工构造含 raw/preclose/`turn`/`daily_basic`/财报行/`index_weight`/利率/成分分片的合成快照测试）；#401/#404/#450 公式与门控规则（本 Spec §5.1/§5.2）。
- **输出产物**：`src/qstock_factor/risk/descriptors.py`（21 小类参数化计算：统一报告期锚 `dominant_coverage` `min_cov=0.90` 单调不回退、`row_at` 版本优先级/去重/TTM/MRQ/CAGR/每股 OLS、`f_ann_date` PIT 门控与银行 `LD` NULL 规则、全截面统一裁剪分析师 3 小类与 `effective_weights`、小类/大类 3σ 与市值加权均值/等权 `ddof=1` z-score、个股缺失重归一与全缺填 0 + `style_missing_mask`、ResVol⊥Beta 与 NLSIZE 正交；两套预设参数表常量）、`src/qstock_factor/risk/x_style_store.py`（物化 `derived_inputs/x_style/<derived_input_id>/` Parquet 载荷段 + `x_style_payload_index/v1` 索引 + 完整 manifest 审计字段（`P_ref`/`FY_ref`/覆盖率/`size_total_mv_coverage`/`coverage_warning`/`style_missing_mask`/`version_observation_mode`/`restatement_bias`/原始与生效权重）与 SHA256 复算校验；按 Manifest `style_snapshot_ref` 读取并核对索引/段 SHA 的加载器供 T7/T8 使用）、`src/qstock_factor/risk/ff3.py`（`ff3_classic_bm_v1` 年度形成、6 组合分位与市值加权漂移、摘牌残余比例再投、`AllA` 前一日市值加权 `R_mkt`、中债 RF `≤t−1` 与 LOCF≤5 后 `0` 标记、`MKT`/`SMB`/`HML` 小数序列与诊断列、CH-3 xlsx 读入对拍门禁函数 `check_ff3_against_ch3`（纯函数接收 DataFrame/文件路径算相关，不自行下载——下载归 D0/外部手册步骤，`ff3` manifest 记录外部提供的 CH-3 文件路径与 SHA256、`approved` 布尔、参数哈希）与不可变 `derived_inputs/ff3/` 分段物化）、`src/qstock_factor/risk/benchmark.py`（`b` 的 L1–L4 选择、`m<t` 月末锚与 `>45` 天 L2 阈值、`b` 在完整成分域计算不缩 `U_t`、月内漂移与摘牌清 0、`b_ind`/`d_S` 聚合、跟踪差诊断指标函数与 `benchmark_weight_mode` 标注；输入 `b` 快照物化 `derived_inputs/benchmark_weights/` 或随回测 Run 在内存确定性计算并落 Parquet + manifest——**统一：物化为不可变派生输入快照以便多次回测复用同一 `b` 序列**，由 `derived_input_id` 寻址并写 Run Manifest 引用哈希）。
- **非目标**：不在 `qstock_factor` 内联网采集东财/中债/CH-3/Tushare（只读输入快照中由 D0 预采的文件）、不做逐股分析师预期异构公式、不把 CH-3 `VMG` 当 `HML`、不把 `b` 缩到非 ST `U_t`。
- **Blocking**：T1（代码与合成金标开发）；真实全历史派生输入物化数据验收放到 P1（依赖 D1-a/D1-b），**不阻塞 T6 代码票完成**（T6 用合成快照测试 + 可用 #413 局部真实数据对拍可算小类做补充证据）。
- **完成证据**：§8 要求的全部手算金标：21 小类与 WLS 权重精确断言（含半衰 `h=60/120` 数值手算例、`BETA` WLS 含截距与 OLS 区分例、`HSIGMA` 复用残差）；分析师裁剪权重精确分数（`0.34375`/`0.65625`/`47/71`/`24/71`）与未裁剪个股缺失重归一/全缺填 0 掩码区分测试；银行 `total_ncl` 全 NULL 时 `MLEV`/`BLEV` NaN、`Leverage == DTOA` 且掩码与 `ld_total_ncl_null_share` 正确；`P_ref` 单调不回退与 `cov` 恰 0.90/0.899 边界；`f_ann_date` 恰等于 `t` 可见、晚于 `t` 不可见、同 `f_ann_date` 不同值重复行按 canonical 规则确定性选择；窄窗版本选择不回退旧期；`LNCAP` 三级兜底链四级顺序手算与负分母/股本不明 NaN 分支；FF3 形成区间归属（`F_y` 当日归旧组合、下一交易日起新组合至 `F_{y+1}` 含当日）、`np.quantile` linear 分位边界值、RF 用 `<=t−1` 与前值 LOCF 第 5 日 vs 第 6 日回退 `rf=0` 标记边界、CH-3 相关 `0.49` 判 `approved=false` 而 `0.5` 判过（注意边界：`任一相关系数 < 0.5` 触发失败，`>=0.5` 且非反号过）；`b` 的 L1/L2（45 天 vs 46 天边界）/L3（`circ_mv` 缺失 5% vs 5.1% 切 `total_mv` 再切等权）/L4 分支、`m<t` 严格锚（锚日等于信号日不可用）、`UNKNOWN` 不在 LP 行业带但计入诊断；物化索引通过 T5 Manifest `check_files=True` 校验。

#### T7（代码票）自研主口径研究引擎（Step1/Step2、`f_k`/IR/IC/Top-N/相关/HAC-BH）、AP 辅助块集成与 `factor_research_report/v2` 报告

- **输入产物**：T3 因子值快照读取、T4 AP 桥、T5 Manifest/注册表/Holdout 加载接口、T6 `X_style` 加载接口（仅辅助块按需使用，缺失可降级）；本 Spec §4.2–4.10 全部契约。
- **输出产物**：`src/qstock_factor/research/` 下：
  - `cross_section.py`：39 列 Step1 清洗/`mean±3σ` 截断缩尾/`lstsq` 投影与两种 `residual_scale_mode`、单因子 `S_{k,t}` 与联合 `S_{t,J}`/`S^IC` 截面与 `min_cross_section_n=250`/`min_joint_residual_df=100` 门禁及 `skip_reason` 计数。
  - `windows.py`（或在 `research/returns.py` 导出唯一共享函数）：收益标签 `R_open`/`R_cc`、因果右端与 **`select_factor_return_window(...)` 唯一共享函数**（实现 §4.3 `T+K_max` 扫描与 `window_earliest_exposure_date`/`n_skipped_missing_slots` 等全部诊断字段，供 T8 `apply` 直接 import 调用，不复制实现）。
  - `stats.py`：`f_k`/`f^{(J)}` 计算（FWL `lstsq`）、IR_report/IR_std/Factor Return、Alpha Model IC 全套、NW HAC 两带宽、非重叠 `grid_slot % d` 相位 t（`>=30` `ddof=1`）、BH 两族校正、Top-N（`topn_grid` 子集规则、`report_insample_topn` 与 `rolling_topn` `250/200` 规则、每 N 重估联合 `f` 禁截列、N=191 自洽断言）、相关分布与 40 桶直方图。
  - `auxiliary.py`：自研 RankIC/RankICIR 两尺度/自相关 lag1&lag_holding/39 行业 IC 表；集成 T4 `ic_only`（默认全量，`--no-ap` 跳过）与差异比对字段；`preprocess_sensitivity` 白名单清洗与受限 `multiOLS` wrapper（`_row_id` left-join 行数行序断言、`min_obs_per_date=250`、`scale_X=False`、`X_style` 缺时 `skipped_reason="x_style_not_materialized"`、`mad` 未乘 1.4826 披露、禁用方法表）；`quantile_html` 桥 worker 模式扩展（在 T4 worker 模板加 `quantile_html` 分支：完整 `FactorAnalyzer.run()` 非空 `rebalance_periods` + F1–F4 补丁生效下运行、4 子 sheet `fig.write_html(include_plotlyjs=True)` 自包含落盘、`returns_dict`/`agg_dfs_dict` 分开 Parquet、`cost_assumptions` 与 `research_diagnostic_only_not_lp_nav` 水印字段；主进程按 §4.8.6 分级与 `--all-factors` 批 manifest/断点/总超时编排，超时不影响主报告发布、写降级码）。
  - `report.py`：`.tmp-<run_id>` 目录写 `report.md`（§4.10.3 全部章节/固定文案/口径分层表）、`metrics.json`（通过 `factor_research_report/v2` Schema 与交叉检查、非有限转 null）、6 个 `series/*.parquet`（按列契约与主键）、`html/`（可选）、`run_manifest_ref.json` 并写 `runs/<run_id>/run_manifest.json`（启动冻结）与 `receipt.json`；`recompute_check` 独立聚合函数（从落盘 Parquet 重读重算，容差 `1e-10`）与 `registry/output_index.jsonl` 登记；加载层 `sealed` 状态硬截断 `trade_date < "2022-01-04"` 并断言 `max_loaded_trade_date < "2022-01-04"` 落审计字段。
  - 在 `qstock-factor` CLI 注册 **`research`** 子命令（参数按 §6.2.1）并更新独立契约快照。
- **非目标**：不做 LP/组合回测、不写 `conclusions`、不自动改 `approved_default.json`、不引入 `exposure_attribution`、不用单一 HAC/BH 阈值硬筛因子。
- **Blocking**：T3、T4、T5（T2/T1 经 T3 传递；**不依赖 T6 或 D1-b 财报回补**——主报告只用 39 行业矩阵）。
- **完成证据**：§8.1/8.2/8.3/8.5 全部测试通过：`lstsq` 共线/病态矩阵反例与源码零 `inv/solve` AST 扫描；FWL 与 `T+K_max` 边界（缺 ≤20 槽 ready、缺 21 槽 incomplete、2015-07-09/10 型缺口回归）手算金标；`IR_report = √d·IR_std` 恒等与根号防回归测试；Top-N 子集重估验证（构造数据证明 191 联合 `f` 前 N 列与 N 子集 `f` 不等而实现选后者）、`rolling_topn` 无前视断言（篡改 `t0` 之后的 `f` 不改变 `t0` 当日入选名单）；相关直方图 40 桶计数和与相关系数有效对数一致；`report.md` 固定小节标题与 `universe_includes_delisted` true/false 两套强制句机检、5 行口径分层表存在；`metrics.json` 通过 v2 Schema 且 JSON 文本无 `NaN`/`Infinity` 字面量、无 `exposure_attribution` 键；篡改 `metrics` 或 Parquet 后 `recompute_check` 拒绝 rename；`research` 真实 CLI 在手工合成快照（含跨 2022 物理行测试加载截断）跑通端到端并产出合法目录；独立契约快照 verify 通过。

#### T8（代码票）`strategy_params_v1`、LP 建模、`bounds`/`B_lex` 与 `apply --mode signal` 三层产物

- **输入产物**：T5 Manifest/清单接口；T7 共享 `select_factor_return_window` 与 Step1 `u_k` 计算函数（复用 import）；T6 `X_style` 索引加载器与 `b` 序列接口（测试用手工构造物化索引与 `b` Parquet）；`strategy-params-v1.schema.json`。
- **输出产物**：`src/qstock_factor/apply/` 下：
  - `params.py`：`DEFAULT_STRATEGY_PARAMS`（严格按 §5.3.2 与 Schema 35 键）、三层合并解析（内置默认 < `--strategy-params-file` < 显式 CLI/`--param` 白名单点路径）、`lambda_leg_split` 同步规则、`strategy_params_hash`（拒 NaN `allow_nan=False`）、`override_diff` 生成与 Schema 校验；研究口径 5 键与 Manifest 一致性断言（冲突抛 `research_config_mismatch`）；`tradable_sim --tc` 参数拒绝（`invalid_arguments` exit 2）与 `report_sim` 绑定参数生成；`non_default_strategy_params` 计算；`stamp_tax_official_text_verified`/`limit_rule_official_doc_verified` 常量开关表（默认 false，附 P0 核验元数据字段，供 T9 Run Manifest/报告披露）。
  - `limits.py`：`limit_rule_table_version="cn_limit_bands_v1"` 分段 `lim` 函数（板块代码前缀 + `isST` + 日期切点）与 `Decimal` `ROUND_HALF_UP` 精确限价函数（返回 `limit_up_raw`/`limit_down_raw` 与输入缺失标志），`exact_raw_limit_price` 和 `ratio_approx_degraded` 两模式（后者标降级使主验收 false）。
  - `lp.py`：HiGHS `linprog` LP 构造器（`w, b_leg, s_leg` 变量与交易恒等式、预算 `Σw_var=budget_rhs`、四类开盘锁/持仓 ST 禁买/退市整理期禁买与强制清出 `w_i<=0` bounds、`held_missing_alpha_policy` 三策略）、行业 38 行相对带（`UNKNOWN` 排除）与风格 9 行围绕 `d_S=X_style'b` 带（含 `w_fixed` RHS 扣除）、`w_fixed_sum` 边界断言（不 clip）、解后 `<1e-9` 硬约束/bounds 核验（禁手工改权重）、`B_lex` Stage 1/2 两阶段与 `forced_exit_deferred` 重跑、`fixed_ladder_relax`（A）与 `hold_prev`（C）对照分支、`solver_status` 6 态与 `skip_reason` 4 值映射与 `constraint_relaxations` 对象生成。目标 `E(ε)` 不除 2 不年化。
  - `signal.py`：信号日 `E(ε)` 向量生成（复用 T7 共享窗口函数与当期 Step1 `u` 截面；当期共同截面 `<250` 判信号不可用）与组合构建调度：`--mode signal` 默认收盘已知锁 `planned_at_signal_close`（`open_locks_unresolved=true`）与 `--as-of-open`（必须配 `--open-input-snapshot`）`executable_at_open`（bounds 与回测 `tradable_sim` 同一构造函数）；`--portfolio-state` 持仓种子解析或全现金默认假设标记；`signal_target_not_closed` 门（按输入快照交易日历与收盘状态）；signal 遇 L4 `benchmark_constraints_unavailable` 或 `style_snapshot_not_materialized` fail closed `exit 1` 不产 `target_weights` 文件；`alpha_scores.parquet`、`ranked_candidates.parquet`（`alpha_score` 降序、`stock_code` 升序 tie-break、`rank` 连续 1..N）、`target_weights.parquet`（合并 `w_fixed` 为 `w_target_full`）、`rebalance_plan.parquet` 与 `summary.json`/`report.md`/Run Manifest 原子发布（本票信号模式亦跑信号级自检 `signal_consistency_check` 核权重有限性/预算关系/非负性并在 summary 记录，完整回测 `recompute_check` 在 T9）；信号 Holdout 区间未授权拒绝。
  - 在 `qstock-factor` CLI 注册 `apply` 子命令先支持 `--mode signal`（`--mode backtest` 在 T9 接通；argparse 的 `--mode` choices 在 T8 先为 `["signal"]` 或在 T9 扩为 `["signal","backtest"]`，独立契约快照同步演进；**不先暴露报桩错的 backtest 分支**）。
- **非目标**：不做逐日成交现金账本/绩效回测（T9）、不自动调度、不绕过清单换风险模型、不用 AP 算 LP。
- **Blocking**：T6、T7（直接 import T6 的 `X_style`/`b` 接口与 T7 共享窗口/残差函数，T5/T3 经其传递；为 GitHub `blockedBy` 精简准确，可设直接 `Blocked by: T6, T7`，T5 已经 T7 阻塞传递）。
- **完成证据**：§8.4 全部 LP 手算金标（λ 罚恒等式 Fraction 精确、四类开盘锁、B_lex Stage1/2 与 `forced_exit_deferred`、A/C 对照参数、`w_fixed` 扣除与 `w_fixed_sum` 异常、raw 限价 `ROUND_HALF_UP` 与板块/ST 切点手算）；6 态 `solver_status` 与 4 值 `skip_reason` 映射测试；信号 `E(ε)` 与 T7 研究层同一信号日 `α̂` 一致性断言（差 `<1e-12`——证明 `research` 和 `apply` 共用同一窗口函数无漂移）；`weight_stage` 四种场景映射与 `open_locks_unresolved` 字段一致；signal L4 基准/未物化 `X_style` 报错不产权重文件、未收盘默认拒绝而显式历史日期允许；`strategy_params_hash` 稳定与 NaN 拒绝、`override_diff` 逐键路径断言；`--mode signal` 端到端在合成快照 + 手工 `X_style` 索引上产三层 Parquet 与报告，Schema/契约快照更新 verify 通过。

#### T9（代码票）`tradable_sim`/`report_sim` 回测引擎、独立审计、17 情景矩阵与完整 `qstock-factor` 契约收口

- **输入产物**：T8 LP/参数/限价/信号层；T6 `b`/`X_style` 输入接口；T5 Holdout 账本（`--unseal-id` 唯一验收与 `unseal_completed`/`unseal_failed` 写入）与注册表；§5.5–5.8 全部契约。
- **输出产物**：`src/qstock_factor/apply/backtest.py` 与 `audit.py`：
  - 每日循环（相位与预热起点规则、非调仓日先核销后估值不调 LP、信号优先于基准的检查顺序与 `benchmark_unavailable_flag`、L4 backtest `benchmark_unavailable_hold_prev` 计数与主验收影响）。
  - 固定点滑点/费率不动点账本（最多 20 次、`|cash_new|<1e-12` 否则记 `solver_error_hold_prev` 或账本异常按保守规则处理并记录、`|cash_new|` 与迭代次数落盘、不手工抹零）与最终 `qty_qfq_units`/`cash` 定账、收盘净值 `NAV` 序列（`cash+Σq*p_close_mark`）与池外持仓合并；精确 `stamp_tax_sell_schedule` 与 `commission` 腿费用拆分入账。
  - 退市整理期强制清出顺延、摘牌核销（默认 0 回收与非默认回收留现金至下一正常调仓、`delisted_writeoff_events.parquet` 全列、`delisted_writeoff_loss`、非默认回收头部披露）与「不核销冻结残值」对照净值序列及对照绩效块；长期停牌零收益估值与停牌锁定权重峰值统计；`report_sim` 理想化剔除出清（`n_idealized_sold_holdings`、`report_sim_idealized_exclusion=true` 与固定乐观偏差页脚）。
  - 绩效全套指标（算术/几何年化超额、IR/TE 与恒等式自检、超额最大回撤与峰/谷/修复日、自身年化与回撤、分年表全字段、换手多口径与 `active_turnover_oneway_mean`/`turnover_oneway_ann_over_all_days`/`forced_hold_days`/`forced_hold_ratio`、基准跟踪诊断与四级占比、容量 `cap_i` 与 linear 5% 分位全套统计及 ex-post 对照）。
  - `--scenario-matrix default17` 运行器（9 `tradable_sim` + 8 `report_sim` 绑定情景的精确参数派生，每情景独立参数哈希/Run Manifest/子目录或单情景目录，顶层 `scenario_matrix_summary.json` 与对照对比表，对照臂全标 `comparison_arm=true` 与规定 `comparison_arm_kind`）。
  - 回测 `recompute_check` 独立模块 `audit.py`（实现 §5.8.3 四条：从落盘 Parquet 独立路径重算 `<1e-10`、抽样 ≥3 调仓日且覆盖发生过的松弛/强制清出/锁仓各 ≥1 用 `Decimal`/`Fraction` 核残差 `<1e-8` 元、`optimal` 期 `w_target` 约束违约 `<1e-9`、清单文件 SHA 与 Run Manifest 一致；附抽样日期清单与实测残差字段），写 Run Manifest 与 `receipt.json`、原子 rename 发布与 `output_index.jsonl` 登记；`main_acceptance_passed` 七条件、`acceptance_block_reasons` 稳定原因码、`severe_warnings` 三条件与 `--require-main-acceptance` 退出码逻辑；`--unseal-id` Holdout 唯一验收接入（与 `research` 共用同一 Holdout 上下文函数）。
  - `apply --mode` choices 扩为 `["signal", "backtest"]` 并开放 backtest 全部参数；`materialize`/`research`/`apply`/`inspect` 四子命令**全部真实实现齐**，更新 `docs/contracts/qstock-factor-contract.json` 为最终 `command_count=4` 完整版（含全部 `error_kind`/`exit_codes`/参数默认值）并通过 `scripts/qstock_factor_contract.py verify` 与黑盒契约测试。
- **非目标**：不实盘下单、不设业绩硬及格线、不让 `report_sim` 主验收、不绕过账本输出 Holdout、不在 `recompute_check` 失败时发布目录。
- **Blocking**：T6、T8（T5/T7/T3 经其传递；GitHub 直接 `blockedBy` 写 `T6, T8`）。
- **完成证据**：**§8.4 纯 Python `fractions.Fraction` / `Decimal` 独立模拟器逐日对账报告**（不 import `qstock_factor` 计算逻辑的标准库模拟器，覆盖份额/现金守恒、不可卖强制持有漂移、次日 open 零未来函数、停牌/跌停/ST/退市整理/摘牌核销与滑点不动点场景，误差 `<1e-8` 元或精确分数下 `0.0`，报告文件/JSON 路径与断言附票评论）+ `audit.py` 四项 `recompute_check` 与篡改拒绝 rename 测试；`main_acceptance_passed` 7 条件逐一破坏测试、`--require-main-acceptance` exit 0/1 行为测试、`severe_warnings` 阈值边界测试、17 情景矩阵小规模测试全部标签/参数/`comparison_arm` 断言正确；印花税/限价未核标志在报告头部披露断言；回测跨 Holdout 未带 `unseal-id` exit 1 `holdout_sealed` 不产目录、授权验收一次后第二次重算被拒；`qstock-factor-contract.json`（4 命令）capture/verify 黑盒测试绿、原 `qstock-external-contract.json` verify 不变、`qstock-scheduler` 子命令数与 MCP 工具数零变化。

#### T10（代码票）方法论 skill `skills/factor-selection` 与 CLI/审批/清理操作手册

- **输入产物**：T9 完整 `qstock-factor` 契约快照与 CLI 行为；#406 §五 skill 边界；本 Spec §6.4。
- **输出产物**：`skills/factor-selection/SKILL.md`（分类=方法论 skill、仅用户手动触发、5 步流程、门禁失败停止纪律、强制披露模板与口径分层表）、`scripts/factor_task.py`（薄参数校验 + 子进程调用 + 路径汇总，零 PG/零网络/零公式重实现）、`templates/report_outline.md`（含 #405/#406 全部强制披露句与口径分层表）；`skills/factor-selection/tests/` 离线测试（fake `qstock-factor` 脚本测成功/错误码透传、参数显式性、非零码停止规则、脚本静态无 `psycopg2`/urllib/公式函数）；`docs/factor-cli.md` 完整操作手册：安装 `factor` extra 与独立 AP venv 步骤（non-editable git pin lock）、输入快照外部准备入口（指向 D0 手册）、四子命令全部示例、`local_screen_abs_ir_v1` 候选生成与 `approval` 人工审批/设默认流程（HITL）、Holdout `scripts/qstock_holdout_admin.py grant` 唯一授权 runbook 与不可恢复警示、默认全保留不自动清理下的安全清理手册（先清废弃 staging/`.tmp`，删封板快照前用 `inspect` 核对引用，账本与审计日志永不删）、可选外部调度示例（前置条件写明「输入快照 manifest ready 且目标日已收盘」，并声明首版不接 `close`、不自动安装 launchd/cron，由用户自行决定）。
- **非目标**：不改编排 skill（`daily-review`/`sepa`/`limit-up-analysis`）与 `indicator-tools`，不写 `conclusions`/`collection_log`，skill 内不自动签发 Holdout 授权或改默认指针，不在手册声称生产已执行。
- **Blocking**：T9。
- **完成证据**：`skills/factor-selection` 离线测试全绿（用 `.venv/bin/pytest skills/factor-selection/tests/`）；skill 脚本静态扫描无数据库/HTTP 客户端与因子/IC/LP 公式实现；手册中所有 `qstock-factor` 示例命令的参数名与 `qstock-factor-contract.json` 逐一比对脚本通过（无过期参数名）；手册清理示例在 `tmp_path` 演练夹具上验证「不误删仍被引用的封板快照/默认指针、不删 Holdout 账本」；`SKILL.md` 含全部强制披露小节标题与口径分层表机检。

#### T11（Spec 收口票）Spec 代码级集成验收、外部契约隔离核验与测试库收口

- **输入产物**：T1–T10 全部 merge 进 spec 分支 `spec/<specId>-factor-system`（含 X1 远端 SHA 写入 lock）；D0 已在 spec 分支。
- **输出产物**：spec 分支一次完整集成验收报告（`docs/research/<日期>-factor-system-spec-integration-<specId>.md`）与机读 JSON 证据；修复集成中发现的跨模块接口缝隙（仅限本 Spec 范围内缺陷，不改契约语义；需改契约则先回报用户走变更）；`qstock_test_<specId>` 验收数据库保留供查看（D0 PG 只读导出集成测试使用），全部 task 级 `qstock_test_<specId>_<taskId>` 与配套 `qstock_maint_<specId>_<taskId>` 清理完成。
- **非目标**：不在本票执行 D1-b 全量上游财报回补或 Holdout 解封（属 P1/P3 地图外执行任务）；不自动合并 spec 分支进 `main`（spec 分支 PR 由用户按仓库流程审核合并）；不改 `qstock_prod`/`qstock_test_qfq`。
- **Blocking**：T1–T10（直接 `blockedBy` 列 T10 加全部未直接传递的并行分支顶节点如 D0/T11 要求 T1–T10 与 D0 全关闭）。
- **完成证据**：
  - `QSTOCK_TEST_PG_DSN=postgresql://localhost/qstock_test_<specId>`（维护库默认 `postgres`）运行 spec 级全量测试：`.venv/bin/pytest tests/`（全量套件含第七 `factor` 套件、受影响 `tests/infra` 门禁、D0 外部侧测试在隔离库执行；核心套件无超时/中断，无 unexplained skip）+ `.venv/bin/pytest skills/factor-selection/tests/`（以及未受影响的 indicator-tools 测试按仓库确认无波及可引用已过证据）；全包 mypy 0 错误。
  - `python scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json` 通过且 git diff 该文件为空（39 命令/21 工具或实施时 main 基线零改动）；`python scripts/qstock_factor_contract.py verify` 通过且四命令黑盒契约测试绿。
  - 离线端到端冒烟（在临时 `<store_root>`，用已授权零上游读取的 #413 非 Holdout staging 或 `D0` 小样本快照导出 + 手工金标 `X_style`/`b` 快照）：`qstock-factor materialize`（191 因子或正式输入支持的全集）→ `qstock-factor research --run-selection-rule local_screen_abs_ir_v1 --emit-candidate-manifest ...` → `qstock-factor apply --mode signal`（显式候选草稿路径）与 `apply --mode backtest`（非默认场景臂）→ `inspect` 全链路真实退出码符合预期、所有报告/回测 `recompute_check.passed=true`、非默认旗标与披露完整、全程**上游证券请求 0 次、PG 写 0 行、Holdout 0 读取**（断言日志/计数器）。若冒烟使用了 `P_common` 研究对照面板与正式 `input_base_400_v1` 差异，报告明确标冒烟验证的是管线闭环非正式主验收（正式主验收归 P2）。
  - 数据库收口 SQL 输出：`SELECT datname FROM pg_database WHERE datname LIKE 'qstock%_<specId>_%'` 返回 **0 行**（task/maint 库已删净）；`qstock_test_<specId>` 存在；`qstock_prod` 与 `qstock_test_qfq` 未发生任何本 spec 写入（行数/表清单核对）。
  - 按 AGENTS 在每张 task issue 与本 Spec issue 发布完成摘要（commit 哈希、范围差异、验证命令与结果、未执行项与剩余阻断，附上述报告链接）。**注意：spec 代码级验收全绿 ≠ `main_acceptance_passed` 生产回测已跑**，两者分开报告。

#### 地图外后续生产执行任务建议（P1/P2/P3，HITL 授权，不与代码 Spec 完成判据混同）

- **P1（执行票 · 需用户授权审批动作）**：全量派生输入物化与 `report191` 默认批准准备。
  - 前置：D1-a、D1-b、D1-r（含退市 raw 定向补采，或用户另行拍板的等效含退市 raw staging）完成且输入快照 `--verify` 通过；P0 印花税/ST 文号/`outDate` 核验完成或明确保持 `verified=false`（注意：若官方核验未完成，`main_acceptance_passed` 的 #408 七条本身未直接卡 `stamp_tax_official_text_verified` 布尔，但报告必须大字披露且 runbook 建议核完再跑正式验收——本 Spec 建议正式 P2 前完成 P0 官方原文核验）；#413 `X_style` 全量物化完成（T6 `x_style` 工具在输入快照上运行，**纯本地 0 上游**）、正式 `input_base_400_v1` 191 因子值快照物化（T3，纯本地 0 上游）与 FF3 最新分段/`b` 派生输入物化（T6，纯本地 0 上游）；跑 CH-3 门禁确认 `approved=true`。
  - 动作：用确定性构建脚本生成 `report191` Factor Set Manifest（`formula_version`/`ff_params_hash`/`ff_parquet_sha256`/`style_snapshot_ref` 指向新物化 `x_style_payload_index/v1`、gate snapshot 引用非 Holdout 报告指标且 `evaluated_window.end <= "2021-12-31"`、`universe_includes_delisted` 按实际输入快照如实填、`approval` 先 `draft`）→ 用户在 issue 显式确认批准 `report191` → 执行注册表原子写入 `approval.status="approved_default"` 与更新 `approved_default.json`（全程审计日志记录）。同时按 §4.12.3 在正式 `input_base_400_v1` 快照上重跑 `local_screen_abs_ir_v1` 决定是否注册候选集及其 `factor_set_version`（候选仍 `candidate`，不改默认指针）。
  - 完成证据：派生输入与因子值快照全部 `manifest.json` SHA 核验通过；FF3 CH-3 相关与门禁 `approved` 截图/JSON；`report191` 审批审计行与 `approved_default.json` 指针读回核验；用户批准评论链接；全程上游请求 0、PG 写 0 的证明。**若输入快照 `universe_includes_delisted` 或财报/源混合局限未达理想，如实写入披露并让用户决定是否批准**。
- **P2（执行票 · 纯本地 0 上游）**：正式非 Holdout 主验收回测（`--scenario-matrix default17` + `--require-main-acceptance`，主臂须 `main_acceptance_passed=true` 且 `recompute_check.passed=true`）。前置 = P1 完成（含 D1-r 含退市 raw 就绪，实测 `universe_includes_delisted=true` 满足主验收第 ③ 条）。输出 17 情景汇总报告、主臂四步 `recompute_check` 与独立 `Fraction` 抽样账本报告、表 11/13 参考值并排对拍与「不复刻承诺」披露；若主臂 `main_acceptance_passed=false`（例如某第 4/5 条条件因数据未达而未过）则 CLI `--require-main-acceptance` 返回 exit 1，P1 排查数据/配置原因，**绝不手改参数绕过或关掉条件充绿**。全程上游请求 0、PG 0。
- **P3（条件执行票 · 默认不排期，须用户单独显式 HITL）**：一次性 Holdout 样本外验收。只有用户单独发起并明确批准 Holdout 解封验收时才建；用户亲自确认 `--approved-by` 与审批 issue 后运行 `scripts/qstock_holdout_admin.py grant` 生成唯一 `unseal_id`（写 `unseal_granted`），随后单次运行 `qstock-factor apply --mode backtest --start ... --end ... --unseal-id <U> --require-main-acceptance`（或对应 `research` holdout_acceptance 报告）完成唯一一次验收；完成后全局状态 `unsealed_once`，不可再重跑。手册醒目标明不可逆纪律。

### 10.4 需要用户另行确认的数据源/生产授权节点汇总

1. **#412 独立缺陷修复（已存在 OPEN issue，不在本 Spec 内自动实施）**：若外部数据侧希望从现役 PG 获得 `2026-12-02` 后干净 `is_st` 写入链，需按 #412 自身 issue 走 triage/修复与生产回补审批；因子域 B staging 若走 raw `isST` 或 `namechange` 不依赖它（§3.4 已给 #413 验证的 `namechange` 重建路径）。
2. **X1 跨仓 fork 推送/合入**：地图 Notes 已预授权地图外实施阶段在 `daanZao/AlphaPurify` 单独建 issue/分支修小 bug；首次 PR/合入分支选择与维护分支名称在实施前确认一次即可。
3. **P0-b Tushare ≤30 次参数探针**：需用户确认执行（只读，不碰 PG，不动 `.env`）。
4. **D0-e1 跨库只读导出授权**：对退役 `qstock` 库只读导出本地预防性快照建议尽快做（防误删），仍需用户确认可连接的源库 DSN 与本地落盘目录。
5. **D1-a / D1-b / D1-r 外部历史数据 staging 执行**（D1-r 另需用户批 baostock 租约与定向/全市场预算选择）：D1-a 小额（数百请求级）与 D1-b 大额（数万至十万级窄窗请求、跨多轮数小时至数十小时）分开授权；用户确认 Tushare 积分在有效期内、确认当前请求预算与分批 `--max-runtime-seconds` 后才跑。任何新增付费权限（如未来想用 `report_rc` 解锁分析师小类）不在本 Spec 内，须另起决策。
6. **P1 `report191` `approved_default` 审批与默认指针原子写入**：必须由用户显式批准（agent 不得自行把草稿设为默认）；任何未来从 `report191` 切到候选集 `local_screened_absir1p2_xi0p5` 也必须另行用户明确拍板。
7. **P3 Holdout 解封授权（一次性、不可逆）**：单独 HITL 明确批准，默认永不触发。
8. **定时调度安装（launchd/cron）与接入 `close` 批**：首版明确不接、不装；用户日后想自动化须单独确认调度方案与前置快照 ready 机制。

---

## 11. 证据索引与固定链接（评审时可回溯全部一手结论）

- 地图与纠偏：#394 Notes（IR 矢量根号纠偏、R2 基线 11 条、Out of scope）；#409 正文与 C0–C8 交接评论。
- 公式与算子：#395（`4c7d4f7` 勘误报告）、#396（`1660f6e` 统计建模/矢量根号/MC 误拒率/L_max 日历）、#402（`1e8eb25` 冻结 JSON/CSV/验证器，`formula_set_hash=sha256:9c7ff72b…`）、#413（`9d832a1b` 正式报告与 `9649706` 资产索引；2,800 天面板与 RANK/FILTER/SELF/DELTA 实测）、#415（`db7da7c` VWAP 三口径小样本对拍）。
- 输入/风险/基准：#397（PG PIT 核查与 is_st 缺陷）、#398（外部源调研）、#400（Resolution `8024095319` VWAP/Universe/行业/2010-12-22 staging/B 补采/DELTA as-of-t）、#401（Resolution `8054116663` CNE5 双层/20 小类/统一报告期锚/PIT/限流）、#404（Resolution `8058735711` 39 行业列/b 四级/约束形式/FF3 `ff3_classic_bm_v1`/`000905` 与 `000300`）、#410（`2bf5d82` 本机 raw/dump 盘点与旧库脏数据证据）、#411（`18e3a6c` 341 退市 A 股名单/缺失率与补采预算）、#450（Resolution `8092726493` Tushare 2000 积分 11 次实测与 100 行截断/银行 `LD`/重复行发现）、#412（独立 OPEN `is_st` bug）。
- AP 与原型：#399（`541a465` 隔离环境 `polars 1.35.2`/T+2 时间索引手算 0.0/Fraction 模拟器法）、#403（Resolution `8058037539` 桥契约/锁组合/F1–F4 白名单 + C1/C2 后序修订与 NaN 反例）、#453（`7b4a718` Exposures 手算探针禁用证据）、#454（`d9d216a` 早期原型闭环与 NaN 虚增 RankIC 证据；原型 Manifest 额外键不合 v1 Schema 的警示）。
- 研究/筛选/应用契约：#405（Resolution `8062004721` + 附录 `8062005575` + 修订评论 `8085690168`（#406 v2/分段）与 `8092380713`（#408 warmup 窗口与 Manifest 修订））、#406（Resolution `8085681326` 第四包/`qstock-factor`/因子值布局/注册表与账本落点/零 PG 写/AP 子项目/skill `factor-selection`/保留清理）、#407（Resolution `8089788572` LP 原型与 `λ_opt`/`c_exec` 词条）、#408（Resolution `8092378923` `strategy_params_v1`/`B_lex`/不可成交 bounds/主验收/7 词条与 ADR 草案）、#455（Resolution `8114256410` + commit `5440b84` 191 因子 IR/相关矩阵实测）、#456（Resolution `8115583358` + 预览 commit `14f52d9` 阈值 ξ=0.5、|IR|>=1.2 与 32 只候选终裁）。

> 本文所有未特别标注「待验证」的默认参数与规则均直接来自上述已关闭 HITL Resolution 或其后序已生效修订；本票新增的工程收敛仅 §0 C1–C9 明确列出的统一规则与 Schema 显式 null/哈希安全细化，均已在对应章节给出依据，随本 Spec 一并提交用户终审。
