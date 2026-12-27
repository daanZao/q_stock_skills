# ADR 0043：首版 Step1/Step2 行业 39 列正交矩阵、LP 风格 9 列约束与 `style_snapshot_ref` 阶段契约

> 草案文件（#409 同步工件草案）。终审通过后目标路径 `docs/adr/0043-step1-industry39-and-lp-style9-boundary.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #405 §2.1（Z=48 原文）、#413 用户拍板与 Resolution、#455 Resolution §1/§4、#456 Resolution §2/§4/§8、#408 §一.2

## Context

多票关闭后出现一处**明确的后序覆盖前序文字**的跨票冲突，#456 与 #409 交接均要求 #409 显式统一、不得两套矩阵并存：

- #405（2026-12-25）正文写 Step1 正交设计矩阵 `Z = [X_industry(39), X_style(9)]`（48 列，无截距），`S_{k,t}` 与 `S_{t,J}` 定义亦写「Z 全部 48 列可用」，Alpha Model IC 的事后残差 `ε_actual` 写「对 Z 的 `lstsq` 残差」。
- #404 已固定：39 个互斥完备行业哑列（38 个申万一级码升序 + `UNKNOWN`，`801890→640000`）本身已张成常数空间，**不加截距列**；`X_industry` 对每只股票必有 0/1 归属（未匹配置 `UNKNOWN`），行业载荷永不因 NaN 丢股。
- #413（2026-12-27，晚于 #405）在 Resolution §3 明确记录「残差矩阵按**用户拍板**用 `X_industry` 39 列（38 申万一级 + `UNKNOWN`）」，#455 主口径 `f_k` 与 #456 `local_screen_abs_ir_v1` 固定参数表均按 **`X_industry` 39 列**执行并产出了 32 只候选因子清单 `local_screened_absir1p2_xi0p5`。
- 另一方面 #408 已拍板 LP 组合层风格约束：9 个 `cne5_avail_report14_v1` 风格列以基准暴露中心 `d_S = X_style'b`、带宽 `δ_style = 0.1` 约束 `X_style'w`（风格约束是 LP 层的硬约束/松弛对象），且 #405 Manifest Schema 中已含 `style_columns`、`risk_model_version`、`style_snapshot_ref`（均进哈希）。

此外，`X_style` 全量 9 列面板在本地 #455/#456 环境尚未物化为 Parquet：#456 候选预览的 `style_snapshot_ref` 指向规格与输入绑定索引 JSON（`x_style_snapshot_spec_ref.json`，其内部 `schema` 为 `"x_style_snapshot_spec_reference/v1"`、`materialization_status` 标明未物化），不能伪造已物化面板哈希。

## Decision

1. **首版 Step1/Step2 与 Alpha Model IC 的投影矩阵统一为 `X_industry` 39 列（唯一口径，无运行时开关）**：
   - 在 `factor_research_report/v2` 与 v1 研究/应用主链中，Step1 设计矩阵固定记为 `Z_1 = X_industry`（39 列全哑变量、无截距），并给机器可读标签 `step1_neutralization_matrix = "X_industry_39"`（已写入本蓝本 `factor-research-report-v2.schema.json` `time_and_sample_contract` 必填常量）。
   - `rank_z` 为当日截面 `X_industry` 的 SVD 实测秩（正常为 ≤39）；`min_joint_residual_df` 校验公式为 `joint_residual_df = n_joint_obs - rank_z - m_j >= 100`（`m_j` 为当期联合因子数，注意这里是联合回归 `R ~ Z_1 + U_J` 的自由度：`n_joint_obs - rank_z - m_j`），`min_cross_section_n = 250` 不变（250 仍远大于 `5*39=195`）。
   - 单因子截面 `S_{k,t}(d) = {i ∈ U_t : X_{k,i,t} 非 NaN ∧ u_{k,i,t} 非 NaN ∧ R_{i,t}(d) 非 NaN}`（`X_industry` 因 `UNKNOWN` 兜底恒 0/1 完整，不再单独构成丢股条件）。基础清洗顺序：`±inf→NaN` → 定截面 `S_{k,t}(d)` → 因子截面 `mean±3σ` 截断缩尾（`report_literal_raw_resid` 关闭）→ `X_k = Z_1 β_k + u_k`（`numpy.linalg.lstsq` SVD，`rcond=None`，禁 `inv(X'X)`/`solve`）→ 残差尺度步骤。
   - **Step2 与 FWL 一致性**：单因子 `f_{k,s}(d)` 为同一截面 `S_{k,s}(d)` 上 `R ~ Z_1 + u_k` 的 `lstsq` 系数（等价于 `u_k` 与 `R^⊥` 的单变量斜率，与 FWL 投影一致）；联合 `f^{(J)}_s` 在联合共同截面 `S_{s,J}`（及实现收益 `R` 非 NaN 子集，并在该子集重新对 `Z_1` 投影保持 FWL）上由 `[Z_1, U_J]` `lstsq` 估计 `U_J` 的边际贡献系数。
   - **Alpha Model IC 的事后纯阿尔法 `ε_actual`** 为同一评估截面 `S^IC_{t,J}` 上 `R(d)` 对 `Z_1` 的 `lstsq` 残差（与 Step1 同一矩阵），模型 IC = `PearsonCorr(α̂_t, ε_actual)` 在 `S^IC_{t,J}` 上计算。数学自洽性：因为 `α̂_t = Σ_k μ̂^f_k u_{k,t}` 是同一截面上 `col(Z_1)⊥` 中向量的线性组合，`α̂_t` 与 `ε_actual` 都在 `col(Z_1)⊥` 内，故再对 `Z_1` 投影不改变相关系数，与单因子 FWL 斜率口径严格同源。
