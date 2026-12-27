# ADR 0046：组合优化成本双参数解耦、不可成交边界约束与最小松弛回退契约

> 草案文件（#409 同步工件草案；正文主决策段与备选/后果忠实沿用 #408 Resolution §六，补充跨票修订索引）。终审通过后目标路径 `docs/adr/0046-lp-cost-bounds-and-lex-relaxation.md`。

Status: Proposed
Baseline: 0.1.0rc1
Map: #394
Draft-task: #409
Sources: #407 Resolution、#408 Resolution（全文，尤其 §六 ADR 草案、§一–§四参数与决策树）

## Context

组合优化需要同时处理三件事：① 报告 LP 目标含换手惩罚项 `λ_opt`（如表 13 的 `TC·Σ|w−w_prev|/2`），而真实回测账单按实际成交扣佣金/印花税/滑点，两者混同会或重复扣费或把账单费率当调参旋钮；② 次日开盘存在停牌、涨停不可买、跌停不可卖等交易锁，若 LP 先解再手工改权重归一，会系统性破坏行业/风格中性；③ 行业 ±5% 相对带、风格 ±0.1 带与既有锁定持仓冲突时 LP 无解，固定档位放宽（A）与保持原仓（C）在 #407 实测中优劣跨 2014/2015 反转，固定大 M 软约束又需手调罚系数且可能为追 α 主动越界。

#408 经用户三轮 HITL 确认了唯一主回退 `B_lex`、容忍带终裁 `(δ_ind=0.05, δ_style=0.1)`、`λ_opt=0.003` 与 `c_exec` 默认解耦、`tradable_sim` 主验收口径，并对 #405 信号窗口规则做了已生效修订（`T+K_max` 收集 250 个有效 `f`，`K_max=20`）。详细参数数值与公式不在本 ADR 重复，以主 Spec §`strategy_params_v1`（及 `strategy-params-v1.schema.json`）为唯一契约。

## Decision

组合优化采用 LP 变量上下界直接表达开盘不可买、不可卖与停牌锁（买卖腿分离变量 `b_leg ≥ 0, s_leg ≥ 0`，`w − b_leg + s_leg = w_prev_drift`，上下界直接约束 `b_leg`/`s_leg` 或等价约束 `w` 且恒等式同步），并将优化换手罚系数 `λ_opt` 与回测实际成交扣费 `c_exec`（佣金、分段印花税、限价内滑点）解耦设置；基础 LP 因行业/风格容忍带与锁仓冲突无解时，唯一默认回退是不动任何交易锁、先最小化行业与风格带归一化总松弛再在该最小预算内最大化原目标的两阶段最小松弛求解（`B_lex` Stage 1 最小化 `S = Σ(s_ind^+ + s_ind^-)/0.01 + Σ(s_sty^+ + s_sty^-)/0.1`，Stage 2 在 `S ≤ S*·(1+1e-6) + 1e-7` 下最大化原目标；若 Stage 1/2 因强制清出 `w_i≤0` 不可行则先移除强制清出退为仅禁买并重跑 B_lex，仍失败才 `hard_infeasible_hold_prev`）。

信号不可用（`warmup_incomplete`）与基准不可用（L4）与 LP 无解严格分离，分别走 `signal_unavailable_hold_prev` / `benchmark_unavailable_hold_prev`（不调 LP、零成交零费、不计入 `base_infeasible_count`）。约束违约检查基准统一为全组合目标权重 `w_target`（含池外固定权重），非放宽 `optimal` 期要求 `<1e-9`；HiGHS 容差固定 `1e-9`，解后只核验不手工 clip/清零/归一。LP 目标内 `E(ε)` 已是 2 日 open-to-open 周期收益尺度，不除 2、不乘 252；买卖腿系数 `lambda_b = lambda_s = lambda_opt/2`，对应目标 `max w'E(ε) − λ_opt·(1/2)Σ|Δw|` 精确无双算不少算。

## Considered Options（备选与否决理由）

- **事后手工改回锁仓权重再归一**：#407 实测 121/122 期破坏中性（最大行业越界 9.38pp），否决。
- **`λ_opt` 与 `c_exec` 默认绑定或一律固定 0.5% 贴近报告 52 只持仓**：用户明确选小 λ 换手惩罚（`0.3%` 首选、`0.2%` 备选），接受约 39 只精选持仓而非 52 只；仅 `report_sim` 表 13 对拍保留 `TC` 绑定（`λ_opt=TC, c_buy=TC/3, c_sell=2TC/3`、滑点 0）以复现报告敏感性机制；`tradable_sim` 传 `--tc` 报 exit 2 参数错误。
- **无解固定选 A（阶梯放宽至 0.5/0.15）或 C（保持原仓）**：#407 实测优劣跨 2014/2015 反转，且 C 在锁仓已越界时并未恢复中性；固定大 M 软约束需手调罚系数且可能为追 α 主动越界，故改用无大 M 的两阶段字典序最小松弛（A/C 降为 `comparison_arm` 对照臂）。

## Consequences

- `λ_opt` 默认 `0.003` 略低于含默认滑点后的往返成本（约 `0.0036`），这是有意解耦结果而非参数错误；报告必须并列披露主动换手、被迫持有天数占比（`forced_hold_ratio`）与实际越界松弛量（`constraint_relaxations`），防止把危机躺平误读成策略有效。
- 含退市与停牌尾部必须显式建模残余价值（默认摘牌零残值核销 `delisted_residual_recovery_rate=0.0` + 按最后收盘价留存的对照净值），否则残余持仓按最后收盘价永远复利会虚增净值。
- `main_acceptance_passed` 资格旗标与 `recompute_check` 完整性门禁解耦：普通对照运行 `main_acceptance_passed=false` 仍正常原子发布并 `exit 0`（`--require-main-acceptance` 时例外 `exit 1`）；`recompute_check` 失败恒不发布并 `exit 1`、`error_kind="recompute_check_failed"`。
