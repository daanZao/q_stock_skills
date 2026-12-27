# ADR 草案索引与三条件核对（#409 同步工件草案）

基线核对：`origin/main@a42eacf` 上 `docs/adr/` 已存在至 **0039**（`0039-index-minute60-source-contract.md`）。因此本蓝本草稿编号从 **0040** 起连续分配至 **0047**；若终审合入前 main 新增 ADR，落盘实施票须顺延重编号并同步正文引用（本目录草案文件名按当前 main 无冲突分配）。

本目录 8 篇草案文件仅存于任务分支 `adr-drafts/`（**未经用户终审、不合 main、当前不进入 `docs/adr/`**）。为使用户终审确认后 T1 直接复制即可通过仓库门禁 `tests/infra/test_adr_baseline.py`，文件头已预置落盘格式 `Status: Accepted` 与 `Baseline: 0.1.0rc1`（仅在终审通过并随 T1 落盘后生效），且不含 40 位提交 SHA、无 `## Evidence` 或修订类标题；T1 落盘时只需回填 `Spec:` 主 Spec 编号并运行该门禁测试。每篇均按「难逆转 + 无背景会惊讶 + 有真实权衡」三条核对。

| 草案编号 | 标题 | 来源票 ADR 建议归并 | ① 难逆转 | ② 无背景会惊讶 | ③ 真实权衡 |
|---|---|---|---|---|---|
| **0040** `0040-factor-domain-fourth-package-and-boundary.md` | 因子域独立第四包 `qstock_factor`、独立入口 `qstock-factor` 与 PG/MCP 零写边界 | #406 建议① + #406 外部契约独立快照 + #403 导出/桥归属 | 一旦包名/console script/extra/四包门禁落盘并有外部脚本调用，拆包或改入口名即破坏调用方 | 后来者会疑惑为何不进 `qstock-scheduler`、为何因子结果不写 `conclusions`、为何 main 已有 39/21 而 spec 引用 35/14 | 独立第四包 vs 挂 scheduler 子命令 vs 走 MCP/conclusions |
| **0041** `0041-immutable-factor-value-snapshots-and-run-manifests.md` | 因子值不可变 `materialization_key` 快照、固定分片布局与三类清单分层 | #406 建议② + #402 不可变注册/哈希交接 + #405 §4.2 分层 | `materialization_key` 参与哈希的 9 键定义与目录寻址一旦产生封板快照，改键定义即令全部历史引用不可复算 | 为何 `formula_version` 相同还要不同快照、为何行情水位不进配方哈希、为何禁跨快照拼列、为何 16 hex 目录名仍要核完整 64 hex 键 | Parquet 不可变快照 vs PG 数十亿行表 vs 原地更新/跨快照拼接 |
| **0042** `0042-factor-set-hash-and-holdout-ledger.md` | Factor Set Manifest 不可变内容哈希边界与 Holdout 解封账本契约 | #405 A.3 原样保留（并入 #408 `warmup_max_missing_slots` 修订与显式 null 规则） | 改 `manifest_hash`/`research_config_hash` 载荷或账本状态规则会使历史审批与 `unseal_granted` 哈希失配 | 为何改 `approved_at` 哈希不变、为何 `selection` 默认值必须显式写 null、为何写了一半文件的失败不能续跑完 | 审批/行情哈希排除 vs 全字段进哈希；部分指标落盘后重跑判 `broken` vs 按成功次数判破封 |
| **0043** `0043-step1-industry39-and-lp-style9-boundary.md` | 首版 Step1/Step2 行业 39 列正交矩阵、LP 风格 9 列约束与 `style_snapshot_ref` 阶段契约 | #404 ADR 建议（矩阵同源部分）+ #413/#455/#456 39 vs 48 跨票统一 + #456 `style_snapshot_ref` 阶段差异 | `u_k`/`f_k` 的投影矩阵决定全部筛选 IR、候选 32 只名单与合成预测；定 39 或 48 后更换会使已注册配方不可比 | 为何清单有 `style_columns` 却不进 Step1 主矩阵、为何 LP 仍做风格约束、为何 candidate 可先用占位索引而 `apply` 却 fail closed | #405 文字 48 列 vs #413 用户拍板/#455/#456 实测 39 列；动态切换 vs 单一固定矩阵；规格占位引用 vs 物化载荷索引 |
| **0044** `0044-cne5-dual-contract-and-analyst-omission.md` | CNE5 双层契约、分析师预期小类全截面统一裁剪与 Tushare 2000 积分外部源取舍 | #401 ADR 建议 + #404 风险载荷接口衔接 + #450 实测边界收敛（银行 LD、100 行截断、版本观测） | 载荷语义影响所有风格正交与 LP 风格约束；改小类裁剪/权重或银行科目即须升 `risk_model_version` | 为何 EY 缺官方 0.68 权重、为何 Growth 缺 0.29、为何银行股 Leverage 由 DTOA 承载而不直接拿 `total_liab` 填 `total_ncl` | 2000 积分档 + 裁剪 vs 买一致预期商业权限；全截面统一裁剪 vs 逐股异构公式；原科目 NaN 重归一 vs 银行改科目代理 |
| **0045** `0045-alphapurify-subproject-and-isolated-bridge.md` | AlphaPurify 上游优先子项目治理、锁版本隔离 venv 批处理桥与禁用边界 | #403 ADR 建议（隔离 venv + Parquet 批桥 + 白名单）+ #406 建议③（上游优先子项目）+ #454 NaN 防线 + #453 归因禁用 | pin 的 fork 提交 SHA、lock 组合与禁入模块名单写入 `metrics.json`/lock 后，改默认语义会破坏报告辅助对照可比性 | 为何 AP 不能进主 `.venv`/MCP、为何打了 F4 仍必须双端 `fill_nan(None)`、为何 HAC/IC 全自研却保留 AP `ic_only`、为何禁用看起来现成的 `PureExposures` | 零 fork 包装 vs 单文件补丁 vs 上游兼容子项目；进程内 import vs 隔离子进程；复用 Exposures vs 首版禁用 |
| **0046** `0046-lp-cost-bounds-and-lex-relaxation.md` | 组合优化成本双参数解耦、不可成交边界约束与最小松弛回退契约 | #408 §六 ADR 草案（原样沿用主段/备选/后果）+ #407 6 词条衔接 | `λ_opt`/`c_exec` 解耦与 `B_lex` 进入策略哈希后，改变绑法或回退规则即改变历史回测策略含义 | 为何 `λ_opt=0.003` 低于往返成本约 `0.0036`、为何 `tradable_sim` 传 `--tc` 报错、为何解后禁止手工 clip 权重 | 事后改权重 vs LP bounds；`λ` 与 `c` 绑定 vs 解耦；固定阶梯 A / 躺平 C vs 无大 M 两阶段 `B_lex` |
| **0047** `0047-local-screen-abs-ir-greedy-dedup.md` | 本地筛选因子集的双侧 `\|IR\|` 与 `\|corr\|` 贪心去重规则及稳健推断非硬门禁边界 | #456 §7 ADR 建议原题 + #455 实证 + 预览工件 Schema 迁移规则 | `local_screen_abs_ir_v1` 被写入清单与快照哈希后，改 `\|IR\|`/`ξ`/方向语义会使候选配方证据失效 | 为何负 IR 因子也入选却没有 `sign`、为何 HAC/BH 摆在表里却不作硬门禁、为何不用单链聚类、为何预览哈希不能直接进正式 Store | 双侧 `abs IR`+`\|corr\|` 贪心 vs `BH q` 硬门禁 / 单链连通簇；参数进版本常量表 vs 破坏 v1 `selection` 5 键闭包 |

## 已考虑但未单独成篇的 ADR 建议

- **#402「`formula_version` 不可变注册与非 PIT 输入快照解耦」**：其独立可写内容（`formula_version` ↔ `formula_set_hash` 一一映射、外源槽位改规格升版本）已被 ADR 0041 §1/§2 与 ADR 0043/0047 覆盖；单独立篇会与 0041 大量重复，故不另立编号。
- **#404「中证500 月末锚漂移与 `000905`/`000300` 双基准」**：纯契约规则（L1–L4 降级、`m < t` 锚、月内 B-a 漂移不解析调样 PDF、`b` 不缩到 `U_t`）已完整写入主 Spec §基准与外源绑定与 ADR 0043/0046 交叉引用；其核心权衡属模型实现契约细节而非独立跨包不可逆架构抉择，并入主 Spec 正文与 ADR 0043 边界说明，不单独占编号。