2. **LP 风格约束保留并使用 `X_style` 9 列（组合层显式风格中性）**：
   - LP 行业约束用同一 `X_industry` 前 38 个经济行业列（`UNKNOWN` 不进 38 行约束带，只报诊断权重），风格约束用 `X_style` 9 列围绕中心 `d_S = X_style'b` 的 `±δ_style`（默认 `0.1`）带（详见 ADR 0046）。LP 前不对 `X_style` 二次标准化。
   - 必须明确披露的口径含义（写进报告头部口径分层说明）：在 v1 主链中，`u_k` 与 `E(ε)` 是在**行业正交后**的残差上构造的，未在 Step1 显式风格正交；组合的**风格暴露中性由 LP 的 `X_style'w ≈ X_style'b ± 0.1` 约束保证**（组合层风险约束，非因子残差正交）。这一区分与 `local_screened_absir1p2_xi0p5` 候选因子的筛选口径完全一致——筛选时的 `IR_report(2)` 与运行时的 `E(ε)` 都是同一组 39 列行业残差 `u_k` 上的斜率序列，候选配方与其筛选证据不失配。
   - 若未来要把 `X_style` 重新纳入 Step1 投影矩阵，属于研究契约变更：须另立版本参数（不能靠覆盖 `style_columns` 偷换含义）并重估候选筛选快照与 `research_config_hash`；**v1 不允许 39/48 双矩阵运行时切换或按数据集自动回退**。
3. **`X_style` 未物化时的各命令确定行为**（消除「未物化能不能跑」歧义）：
   - `materialize`：只产原始因子值（仅需要行情/FF/基准外源，Alpha30 需要 FF3 不需要 `X_style`），`X_style` 未物化不影响。
   - `research` 主报告口径（单因子/联合 `f_k`、IR、Alpha Model IC、Top-N、相关分布、`local_screen_abs_ir_v1` 筛选）：**不依赖 `X_style` Parquet**，只按 `X_industry` 计算，因此 `X_style` 未物化时可正常产出完整主裁决报告。
   - `research` 的 `auxiliary.preprocess_sensitivity`：不依赖风格载荷的清洗方法（`mean_std`/`iqr`/`mad`/`zscore`/`robust_zscore`/`rank`）正常跑；含风格列的受限 `multiOLS` 子对照若 `X_style` 未物化，则该子块写 `null` 与 `"skipped_reason": "x_style_not_materialized"`，不影响主报告发布（标 `auxiliary: true`）。
   - `apply`（任何 LP 组合求解，含 `signal` 与 `backtest`）：**必须**有已物化 `X_style` 载荷快照（用于 LP 风格带与约束 RHS 扣除）。若 `style_snapshot_ref` 只解析到规格占位索引或载荷文件 SHA256 校验失败，`apply` fail closed：`exit 1`、`error_kind="style_snapshot_not_materialized"`，绝不退化成「无风格约束 LP」偷跑。
   - 非默认本地筛选规则（如 `local_screen_abs_ir_v1`）的参数常量在 v1 存于 `qstock_factor` 版本化规则常量表，并完整写入 `gate_metrics_snapshot_ref` 快照与 `selection.evaluated_metrics_note`（遵守 #456，不为塞参数破坏 `factor_set_manifest/v1` 的 `selection` 5 键闭包）。
