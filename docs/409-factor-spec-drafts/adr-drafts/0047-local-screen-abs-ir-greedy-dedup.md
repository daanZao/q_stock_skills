# ADR 0047：本地筛选因子集的双侧 `|IR|` 与 `|corr|` 贪心去重规则及稳健推断非硬门禁边界

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0047-local-screen-abs-ir-greedy-dedup.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #396 MC 证据、#405 §2.3/§2.4、#455 Resolution、#456 Resolution

## Context

#405 搭好了双口径与稳健推断框架，但按分工**未拍** `ξ`、单因子入选 IR 门槛、正负 IR 方向取舍及 HAC/BH 权重。此后 #455 在本地非 Holdout 真实面板（2,431 个暴露日：`dev_repro` 1,291 天 + `selection` 1,140 天；固定 `r/N_valid` 下 191/191 因子正常产出、`Alpha108/115` 零溢出）给出了直接实测证据：

- `d=2` 因子收益两两 Pearson `corr` 均值仅 `0.0154`（dev）/`0.0179`（sel），但 `|corr|<0.1` 占比仅 `25.19%` / `20.04%`（远低于报告图 20 的 `94%`），`selection` 中 `|corr|≥0.6` 对占 `17.46%`。
- 存在**精确仿射/镜像因子对**：`Alpha50 ≡ -1 + 2×Alpha51`（`corr=+1.0`）、`Alpha49 ≡ 1 - Alpha51`（与 `Alpha50` 相关 `corr=-1.0`，IR 等大反号）。只用有符号正相关去重会把精确负镜像同时保留。
- **单链连通聚类产生巨型簇**：`selection` `abs` 边在 `ξ=0.3` 时全 191 因子并成 1 簇，`ξ=0.5` 时最大簇仍达 174（15 簇），而同图贪心两两非冗余只保留远更少的因子（`ξ=0.5` 有符号 IR 降序保留 35 只）。
- #396 20,000 次 Monte Carlo 表明 d 日重叠收益带来 MA(d−1) 自相关，朴素 i.i.d. t 名义 5% 误拒率升至 `10.60%`（d=5），单一 NW 带宽有限样本误拒仍 `5.04%–11.02%`。若把某一 HAC 带宽的 t/p 或 BH q 设成硬门禁，会把统计模型近似误差变成一票否决。
- #456 用户经两轮 HITL 已拍板上述所有数值与算法，产出 32 只候选集 `local_screened_absir1p2_xi0p5`；同时要求 `report191` 默认地位不变。

## Decision

1. **规则版本常量表（不改 `factor_set_manifest/v1` 的 `selection` Schema）**：
   - `selection_rule_version = "local_screen_abs_ir_v1"` 的全部参数固化在版本化代码常量表（实施位置：`src/qstock_factor/domain/selection_rules.py` 的 `SELECTION_RULES["local_screen_abs_ir_v1"]`；禁止调用方用自由 dict 参数覆盖该版本名对应的数值）和门禁快照 `rule_parameters` 中，并由 Manifest `selection.selection_rule_version = "local_screen_abs_ir_v1"` 引用、`gate_metrics_snapshot_ref` 绑定快照 SHA256。`selection` 子对象严格保持 5 键闭包，摘要文字写 `selection.evaluated_metrics_note`。
   - 固定参数表（完整落 `rule_parameters`，详见主 Spec 与 `local-screen-abs-ir-gate-snapshot-v1.schema.json`）：`screening_window = {"start": "2012-01-04", "end": "2017-04-28"}`（`dev_repro`）、`horizon_d = 2`、`return_price_basis = "next_open_to_next_open"`、`residual_scale_mode = "spec_recommended_zresid"`、`winsorize_mean_3sd = true`、单因子 Step1 中性化矩阵 = `X_industry` 39 列（与 ADR 0043 统一）、`ir_threshold_abs = 1.2`（`|factor_ir_report(2)| >= 1.2` 闭区间初筛）、`xi = 0.5`、`min_cross_section_n = 250`、`min_joint_residual_df = 100`、`min_pair_overlap_days = 120`、`random_seed = null`（纯确定性）。
