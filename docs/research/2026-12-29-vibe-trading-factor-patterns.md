# Vibe-Trading 因子/算子「保存与应用」模式借鉴取舍及 GTJA191 对照（Issue #495）

- **关联**：Wayfinder map #488 research 子票 #495（分支 `research/495-vibe-trading-factor-patterns`，报告供 map Q1 新 slim Spec 蓝图直接引用；本报告不修改任何产品代码）。
- **对照基线**：
  - Vibe-Trading（下简称 VT）只读 checkout commit `30accc2bdba99a27b91a76a8223b1df18f91ae41`（`daanZao/Vibe-Trading`，fork 自 `HKUDS/Vibe-Trading`，LICENSE 为 MIT，`Copyright (c) 2026 Vibe-Trading Contributors`：[LICENSE](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/LICENSE)）。下文 VT permalink 均锁定该 SHA。
  - 我方 `qstock_factor` 参考基线 `origin/spec/459-factor-system` commit `a95587a1d9e8479fe98cc8720227f90251f5ce4c`（按 map Q5 仅作只读参考，不合并 PR #487）。下文我方代码 permalink 均锁定该 SHA。
  - 报告所在分支基线 `origin/main` = `5edc030e66b7fdf4b7aa33d93e4e19d80a4cb85e`。