4. **`style_snapshot_ref` 两阶段引用内容规则**（不改 Manifest 字段的 `{uri, sha256}` 外壳结构，靠被引 JSON 的 `schema` 判别）：
   - **候选/草稿阶段（`approval.status ∈ {draft, candidate}`）**：`style_snapshot_ref` 可指向「规格与输入绑定索引 JSON」（如 #456 的 `x_style_snapshot_spec_reference/v1`，含 `risk_model_version`、`style_columns`、尺度契约、`materialization_status`，并附文件真实字节 SHA256）或已物化的载荷索引。`style_snapshot_ref` 本身在 `manifest_hash` 载荷内，因此从规格占位引用替换为物化载荷索引会产生新的 `manifest_hash`（合法，配方身份随之显式变化）。
   - **已物化载荷索引格式（`x_style_payload_index/v1`）**：
     ```json
     {
       "schema": "x_style_payload_index/v1",
       "risk_model_version": "cne5_avail_report14_v1",
       "style_columns": ["Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity"],
       "segments": [{"path": "相对索引目录的 parquet 路径", "sha256": "sha256:...", "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD", "rows": 123}]
     }
     ```
     Run Manifest 另记本次实际消费的各段文件 SHA256 列表，要求 `X_style` 输入水位与因子值同源输入水位对齐（`risk_model_version` 与 `style_columns` 必须与 Manifest 完全一致）。
   - **晋升 `approved_default` 门禁**：`style_snapshot_ref` 必须指向 `schema == "x_style_payload_index/v1"` 的索引，所有 `segments` 文件存在且 SHA256 逐一核对通过，日期覆盖满足申请范围（在排他锁内机检，不信只写字符串的 URI）。本蓝本离线校验器 `validate_blueprint.py` 已实现此检查并测试通过。
   - #456 预览 Manifest 中 `style_snapshot_ref.uri = "artifact_snapshots/x_style_snapshot_spec_ref.json"` 保持历史原文与 SHA 不改；它只证明 `candidate` 阶段合法，不能被 `apply` 直接拿去解 LP，也不能直接凭该引用晋升 `approved_default`。

## Considered Options

- **维持 #405 文字 48 列，要求 #455/#456 39 列只是实验近似**：会使已拍板的 `local_screen_abs_ir_v1` 32 只候选名单是在另一套残差矩阵上筛选出来的，运行时 `f_k` 与筛选证据不可比，且推翻 #413 记录的用户拍板；否决。
- **按 `X_style` 是否物化动态切换 39/48 列**：同一 `manifest_hash` 在不同机器/日期产出不同 `f_k`，严重违反确定性复算原则；坚决否决。
- **为区分占位引用在 `style_snapshot_ref` 内加 `kind` 字段**：会破坏 #405 已定的 `{uri, sha256}` 精确结构（`additionalProperties:false`）并使 #456 预览结构不符；改为检查被引 JSON 自身的 `schema` 字段（`x_style_snapshot_spec_reference/v1` vs `x_style_payload_index/v1`），外壳零变更。
- **LP 因 `X_style` 未物化退化为仅行业约束运行**：违反 #404/#408 风格带与 `main_acceptance_passed` 风险约束语义，会让用户在不知情下拿到无风格约束的组合；改为 `style_snapshot_not_materialized` fail closed。

## Consequences

- 39 列 vs 48 列在代码、Schema（`metrics.json` 常量字段）、Manifest 注释和测试金标中只有一套主链答案；#413/#455/#456 的实测数字成为 v1 正式口径的实证基线而非例外。
- 代价与诚实披露：v1 因子残差 `u_k` 未对风格正交（极端风格行情下单因子 `IR_report` 含风格暴露贡献，报告须注明「行业正交残差 IR」语义并与辅助风格敏感性对照并列解释）；但 LP 组合层对 9 风格相对基准暴露仍有显式 `±0.1` 约束。
- 候选集未来申请 `approved_default` 的前置中多一项确定任务：先物化 `X_style` 全量载荷并更新 `style_snapshot_ref`（更新后 `manifest_hash` 改变，属预期行为并须在审批审计日志记录前后哈希）。