2. **确定性筛选算法（可精确复算）**：
   - 输入：各因子在 `dev_repro` 暴露日 `s` 的单因子 Step2 斜率 `f_{k,s}(2)`（与联合预测用的联合 `f^{(J)}` 职能区分——单因子斜率用于筛选，禁混用）。单因子截面/指标有效日均须满足 `realized_end_trade_date` 不晚于对应信号因果界且严格不触及 Holdout；#455 实算对 `selection` 末端前瞻越界或触及 `2022-01-04` 的暴露日做 NaN 剔除并计数，`dev_repro` 末端实现日不晚于 `2017-05-04`（gate 快照 `holdout_boundary_guard` 如实登记 `max_exposure_date` 与 `max_realized_end_trade_date_used`）。
   - 初筛：保留 `ir_k = factor_ir_report(d=2)` 非 NaN 且 **`|ir_k| >= 1.2`** 的因子（`IR_std` 为 `IR_report/√2` 并列说明，固定 d=2 排序完全等价）。方向用双侧 `|IR|`：**负 IR 因子可入选**，合成时方向由 `μ̂f_k` 原值符号自带（`α̂ = Σ μ̂f_k · u_k`），Manifest 不加 `sign`/`direction`。
   - 相关矩阵：对象为单因子 `f_k` 时间序列，Pearson 相关；对每对因子取共同非 NaN 暴露日交集，要求 `n_overlap >= 120`。**若 `n_overlap < 120` 或相关系数无法定义（如零方差），该对不触发冗余排除**（本地 #455 `dev_repro d=2` 全部 18,145 对均满足 `n_overlap >= 120`，0 触发）。Spearman 相关矩阵只作报告对照列。
   - 贪心两两非冗余前向选择：按 `(-|ir_k|, factor_num)` 排序候选（即 `|factor_ir_report(2)|` 降序、并列因子数字编号升序）；依次考察候选，**仅当它与当前所有已入选因子的 Pearson 相关系数均满足 `|corr(f_k, f_j)| < 0.5`（严格 `<`）** 时保留，否则剔除并记录 `blocking_factor_ids`（阻止它的已选因子 ID 列表）。**不用**单链/连通簇代表替代，也不用 `<= ξ`。
   - 去重相关矩阵只在 `dev_repro` 计算；`selection`（`2017-05-02`–`2021-12-31`）只用于对已冻结名单做样本外验证展示（窗口长度按实际交易日与前瞻实现边界披露），窗内两两 `|corr| >= 0.5` 属跨窗漂移，只披露不返工重筛。
3. **硬门禁与并列参照列的边界（#456 终裁）**：
   - 本地筛选硬门禁**只有** `|IR_report(2)| >= 1.2` 与 `|corr| < 0.5` 贪心去重两条。任何 HAC 带宽的 t/p 或 BH q **永不作硬否决门禁**。
   - 研究报告单因子表与门禁快照 `per_factor_detail[].dev` **强制并列携带**以下字段（ Schema 已全部设为 required）：
     - HAC 主参照：`t_hac_nw` / `p_hac_nw`（预注册固定 `L_NW = max(d-1, floor(4*(N_eff/100)^(2/9)))`，字段亦落 `l_nw`），并列敏感性 `t_hac_lag_dminus1` / `p_hac_lag_dminus1`（`L = d-1`）；两侧 p 值 `p_dist = "normal_asymptotic"`（在报告/metrics 注明），退化零方差输出 null 并标退化原因。
     - 非重叠相位：`nonoverlap_t_median` / `nonoverlap_t_min` / `nonoverlap_t_max`（窗口内交易日网格槽位 `grid_slot = 0..N_slots-1` 按 `phase = grid_slot % d` 划分，`phase = 0..d-1`；这与 #405 写法的交易日索引 `s ≡ phase (mod d)` 只相差常数相位标签平移，划分出的 d 个子序列集合完全相同）。每个相位子序列只取该因子 `f_{k,s}` 非 NaN 的观测点计算普通 t（`std` 固定 `ddof=1`），单相位有效点数 `>=30` 才计入，否则该相位记 NaN 并在 `n_phases_valid` 中少计 1。跨相位方向一致性读法：正 IR 看 `nonoverlap_t_min`、负 IR 看 `nonoverlap_t_max` 是否与均值同号，`d=2` 仅 2 个相位。
     - BH-FDR：`bh_qvalue_within_d`（同一窗口同一 `d` 非 NaN `p_hac_nw` 族校正，主参考 q 值，`m_test_within_d` 落族大小）与 **`bh_qvalue_global`（跨 `d=1..5` 族，辅参考 q 值，`m_test_global` 落族大小）**；布尔参考标签 `bh_q_within_d_lt_0_05` / `lt_0_10` 只展示不作门禁。
4. **`gate_metrics_snapshot_ref` 快照内部契约（正式版）**：
   - 文件 Schema 固定 `"local_screen_abs_ir_gate_snapshot/v1"`，对应本蓝本 `local-screen-abs-ir-gate-snapshot-v1.schema.json`（`additionalProperties: false` 顶层与 `rule_parameters`/`dev`/`nonoverlap_dev`/`counts` 闭包）。结构 = `{schema_version, rule_parameters, source_identity, screening_window, evaluated_window, excluded_holdout: true, holdout_boundary_guard, counts, selected_factor_ids_by_ir_priority, selected_factor_ids_canonical, selection_out_of_sample_validation, per_factor_detail[191]}`。
   - Manifest `gate_metrics_snapshot_ref` = `{"uri", "sha256", "evaluated_window": {"start","end"}, "excluded_holdout": true}`，指向快照 JSON 的实际文件字节 SHA256；`evaluated_window` 即筛选评估窗 `dev_repro`（`end <= "2021-12-31"` 机检）。`source_identity` 记录 `input_data_version`、面板 SHA、`formula_set_hash` 等实际输入来源与尾段 fill 构成披露（#455 面板为 2,632 天 baostock raw + 168 天 Tushare `daily` fill `20210427`–`20211231`）。