- **一票事实勘误**：票面写 `AlphaMeta`「14 字段」，实际 `registry.py` 定义 **12 个字段**（`len(AlphaMeta.model_fields) == 12` 已实测验证）：[registry.py#L94-L110](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L94-L110)。下文按真实 12 字段逐条取舍。
- **纪律核验**：上游行情请求 **0**、PostgreSQL 连接/DDL 写入 **0**；数值实验全部使用固定随机种子合成面板。VT 源码用 `git archive` 导出到 `/tmp/vt-src-495`（用户 VT checkout 零写入、`git status` 干净、无 `__pycache__` 产生），我方代码经 `git worktree` 只读挂载 `/tmp/read-487-b` 并全程 `PYTHONDONTWRITEBYTECODE=1`。独立临时 venv `/tmp/venv-495`（Python 3.11.15，numpy 2.2.6 / pandas 2.2.3 / bottleneck 1.6.1 / pydantic 2.14.4 / polars 1.35.2 / scipy 1.17.1），未污染仓库 `.venv` 或 `~/.venvs/qstock-factor-research`。
- **可复验脚本与原始结果**（本分支 `files/research-495/`）：
  - `compare_gtja191.py` → `gtja191_comparison_results.json`（191 静态扫描 + 算子微测 + S1/S2 全量 191 数值对照 + `audit_factors` + wrapper 边界实验，运行约 161s）。
  - `verify_divergence_causes.py` → `divergence_attribution.json`（分歧归因：S1 `RANK` `min_valid` 干预实验、S2 停牌/除权分解、8 项 warmup 差值、代数恒等式验证）。

---

## 0. 一页结论与 map gist

**核心判断**：在「191 原值物化 + AlphaPurify（AP）研究」目标下，**我方现有声明式 DSL AST + `canonical_expr`/`definition_hash` + 纯 numpy 算子内核 + 不可变 Parquet 因子值快照的「保存」主干明显优于 VT 的手写 `.py` 插件模式，应整体保留、不换成 VT 模式**。VT 真正值得借鉴的是三处外围设计：

1. **元数据只读静态发现与健康摘要门面**（扫描即得元数据、执行才加载代码；`list/get/health` 单 action、白名单字段、分页与 `{loaded, failed, errors}` 健康汇总）——映射到我方声明式 JSON 注册表后甚至更简单、更安全，落在 slim `qstock-factor inspect` + `skills/factor-selection` 子进程，**按 ADR 0040 不新增 MCP 工具**。
2. **审计契约思想，但要修正 VT 的两处缺陷**：VT 用 raw 源文件 SHA 绑版本（注释敏感）且 `audit_factors` 检查的是**已被 wrapper 截断过**的输出（190/191 自证循环）；我方应改用 **AST 规范化实现指纹（`ast.dump(..., include_attributes=False)` 哈希）做运行/快照 provenance 元数据**（不进 `formula_version`），并对**未截断**原始引擎输出做 warmup 断言。
3. **输出健全性统计与研究侧查重思想**：把逐因子 `nan_ratio` / 首个有限值位置 / 截面有效样本数写入 Run Manifest 与 `inspect`（替代 VT `nan_ratio > 0.95` 一刀切报错和 `SkipAlpha` 静默缺列）；因子查重用「截面 Spearman rank 相关均值 + top-K 重合度」作为**研究侧 advisory**（放 AP/离线脚本），不放进物化硬阻断、不借 VT 的 5×5 玩具 `Formula` 文法与 `scale`。

GTJA191 对照关键数字（详见 §1）：

- 覆盖率：双方均为 **191/191**；VT 191 个文件是**手写 Python**（非公式生成），`formula_latex` 与我方规范表达式仅 **36/191** 文本相同（含 prose 混写与 code-latex 不一致实例）。
- 干净面板 S1：VT `Registry.compute` **191/191** 成功；未包装原始 `compute` 对比我方 `compute_factors`，严格阈值（`relp99 < 1e-7` 且掩码一致率 `≥ 0.9999`）下 **160/191 近精确一致**；放宽到 `<1e-6` 为 **162/191**；再把 Alpha8 精确行常数平移（`ours - vt = 1.025 = (N+1)/N`、截面 Spearman=1.0）计入，共 **163/191** 在共同有限值上截面序等价。其余 31 个的差异**全部可归因**：7 个完全由我方 `RANK` 的 `min_valid=30` 截面下限（在 N=40 合成池上触发）造成；11 个为离散 rank/2 点相关（数学上恒为 ±1）的浮点 ULP tie-breaking；10 个为真实公式/常量/基准源/方向或裁决语义差异（其中 **Alpha166 证实 VT 代码漏掉三次方且分母未去均值、Alpha181 VT 代码与其自身 `formula_latex` 互相矛盾、Alpha75 VT 完全忽略传入的 `benchmark_close`、Alpha154 与我方互为相反数 `ours == -vt`、Alpha149 为 `FILTER min_valid=126` 与 VT `downside_beta 252` 的已裁决差异**）。
- 带停牌/缺口/除权的摩擦面板 S2：我方 `max_asof_lag0_close_rel_err` 仍保持 `2.22e-16`；VT `Registry.compute` 只通过 190/191（`gtja191_149` 因 `downside_beta` 全 NaN 触发 `nan_ratio=1.000` 被整体判错），而我方正常产出。分歧主要来自**停牌 NaN 窗口策略与 `min_valid` 截面级联**，其次才是除权价格尺度（S2b 仅除权跳变下 136/191 仍近精确）。
- 算子精度：我方 `tsrank`（平局平均秩）与 VT `ts_rank` 微测差 **0.0**；`decay_linear` 满窗差 `2.2e-16`；`ts_argmax` 与 `highday` 是精确坐标换算（`ours = (n-1) - vt`，均取最近平局），**跨 zoo 移植公式时极易踩坑**；`pow_real` vs `signed_power`（`(-4)^2`：我方 16、VT **-16**）、`sma` vs `.ewm` 缺口行为、NaN 条件三元（我方 Kleene NaN；VT `np.where`/pandas 比较/`where_ternary` 三种互不一致的结果）均有可复现微测差异。

**Map gist（≤60 字）**：`191留我方DSL；借健康摘要与未截断审计，拒py插件与raw SHA；走CLI+skill`

---

## 1. GTJA191：覆盖、语义等价、算子精度、NaN/inf 与防未来函数

### 1.1 代码形态与 191 覆盖

- **VT 是 191 个手写 Python 文件，不是由公式字符串生成**：`agent/src/factors/zoo/gtja191/alpha_001.py` … `alpha_191.py`（外加 `__init__.py`），每个文件顶部大段中文注释 + docstring + `__alpha_meta__` + 模板化批量 import（常导入十几个并未调用的 helper），随后手写 `compute(panel)` 直接混合使用 pandas 方法、numpy 函数与 `base.py` 算子。示例：[alpha_001.py#L34](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_001.py#L34)（`__alpha_meta__` 与 `compute` 在 [L48](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_001.py#L48)）。
- **五个 zoo 共 478 个因子**（实测 `Registry` 扫描 + `health()`：`loaded=478, failed=0`）：`gtja191` 191、`alpha101` 101、`qlib158` 154、`academic` 12、`fund` 20（目录名 `fundamental`，zoo id 为 `fund`）。
- **元数据与实现脱节**：`formula_latex` 名为 latex，实为手填展示文本。191 个中与我方 `canonical_string`（空白归一后）文本相同者仅 **36 个**。典型反例：
  - Alpha154 `formula_latex` 含英文自然语言：`... cast to float * -1 (binary indicator)`（[alpha_154.py#L44](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_154.py#L44)）。
  - Alpha181 `formula_latex` 用基准价水平偏离均值，但代码用基准收益率偏离均值（[alpha_181.py#L65](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_181.py#L65)）。
  - Alpha166 `formula_latex` 与代码一起漏掉 `^3`，并且分母丢失括号（[alpha_166.py#L42](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_166.py#L42)）。
- **我方 DSL 覆盖 GTJA191 完整**：`FormulaRegistry`（[formula_registry.py#L38](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/formula_registry.py#L38)）加载 JSON 公式集并逐项校验 `formula_version="gtja191_v1"`、`op_semantics_version="ops_v1"`、`formula_set_hash`（实测 `sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682`）、逐因子 `definition_hash` 与 `canonical_expr(parse_formula(text)) == text` round-trip。191 个公式在我方全部解析并通过引擎计算（覆盖宏 `DTM/DBM/TR/HD/LD`、`SELF` 仅 Alpha143 使用、`FILTER` 仅 Alpha149 使用）。裁决分布：`unchanged` 145、`A` 34、`B` 12（共 46 个有裁决记录）。
- **模块纯度与导入**：静态 AST 扫描 191 个 VT 文件：模块顶层只有 import / docstring / `__alpha_meta__` / `ALPHA_ID` / `def compute`，无模块级可变计算状态，无跨 zoo import；但普遍 import 未使用的 base helper（宽松但无害）。`test_alpha_purity.py`（[test_alpha_purity.py#L49](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/tests/factors/test_alpha_purity.py#L49)、[L268](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/tests/factors/test_alpha_purity.py#L268)）只做禁用名字/属性黑名单 AST 检查（`_FORBIDDEN_NAMES`）。

### 1.2 特殊算子精度与语义逐项对照（含合成微测实证）

微测全部在 `gtja191_comparison_results.json` 的 `operator_micro_tests` 中可复验；VT 算子源码在 [base.py](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py)（下文逐项标行号），我方在 [ops.py](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py)。

| 算子/语义 | VT 实现（函数与行号） | 我方 `ops.py` 实现（行号） | 微测/静态实证与结论 |
|---|---|---|---|
| 延迟与差分 | `delay(df, n)` [L681](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L681)、`delta(df, d)` [L368](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L368)：强制 `n/d >= 1` | `delay(a, n)` [L37](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L37)：允许 `n >= 0`（0 为恒等拷贝），`n<0` 抛 `ValueError`；`DELTA` 由 `rolling_delta` 计算 | 均不允许负 lag。我方注册表经 `lookback_slots`（[ast_parser.py#L460-L495](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ast_parser.py#L460-L495) 的 `_int_lit`）强制窗口为**正整数字面量**；引擎运行时 `_int_literal`（[engine.py#L45](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/engine.py#L45)）拒绝非字面量窗。 |
| 最高/最低距今位置 | `ts_argmax/ts_argmin` [L334/L351](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L334)：bottleneck `move_argmax` 修正 `(n-1)-raw`，pandas fallback 同义；返回**窗口起点 0 基下标**（今日=`n-1`），平局取最近 | `highday/lowday`（`_highlowday`）[L298](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L298)：返回**距今日 lag `k`**（今日=0），平局取最小 `k`（最近） | 实测 `w=5` 平局序列：VT `[3,4,3,2,1,0]`，我方 `[1,0,1,2,3,4]`，`ours == (n-1) - vt` **100% 成立**（bottleneck 开关两种路径均验证）。GTJA191 内双方各自自洽；但若把 VT `alpha101` 公式移植到我方 DSL，凡含 `ts_argmax` 的项都须改写为 `HIGHDAY` 语义（反之亦然），不能直接按同名函数替换。 |
| 线性衰减加权 | `decay_linear` [L378](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L378)：权重 1..n（最旧→最新），要求满窗非 NaN | `decay_linear` [L242](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L242)：lag k 权重 `(n-k)/denom`（今日权重最大），满窗 | 有限值最大绝对差 `2.22e-16`。窗口含 `+inf` 时：我方 `_clean` 映射 NaN 后触发满窗 mask → 输出 NaN；VT 也出现非有限结果。语义一致。 |
| 时间序列排名 | `ts_rank` [L179](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L179)：**刻意不用** `bn.move_rank`（那是 Spearman 相关），自实现 `sliding_window_view` 平局平均百分位 `(less + 0.5*(eq+1))/valid.size`，满窗 | `tsrank` [L276](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L276)：`(lt + (eq+1)/2)/n` 平局平均，`eq` 含自身 | 含平局数组微测最大绝对差 **0.0**。这里 VT 的实现注释与避坑值得肯定（避开了 `bn.move_rank` 常见误用），我方早已同构实现。 |
| 截面排名 | `rank` [L79](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L79)：`df.rank(axis=1, method='average', pct=True)`，任意非空截面即排名 | `rank_cs` [L365](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L365)：平均平局秩 / `n_valid`，**硬约束 `min_valid=30`**（`engine.py:336` 写死），不足 30 整行 NaN | **这是 S1 合成测试最大的掩码分歧来源**（详见 §1.5）。`operator_semantics.RANK` 明文规定 `output all NaN if N_valid < 30`——是我方显式契约而非 bug；但在小股票池（<30 或内层 CORR 常量窗致有效数 <30）上 VT 会出值而我方整行 NaN。建议保留 `ops_v1` 不动、在 `inspect` 元数据中显式披露该契约。 |
| 几何加权 WMA | `geometric_wma` [L521](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L521)：`0.9**age`（最旧→最新 `0.9**(n-1)..0.9**0`），满窗 | `wma` [L231](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L231)：`0.9**k`（lag k，今日权重 1 归一化），满窗 | 公式等价（VT Alpha27/30 用它替换原报告线性衰减，我方 Alpha30 canonical 也用 `WMA`；Alpha27 未在我方 S1 分歧中出现，说明两边权重实现一致）。 |
| 递归 SMA / EMA | 无统一 `sma` 函数；33/191 文件直接写 pandas `.ewm(alpha=m/n, adjust=False).mean()`（默认 `ignore_na=False`） | `sma` [L394](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L394)：NaN `at` 不更新 state、但当期 `out[t]=NaN`；首个非 NaN 初始化 | 输入 `[1, 2, NaN, 4, 8]`、`n=4, m=1`：我方 `[1, 1.25, NaN, 1.9375, 3.453125]`，pandas `.ewm` `[1, 1.25, 1.25, 2.0961538, 3.5721154]`。pandas 在缺口 bar 输出旧 state，且跨缺口权重重新归一化，导致缺口后数值持续偏离；我方行为更显式、无旧值冒充新观测。 |
| 幂运算 | `signed_power(x, p)` [L416](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L416)：`sign(x)*|x|**p` | `pow_real` [L55](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L55)：正底任意实指数；负底**仅整数指数**取实幂；0 底要求 `e>0`；其余 NaN | 实测：`(-4)^0.5` 我方 NaN / VT **-2.0**；`(-4)^2` 我方 **16.0** / VT **-16.0**；`0^0` 我方 NaN / VT **0.0**。`signed_power` 不是实幂函数（整数次幂连符号都错），我方 `pow_real` 数学上正确。VT 仅 4 个 GTJA 文件调用 `signed_power`（如 Alpha17 底为 `RANK` ∈(0,1] 为正，不受影响）。注意部分 VT 文件直接用 `np.power` 绕过它。 |
| 除法 | `safe_div(a, b, eps=1e-12)` [L469](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L469)：`a / (b + eps*sign(b))`，99/191 文件调用 | `binary_op("/", a, b)` [L100](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L100)：`b` 有限且 `b != 0` 才除，否则 NaN | `b = 1e-13, a = 1`：VT `9.090909e11` vs 我方 `1e13`（约 10% 偏差）；`b = 0` 双方均 NaN。`safe_div` 对近零分母有系统性扭曲，**不应借鉴**。 |
| 三元与布尔 | `where_ternary` [L641](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L641)（`cond.to_numpy(dtype=bool, na_value=False)`）+ 文件内混用 `np.where`（6 文件）与 pandas `.where`（36 文件） | `ternary` [L90](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L90)：Kleene 三值逻辑，`cond` NaN → `NaN`，只清洗选中分支（未选中分支 NaN 不污染结果） | 条件为 float `np.nan` 微测：我方 `NaN`；`where_ternary` 返回**真分支 10.0**（`float(np.nan)` 转 bool 为 True，`na_value=False` 管不到 float NaN）；`np.where` 也返回 10.0；而 pandas 比较 `NaN > 1.5` 为 False（取假分支 20.0）。VT 三种写法在 NaN 条件下三种答案互相矛盾；我方 Kleene 统一且无歧义。 |
| 相关与协方差 | `ts_corr` [L233](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L233)、`ts_cov` [L252](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L252)：pandas `.rolling(n).corr/cov`（ddof=1），常量序列 NaN | `corr` [L310](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L310)（精确 `tsmax>tsmin` 非零 spread 守卫 + `den>1e-24`）、`coviance` [L342](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L342) | 在 `RANK(VWAP)` 常量窗口测试上双方输出**完全相同的有限单元数**（10641，互斥差为 0）。差异主要出在下游离散平局浮点破缺与个别文件的 ad-hoc 补丁（见 Alpha64 的 `fillna(0.0)`）。`CORR(x, y, 2)` 数学上恒为 ±1（见 §1.5 微测）。 |
| 回归类算子 | `ts_slope` [L279](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L279)（`x=0..n-1`）、`ts_resi` [L297](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L297)、`factor_residuals` [L578](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L578)（**矩阵秩校验，共线 X 返回全 NaN**）、`downside_beta` [L536](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L536) | `regbeta`/`regbeta_sequence` [L420](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L420)（SVD `lstsq`，序列窗 `x=1..n` 斜率与 `x=0..n-1` 等价，微测差 **0.0**）、`regresi` [L449](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L449)（SVD 残差，**无显式秩守卫**）、`REGBETA(FILTER(...))` → `engine._regbeta_filter`（[engine.py#L371](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/engine.py#L371)） | 共线 X 微测：`factor_residuals` 全 NaN，我方 `regresi` 返回 SVD 最小范数残差（有限值）——这是唯一一个我方**可考虑在后续版本借鉴的守卫点**，但改动会变更 `ops` 语义，必须走新 `op_semantics_version` 裁决，不在本次不动。`downside_beta` 与我方 `FILTER` 差异见 Alpha149。 |
| 观测存在性掩码 | `observed_over(*inputs)` [L442](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L442)：按各输入声明的 reach 长度检查回看区间内是否全有观测 | 无同名函数；由算子内建 `_full_window_mask` 表达满窗非 NaN | 191 中实际调用 `observed_over(` 的只有 **4 个**（Alpha **56, 101, 123, 154**），属于对特定公式事后补洞（issue #1452/#1463 系列修复痕迹）。我方统一在算子层定义满窗规则，无需逐公式打补丁。 |

**VT 有而我方 DSL 没有、但 GTJA191 原值物化不需要的算子**：`zscore`、`scale`、`ts_slope`/`ts_resi`（可组合现有算子表达）、`ind_neutralize`（行业去均值，缺行业列时**静默退化为全市场均值**：[base.py#L603](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L603)）、`factor_residuals`（截面多因子中性化残差）。这些属于**研究预处理**职责——按 map Q2/Q3 归 AlphaPurify 研究环境处理，**不建议塞进 `qstock_factor` 的 191 原值 DSL**（保持「191 原值」与「研究加工」边界干净）。

### 1.3 NaN / ±inf / 价格尺度 / 基准处理对照

1. **±inf**：双方一致映射为 NaN（我方 `_clean` [ops.py#L20](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L20)，VT `base.py` 头部契约与各算子显式处理），且双方最终输出都拒绝 `±inf` 泄漏。
2. **滚动窗口 NaN 策略**：
   - 我方统一「满窗 `n` 个非 NaN 槽位」（`SMA` 状态跨缺口延续但当期置 NaN、`FILTER` compact 两个显式例外写进 `ops.py` 模块 docstring 与 `operator_semantics`），外加 `universe_mask` 最终掩码。
   - VT 是**三层异构混合**：算子内部 pandas rolling / `ewm`（NaN skip 或满窗不一）→ `compute` 内部手写 `.fillna(0.0)` 或 `np.where` → `Registry.compute` wrapper 按 `columns_required` 做**当前 bar `notna()` 掩码**（不管窗口内历史 NaN）+ `min_warmup_bars` 前缀置 NaN。结果是在停牌/缺口后，VT 不同因子的 NaN 恢复时点取决于各自手写的中间步骤，而缺乏统一的窗口完整性语义。
3. **`columns_required` 声明不可靠（静态实测）**：
   - 0 个文件在代码里下标读取了未声明的 `panel["..."]` 键；
   - 但 **61/191** 声明了代码下标未直接访问的列（其中 **25** 声明了 `close` 却未用 `panel["close"]` 下标——例如直接用 `vwap` 或 `open`）；
   - 调用 `vwap` helper 的 **36/36 全部未在 `columns_required` 声明 `vwap`**（依赖 helper 内部 fallback）；
   - 调用 `benchmark_close` 的 **3/3（Alpha 149, 181, 182）全部未声明 `benchmark_close`**。
   - 后果：wrapper 的前置 `SkipAlpha` 检查和事后 `notna()` 掩码对这些隐式依赖**不生效**；且 shape 校验只对 `panel.get("close")` 做（[registry.py#L414-L418](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L414-L418)），对 78 个不依赖 `close` 的因子 shape 校验自动失效。相比之下我方 DSL 基础变量来自固定 `ALLOWED_IDS`（[ast_parser.py#L34](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ast_parser.py#L34)），所需输入可从 AST **精确静态推导**，不存在手填漏报。
4. **`vwap` 单位与 `+1` 分母陷阱**（[base.py#L484-L518](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L484-L518)）：若 `panel` 含 `vwap` 键直接返回；否则 `equity_cn` 用 `(amount*1000)/(volume*100 + 1)`（假设 Tushare 千元/手，且分母 `+1` 股会把停牌 `volume=0` 的 bar 算成 `amount*10` 或 `0`），非 CN 市场直接退化成 OHLC4（`O+H+L+C)/4`）。微测真实 VWAP = 20.0（100 万元 / 5 万股）：给 VT 传我方单位（万元、股）得到 **0.019999996**（小 1000 倍！）；给 Tushare 单位得到 `19.99960001`（受 `+1` 微扰）；非 CN fallback 得 `10.25`（OHLC4）。我方 `compute_vwap_raw`（[price_scale.py#L61](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/price_scale.py#L61)）固定 `amount_wan*10000/volume_shares`、`volume<=0` 或停牌置 NaN，精确且单位唯一。
5. **`benchmark_close` 静默横截面均值代理**（[base.py#L724](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L724)）：panel 无 `benchmark_close` 时返回**当日所有股票收盘价的横截面均值并广播到全部股票**（不是指数收益、也不是指定基准指数！）。实测缺 `benchmark_close` 跑 Alpha149：不报错不 `SkipAlpha`，静默产出另一组数（有限单元 3320 vs 有基准 5040，首个有限行从 1 基第 508 行漂到第 598 行）。**Alpha75 更极端**：代码硬编码 `bench_row = c.mean(axis=1)`（[alpha_075.py#L51](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_075.py#L51)），实测把 `panel["benchmark_close"]` 换成完全不同的随机序列后 VT Alpha75 输出**逐位完全相同**（`np.allclose(..., equal_nan=True) == True`）。我方对缺失可选基准序列（`BENCH_CLOSE` 等 `_OPTIONAL_MISSING_IDS`）采取显式 NaN 或外源绑定契约，绝不静默用横截面均值冒充指数（符合 `CONTEXT.md` 「隐式默认基准指数」禁忌）。
6. **价格尺度与复权（我方独有且经数值验证的优势）**：我方非 DELTA 公式在共同前复权基 `Q_common = raw * m_common` 上计算，27 个含 `DELTA` 的因子按信号日 `t` 用 `m_common(t)` 做 as-of 尺度归一（`PRICE_SCALE_POLICY_VERSION = "input_base_400_v1"`，`constants.py:25`）。S1 与 S2 实测 `max_asof_lag0_close_rel_err_ours` 分别为 **0.0** 和 **`2.22e-16`**（当日滞后 0 价格与真实收盘严格对齐），除权跳变不会制造伪 `DELTA` 信号；VT 没有这层价格尺度策略概念，只能依赖上游传入价格是否已经处理好。

### 1.4 防未来函数（lookahead）守卫对照

- **VT**：
  - `base.delta`/`base.delay` 在运行时拒绝 `d/n < 1`（抛 `ValueError`）；
  - 但 GTJA `compute(panel)` 大量使用裸 pandas `.shift(n)`（例如 `c.shift(1)`、`bench.shift(1)`），而 `test_alpha_purity.py` 只做 `_FORBIDDEN_NAMES` 名称黑名单，**没有任何针对 `.shift` 参数正负的检查**（grep `shift|delta|delay|negative` 在 purity 测试文件命中数为 0）；
  - 对 191 个 GTJA 文件 AST 全量扫描结果：**负数字面量 `.shift` 0 个、非字面量 `.shift` 0 个**（即现役 191 本身没有前视），但若未来用户/LLM 按 VT 的自定义 `.py` 模式写一个新因子 `return panel["close"].shift(-5)`， purity 测试与 `Registry.compute` 均**不会拦截**；`audit_factors` 也**不会发现**（它只检查前缀预热行是否被截断，而后缀/当期引用未来 5 天完全可能在第 8 行起就输出有限值）。
- **我方**：DSL 语法层面根本没有方法调用/`.shift` 表达式，时间位移只能写 `DELAY`/`DELTA`：
  1. 注册表加载经 `lookback_slots` 的 `_int_lit`（[ast_parser.py#L460-L463](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ast_parser.py#L460-L463)）强制窗口参数为 `>0` 整数字面量，拒绝 `0` 和负数和表达式动态窗；
  2. 引擎运行 `_int_literal` 强制数字字面量，底层 `ops.delay` 再拒绝 `n < 0`（[ops.py#L37-L45](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ops.py#L37-L45)，双重防线，仅旁路注册表的 ad-hoc 表达式可写恒等 `DELAY(...,0)` 而不会前视）；
  3. 最大结构回看 `MAX_LOOKBACK_L = 252`（`constants.py:43`），`DELTA` 因子逐日用 `[t-252, t]` 窗口切片（不触碰 `t` 之后数据），`SELF` 递推带 `RecursionCheckpoint` 状态哈希与 `anchor_prefix_sha256` 锚定。
  - 结论：**在防未来函数这一点上，我方声明式 AST 是结构性免疫，优于 VT 的「Python 函数自觉调用 `base.delay` + 黑名单测试」**。在自定义 `.py` 模式下让 LLM 写因子，最大的风险正是这类难以靠单面板测试发现的未来函数/全窗口回写。

### 1.5 全量 191 合成数值对照与分歧归因（可复验）

#### 实验设计

- **输入对齐原则**：为隔离公式与算子差异，给 VT 的 panel 显式提供 `open/high/low/close/vwap`（我方共同前复权基 `common[...]`，同一数组）以及 `vwap`、`benchmark_close`（广播我方 `bench_close`）、`mkt/mkt_ret/smb/hml`，并同样施加 `universe_mask`（`where(u_mask)`）后再算指标。我方直接调 `compute_factors(..., start_idx=0, end_idx=T)`，指标在尾部 `t >= 300` 上统计（`relp99` 为共同有限值相对误差 99 分位，`xs_sp` 为抽样截面 Spearman 均值，`mask_agree` 为有限性掩码一致比例）。
- **S1 干净面板**：`T=680, N=40`，40 只股票同起点 `20` 缓慢随机游走扩散（导致 `RANK(价格水平)` 在 5 日窗内频繁出现常量平局，刻意放大并观察了内层 CORR 常量窗行为），无停牌、无复权跳变（`m_common=1`），收盘价/基准/风格因子全部由固定 seed `459495` 生成。
- **S2 摩擦面板**：在 S1 基础上叠加（RNG seed `995`）随机连续 1–5 日停牌（`tradestatus=0`、`volume=amount=0`、一半停牌 bar 价格保持上一收盘平盘、一半 OHLC 置 NaN，从 `t>=260` 起），每股 3 次除权 `foreAdjustFactor` 阶跃（`m_common[:t_jump] *= U(0.55, 0.95)`），`universe_mask = tradestatus != 0`。给 VT 同样的 `common`（qfq 后）价格与显式 `vwap`/`benchmark_close`。
- 由于 `N=40` 较小，我方 `RANK(min_valid=30)` 在内层 `CORR` 产生常量窗 NaN 时会大量触发，因此专门做了**干预实验**：仅将 `ops.rank_cs` 的 `min_valid` 从 30 改为 1（其余算子完全不动），分离出「截面下限级联」解释了多少分歧。另将 S2 拆为 **S2a 仅停牌（`m_common=1`）** 与 **S2b 仅除权跳变（无停牌）** 分解主因。

#### 结果总表

| 场景 | 近精确（`relp99<1e-7` & `mask>=0.9999`） | `xs_sp>=0.995` & `mask>=0.98` | `xs_sp>=0.90` | 低相关或符号分歧 | VT `Registry.compute` 状态 |
|---|---|---|---|---|---|
| S1 干净（全部 191） | **160** | 11（另有 Alpha8 精确行平移、2 个 `<1e-6` 等落在不同档） | — | — | **191 ok / 0 失败** |
| S1 仅对 31 个非近精确项 patch `min_valid=1` | 7/31 变近精确（另共 20/31 进入 `xs_sp>=0.995`） | — | — | — | — |
| S2 完整摩擦（全部 191） | **73** | 11 | 70 | 37 | **190 ok / 1 `RegistryError`** |
| S2a 仅停牌（全部 191，`m_common=1`） | **75** | 10 | 69 | 37 | — |
| S2b 仅除权跳变（全部 191，无停牌） | **136** | 12 | 37 | 6 | — |

- **S2 唯一 VT 失败项**：`gtja191_149` 在停牌/缺口下 `downside_beta` 产出 `nan_ratio=1.000`，`Registry.compute` 抛 `RegistryError: gtja191_149: output >95% NaN (nan_ratio=1.000)`；同一输入下我方 Alpha149 正常产出有效截面。
- **S2 对比 S1 净减少 87 个近精确因子**（160 → 73），没有因子在 S2 反而变得更近精确。对这 87 个因子做分解（见 `divergence_attribution.json` 的 `s2_subset_decomposition`）：
  - 在 **S2b（仅除权跳变）** 中，87 个里有 **63 个恢复近精确**；全量 191 中 S2b 非近精确的 55 个因子里有 **21 个属于 27 个 `DELTA` 因子**——这部分是我方 `input_base_400_v1` 的 as-of 价格尺度规则（消除跨除权尺度差分）与 VT 直接在 qfq 序列上做 `DELTA` 之间的**有意语义差异**（同时 Alpha8 等 `-1` 位置、以及部分含 `RANK` 水平项公式受尺度影响）。
  - 在 **S2a（仅停牌）** 中，87 个里仅 2 个在近精确档；把 `min_valid` 改为 1 后近精确升至 21/87，但仍有 53/87 在 `xs_sp >= 0.90` 的中等相关档（`low_or_sign` 从 22 降到 6）。说明停牌场景的差距主要**不是截面下限**，而是**窗口 NaN 处理 + `ewm` 跳过缺口 + VT 个别 `observed_over`/`fillna` 局部补丁**共同改变了有效观测集合。
- **wrapper 本身的影响在 S1 为零**：31 个 S1 非近精确因子的 `wrapper_only_tail_mask_diff_frac` 全部为 **0.0**——即在 `t>=300` 上，差异全部来自 `compute(panel)` 公式/算子内部，不是 `min_warmup_bars` 截断或 post-mask 造成（后缀截断只在预热期生效）。

#### S1 31 个非近精确因子的互斥完整归因（7 + 2 + 1 + 11 + 10 = 31，已程序核验与 31 集合完全相等）

| 归因桶 | 因子编号（共 31 个） | 数值与代码证据 |
|---|---|---|
| **B1. 纯 `min_valid=30` 截面下限级联**（7 个） | **16, 36, 74, 90, 130, 141, 179** | N=40 池上内层 `CORR` 常量窗使当日有效股票数 min=16、中位 28（380 个尾部行中 254 行 <30）；我方 `rank_cs` 整行置 NaN，VT 照常排名。内层 `CORR` 在双方有限数完全相同（`vt_only` 在内层为 0）。仅 patch `min_valid=1` 后这 7 个立即变成 `relp99<1e-7` 且掩码完全一致。真实 A 股全市场数千只票很少触发 `<30`，但自定义小池/小行业池需注意。 |
| **B2. 递归 SMA 浮点累计误差略高于阈值**（2 个） | **160, 174** | `mask_agree=1.0`、`xs_sp=1.0`、`pear=1.0`，`relp99` 分别为 `6.74e-7`、`7.94e-7`（仅略超实验 `1e-7` 阈值，在 `1e-6` 下即近精确）。 |
| **B3. 负号在 RANK 内外的位置差，精确仿射平移**（1 个） | **8** | 我方 `RANK(DELTA(...) * -1)` vs VT `-1.0 * rank(delta(x, 4))`（[alpha_008.py#L55](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_008.py#L55)）。实测 `ours - vt = 1.0250000000000001`（即 `(N+1)/N = 41/40`），行间标准差最大 **`7.02e-17`**，`xs_sp=1.0`。**截面排序与 IC 完全等价**，仅原始因子均值常数偏移。 |
| **B4. 离散 rank 平局 / 2 点 CORR 数学退化导致 ULP 破缺**（11 个） | **5, 32, 76, 83, 99, 113, 115, 119, 121, 138, 140** | 共同有限掩码基本一致（多为 `mask=1.0`），`xs_sp` 在 `0.9615~1.0` 间。根因：`RANK`/`TSRANK`/`DECAYLINEAR` 输出大量**精确平局值**（如 `1/40` 的整数倍），双方浮点求和顺序差 ~`1e-16` 在平局处打破相等关系，经外层 `RANK` 放大成相邻秩交换（如 Alpha140 `relp99=0.0277` 只是高秩位上 1 个秩步 `0.025/0.9≈2.8%`）。**Alpha113** 典型：含 `CORR(CLOSE, VOLUME, 2)`——2 点相关系数数学上恒为 ±1！实测我方 `m2` 四舍五入到 6 位小数**只有 2 个取值**（+1 簇 `[0.9999999999999997, 1.0000000000000002]`，-1 簇对称），双方 `corr(...,2)` 的 **±1 符号一致率 100%**，但簇内 `~1e-15` 的 ULP 差异与离散 `RANK` 相乘后排序被打乱。属公式自身的数值病态，不是实现逻辑错误。 |
| **B5. 真实公式/常量/基准/方向/ad-hoc NaN 补丁/已裁决差异**（10 个） | **54, 64, 75, 101, 146, 149, 154, 166, 181, 182** | 逐项见下表。 |

#### B5 十个真实差异逐项证据

| Alpha（我方裁决组） | 我方 canonical / 规则 | VT 代码 / 行为（permalink） | 实测指标与定性 |
|---|---|---|---|
| **54**（B） | `... STD(ABS(CLOSE - OPEN), 5) ...` | `ts_std((c-o).abs(), 10)`（[alpha_054.py#L48-L51](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_054.py#L48-L51)） | 窗口常量 **5 vs 10**（VT `formula_latex` 也是 10，我方 B 组按原报告/裁决为 5）。`xs_sp=0.976, rel_p99=0.50`。 |
| **64** | `MAX` 严格 NaN 传播 | 对内层 `ts_corr(...,4)` 显式 `.fillna(0.0).where(present)`（[alpha_064.py#L56](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_064.py#L56)，注释引 #1452/#1463 把常量窗相关未定义解释为「无共动=0」） | VT 把数学上未定义的相关性填 0 后污染外层 `MAX` 选择，把 6049 个我方 NaN 单元变成 VT 有限值（`mask_agree=0.60`）。我方不填伪值 0，契约更忠实。 |
| **75** | `COUNT(CLOSE>OPEN & BENCH_CLOSE<BENCH_OPEN, 50) / COUNT(BENCH_CLOSE<BENCH_OPEN, 50)` | `bench_row = c.mean(axis=1)` 硬编码横截面均值 + `bench_df.shift(1)` 昨收比较（[alpha_075.py#L51](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_075.py#L51)） | VT **完全忽略 `panel["benchmark_close"]`**（替换后输出逐位相同已实证），且用昨收而非 `BENCH_OPEN`；`notes` 自承降级代理。`xs_sp=0.388`。我方用外源基准开收盘更忠实原式。 |
| **101** | `observed_over` 对应项无 reach 后掩码；内层严格满窗 | 外层结果包 `observed_over((v,80),(c,15),(h,11),(vw,11))`（4 个使用 `observed_over` 的文件之一） | `patch min_valid=1` 后共同有限值 `rel_p99 = 0.0`（值完全相同），剩余差异仅是 `observed_over` reach=80 的存在性掩码使 `mask_agree=0.784`（VT 比 inner NaN 局部更严/更宽的混合边界）。属 NaN 掩码策略差异。 |
| **146**（B） | 外分母 `SMA((...)^2, 60, 1)` | `_sma(dev**2, 60, 2)`（`m=2`；[alpha_146.py#L53-L71](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_146.py#L53-L71)） | SMA 第二参数 `m` **1 vs 2**（VT 的 `formula_latex` 也写 `60,2`），`xs_sp=0.998, rel_p99=0.18`。属 46 项裁决差异之一。 |
| **149**（B，唯一 `FILTER`） | `REGBETA(FILTER(...), FILTER(...), 252)`，`min_valid=126` 个下跌对即开始输出，非下跌 bar 不清空环形样本（`FILTER` 契约） | `downside_beta(c, benchmark_close(panel), 252)`（[alpha_149.py#L67](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_149.py#L67)）：需严格攒满 252 个完整下跌对、基准 NaN 时 `selected.clear()` 清空重来 | S1 共同有限值 `rel_p99 = 3.09e-14`、`xs_sp=1.0`（相同样本对上 OLS 完全一致），但我方更早开始产出（`ours_only=10160, vt_only=0`，`mask_agree=0.33`）。S2 停牌缺口下 VT 100% NaN 被整体拒绝，我方仍有效产出。**我方裁决更稳健**。 |
| **154**（A） | `VWAP - TSMIN(VWAP, 16) < CORR(...)`，布尔指示值域 `{0.0, 1.0}` | `(left < right).astype("float64") * -1.0`（[alpha_154.py#L69](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_154.py#L69)） | 实测尾部我方唯一值 `[0.0, 1.0]`，VT 唯一值 `[-1.0, -0.0]`，共同有限单元上 **`ours == -vt` 比例 = 1.0（100%）**。纯方向符号约定差异。注意我方 `contracts.py` 明令 `FORBIDDEN_MANIFEST_KEYS` 禁 `sign/direction`（[contracts.py#L38](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/contracts.py#L38)），方向归研究层；跨实现比较时须知 Alpha154 原值符号约定不同。 |
| **166** | 分子 `SUM((ret - MEAN(ret,20)) ^ 3, 20)`；分母含 `(ret - MEAN(ret,20))^2` | 分子 `num = (ret - m).rolling(20).sum()`（**漏掉 `**3`**）；分母 `den = (ret ** 2).rolling(20).sum()`（**未去均值 `m`**）（[alpha_166.py#L65-L66](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_166.py#L65-L66)） | **VT 代码级公式 bug 铁证**：20 日收益对各自 20 日均值求和，数学上恒等于 0（只剩浮点噪声！），再加上未去均值分母 → `xs_sp=0.72, pear=0.70`。VT 的 `formula_latex` 也同步抄错。**说明绝不能把 VT 手写 GTJA 当作公式真源**。 |
| **181**（B） | 分子分母用基准价格水平 `BENCH_CLOSE - MEAN(BENCH_CLOSE, 20)` 的平方/三次方 | 代码计算基准**收益率** `br = bench/bench.shift(1) - 1` 再去均值（[alpha_181.py#L65](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_181.py#L65)），但其 `formula_latex` 写的却是价格水平 `BENCH - MEAN(BENCH, 20)` | **VT 代码与自身 `formula_latex` 互相矛盾**的直接证据：`xs_sp=0.164, pear=0.0007`（几乎不相关）。 |
| **182**（A） | `COUNT(BENCH_CLOSE > BENCH_OPEN, ...) / COUNT(BENCH_CLOSE < BENCH_OPEN, ...)` | `bench > bench.shift(1)` 与 `bench < bench.shift(1)`（[alpha_182.py#L66-L69](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/zoo/gtja191/alpha_182.py#L66-L69)） | VT 用指数**昨收**比较，`formula_latex` 也是 `DELAY(BENCH,1)`；我方 A 组裁决采用 `BENCH_OPEN`。`xs_sp=0.909`。 |

#### `audit_factors` 与 warmup 契约实测（关系「保存/验证」借鉴价值）

- `warmup_contracts.json` 含全部 **478** 个因子的契约（字段 `minimum_bars, policy, basis, source_sha256`），当前 `source_sha256` 与文件原文匹配 **478/478**，`operators_sha256`（`sha256(base.py)` = `a558ea2c...f151`）匹配，顶层 `min_warmup_bars` 与契约 `minimum_bars` 一致。
- 我方 `min_warmup_bars` 对比：以我方注册表宏展开后 `lookback`（[ast_parser.py#L466](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ast_parser.py#L466)）计算 `lookback + 1`，**183/191 与 VT `min_warmup_bars` 完全一致**，另外 **8 个** VT 恰好多 1 bar：
  `Alpha10 (VT 25 vs 我方 24)`、`Alpha25 (251 vs 250)`、`Alpha33 (241 vs 240)`、`Alpha37 (16 vs 15)`、`Alpha75 (51 vs 50)`、`Alpha117 (33 vs 32)`、`Alpha157 (12 vs 11)`、`Alpha182 (21 vs 20)`。其中 25/33 的 `notes` 明写 `Original report windows; full nested-window coverage is required`（属 VT 为嵌套覆盖额外预留 1 bar 的保守对齐约定，非前视）。
- **关键审计缺陷（截断自证循环）**：`audit_factors` 调的是 `registry.compute(identifier, panel)`（[audit.py#L99-L104](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L99-L104)），而 `Registry.compute` 内部**刚刚执行过** `result.iloc[:max(0, min_warmup_bars-1)] = np.nan`（[registry.py#L371-L377](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L371-L377)）。随后 `audit` 再检查「`minimum_bars - 1` 之前没有有限值」——**对被 wrapper 置 NaN 的前缀再断言没有有限值，逻辑上恒真（tautology）**。实测 191 个 GTJA 跑 `audit_factors`：`finding_count=0`，**190/191 的 `first_observed_bar` 恰好等于 `minimum_bars`**（纯截断产物），只有 `gtja191_149` 因内层计算更晚才出值而为 `507`（> `minimum_bars=253`）。若某因子因前视或短窗口在第 3 行就错误地输出了有限值，wrapper 会先把前 `minimum_bars-1` 行抹成 NaN，`audit_factors` 照样报 **PASS**！
  - **借鉴时必须改正的一点**：warmup 审计必须跑**未经 wrapper 截断的原始计算输出**（我方 `compute_factors` 的 `values` 本身不做 `min_warmup` 前缀截断，天然适合直接审计），断言首个有限 bar `>= 契约下界`（并按 `SMA`/`FILTER` 已声明的状态初始化/compact 规则设定期望，而不是一刀切 `lookback+1`）。

---

## 2. 「保存」模式：借鉴与取舍

### 2(a) 每因子 `.py` + `__alpha_meta__` + AST 静态抽取 + 懒加载 vs 我方声明式 AST + `canonical_expr`/`definition_hash` + Python/JSON 注册表

VT 机制：
- 扫描目录 `_scan`（[registry.py#L216](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L216)）只调 `load_alpha_meta_from_py`（[L155](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L155)）：限制文件 ≤200KB，`ast.parse` 找顶层 `__alpha_meta__` 赋值，`ast.literal_eval` + `AlphaMeta`（pydantic `extra="forbid", frozen=True`）校验，**扫描阶段不 import 因子模块**。
- 计算时才 `importlib.import_module` 懒加载并执行 `compute(panel)`（`registry.py:318-350`，模块缓存 key 设计在 [L380-L400](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L380-L400)）。

四维度对比与实测反例：

| 维度 | VT `.py` + `__alpha_meta__` + 懒 import | 我方声明式 JSON AST + canonical/hash | 裁决 |
|---|---|---|---|
| 用户/LLM 自定义因子 | LLM 写 Python 自由度高，但极易写出隐藏前视（`.shift(-1)` 无静态拦截）、隐式状态、未声明列依赖、公式笔误（如 Alpha166 漏立方）；`compute` 异常只能运行时包 `RegistryError` | LLM 写受限公式字符串 → `parse_formula` 静态文法/元数/标识符白名单校验 → `canonical_expr`/`lookback_slots`（正整数窗、≤252 回看）→ 运行前全部可证 | **我方优**（自定义因子若开放，也必须走受限 DSL，不走自由 Python） |
| 版本追踪 | `formula_latex` 手写展示串，常与代码不一致（实测仅 36/191 文本等于我方 canonical，Alpha181/166 与代码冲突）；元数据 `__alpha_meta__` 与 `compute` 两份真相无机器绑定 | `canonical_string` 同时是唯一输入与文档；`definition_hash = sha256(canonical_string)` 机器强绑定，`formula_set_hash` 绑定整组 | **我方优**（消灭 code vs latex 双真相漂移） |
| 回测 provenance | 依赖 `source_sha256`（原始 `.py` 字节）与 `operators_sha256`，注释/排版改动即破坏 provenance（见 2(b)） | `canonical_expr` 已消除空白/括号/别名差异，`canonical_sha256`（[constants.py#L63](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/constants.py#L63)）稳定；`materialization_key` 绑定 `formula_set_hash` + `engine_version` | **我方主干优**，补一个非注释敏感的算子实现指纹即可（见 2(b)） |
| 静态验证与代码加载安全 | `literal_eval` 本身安全，但一旦进入计算就执行任意 Python 模块代码；`sys.modules` 命名空间隔离需额外 cache_key 逻辑 | 纯 JSON + tuple AST，从不执行因子侧代码；零 pandas / 零 pydantic / 零 importlib 动态加载 | **我方优**（`qstock_factor` 实测 0 `pydantic`、0 `import pandas`） |
| 跨因子依赖（factor-of-factor） | 无依赖声明字段（无 `depends_on`），`compute(panel)` 只接收原始 panel，不支持声明式因子间 DAG 复用 | 我方 AST 同样只引用基础序列 ID 与宏展开（无跨因子依赖图） | **打平**：191 原值无需跨因子 DAG；组合合成属于研究层职责，不要为不存在的 DAG 需求引入复杂度 |
| 细节工程质量 | 注释声称「filename matches alpha id」交叉检查（[registry.py#L249-L251](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L249-L251)），但实测自定义 zoo 放入 `alpha_999.py` 且 `id="custom_mismatch"` **照常注册成功、无任何警告**（且 `zoo_id` 前缀都不强校验，而 GTJA 自身文件名 `alpha_001.py` 与 id `gtja191_001` 也不一致）。`_scan` 前缀 `_` 跳过、目录正则等约定有效 | 我方 `FormulaRegistry` 强制 id 集合恰为 `Alpha1..Alpha191`、按 num 升序、`definition_hash` 与 `formula_set_hash` 逐项验真 | 我方约束更严且真的执行了；**借鉴「元数据列表不触发因子执行」的思想即可，不借其目录/importlib 机制** |

**推荐的「混合」形态（实为在我方纯声明式上吸收其元数据体验）**：
- **唯一真源保持 JSON 声明式公式定义**（沿用 `gtja191_v1_canonical_formulas.json` 结构），自定义新因子若纳入新版本，也以同 schema 的 JSON 条目加入新 `formula_version` 的公式集，**绝不落 `.py` 插件文件**。
- 列表/详情查询直接由 `FormulaRegistry` 在内存 JSON 元数据上回答（天然「不执行代码即可列出全部元数据」），按需提供 `canonical_expr` 字符串供人类/LLM 阅读与再解析（不要再维护独立的 `formula_latex` 字符串字段）。
- 静态校验沿用我方 `ast_parser` + JSON Schema，不引入 pydantic 到 `qstock_factor`（遵守现有零 pydantic、零 pandas 依赖边界，[pyproject.toml#L21-L27](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/pyproject.toml#L21-L27)）。

### 2(b) `op_semantics_version` vs `operators_sha256` 自动钉死 + `audit_factors`；如何避免源码 SHA 对注释/格式过敏

VT 现状与缺陷实证：
1. `audit_factors` 校验 `sha256(base.py bytes) == document["operators_sha256"]`（[audit.py#L75-L77](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L75-L77)）与逐因子 `sha256(raw .py text)`（[L93](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L93)）。
2. **注释/格式过敏实证**：对全部 191 个 `.py` 文件追加一行纯注释 `# comment only`，raw 文本 SHA **191/191 全部改变**，而 `ast.dump(ast.parse(text), include_attributes=False)` 的哈希 **191/191 完全不变**（`include_attributes=False` 剥离 `lineno/col_offset`）。
3. **Provenance 连坐失效**：`research_lab/provenance.py` 的 `_audit_inputs`（[provenance.py#L106-L135](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/research_lab/provenance.py#L106-L135)）把 `audit.py, base.py, registry.py, warmup_contracts.json` 四个文件的原始字节 SHA 加全部 478 个因子的 `get_source()` **原始文本 SHA** 混在一起哈希成 `audit_sha256`，不一致直接抛 `ValueError("Recorded audit definitions differ")`（[L132](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/research_lab/provenance.py#L132)）。也就是说给 `base.py` 改个错别字注释，所有历史研究记录的 audit 校验都会报错。
4. 此外 `warmup_contracts.json` 在仓库内**找不到对应的生成/校准脚本**（全仓 grep 只有 `audit.py` 和 `provenance.py` 读取它），校准过程不可重放，`basis` 字段靠人填。
5. 如 §1.5 所证，`audit_factors` 的前缀预热检查因检查了 wrapper 截断后的输出而自证循环。

**我方建议的三层分离版本模型**（直接回应「是否并入 `formula_version` 或放快照元数据」）：

| 层级 | 标识 | 内容/算法 | 进哪个哈希 / 放哪里 | 何时变 |
|---|---|---|---|---|
| L1 公式定义层（现有，不动） | `formula_version`（`gtja191_v1`）、`formula_set_hash`、逐因子 `definition_hash` | 基于 `canonical_expr` 文本的 `canonical_sha256`（与算子代码实现无关，天然免疫源码注释/格式） | `materialization_key` + 快照 manifest（现有） | 公式 AST / 公式集合变更 |
| L2 算子契约语义层（现有，保留） | `op_semantics_version`（`ops_v1`） | 算子**数学契约版本标签**（满窗规则、`pow_real`、Kleene 三元、`min_valid=30`、`FILTER` 参数等人类语义裁决） | `materialization_key` + 快照 manifest（现有） | 算子数学定义变更（人工 bump） |
| L3 算子/引擎实现指纹层（**新增建议**） | `op_lib_ast_sha256`（建议命名，避免与 `formula_set_hash` 混淆） | 对 `ops.py` + `engine.py`（或至少 `_MatrixEvaluator` + `compute_factors`）+ `price_scale.py` 的解析树做规范化 AST 哈希：`sha256(ast.dump(ast.parse(src), include_attributes=False).encode("utf-8")).hexdigest()`（各文件哈希排序后 canonical JSON 再 `sha256`），不含注释、不含空行/排版、不含行号 | **写入 Run Manifest 与快照 `manifest.json` provenance 块，并在 `qstock-factor inspect` 输出**；**不并入 `formula_version`**。是否进 `materialization_key` 见下方决策点 | 上述源文件语法树（含数值常量/运算符顺序/函数体）任何实际改动 |

关于 L3 是否进 `materialization_key` 的权衡（留给 map Q1 Spec 拍板，本研究给明确倾向）：
- **现状风险**：我方快照去重靠 `materialization_key`（ADR 0041 九键），其中实现标识只有人工维护的 `engine_version` 字符串（当前 `"ops_v1_compute_factors_v1"`，`constants.py:70`；快照已记录于 `store/snapshots.py:235`）。如果有人改了 `ops.py` 代码实现却忘记 bump `engine_version`，新旧不同语义的计算会命中同一 `materialization_key`，破坏不可变快照纯度。
- **建议**：在新 slim Spec 中让 L3 指纹**参与 `materialization_key`**（例如把 `engine_version` 的值定义为 `f"{ENGINE_VERSION_LABEL}+{op_lib_ast_sha256[:16]}"`，或者作为第 10 个键纳入——推荐前者，改动面最小且仍保持 `materialization_key` 键集合语义清晰），并在 manifest 里同时记录完整 64 位 `op_lib_ast_sha256`。这样「注释修改」不会改变指纹（不引发无谓重物化），而「算子代码任何真实 AST 改变」自动得到新快照身份，不再单靠人工记 bump。注意 Python 版本差异对 `ast.dump` 序列化的稳定性：固定运行 Python 主版本（如 3.11/3.12 锁定在输入环境约定中）或在哈希前做显式 AST 规范化；`1` 与 `1.0` 在 AST 中常量类型不同，对 Python 语义也确实可能不同，保留这种区分是合理的。
- **warmup 契约审计**：借鉴 VT `audit_factors` + `warmup_contracts.json` 的「参考面板固定 seed + 逐因子契约检查 + 汇总 findings 报告」结构，但：
  1. 直接用我方 `compute_factors` 的**未截断原始输出**做前缀 warmup 断言（修掉自证循环）；
  2. 期望值不存手写 `source_sha256`（改用 `definition_hash` 绑定公式，实现变化由 `op_lib_ast_sha256` 记录而非判死刑）；
  3. 契约检查脚本作为**离线测试/CLI 自检功能**（如 `inspect` 只读读取已生成的审计报告，或由显式 `qstock-factor` 子命令/脚本生成审计 JSON 落工件库），且审计期望显式标注 `SMA`（首个非 NaN 初始化，`lookback_slots` 已只对子输入计回看）和 `FILTER`（`min_valid=126` compact 对数）的特殊规则。

### 2(c) `AlphaMeta` 12 字段 → 「191 原值物化 + AP 研究」最小子集

VT 字段定义位置：[registry.py#L99-L110](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L99-L110)。最小子集不需要 14 个（实际 12 个）这么多，且大部分应由 AST/契约派生而非手填：

| VT 字段 | 去向 | 最小子集对应项 / 理由与证据 |
|---|---|---|
| `id` | **保留（改名映射）** | `factor_id`（我方 `Alpha1..Alpha191`，或 `num` 整型；VT 用正则强制 `<zoo>_<short>` 形态 `^[a-z][a-z0-9]+_...` 是多 zoo 全局命名空间需要，我方单一 GTJA191 集用现有 `Alpha{n}` 即可）。 |
| `formula_latex` | **保留其「可读展示」目的，替换为我方已有字段** | `canonical_expr`（规范表达式，`canonical_string`）：既是机器输入又是展示文本，单一真源；不再维护手写 latex/文本公式副本（VT 仅 36/191 与我方一致且有 prose/漏立方错误）。 |
| `columns_required` | **保留概念，改为 AST 派生的 `required_inputs`** | 由宏展开后的 AST 收集 `ALLOWED_IDS` 引用得到（区分价格/量额基础列与 `BENCH_CLOSE`/`BENCH_OPEN`/`MKT`/`SMB`/`HML` 外源绑定键），解决 VT 36/36 漏 `vwap`、3/3 漏 `benchmark_close`、61 个多报的问题。不直接喂给 wrapper 做事后掩码，只用于**计算前外源绑定/输入齐全性预检**与 `inspect` 展示。 |
| `min_warmup_bars` | **保留概念，优先 AST 派生 + 契约策略标注** | 由宏展开 `lookback`（`lookback_slots`）给出基础 `lookback + 1`，并附 `warmup_policy`（如 `full_window` / `sma_state_init` / `filter_compact_min_valid_126`）说明非满窗初始化规则；不手填独立整数以免与公式漂移（我方 183/191 已与 VT 对齐，8 项差 1 bar 也能被自动解释）。 |
| `frequency` | **可选保留（单值）** | 固定 `"1d"`（GTJA191 日频）；不必用 VT 的无约束 `list[str]`，若整集日频也可放因子集级。 |
| `theme` | **可选保留（仅服务研究筛选展示）** | 11 类 Literal 标签（momentum/volume/volatility/...）可帮助 `skills/factor-selection` 按主题分组展示候选因子；对物化零影响。若首版 slim 追求极简，可省略或放因子集级映射。 |
| `universe` | **剔除 per-factor 字段（上提到因子集级已有契约）** | 我方是 A 股特定域，可交易股票域已由 `universe_rule_version`（在 `materialization_key` 中）与外源 `is_st`/上市状态输入共同确定；不需要 VT 的 7 市场 `equity_us/cn/hk/in/kr/crypto/futures` 列表。 |
| `notes` | **剔除自由文本，替换为结构化裁决字段（我方已有）** | 我方已有 `adjudication_group`（`unchanged`/`A`/`B`）与 `operator_semantics` 结构字段；VT `notes` 里混了关键语义说明（如 Alpha75 承认 benchmark 降级代理）和过期备注（见 `decay_horizon`），不适合做机器可读契约。若需保留说明，字段命名为 `adjudication_note` 并仅作展示。 |
| `nickname` | **剔除** | 展示昵称对物化与回测 provenance 均无作用，`factor_id` + `theme` 足够。 |
| `extras_required` | **剔除（并入 `required_inputs`）** | VT 用它给 `fund:...`/`val:...` 基本面外部列开侧门，引入第二套依赖列表并同步参与 post-mask；我方输入 schema 固定、无外源 `fund:` 动态列需求，单一 `required_inputs` 即可。 |
| `requires_sector` | **剔除** | 行业标签属于 AP 研究侧行业中性化预处理（map Q3 归 AP），且 VT 缺行业时 `ind_neutralize` 静默退化为全市场均值，不符合显式契约。 |
| `decay_horizon` | **剔除（死元数据，实证零计算消费）** | 全仓 `git grep decay_horizon agent/src` 证实它**从不参与任何因子计算或信号衰减**：只出现在 API 字段透传（`agent/src/api/alpha_routes.py:520`）、CLI 表格展示（`agent/src/factors/cli_handlers.py:212,330-332,1091`）与 schema 定义（`registry.py:108` 与 [L91](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L91) `MAX_DECAY_HORIZON = 512`）。多个 academic 文件 notes 残留旧上限说明 `"decay_horizon=60 due to registry schema cap (le=60); real signal horizon=252"`，与现 schema 上限常量也已不一致，进一步说明该字段缺乏机器维护与真实消费。前瞻收益持有期 `h` 本来就是 AP 研究标签参数，不应存进原值因子定义。 |

建议最小因子元数据 JSON（在现有 canonical JSON 之上补派生字段即可，不必另起存储）：

```json
{
  "factor_id": "Alpha149",
  "canonical_string": "...",
  "definition_hash": "...",
  "adjudication_group": "B",
  "required_inputs": ["CLOSE", "BENCH_CLOSE"],
  "external_input_binding_keys": ["BENCH_CLOSE"],
  "lookback": 251,
  "warmup_policy": "filter_compact_min_valid_126",
  "has_flags": {"DELTA": false, "SELF": false, "FILTER": true},
  "theme": "momentum"
}
```

---

## 3. 「应用」模式：借鉴与取舍

### 3(a) `Registry.compute` 管线能否套在我方 DSL 引擎上？

VT 管线源码：[registry.py#L318-L425](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L318-L425)（前置 `SkipAlpha` [L329-L336](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L329-L336)、异常包装 [L338-L350](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L338-L350)、事后 `notna()` 掩码与截断 [L358-L377](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L358-L377)、`_validate_output` [L405-L425](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L405-L425)）。

逐环评估（能否/应否包装我方 DSL）：

| 管线环节 | VT 行为 | 与我方契约的冲突 | 取舍结论 |
|---|---|---|---|
| 1. `columns_required` 缺失 → `raise SkipAlpha` | 单因子缺列抛 `SkipAlpha` 跳过该因子 | **与我方不可变快照固定 schema 冲突**：`materialization_key` 与快照分片固定 `factor_ids` 集合，若运行中静默跳过某因子，同一快照内会缺列或混入不同列集。且 VT `columns_required` 本身漏报率高（§1.3）。 | **不借 `SkipAlpha` 运行期跳因子机制**。改为物化**开始前一次性预检**：由 AST 派生的 `required_inputs` 检查 `external_input_binding`（如 `BENCH_CLOSE` 覆盖 `[75,149,181,182]`、`MKT/SMB/HML` 覆盖 `[30]`）是否绑定且列齐全；缺失则整个 run **显式失败**（`FactorCliError` / 非零退出码），不写半成品快照。 |
| 2. lazy import + 执行 `compute(panel)`，异常包 `RegistryError` | 每因子独立容错，失败因子在 `health()` 记 `failed` | 我方无 Python 模块可 import；`compute_factors` 批量在矩阵上求值。单因子求值异常应由物化流程明确报错中止（或记录失败原因后**整批不封板**，禁止「残缺快照冒充完整 191」）。 | **不借 per-alpha 异常隔离继续产残卷模式**；保留我方明确失败语义，错误详情结构化进 stderr 与错误 JSON（`error_kind` 沿用契约）。 |
| 3. 事后按 `columns_required` 当前 bar `notna()` 掩码 `result.where(mask)` | 声明列任一当期 NaN → 输出 NaN（但不管窗口内 NaN，且漏 `vwap`/benchmark） | 与我方**窗口满 `n` 非 NaN** + Kleene 条件 + `universe_mask` 契约冲突。叠加事后 mask 会把我方 `SMA` 或跨分支表达式在合法取值处误抹（或反过来掩盖算子窗口 NaN 不一致），造成双层 NaN 语义混杂。 | **不叠加 VT 式 post-mask**。沿用我方引擎内建 `universe_mask` 与算子满窗规则（这次对照证明我方 NaN 语义在停牌/除权场景更自洽、可预期）。 |
| 4. `result.iloc[:min_warmup_bars-1] = np.nan` 前缀截断 | 按手填 `min_warmup_bars` 抹掉前缀行 | 我方满窗算子天然在前 `n-1` 行输出 NaN，无需事后涂改；而 `SMA`/`FILTER` 若有刻意定义的早期有效输出，硬截断反而会删掉契约允许的有效值（如 Alpha149 我方 `min_valid=126` 对起的输出）。且事后截断会让 warmup 审计自证失效。 | **生产物化不做事后前缀涂改**。把 `min_warmup`/`lookback` 仅用于**离线审计断言的参考下界**（在未截断输出上验证）。 |
| 5. `_validate_output`：DataFrame 类型、shape 对齐 `close`、无 `±inf`、`nan_ratio <= 0.95` | 任一不过则抛 `RegistryError` | - `±inf` 检查有价值（我方算子内已 `_clean`，做最终落盘前兜底校验成本极低）；<br>- shape 校验应检查**完整目标张量形状 `(T_target, N_universe)`** 而非只看 `panel.get("close")`（VT 在缺 `close` 的 78 个因子上漏检 shape）；<br>- **`nan_ratio > 0.95` 硬报错不可取**：S2 实测把合法的 Alpha149 全行判死；反过来若某短窗口因子在非退化输入下 NaN 占 94% 也会原样封板（95% 是任意阈值，与股票池流动性、停牌率强相关）；<br>- 30-bar 小面板上 Alpha001 在我构造的 `O=H=L=C` 常量序列测试里同样触发 `nan_ratio=1.000` 被报错（实测证实 0.95 阈值对输入退化极度敏感）。 | **借「输出健全性检查与报告」思想，改写判定方式**（纯 numpy/polars 实现，约 30–50 行）：<br>① 硬断言仅保留「shape == 目标矩阵形状」与「`±inf` 数为 0」（违反即拒绝封板）；<br>② 逐因子统计 `nan_ratio`、`universe_mask` 内 `nan_ratio`、截面有效数 `< min_valid` 行占比、`first_finite_bar` 写进 **Run Manifest / `summary.json`** 并暴露给 `inspect`，超阈值只打 **warning 标记**（供研究侧决定是否使用），不因 `nan_ratio` 高而静默丢列或整批判死。 |

**语言/依赖裁决**：以上可借鉴部分全部用**纯 numpy（计算期 `engine.py`/`compute_factors` 输出校验）+ polars（物化 Parquet 读写统计）**实现。**不要把 `Registry.compute` 的 pandas DataFrame wrapper 直接包住我方 numpy 引擎**——我方 `qstock_factor` 当前刻意零 pandas 依赖（`ops.py` 纯 numpy `float64` 矩阵 + `FactorInputArrays` dataclass，[engine.py#L490](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/engine.py#L490)），套 pandas wrapper 会迫使每次物化做全市场 `(T, N)` numpy↔DataFrame 双份转换、引入 pandas 版本行为漂移（本次 VT 依赖 `pandas>=2,<3` 而 `.ewm`/`where_ternary` 行为对 NaN 语义敏感），纯属负收益。

### 3(b) 自定义/新因子入口：受限表达式接口（`Formula` schema + rank corr 查重） vs 我方 AST

VT `src/projects/expressions.py`（共 55 行：[expressions.py#L9-L55](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/projects/expressions.py#L9-L55)）：
- pydantic `Formula` 仅允许 `field ∈ {open, high, low, close, volume}`（5 选 1）、`operator ∈ {delta, ts_mean, ts_std, ts_rank, rank}`（5 选 1）、`window ∈ [1, 120]`、`scale ∈ (0, 10000]`。
- `compute` 算 `base(panel[field], window) * scale`；`similarity` 计算与已有公式序列的截面 rank 相关均值与 top-1 重合度并标 `same`；`materialize` 只保留整行非 NaN 的行。

取舍结论：
1. **不要借 `Formula` 文法与 `scale`**：它只有 `5 × 5 = 25` 种单算子形状（连两个子表达式的加减乘除、嵌套窗口、条件三元都表达不了），只是项目早期演示原型。我方 AST（[ast_parser.py#L40](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/domain/ast_parser.py#L40) `FIXED_ARITY` 29 个固定元数算子 + `REGRESI` 变参 + 三元/Kleene 逻辑 + 宏）表达力强几个数量级，且自带规范文本与哈希。
2. **`scale` 线性缩放不要进因子定义**：对原值物化而言乘常数只改变量纲、不改变截面排序，且与我方 `FORBIDDEN_MANIFEST_KEYS` 禁方向乘数的契约精神冲突（AP 做标准化/IC/中性化时会自行处理尺度）。
3. **可以借「截面 rank 相关查重」的思路，但放对位置、用对方法**：
   - VT 的 `similarity` 只看 mean rank corr + top-1 overlap，对**非线性单调变换但高度同源**（如 `log(v)` vs `v`、反向因子 vs 正向因子——Alpha8 `RANK(-x)` 与 `-RANK(x)` 正是强负相关）如果只标同向高相关会漏掉镜像重复。
   - 建议若新 slim Spec 后续支持自定义因子入库，**唯一入口是我方 `parse_formula` DSL 文本 → canonical → `definition_hash`（先做精确公式级查重，零计算成本）**；语法不同但数值高度相似的「近似重复」放到 **AP 研究环境 / 离线筛选脚本**里，基于已物化的快照因子值计算**截面 Spearman 相关绝对值的均值分布 + top-K 组合重合度**（双向正负都查），产出查重报告供人/HITL 审阅。
   - 这符合 map Q3 分工：「`qstock_factor` 只管原值物化，AP 专属研究统计」——**查重统计绝不能塞进 `materialize` 物化主链路，更不能在物化时静默拒绝或改写因子列**。

### 3(c) LLM / skill / MCP 工具门面：能否借鉴 `alpha_zoo_tool.py`？

VT `agent/src/tools/alpha_zoo_tool.py`（197 行）设计亮点（源码核验）：
- **单 `action` 分发** `list_alphas | get_alpha | health`（[alpha_zoo_tool.py#L104-L107](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L104-L107)），非法 action 返回结构化 `{"status": "error", "error": ...}` 而非抛栈。
- **元数据与源码体分离**：`_META_FIELDS_EXPOSED` 白名单（[L28](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L28)）只暴露摘要字段，`get_alpha` **刻意不返回 `.py` 源码全文**（`registry.get_source` 存在但未暴露给工具），避免撑爆 LLM context；只有需要细节时才显式请求对应字段。
- **分页与截断自描述**：`limit` 默认 50、上限 500，返回 `{total, returned, truncated, filters, items}`（[_action_list L69-L87](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L69-L87)），支持 zoo/theme/universe 过滤。
- **健康摘要有损容错**：`health` 返回 `{loaded, failed, errors: [{alpha_id, reason}]}`（`registry.py:309-316`），个别条目异常不拖垮整个 health 查询。
- **工具属性声明**：`is_readonly=True`、`repeatable=True`（[L192-L193](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L192-L193)），同一核心 `run_alpha_zoo(**kwargs)`（[L98](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L98)）同时被 CLI handler 与工具类复用（[L150](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L150)）。

**放到我方落点（严格遵守 ADR 0040 与 map Q4）**：

1. **落点首选：slim `qstock-factor` CLI（`inspect` 子命令扩展只读元数据模式） + `skills/factor-selection`**。
   - 我方 `skills/factor-selection`（[SKILL.md#L32](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/skills/factor-selection/SKILL.md#L32)、[L35-L36](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/skills/factor-selection/SKILL.md#L35-L36)）已有成熟模式：通过子进程调 `qstock-factor inspect --store-dir ...`，`inspect` **纯只读、零写、不建目录、不加写锁**，stdout 输出单行 JSON，退出码 `0` 成功 / `1`、`2` 错误。薄包装 `skills/factor-selection/scripts/factor_task.py` 纯 stdlib 做参数白名单/互斥/超时整组 killpg/JSON 透传（[SKILL.md#L157-L158](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/skills/factor-selection/SKILL.md#L157-L158)）。
   - 建议把 VT 门面中好用的部分融进 `inspect` 的**无 store 元数据模式 + 有 store 健康摘要**（保持 ADR 0040 四个扁平子命令拓扑，map Q4 砍掉 `research`/`apply` 后只剩 `materialize` + `inspect`）：
     - 无 `--store-dir`（或显式 `--formula-catalog`）时：返回因子定义目录 JSON——支持 `--factor-id` 过滤单条详情、`--theme`/`--limit`（带 `total/returned/truncated` 分页结构）与 `--health`（返回 `formula_set_hash, op_semantics_version, engine_version, op_lib_ast_sha256, factor_count, registry_self_check: "ok"` 及未通过项）。
     - 单条 `detail` 默认只回轻量元数据（`factor_id, lookback, required_inputs, has_flags, definition_hash`），**显式加 `--include-expr` 才返回完整 `canonical_string`**（对应 VT 默认不回源码体的防 context 膨胀思想，只是我方「源码体」换成规范表达式字符串，安全得多）。
     - 有 `--store-dir` 时：沿用现有 `inspect_store(store_dir, ...)`（[store/inspection.py#L43-L50](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/src/qstock_factor/store/inspection.py#L43-L50)）返回快照清单，并补充每个快照 manifest 中的实现指纹、`engine_version`、`op_semantics_version`、逐因子覆盖统计（`nan_ratio` 摘要、物化时间、`input_data_version`）。
     - 所有新增旗标与输出 schema **同步登记进独立契约快照 `docs/contracts/qstock-factor-contract.json`**（ADR 0040 第 5 条），并改 `skills/factor-selection` 白名单测试。
2. **CLI vs 只读 MCP 的边界（ADR 0040 明确回答）**：
   - ADR 0040 Decision 1 原文：**「不进 `qstock-scheduler` 子命令树，不新增 MCP 工具」**（[ADR 0040#L19](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/docs/adr/0040-factor-domain-fourth-package-and-boundary.md#L19)）；Decision 2 规定 `qstock_factor` 零 PG、不 import `qstock_mcp`，且 `qstock_cli` 与 `qstock_mcp` 不反向依赖 `qstock_factor`。
   - ADR 0040「Considered Options」第二条专门否决了「经 MCP 暴露因子计算/查询并写 `conclusions`」，理由是把全市场×全历史重计算与重型依赖放进受限只读 MCP 会话会污染 21 工具契约；同时留了一个有严格前提的口子：**「未来若确有跨域只读消费刚需再单独立项只读桥」**（[ADR 0040#L27-L31](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/docs/adr/0040-factor-domain-fourth-package-and-boundary.md#L27-L31)）。
   - 现实主环境约束：现役主 MCP server 是 `qstock_mcp`（PG 只读模型消费者，默认安装不含 `[factor]` extra，契约快照 `docs/contracts/qstock-external-contract.json` 锁定工具列表）。如果让 `qstock_mcp` import `qstock_factor` 做 `alpha_zoo` 式工具，会立刻撞上：① 违反 ADR 0040「`qstock_mcp` 不反向依赖 `qstock_factor`」；② 迫使默认 MCP 安装承担 `factor` extra 依赖或破坏静态导入门禁（`tests/infra/test_core_import_boundaries.py`）；③ 改变主 MCP 外部契约快照；④ `qstock_factor` 的 `<store_root>` 本地 Parquet 工件库与 `qstock_mcp` 的 PG DSN 会话生命周期完全不同。
   - **结论**：首版 slim Spec 下 **MCP 门面属于「不借鉴（暂不落地）」**——不是 VT 的 `alpha_zoo_tool` 设计不好，而是 ADR 0040 明确选择了独立 CLI + skill 子进程消费。LLM/skill 用 `alpha_zoo` 门面提供的便利（列目录、看详情、查 health）全部可以通过 `qstock-factor inspect` 子进程 100% 获得，且无需加载 pandas/pydantic 进 MCP 进程。只有当未来出现明确的跨域在线只读消费刚需时，才按 ADR 0040 预留条款**单独立项一个独立只读桥（独立 MCP server 或显式豁免的桥进程，带独立契约与独立 extra）**，绝不动主 `qstock_mcp`。
   - 另提醒：`origin/spec/459-factor-system` 上的 `skills/factor-selection/SKILL.md` 目前仍包含 `research`/`apply`、CNE5/LP 与 Holdout 解封护栏（如第 3、16、24、54-60 行），按 map Q4 新 slim Spec 必须同步收窄为「`inspect` 核查 → `materialize` 物化 → 引导 AP 隔离环境做研究」的流程，不照搬旧 skill 的研究/回测步骤。

---

## 4. 代码复用 vs 纯模式借鉴、明确不借鉴清单

### 4.1 MIT 许可合规前提

VT 仓库 LICENSE 为 MIT（[LICENSE](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/LICENSE)），允许复制、修改、合并、再许可，唯一条件是「在所有副本或实质部分中保留上述版权声明与许可声明」（并在衍生修改文件中注明修改是良好实践）。

本次调研结论为：**不整包引入、不加第二个 git submodule；下表 95% 以上属于「纯模式借鉴」，在我方纯 numpy/polars 栈内重写即可，不产生代码复制，因此不触发 MIT 源码粘贴义务（保留设计灵感说明即可）**。若 HITL 后续决定对小段纯函数做**直接代码移植**（例如参考 `reference_panel` 构造或某个小工具的实现细节），则在对应源文件头部同时附上 VT 的 MIT 版权声明 + 本仓库 LICENSE/NOTICE 归属说明与源文件 permalink（含 commit SHA），并在 PR 描述中标注。`qstock_factor` 不引入 pandas、pydantic、bottleneck（当前 `pyproject.toml` `factor` extra 只有 numpy/scipy/polars/pyarrow/jsonschema/openpyxl，[pyproject.toml#L21-L27](https://github.com/daanZao/q_stock_skills/blob/a95587a1d9e8479fe98cc8720227f90251f5ce4c/pyproject.toml#L21-L27)），因此即使借鉴设计也应保持这一轻依赖边界，不新加 pandas/pydantic。

### 4.2 「保存」借鉴清单表

| 借鉴项 | VT 精确路径与函数（permalink） | VT 依赖 | 移植到纯 polars 还是保留 pandas/numpy 的判断 | 我方落点与形态 | 复用级别 / MIT |
|---|---|---|---|---|---|
| **S1. 不执行代码即可枚举元数据 + 懒执行分离** | `registry.py` `_scan` [L216](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L216)、`load_alpha_meta_from_py` [L155](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L155)、`_load_module` [L380](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L380) | `ast`（stdlib）、`pydantic`、`importlib`、`pathlib` | **纯模式借鉴，零代码移植**；我方不需要 polars/pandas/pydantic，直接用 stdlib `json` + 已有 `jsonschema` | `qstock_factor/domain/formula_registry.py`：在 JSON 公式集上派生只读目录元数据（`list_catalog()` / `get_definition(factor_id)`），计算路径不变 | 纯模式借鉴 |
| **S2. 健康摘要 `{loaded, failed, errors}` 结构** | `registry.py` `health()` [L309](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L309) | Python dict（stdlib） | 不涉 DataFrame；用纯 Python dict/list | 用于 `qstock-factor inspect` 的注册表自检 health 块（报告 191 公式 canonical round-trip 通过率、哈希校验状态、非致命告警） | 纯模式借鉴（结构概念通用） |
| **S3. 算子/实现指纹与契约校验分离思想（修正 raw SHA 过敏）** | `audit.py` `audit_factors` [L58](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L58)、`operators_sha256` 校验 [L75-L77](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L75-L77)、`warmup_contracts.json` [L2874](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/warmup_contracts.json#L2874) | `hashlib`、`json`、`numpy`（`reference_panel` 用 pandas DataFrame） | **hash 与 JSON 契约部分纯模式借鉴**（stdlib `ast` + `hashlib`）；参考面板用我方**纯 numpy** 生成 `(T,N)` float64 数组（不调 pandas） | 新增 `qstock_factor` 内部纯函数模块（如 `domain/audit_fingerprint.py` 或并入 `constants.py`/`formula_registry.py` 工具函数）：`compute_op_lib_ast_sha256()`；版本三层模型（§2(b)） | 纯模式借鉴（刻意弃用 raw `sha256(source)`） |
| **S4. 确定性参考面板 warmup 审计 + findings 报告（修正截断自证）** | `audit.py` `reference_panel` [L15](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L15) 与 `audit_factors` [L81-L123](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/audit.py#L81-L123) | `numpy` + `pandas.DataFrame` | **用纯 numpy 重写**（生成固定 seed 的 `open/high/low/close/volume/amount` 矩阵喂 `FactorInputArrays`），不移植 pandas 代码；若复制 `reference_panel` 具体随机序列参数需带 MIT 头注 | 离线审计工具函数 / `tests/factor` 契约测试 + 可落盘的审计 JSON 报告（供 `inspect` 只读展示 `first_finite_bar`、前缀有限值违规数、`minimum_bars` 契约满足情况），跑未截断引擎输出 | 模式借鉴为主（若直接改写其参考面板代码则保留 MIT 头注） |
| **S5. `AlphaMeta` 最小子集思想（严格输入声明与 warmup 契约）** | `registry.py` `AlphaMeta` [L94-L110](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L94-L110) | `pydantic` | **不移植 pydantic 模型**；沿用 `jsonschema` + 我方 AST 派生函数（纯 Python set/AST 遍历） | 扩充 `gtja191_v1_canonical_formulas.json`（或派生视图）的 `required_inputs`、`lookback`、`warmup_policy`、`has_flags` 字段（§2(c)） | 纯模式借鉴 |

### 4.3 「应用」借鉴清单表

| 借鉴项 | VT 精确路径与函数（permalink） | VT 依赖 | 移植到纯 polars 还是保留 pandas/numpy 的判断 | 我方落点与形态 | 复用级别 / MIT |
|---|---|---|---|---|---|
| **A1. 输出 shape / `±inf` 硬校验 + 逐因子 `nan_ratio` 等覆盖统计报告（去掉 0.95 硬杀与 `SkipAlpha`）** | `registry.py` `_validate_output` [L405](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L405) 与 `Registry.compute` 管线 [L318-L378](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L318-L378) | `pandas.DataFrame`（`.shape`、`.notna()`、`.iloc`）、`numpy` | **纯 numpy 计算期校验 + polars 落盘写入**（`np.isinf(arr).any()`、`np.isnan(arr).mean()` 直接作用我方 `(T,N)` 矩阵）；**不保留 pandas** | 接入 `store/materialize` 封板前检查与 Run Manifest 统计写入；`inspect` 汇总展示（§3(a) 表格第 5 行） | 纯模式借鉴（~40 行纯 numpy 重写） |
| **A2. 计算前输入齐全性预检（用 AST 派生依赖替代 `SkipAlpha`）** | `registry.py` `compute` 前置检查 [L329-L336](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/registry.py#L329-L336) | 纯 Python 列表推导 + `SkipAlpha` 异常类 | 不涉 DataFrame；用纯 Python + 我方 AST 标识符收集 | 物化入口预检 `external_input_binding`（对 `BENCH_CLOSE`/`BENCH_OPEN`/`MKT`/`SMB`/`HML` 引用因子做显式绑定校验），失败抛契约错误拒绝开跑，不跳因子 | 纯模式借鉴 |
| **A3. 截面 rank 相关 + top-K 重合度的近似查重（研究侧 advisory）** | `projects/expressions.py` `similarity` [L25](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/projects/expressions.py#L25)（**不借**其 `Formula` [L9-L14](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/projects/expressions.py#L9-L14) 文法与 `scale`） | `pydantic`、pandas/numpy | 若后续实现，在 **AP 隔离 venv 内用 polars/numpy 写**（或直接用 AP 自带截面统计），不放进 `qstock_factor` 物化链；`Formula` pydantic 类完全不移植 | 自定义因子离线评审脚本 / AP 研究筛选步骤；先查 `definition_hash` 精确重，再算 Spearman 绝对相关与 top-K 重合，只出报告不阻断物化 | 纯思想借鉴（实现差异大，按自有 AP 桥规范重写） |
| **A4. 单 `action` 分发 + 白名单摘要字段 + 分页 `truncated` + `health` 门面包** | `tools/alpha_zoo_tool.py` `run_alpha_zoo` [L98](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L98)、`action` 分发 [L104-L107](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L104-L107)、`_META_FIELDS_EXPOSED` [L28](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L28)、`AlphaZooTool` [L150](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/tools/alpha_zoo_tool.py#L150) | `src.agent.tools.BaseTool`、`src.tools.tool_errors`（VT 内部 agent 框架）、`logging` | **纯 stdlib + 我方现有 CLI/JSON 风格重写**（argparse + dict + `json.dumps` 单行输出；不移植 `BaseTool`、不引 pydantic）；无 DataFrame 参与（查的是 JSON 元数据） | `qstock-factor inspect` 增加目录/详情/health 只读查询参数 + `skills/factor-selection` 子进程调用白名单同步 + `docs/contracts/qstock-factor-contract.json` 同步（§3(c)） | 纯模式借鉴（接口结构借鉴，代码按我方 `cli.py` 规范写） |

### 4.4 明确「不借鉴」清单（含证据与理由）

| # | 不借鉴项 | VT 位置 / 实证 | 不借鉴理由（与我方契约/地图边界冲突点） |
|---|---|---|---|
| 1 | **每因子手写 `.py` + `__alpha_meta__` 插件执行与 `importlib` 懒加载** | `registry.py` `_load_module`（L380-L400）；Alpha166 漏 `**3`、Alpha181 代码与 latex 冲突 | 自由 Python 代码无静态前视保证、无公式-展示强绑定；带来 `sys.modules` cache_key 碰撞规避（L388-L400）等无谓复杂度。我方声明式 AST + JSON 在正确性、安全性、provenance 上全面占优。 |
| 2 | **自由 `.py` 模式下不做负 `.shift` 静态拦截的 purity 测试** | `agent/tests/factors/test_alpha_purity.py`（`_FORBIDDEN_NAMES` L49，无 `shift` 检查） | 对自定义/LLM 因子不能防 `shift(-k)` 前视。保留我方 DSL 无 `.shift` 语法 + 正整数窗口解析校验 + `ops.delay` `n>=0` 双重防线。 |
| 3 | **原始文件字节/文本 `sha256` 做算子与公式版本/provenance 阻断** | `audit.py:76,93`；`provenance.py` `_audit_inputs` [L106-L135](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/research_lab/provenance.py#L106-L135) | 实测改一行注释 191/191 `source_sha256` 全变，并触发 `"Recorded audit definitions differ"` 阻断历史记录。改用 `definition_hash`（公式规范式）+ `ast.dump(..., include_attributes=False)` 实现指纹。 |
| 4 | **`audit_factors` 在 wrapper 截断后输出上做 warmup 断言** | `audit.py:99-103` 调 `registry.compute` 后查 `finite[:min_bars-1]` | 截断自证循环：190/191 `first_observed_bar == minimum_bars` 只是 wrapper 刚抹完的镜像，早期前视/短窗漏出会被掩盖。必须查未截断原始输出。 |
| 5 | **`SkipAlpha` 运行期静默缺列跳过 + 残缺快照容忍** | `registry.py:329-336` | 破坏我方不可变快照固定 `factor_ids` 集合与 `materialization_key` 语义；且 VT `columns_required` 漏报（36 漏 vwap、3 漏 benchmark）。改为开跑前显式预检失败即停。 |
| 6 | **`result.where(AND inputs.notna())` 事后当前 bar 掩码 + 事后 `min_warmup` 前缀涂改** | `registry.py:358-377` | 与我方满窗 NaN / Kleene 条件 / `SMA`/`FILTER` 特化初始化契约混杂，且导致审计自证。保持我方引擎内算子层 NaN 规则。 |
| 7 | **`nan_ratio <= 0.95` 任意阈值硬报错** | `registry.py:422-424` | S2 实测把合法 Alpha149（`nan_ratio=1.000`）整体判死，而 94.9% NaN 反而封板；阈值与股票池/停牌状态强耦合。改为硬查 shape/±inf + 逐因子 NaN 统计透明记录与告警。 |
| 8 | **`vwap()` 单位硬编码 + 分母 `+1` 股 + 非 CN 用 OHLC4 冒充 VWAP + `panel["vwap"]` 直通** | `base.py` `vwap` [L484-L518](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L484-L518) | 喂我方万元/股单位结果小 1000 倍（0.02 vs 20）；`volume=0` 时 `+1` 产生伪价格；OHLC4 不是 VWAP。我方 `compute_vwap_raw`（`amount*10000/volume`，vol<=0 或停牌 NaN）精确唯一。 |
| 9 | **`safe_div` 的 `eps=1e-12` 分母扰动** | `base.py` `safe_div` [L469](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L469)（99/191 调用） | `b=1e-13` 时把 `1e13` 扭曲成 `9.09e11`（10% 误差）。我方精确 `b != 0` 除法、除零 NaN 更正确。 |
| 10 | **`signed_power` 替代实幂** | `base.py` `signed_power` [L416](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L416) | `(-4)^2 = -16` 连整数平方符号都反（仅适合刻意要 `sign(x)|x|^p` 的场景，不等同 `^` 幂运算）。保留我方 `pow_real`。 |
| 11 | **`benchmark_close` 缺失时静默用当日横截面股票均价代理指数（含 Alpha75 无视基准输入）** | `base.py` `benchmark_close` [L724](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L724)；`alpha_075.py:51` | 静默改变因子含义且导致用户以为用了指数实际用了股票池均价（违反 `CONTEXT.md` 禁隐式默认基准）。我方外源绑定显式化，缺失显式报错或 NaN。 |
| 12 | **pandas `.ewm(adjust=False)` 跨缺口保留旧 state 输出 + 重归一化** | 33/191 文件 `.ewm(` 调用 | 缺口 bar 输出过期 state 充当新观测（微测 `[1,1.25,1.25,2.096,3.572]` vs 我方 `[1,1.25,NaN,1.9375,3.453]`）。保留我方 `ops.sma` 显式状态规则。 |
| 13 | **三元条件对 NaN 各写各的（`np.where` 当真分支、`.where` 当假分支、`where_ternary` 因 float NaN→bool 当真的分支）** | `base.py` `where_ternary` [L641-L666](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L641-L666)；6 处 `np.where`、36 处 `.where` | 同一 NaN 条件三种实现三种输出。保留我方 Kleene `ternary`（cond NaN → NaN，未选中分支不污染）。 |
| 14 | **常量窗口相关 `fillna(0.0)` 局部补丁与 4 处 `observed_over` 手工 reach 补丁** | `alpha_064.py:56` `fillna(0.0)`；`observed_over` 用于 Alpha 56/101/123/154 | 把未定义相关强行解释成「无共动 0」并在特定公式特判，破坏跨因子一致性与原式语义；导致 Alpha64 多出 6049 个伪有限单元。 |
| 15 | **`decay_horizon`、`nickname`、`extras_required`、`requires_sector`、多市场 `universe` 等冗余/死元数据字段** | `registry.py:99-110`；`decay_horizon` 全仓零计算消费 | 对「191 原值物化 + AP 研究」非最小必要，部分已腐化（`decay_horizon` 残留旧 cap=60 注释）。只留 §2(c) 最小子集。 |
| 16 | **`projects/expressions.py` 5×5 玩具 `Formula` 文法与 `scale` 乘数** | `expressions.py` `Formula` [L9-L14](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/projects/expressions.py#L9-L14)、`compute` L16 | 表达力极低（25 种模板）且 `scale` 给原值加无意义缩放，查重也不含负向镜像。用我方 AST DSL + `definition_hash` + 研究侧 Spearman/top-K 查重。 |
| 17 | **把 `alpha_zoo_tool` 作为新 MCP 工具挂进主 `qstock_mcp`，或让 `qstock_mcp` import `qstock_factor`** | `alpha_zoo_tool.py` 继承 `src.agent.tools.BaseTool` | 直接违反 ADR 0040 Decision 1/2 与「Considered Options」第二条，冲击主 MCP 21 工具契约快照、默认安装依赖边界与四包静态门禁。未来跨域只读刚需须按 ADR 0040 单独立项独立只读桥。 |
| 18 | **全栈回测/撮合/仓位/LP/绩效报告/研究引擎模块（`backtest*`、risk、matching 等）以及 `ts_slope`/`ind_neutralize` 等预处理算子混入 191 原值 DSL** | VT 全仓回测栈（本票与 map Q4 明确不引入）；`base.py` `ind_neutralize` [L603](https://github.com/daanZao/Vibe-Trading/blob/30accc2bdba99a27b91a76a8223b1df18f91ae41/agent/src/factors/base.py#L603) | map Q3/Q4 已定：研究与回测/统计/分位数全部归 AP（隔离 venv，`qmain` submodule），`qstock_factor` 只做 191 原值物化与不可变快照；`ind_neutralize` 缺列静默退化全市场均值也不符合显式契约。 |

---

## 5. 对 map #488 Q1 新 slim Spec 蓝图的直接输入建议

以下条目可直接拆进新 slim Spec 的任务票（本研究不写产品代码、不替 HITL 拍板未决选择）：

1. **保留并从 `origin/spec/459-factor-system`（`a95587a...`）cherry-pick 的资产**（按 map Q5 另起分支，不合 PR #487）：
   - `src/qstock_factor/domain/`：`ast_parser.py`、`ops.py`、`engine.py`（裁剪 `SELF` 外部编排中仅服务旧 apply/report 的部分需小心，注意 Alpha143 是 `SELF`、Alpha149 是 `FILTER`，GTJA191 191 原值本身依赖这两套机制——**`SELF` 递推与 `_regbeta_filter` 必须保留在 191 物化内**！）、`price_scale.py`、`formula_registry.py`、`contracts.py`（保留公式/输入/manifest 哈希与禁 `direction` 校验，按 Q4 剔除 Holdout/report191 gates 相关 invariant 时同步改 schema）、`resources.py` + `data/` 公式 JSON。
   - `src/qstock_factor/store/`：输入快照读取、不可变 Parquet 快照写入、`manifests.py`/`snapshots.py`/`inspection.py`（剔除 Holdout 账本、`research`/`apply` 报告与 LP 字段）；`cli.py` 仅保留 `materialize` 与 `inspect` 两子命令，同步精简 `pyproject.toml` 和 `docs/contracts/qstock-factor-contract.json`。
   - 边界纪律保持不变：`qstock_factor` 零 PG、零上游、不 import `qstock_cli`/`qstock_mcp`/`qstock_core`、零 pandas、零 pydantic；`<store_root>` 在 git 工作区外；四包静态门禁 `tests/infra/test_core_import_boundaries.py` 同步更新 `factor` extra 与脚本断言；测试走 `tests/factor` 禁 PG 禁网规则（或按新 slim Spec 的测试库约定）。
   - **不可误砍提醒**：本次对照证实 Alpha149 的 `FILTER` compact 规则与 27 个 `DELTA` 因子的 as-of 价格尺度是**我方相对 VT 更稳健的核心能力**（S2 下 VT Alpha149 全 NaN 失败而我方正常产出，`lag0_close` 误差 2.22e-16），裁剪旧 spec 时绝不能顺手删掉 `_regbeta_filter`、递归 `SELF`（Alpha143 在用）或 `price_scale.py`。

2. **本次建议新增的少量增强（量小、可独立成 task）**：
   - **T-meta**：`inspect` 无 store 元数据目录/详情/health 只读模式（含 `--factor-id`、`--theme`、`--limit`/`truncated` 分页、`--include-expr` 按需展开规范式）+ `required_inputs`/`lookback`/`has_flags`/`warmup_policy` 从 AST 派生的函数与 JSON Schema/契约快照更新 + `skills/factor-selection` 收窄适配（走 `factor_task.py` 子进程）。
   - **T-fingerprint**：`op_lib_ast_sha256`（AST 规范化哈希，覆盖 `ops.py`/`engine.py`/`price_scale.py`）写入 Run Manifest 与快照 `manifest.json` provenance 块及 `inspect` 输出，附「纯注释改动不改变指纹、AST 改动改变指纹」单元测试。
   - **T-validate/audit**：封板前 shape + `±inf` 硬校验与逐因子 NaN 覆盖/`first_finite_bar` 统计入 Run Manifest；用未截断原始引擎输出做 warmup 契约自检函数（明确 `SMA`/`FILTER` 策略规则），挂入 `tests/factor` 回归而非检查 wrapper 截断后结果。

3. **留给 HITL 在新 slim Spec 拍板的 4 个决策点**（事实已查明，不静默选边）：
   - **D1 `op_lib_ast_sha256` 是否进 `materialization_key`**：推荐通过扩展 `engine_version` 值（如 `<label>+<ast_sha16>`）间接进入（最小改动且防「改了代码忘 bump 版本号导致同 key 不同值」）；备选只记 manifest 不进 key（省重物化风险，但依赖人工 bump 纪律）。
   - **D2 `RANK` 的 `min_valid=30` 是否保持现状**：建议 **保持 `ops_v1` 不动**（这是已裁决的 A 股全市场契约，全市场 5000+ 股票几乎不触发；本次 S1 触发主因是合成池只有 40 只票），只在 `inspect` 元数据与文档中显式披露「截面有效数 <30 整行 NaN」，并告知用户小股票池回测时注意。若改它会推翻 `op_semantics_version`。
   - **D3 首版 slim 是否开放用户/LLM 自定义新因子入库**：建议首版**非目标**（只物化内置 GTJA191 原值，`FormulaRegistry` 保持现有 191 严格校验），但目录元数据接口预留通用 schema；待首版收口后再单开「声明式 JSON 自定义因子集 + `definition_hash` + 研究侧查重」票，**任何时候都不开放 `.py` 插件**。
   - **D4 跨实现因子映射注记**：若未来研究对比 VT/Alpha101 等外部库同名公式，须在研究手册记录 3 类非 bug 差异——Alpha154 原值符号约定相反（`{0,1}` vs `{-1,0}`，方向归 AP）、Alpha8 `RANK` 内/外乘 `-1` 只差行常数、跨库移植含极值位置公式时 `ts_argmax`（窗起点下标）与 `HIGHDAY`（距今日 lag）坐标原点不同。