5. **候选集身份、默认指针与预览工件迁移**：
   - 首份正式候选清单配方字段固定：`factor_set_id = "local_screened_absir1p2_xi0p5"`、`factor_set_version = "1.0.0"`、`selection_source = "local_screened"`、`approval.status = "candidate"`。
   - 入选 32 只按数字编号升序（与 #456 Resolution §3 完全一致）：
     - 正 dev IR 20 只：`Alpha1, Alpha5, Alpha7, Alpha15, Alpha38, Alpha42, Alpha85, Alpha98, Alpha99, Alpha101, Alpha113, Alpha114, Alpha130, Alpha154, Alpha165, Alpha170, Alpha180, Alpha183, Alpha184, Alpha190`
     - 负 dev IR 12 只：`Alpha11, Alpha13, Alpha52, Alpha76, Alpha80, Alpha109, Alpha143, Alpha146, Alpha150, Alpha152, Alpha173, Alpha182`
     - `excluded_factors` 159 只按数字编号升序列出且与 `factor_ids` 并集恰 191，二者不相交；`exclusion_reason` 非空概括两类剔除（逐因子原因与 `blocking_factor_ids` 在快照 `per_factor_detail` 明细），`universe_includes_delisted` 与 `delisted_staging_ref` 如实绑定实际筛选面板。
   - `report191` 保持全局唯一 `approved_default` 默认因子集，**绝不自动改写 `registry/approved_default.json`**；候选集默认只能在显式传 `--factor-set-manifest` 时使用。未来申请切默认须另行用户显式拍板并满足 ADR 0042 全部 `approved_default` 门禁（含全量物化 `X_style` 并替换 `style_snapshot_ref`、Holdout 账本核验）。
   - **#456 预览工件（commit `14f52d9`）不作正式封板产物直接使用**：经本蓝本校验器实测，其预览 Manifest 按修订前 Schema 未含 `warmup_max_missing_slots`，预览 gate 快照的 191 个 `dev` 对象均未写 `bh_qvalue_global`/`m_test_within_d`/`m_test_global`。正式注册该候选集时须由确定性构建脚本：① 写入 `warmup_max_missing_slots: 20` 并重算 `research_config_hash` 与 `manifest_hash`；② 从 #455 落盘 `f_k` 序列独立重算并补齐 gate 快照的三列/族大小字段（`bh_qvalue_global` 按 `d=1..5` 全 955 族非 NaN `p_hac_nw` BH 校正计算），重算 gate 快照文件 SHA256 并更新 `gate_metrics_snapshot_ref.sha256`（由此再次更新 `manifest_hash`）；③ 若正式输入 `style_snapshot_ref`/`delisted_staging_ref` 路径迁移到 `<store_root>`，同步更新真实引用与 SHA 后重算 `manifest_hash`。原预览哈希（`manifest_hash = sha256:5f3eb89d...`）保留作研究审计，正式 Store 中的新哈希以迁移后重算值为准，不得手工篡改旧文件伪造哈希。

## Considered Options

- **只用有符号正相关去重（corr < ξ）**：#455 实测会把 `Alpha49` 与 `Alpha50` 精确负镜像同时留下；改 `|corr|` 后正负镜像同归冗余类。
- **单链连通分量代表去重**：`ξ=0.3` 即全 191 并成 1 簇、`ξ=0.5` 最大簇 174，无法产生可用规模的候选集；改确定性贪心两两非冗余。
- **单侧 `IR_report > 阈值` 或给 Manifest 加 `sign` 字段翻正负**：`IR` 正负含公式方向信息，负 IR 因子本身强有效；用双侧 `|IR|` 筛选、`mean(f_k)` 原值符号合成，避免引入双重翻转风险。
- **以 `BH q<0.05` 或单一 HAC t 显著线作硬门禁（包 C 思路）**：与 `local_screen_abs_ir_v1` 名单虽高度重合，但引入了 NW 带宽与多重比较族假设对误拒率的影响（#396 MC 误拒最高 10.6%）；故把 HAC/非重叠/BH 降为强制并列参照列。

## Consequences

- 候选规则无随机种子、排序 tie-break 与缺失重叠规则均确定，跨机器重跑结果逐位一致；任何改动 `|IR|` 阈值或 `ξ` 语义都必须新建 `selection_rule_version`（如 `..._v2`）和 `factor_set_id`/`factor_set_version`，不能原地改 `local_screen_abs_ir_v1` 常量（否则已落盘清单的筛选证据与引用规则名失配）。
- 样本外窗口 `|corr|` 超界（#456 预览实测验证窗内最大 `0.730`）只能披露不自动重筛，意味着候选集的相关去重保证**严格限于 `dev_repro` 窗口**；报告须原样披露这一边界。
- #456 预览中的简单合成对照数字（dev `IR_report` 约 `13.57`、验证窗约 `8.00`）是未扣费、无约束的收益层斜率合成对照，**严禁当作实盘净值夏普或 LP 策略 IR 引用**（`IR_report(2)` 本身也是截面收益斜率的年化信息比率，非扣费后组合净值夏普）。
