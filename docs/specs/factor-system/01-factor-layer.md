# 主 Spec 蓝本（全文附件）01：因子层契约（因子定义库 + 因子值库）

## 3. 因子层契约（因子定义库 + 因子值库）

### 3.1 `formula_version`、`ops_v1` 与冻结工件

- `formula_version = "gtja191_v1"`、`op_semantics_version = "ops_v1"`。
- **`formula_set_hash = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"`**。
- 本蓝本附带两份自足冻结文件（实施票 T1 复制进 `src/qstock_factor` 包数据并纳入 `package-data`）：
  1. `gtja191_v1_formula_set_payload.json`：#402 `formula_set_hash_payload` 逐字副本，含 10 键 `schema`（固定 schema 字符串）、`op_semantics_version`、`factor_definitions_order`、`factor_definitions`（191 个 `{factor_id, definition_hash}`，数字编号 1..191 顺序）、`operator_semantics`（`ops_v1` 机器可读算子语义表）、`operator_config`、`recursion_config`、`builtin_series`、`macro_definitions`、`external_interface_semantics`。对其做 canonical JSON（`ensure_ascii=False, sort_keys=True, separators=(',',':')`）UTF-8 SHA256 已实测精确等于 `formula_set_hash`。
  2. `gtja191_v1_canonical_formulas.json`：全部 191 条 `{factor_id, num, adjudication_group, canonical_string, definition_hash}`（由 #402 JSON `factors` 提取，逐条 `sha256(utf8(canonical_string)) == definition_hash` 已断言全过）。
- 上游固定一手出处（永久 commit）：#402 分支 `research/402-alpha191-formula-decision` commit [`1e8eb25af7d09321bed2c12060ca9bcab53fad3e`](https://github.com/daanZao/q_stock_skills/commit/1e8eb25af7d09321bed2c12060ca9bcab53fad3e)（报告 `.md`、机读 `.json`/`.csv` 与 stdlib 验证器 `docs/research/verify_alpha191_decision_402.py`）。#402 JSON 文件字节 SHA256 = `sha256:224ab6745702a149cd6285c896d821d32877994127b2852e979a62117ea44830`。
- **勘误构成**：191 条 = **145 条不改字** + **A 类 34 条明确/高概率规范修正**（23 已证实 + 11 高概率）+ **B 类 12 个唯一因子 / 11 组裁决**。与 BigQuant wiki 的非循环纯排版对拍精确 148/191 一致（wiki 照抄 PDF 笔误，不作真值）；外部开源库存在方向反号/算子错误，**单测禁止拿开源库输出当真值**。
  - A 类 34 个因子号（全部采纳 #402 规范修正式）：`Alpha3, 7, 10, 11, 17, 19, 21, 22, 23, 28, 36, 41, 52, 59, 60, 64, 69, 78, 91, 108, 111, 116, 119, 121, 127, 131, 147, 154, 157, 162, 164, 180, 182, 188`（规范式全文见 `gtja191_v1_canonical_formulas.json` 与 #402 §3）。
  - B 类 11 组终裁（#402 §4）：B1 Alpha30=`O1`（`REGRESI` 可变参 `O1`，规范式 `WMA(REGRESI(CLOSE/DELAY(CLOSE,1)-1,MKT,SMB,HML,60)^2,20)`）、B2 Alpha54=`W5`（`STD` 补窗 5）、B3 Alpha143=`E1`（上涨日乘毛收益 `CLOSE/DELAY(CLOSE,1)`，禁字面 `r*SELF`）、B4 Alpha146=`E1`（分母 `SMA(dev^2,60,1)` 同窗 60, m=1）、B5 Alpha149=`C1`（DSL 字符串保持 PDF 原式，`FILTER` 走 `operator_config.FILTER` compact）、B6 Alpha159=`E`（**第三项** `*6*24` 修 `*6*12` 使三项系数为 `12*24 : 6*24 : 6*12 = 4:2:1`）、B7+B11 Alpha165/183=`R1`（窗口 N=48/24 补参、分子整体归一）、B8 Alpha166=`S`（按系数指纹重构 `-SKEW`）、B9 Alpha173=`L`（保留 `-2` 与 `LOG(CLOSE)`）、B10 Alpha181=`L`（补 `,20` 不加 ABS，披露分母立方和 D<0 时截面方向整体翻转）、B12 Alpha190=`L`（保留 `COUNT(...,20)-1`，修正 `DELAY(CLOSE,1)` 与两处 `SUMIF` 平方基，`LOG` 非正置 NaN）。
- **字面公式特性披露（不改 AST，报告旁注）**：Alpha181 分母立方和可能为负致整体方向翻转；Alpha173 `LOG(CLOSE)` 含价格水平项与非正 NaN；Alpha30 个股腿是 `CLOSE/DELAY(CLOSE,1)-1`（相邻交易日 qfq 比值，含除权尺度残余且满 60 槽窗口受停牌 NaN 影响），而 `MKT` 按 FF 标准减了 `RF`（日频 RF 小，主要进截距）；Alpha75 分母 `COUNT(BENCH_CLOSE < BENCH_OPEN, 50)` 可为 0（按 G-NAN 置 NaN）；Alpha143 长期只连乘毛收益右偏至约 `1e12`–`1e15`（#413 实测有限值最大 `4.61e15`，0 锁死）。

### 3.2 `ops_v1` 算子语义全集（冻结；改动任一项须升 `formula_version`）

| G 项 / 算子 | 冻结语义（实现唯一准绳） |
|---|---|
| `G-RANK`：`RANK(x)` | 截面 `average_rank / N_valid ∈ (0,1]`；平局取平均名次 `average`；`NaN` 不进 `N_valid` 分母且自身保持 `NaN`；`N_valid < 30` 整截面输出 `NaN`。**锁定分母 `N_valid`**：本版本不引入整数名次 `int` RANK 开关（#413：各自 `N_valid` 下 8 个 SV_PRES 偏离尺度不变性、32 个 C19/D13 敏感，`Alpha108/115` 整数 `RANK^RANK` float64 幂溢出至 0 天达 250 截面）。 |
| `G-TSRANK`：`TSRANK(x, n)` | 窗口内最后有效位置的 `rank_last / n ∈ (0,1]`，平局 `average`；窗口满 `n` 个非 NaN 槽位才输出，否则 `NaN`（不短路 MIN/MAX 支路）。 |
| `G-MINMAX`：`MAX`/`MIN`/`TSMAX`/`TSMIN` | 规范 AST 中滚动窗口统一写 `TSMAX`/`TSMIN`。导入归一：PDF `MAX/MIN(非常数序列, 整数常数 k>=2)` 归一滚动窗口；`MAX(x,0)`/`MAX(0,x)` 与序列二元仍取逐元素极值。 |
| `G-POW`：`^`（右结合） | 实数幂 `pow`（非 XOR、非 `signedpower`）：`base > 0` 任意实指数；`base = 0` 仅 `exp > 0` 输出 0；`base < 0` 仅整数指数；其余与非有限结果一律置 `NaN`（防 `1e200` 级溢出）。幂优先级最高且右结合（`a^b^c = a^(b^c)`）。 |
| `G-SMA`：`SMA(A, n, m)` | 同点递推 `α = m/n`、`Y_t = α·A_t + (1−α)·Y_{t−1}`；首有效值种子 `Y_0 = A_0` 且首值即输出（不屏蔽 `n−1`）；输入 `A_t` 为 `NaN` 时**内部状态冻结、当日输出 `NaN`**（下一非 NaN 日接着冻结前状态递推）。全局结构预热 `L_max=252` 不变。 |
| `G-WMA`：`WMA(A, n)` | 几何权重 `w_i = 0.9^i`（今天 `i=0`）归一化除以权重和（`Σ_{i=0}^{n-1} 0.9^i`），满 `n` 非 NaN 窗才输出。 |
| `G-DECAY`：`DECAYLINEAR(A, d)` | 当期权重 `d`、最老权重 `1`（线性递减），除以权重和 `d(d+1)/2` 归一；满 `d` 非 NaN 窗。 |
| `G-REGR`：`REGBETA` / `REGRESI` | 第 1 参 `y`、第 2 参 `x`（或多自变量 `REGRESI(Y, X1..Xk, n)`，末参恒为窗口 `n`）；含截距 OLS 用 `numpy.linalg.lstsq`（SVD），NaN 成对掩码，常规要求窗口满 `n` 配对样本。`REGBETA` 返回斜率（`x` 零方差输出 `NaN`），2 参省略 `n` 仅在导入兼容时补第 3 参并在规范 AST 显式带 `n`（裸 `SEQUENCE` 由第 3 参 `n` 绑定 `SEQUENCE(n)`）；`REGRESI` 返回**窗口末端 `t` 当期残差标量** `e_t = y_t − (α̂ + Σ β̂_j x_{j,t})`（不是 n 维残差向量）。 |
| `G-HLDAY`：`HIGHDAY` / `LOWDAY` | 返回距今天数 **0 起间隔**（`0` = 今天，`1` = 前一交易日…）；并列极值取**最近**那次；`LOWDAY` 取最小值出现间隔；满 `n` 窗。 |
| `G-SUMAC`：`SUMAC(A, n)` | 恒等 `SUM(A, n)`；省略窗口导入时补 `N` 并规范为 `SUM(A, N)`。 |
| `G-SELF`：`SELF`（仅 Alpha143） | `SELF_0 = 1.0`、`anchor_date = "2010-12-22"`（`recursion.anchor_date`），按市场交易日历 `sequential_daily` 顺序物化；停牌日延续上一有效状态（不递乘）；上市晚于锚点的股票在各自首个有效计算日以 `1.0` 初始化（`per_stock_first_valid_init = 1.0`）；`suspension_policy = "carry_last_valid_state"`。规范式用 B3 `E1` 毛收益乘子。 |
| `G-DDOF`：`STD` / `COVIANCE` | 样本标准差/协方差统一 `ddof = 1`（协方差分母 `n−1`）；样本不足（`< n` 或 `< 2`）输出 `NaN`。 |
| `G-CORR0` 与 `CORR`/`COVIANCE` 满窗消歧 | **`CORR(A,B,n)` 与 `COVIANCE(A,B,n)` 按交易日历固定 `n` 个连续日历槽位计算，槽内成对非 NaN 计数必须 `cnt == n` 才输出，否则输出 `NaN`**（此条消歧 #415/#409 发现的英文短句「on n pairwise non-NaN observations」歧义，与 #402 G-NAN 满窗规则及原型 `(cnt == n)` 实现一致）；`CORR` 任一序列窗口方差为 0 时输出 `NaN`，**严禁填 0** 伪造零相关。 |
| `G-NAN` 缺失与定义域 | 按交易日历固定 `n` 槽位满窗（**仅有已拍板两例外**：`SMA` 状态规则与 A149 `FILTER` 的 `min_valid` compact 抽取）。除零、`LOG(x<=0)`、负开方（实数域非整数幂）、定义域外幂与 `±inf` 一律置 `NaN`；严禁截面填 0；停牌日不进截面、不 LOCF。`COUNT(cond, n)` 按 `cond == True` **真值**计数（满 `n` 非 NaN 条件槽；条件为 `NaN` 时窗口不完整置 NaN，按 G-NAN 处理）；`SUMIF(A, n, cond)` 参数序固定 `(A, n, cond)`，按 `cond` 真值做**非破坏性掩码求和**（只对条件为 True 的槽位值求和，条件 False 贡献 0 而非把 A 改写成删行压缩序列，满 `n` 窗输出）。 |
| `G-BOOL` 三值逻辑与 AST | Kleene 三值逻辑：`cond = NaN` 时三元 `cond ? T : F` 输出 `NaN`；严禁用数值式 `cond*T + (1-cond)*F` 代替三元（须安全掩码后选择，避免被未选中分支 `NaN/inf` 污染）；`True→1, False→0`（如 Alpha154 比较结果）。`&`、`\|\|` 按 Kleene 三值真值表。自建递归下降 AST 解析器，**严禁 Python `eval`/`exec`**。运算符优先级由低到高：`?:` < `\|\|` < `&` < `==`（含 `!=` 规范解析）< `<`/`<=`/`>`/`>=` 等比较 < `+ -` < `* /` < 一元正负 < `^`（`^` 右结合，一元负号与幂结合顺序以 #402 `verify_alpha191_decision_402.py` 解析器为唯一参考实现并做 AST roundtrip 191/191 全等断言）。 |
| `G-FILTER`（仅 Alpha149） | `operator_config.FILTER` 固定：`{"mode":"compact","max_samples":252,"min_valid":126,"history_start":"2010-12-22","selection":"most_recent_up_to_max_samples_valid_pairs","pairwise_nan_mask":true,"regbeta_min_periods_override":126,"ols_intercept":true,"solver":"numpy.linalg.lstsq_svd"}`。从历史起点顺序扫描：按 `cond` 为 True 的条件抽取成对 `(y, x)` 非 NaN 样本（绝不填 `(0,0)`），对当前样本集按 `most_recent_up_to_max_samples_valid_pairs` 取最近至多 252 对，`regbeta_min_periods_override = 126`：累计有效对 `<126` 输出 NaN，满 126 后输出 `REGBETA` 且**此后累计有效对数单调不减、绝不因窗口滑过早期样本回落到 NaN**（最多取最近 252 对子集回归，样本数 ≥126 恒成立）。 |
| `G-MISC-OK` 其余基础算子 | `DELAY(x,n)`（前推 n 个市场交易日槽）、`DELTA(x,n)=x−DELAY(x,n)`、`SIGN(x)`（表 15 分段：正 1、负 −1、零 0、NaN→NaN）、`SUM`、`MEAN`、`COUNT`、`SUMIF`、`PROD`、`SEQUENCE(n)`（`1..n` 等差序列，供截面/时序回归自变量）、`ABS`、`LOG`（自然对数）、`SQRT` 等基础算术按冻结 `operator_semantics` 表实现；实现完成后对 `operator_semantics` 中每个键写逐算子契约测试，覆盖率 100%。 |

- **内置序列（`builtin_series`，已进 `formula_set_hash`）**：`OPEN/HIGH/LOW/CLOSE`（`scale: qfq_price`，尺度政策 **`input_base_400_v1`**，详见 §3.4）、`VWAP`（`qfq_price`）、`VOLUME`（`raw_shares`，股，原始口径不乘复权因子）、`AMOUNT`（`raw_wan_yuan`，万元，原始口径）、`RET`（`close_qfq / preclose_qfq − 1`，用除权参考前收口径；**注意**：内置 `RET` 不等同于公式显式写的 `CLOSE/DELAY(CLOSE,1)-1` 字面相邻槽比值，两者在除息日差异是 #400/#402 明确保留的语义，禁止把 `RET` 偷换成 `CLOSE/DELAY(CLOSE,1)-1`）。
- **宏定义（规范 AST 保留宏节点名，定义进哈希）**：`DTM = OPEN<=DELAY(OPEN,1)?0:MAX(HIGH-OPEN,OPEN-DELAY(OPEN,1))`；`DBM = OPEN>=DELAY(OPEN,1)?0:MAX(OPEN-LOW,OPEN-DELAY(OPEN,1))`；`TR = MAX(MAX(HIGH-LOW,ABS(HIGH-DELAY(CLOSE,1))),ABS(LOW-DELAY(CLOSE,1)))`；`HD = HIGH-DELAY(HIGH,1)`；`LD = DELAY(LOW,1)-LOW`。计算 `L_max` 与展开布尔时间线时宏须展开计入回看窗。
- **C 类外源槽位（接口签名与缺失铁律）**：`BENCH_CLOSE`（基准日收盘点位）、`BENCH_OPEN`（基准日开盘点位）按 `trade_date` 广播到个股网格，只出现在 `Alpha75, Alpha149, Alpha181, Alpha182`（**Alpha190 不含基准列**，原拼写 `BANCHMARKINDEXCLOSE/OPEN` 仅作导入别名）；`MKT/SMB/HML` 为**小数日收益**（如 `0.012` = 1.2%），只注入 `Alpha30`（表 15 `MKE→MKT`）；`SELF` 仅 `{143}`，`FILTER` 仅 `{149}`。外源数据缺失/未接入时对应因子输出 `NaN` 并在快照 `manifest.json` 标覆盖率和不可用段，**严禁填 0**。

### 3.3 哈希、规范化与升版治理

1. `definition_hash = "sha256:" + sha256(utf8(canonical_string))`。`canonical_string` 由 `canonical_expr` AST 经确定性序列化器输出：统一规范算子/变量名（`TSMAX/TSMIN` 显式化、`SMEAN→SMA`、`MA→MEAN`、`DELAT→DELTA`、`VOL→VOLUME`、`MKE→MKT`、`BANCHMARKINDEXCLOSE/OPEN→BENCH_CLOSE/BENCH_OPEN`）；`=`→`==`、`OR`/`&&`→`||`/`&`、全角与 MATLAB `./`/`.*` 归一；整数不带 `.0`、浮点用 Python `repr` 最短往返十进制；只按优先级与结合性输出必要括号。**不做代数交换/结合重排**（`A+B` 不改 `B+A`），保留 `RET` 与宏节点名不内联展开（定义进 `formula_set_hash_payload`）。
2. `formula_set_hash` = 对 `formula_set_hash_payload`（10 键，见 §3.1）做 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(',',':'))` UTF-8 SHA256。载荷**不含**时间戳、行情 `input_data_version`、Universe 选择或残差模式。注册表强制 `formula_version ↔ formula_set_hash` 不可变一一映射：同标签不同哈希拒绝注册或加载。
3. **必须递增 `formula_version` 的变更**：任一规范式 AST、`operator_config`（含 A149 FILTER 参数）、全局算子语义、宏/内置序列定义、外源接口槽位语义、`SELF` 初值/锚点/顺序契约，以及**首次物化后**改变 `ff_spec_version`（FF 经济构建规格）或已冻结基准标的身份（`bench_index_code` 在 Alpha 公式外源语义中的身份替换，按 #402 §5.4/#404 §4.4 执行）。字面原版对比只能另建独立命名集合（如 `gtja191_legacy_literal_v1`），不混入 `gtja191_v1` 或 `report191`。
4. **不递增 `formula_version` 的变更**：同定义下行情重抓/除权事件重锚/输入快照水位前进 → 更新 Run Manifest 的 `input_data_version` 与产生新 `materialization_key` 的新因子值快照；`residual_scale_mode`、缩尾、截面门槛、`T`/`K_max` 等研究派生参数变化 → 改 `research_config_hash` 与 Run/研究报告，不动 `formula_version` 和 `formula_set_hash`（也不改变原始因子值列，故原因子值快照可复用——残差在 `research/apply` 层算，不入因子值库）。

### 3.4 价格尺度（`input_base_400_v1`）、`m_t`、VWAP、`RET` 与 Universe/行业

1. **`m_t` 定义与来源**：`m_t` 为把当日未复权 raw 价格折算到目标 qfq 尺度的乘数（#400 写 `m_t = foreAdjustFactor(t)`，等价 `close_qfq/close_raw`）。因子输入快照允许两种已批准来源之一，须在快照 `manifest.json` 记录 `m_t_source` 与锚参数并在同一快照内保持一致：
   - `baostock_foreAdjustFactor`：上游 `adjustflag` 对应 `foreAdjustFactor`（或按统一锚日折算的 `foreAdjustFactor(t)/foreAdjustFactor(T_a)`）；
   - `tushare_adj_factor_ratio_M_A`（#413 用户批准的等价源 M_A）：`m_common(t) = adj_factor(t) / adj_factor(T_a)`，其中 Tushare `adj_factor` 为后复权因子，除以锚日 `T_a` 的值即归一到锚日尺度（#413 面板 `m_common` 即此比值构造）。不得用 `preclose` 链逐日猜 `m_t`；导出须核验同锚 `close_qfq / close_raw` 与 `m_t` 一致性（误差容差在快照预检报告记录）。
2. **`input_base_400_v1` 精确价格面板规则**（`formula_set_hash_payload.builtin_series` 已写 `尺度政策 input_base_400_v1` 与 DELTA as-of-t 说明）：
   - 设固定快照公共锚日为 `T_a`（由输入快照确定并写入快照 manifest；`m(u)` 为相对该锚的乘数 `m_common(u)`）。
   - **非 `DELTA` 因子（164 个）**：全部价格叶子 `OPEN/HIGH/LOW/CLOSE` 在 `[t-L_k, t]` 窗内取**固定公共锚 qfq** `P_qfq(u) = raw_price(u) × m_common(u)`；`VWAP` 叶子取 `VWAP_qfq(u) = VWAP_raw(u) × m_common(u)`。它消除了 PG `stock_daily_qfq` 每股异锚 `K_i` 截面差异，且比值/窗内收益尺度自洽。
   - **含 `DELTA(` 的 27 个因子**（`Alpha1,2,6,7,8,17,25,35,38,39,41,44,45,61,85,87,92,98,104,125,131,136,138,142,156,157,180`）：在信号暴露日 `t` 求值整条公式 AST 时，所有价格叶子与 `VWAP` 统一使用**时点前复权 as-of-t 尺度** `P_asof(u; t) = raw_price(u) × m(u) / m(t) = P_qfq(u) / m_common(t)`（#413 `Q_common(s)/m_common(t)` 精确式）。即对该因子在 `t` 的求值，价格向量整体除以股票自身当日常数 `m_common(t)`，使 `lag=0` 收盘价精确等于 `raw_close(t)`，同因子内所有价格量严格同尺度，消除非 PIT 扭曲。非价格叶子 `VOLUME`、`AMOUNT`、`BENCH_*`、`MKT/SMB/HML` 不变；内置 `RET` 因比值同除 `m(t)` 不变。
   - 因子注册表在加载时自动用 AST 扫描精确函数调用节点 `DELTA`（**不是字符串子串匹配 `DELAY`**）生成这 27 个编号列表，单测断言与上述列表完全相等；新增/修改公式后若含 `DELTA` 节点数变化则按规则自动归属，但 `gtja191_v1` 因 `formula_set_hash` 冻结列表恒为上述 27 个。
   - 全市场落地自检：每个因子快照抽样截面断言 `as-of-t lag0 close / raw_close − 1` 绝对误差 `< 1e-12`（#413 实测 `2.22e-16`），并断言任何公式内不存在「raw VWAP 直接减 qfq CLOSE」路径。
3. **全天 VWAP 精确单位契约**：
   - 库内万元/股口径：`VWAP_raw = amount_wan × 10000 ÷ volume_shares`；若直接读 baostock raw 响应且其 `amount` 单位为元（`adjustflag=3` raw 查询），则 **`VWAP_raw = amount_yuan ÷ volume_shares`**（**不可再乘 10000**）。`volume = 0`、`volume` 为 NULL/非正或 `tradestatus=0` 停牌日 → `VWAP` 输出 `NaN`，不 LOCF；严禁用分钟均价、分钟 `(H+L+C)/3` 或分钟 VWAP 平均替代（`CONTEXT.md`「全天 VWAP」词条）。
   - #415 实证依据：样本 `m_t ∈ [0.2296, 0.8199]`，口径①同锚 qfq `[LOW,HIGH]` 落内率（`1e-5` 相对容差）`100%`，朴素 raw VWAP 混 qfq 价落内率 `0%`（全市场 998 天 2,631,949 活跃股日落内率仅 `16.00%`、VWAP 误差中位 `+42.57%`）；把 AST 中 `VWAP` 比值化是改公式，27 个充分诊断因子中 `26/27` 失真（4 个非 RANK 因子 `4/4` 严重失真，`Alpha154` 翻转率 `47.76%`），故 `gtja191_v1` 唯一合规口径是折算 VWAP。
4. **`RET`**：`RET = close_qfq / preclose_qfq − 1`（`preclose_qfq` 为当日 qfq 尺度除权参考价；在 `input_base_400_v1` 中由同源 `close_raw`/`preclose` 与 `m_t` 一致计算，或用输入快照直接提供的同源 `preclose` 口径序列）。`volume/amount/turnover_rate` 保持原始量纲（`volume` 股、`amount` 万元），除权事件不影响量额序列本身的复权。
5. **Universe（`universe_rule_version = "hs_a_non_st_bj_excl_pit_sw_v1"`）**：
   - ① 沪深交易所 A 股，剔除 B 股/基金/转债等非 A 标的，**显式排除北交所**（代码前缀 `4`/`8`/`9` 或 `92` 等北交所段按库内 `market_of`/`is_bse_code` 规则判定，并在 `bj_excluded_count` 披露）；股票代码在因子域内部统一规范 6 位数字字符串（或快照声明的唯一格式），全层一致，导出 AP 桥时按 §4.1 映射。
   - ② `is_st = false`：优先用上游 raw `isST`（B staging 14 字段）或 #412 修复后的上游 `isST` 回补；#413 非 Holdout 面板已用 Tushare `namechange` 历史名称区间重建 `isST` 并通过 20 个重叠日 60,222 格与 baostock `isST` 0 不一致审计，属已验证输入快照口径；不可得降级 LOCF 时必须逐行打 `is_st_is_locf=true` 并在 `is_st_locf_share` 汇总披露。
   - ③ `tradestatus = 0`（或 `volume = 0` 停牌判定与输入快照口径一致并记录）**剔除出当日截面 `U_t`**，不进 `RANK` 分母（记 `excluded_suspended` stock-days），不 LOCF 填价；桥接 AP 时再补网格占位行（横截面语义与时间序列网格语义分层）。
   - ④ 新股不设硬上市天数门槛（窗口长度不足由结构 NaN 自然落出截面）。
   - ⑤ 行业归属取 `sw_industry_class`（过滤 `source_system = 'sw'`）中 `effective_date <= t` 最新行（**允许生效日早于 2012 的回看行**，不截断 `>=2012`；同一股票同一 `effective_date` 多码按 `board_code DESC` 取序），`level1_code` 取 `left(board_code,2)+'0000'`，`801890` 写死映射 `640000`。披露：行业表 `更新日期` 晚于生效日（非文件 vintage / 非严格 as-known-at-T 双时态 PIT）。
   - **39 列固定行业字典与 `UNKNOWN`**：`industry_columns` 恒为 38 个申万一级码升序 + `"UNKNOWN"`（完整字符串数组已作为 `const` 写进 Manifest/策略 JSON Schema）：`["110000","210000","220000","230000","240000","250000","260000","270000","280000","310000","320000","330000","340000","350000","360000","370000","410000","420000","430000","440000","450000","460000","470000","480000","490000","510000","610000","620000","630000","640000","650000","710000","720000","730000","740000","750000","760000","770000","UNKNOWN"]`。仅无任何 `effective_date <= t` 归属的股票 `UNKNOWN` 列置 1（其余 38 列 0），每行 39 列之和恒为 1，`UNKNOWN` 股留在截面回归中不丢股；遇 38 码之外非空 `level1_code` 立即 **fail fast**（不静默塞 `UNKNOWN`、不静默丢列）。

### 3.5 最大预热窗、窗前 staging 与 #413 实测边界

- **Alpha 因子 `L_max = 252` 个前序交易日偏移**（含 `t` 共 253 根 bar）：全局唯一 argmax 为 `Alpha149`（结构跨度 `1+251=252`）。次高 `Alpha25=249`（`SUM(RET,250)`）、`Alpha33=Alpha39=239`、`Alpha26=234`、`Alpha92=209`。在 `gtja191_v1` 全部 191 条上闭式递推与布尔时间线交叉核验，变体（SMA 满 n 种子/`RET` 来源等）下 `L_max` 均保持 252。
- **首版信号起点 `t0 = 2012-01-04`**（不追报告 2010-01-04 起点，避免 2008/2007 深 staging 翻倍）；**Alpha 窗前 `统计前置 staging` 首日 = `2010-12-22`**（`CAL[idx(2012-01-04)-252]`，含 2010 年末 8 个交易日 + 2011 全年 244 个交易日 = 252 个前序交易日）。窗前数据只读参与预热计算，窗外不产正式信号行、不写业务表。风险模型 `RSTR` 满窗（avail 最早偏移 `s−520`，full `s−524`，对应 `T+L` 含 t 跨度 521/525 交易日）需要的风险模型行情 staging 起点前移到 **`2009-11-01`**（只前移风险模型价量 staging，不改 Alpha `L_max` 与 `t0`）。
- **Alpha143 `SELF`**：锚固定 `recursion.anchor_date = "2010-12-22"`、`init_value = 1.0`、`schedule = "sequential_daily"`。E1 毛收益版 #413 实测 0 下溢、0 次正规锁死（最小截面 std `0.008416`），初值乘常数缩放截面 Spearman 不变（`1.0`）；但锚移到 `2011-07-01`/`2012-01-04` Spearman 均值降至 `0.9553`/`0.9101`，故**锚点必须钉死并写入 `manifest_hash` 与快照键**，禁止从 `--start` 重起初值或乱序跳算。恢复可用「从固定锚顺序物化」或「经 SHA256 校验且记录锚点前缀文件哈希的状态检查点恢复」，检查点必须存每只股票当前状态值、最后处理交易日与锚点前缀摘要哈希。
- **Alpha149 `FILTER`**：继续 C1 compact `min_valid=126, max_samples=252, history_start="2010-12-22"`。固定 252 日历槽 `min_valid≤108` 已被 #413 真实面板**实证推翻**（固定 252 槽 `min_valid=126` 个股截面非 NaN 均值仅 `15.72%/20.55%`，即使降到 90 也只有 `80.63%/89.60%`，达不到全截面 ≥99% 覆盖）。C1 在 `t0` 非 NaN `69.19%`（正常个股历史长度差异而非同步塌空，全窗 0 天全截面为 0 只；窗口内非 NaN `92.47%` dev / `90.48%` sel）。改变 `min_valid`（如 `[95,126]` 研究）只能在**新 `formula_version`** 下测试。
- **#413 低覆盖因子与 RANK 敏感性披露（进研究报告固定说明）**：双窗口平均 `non_nan_in_U < 0.85` 的 12 个因子为 `Alpha138 (20.81%), Alpha25 (53.59%), Alpha33 (54.79%), Alpha26 (55.42%), Alpha184 (59.83%), Alpha98 (59.97%), Alpha140 (67.18%), Alpha165 (68.67%), Alpha121 (71.50%), Alpha87 (76.07%), Alpha30 (80.03%), Alpha183 (82.15%)`；主因是固定日历槽停牌 NaN 摊薄有效观测 + 新股年龄不足 + 多层窗口传染（`window_slots_shortage`），非定义域错误。40 个 RANK 值域敏感关注名单 = `SV_PRES` 偏离 8 个（`Alpha35,39,56,77,123,148,156,184`）+ `C19` 19 个 + `D13` 其余 13 个（`D13` 含 `Alpha108/115` 等；完整 40 名单以 #413 `group2_factor_summary.csv` 为准写入报告附录引用），正式口径锁 `r/N_valid` 后 191/191 在 `d=1..5` 全部正常产出（`Alpha108/115` 非 NaN 率约 `95%–96%`）。


### 3.6 因子值库物理布局、三类清单与幂等（ADR 0041）

#### 3.6.1 `<store_root>` 目录树

优先级：`--store-dir` > 环境变量 `QSTOCK_FACTOR_STORE_DIR` > 默认 `~/.local/share/qstock/factor_store/`。根目录必须在代码仓库工作区外（启动校验解析后的 realpath 不在任何含 `.git` 的工作树内，否则拒绝写入，防大文件污染 git）。

```text
<store_root>/
├── input_snapshots/                      # 外部冻结因子输入快照引用或登记（可外部目录引用，Manifest 记绝对/相对 URI+SHA256；不在因子域内改写）
├── derived_inputs/                       # qstock_factor 预计算的派生输入不可变快照（每次生成新目录，不原地覆盖）
│   ├── x_style/<derived_input_id>/       # X_style Parquet 分段 + index.json（schema=x_style_payload_index/v1）
│   ├── ff3/<derived_input_id>/           # ff3_classic_bm_v1 Parquet 分段 + ff3 manifest（含参数哈希与 CH-3 门禁）
│   └── benchmark_weights/<derived_input_id>/ # 漂移 b 序列 Parquet + 来源锚/模式 manifest
├── factor_values/snapshots/<snapshot_id>/ # 不可变因子值快照（snapshot_id = materialization_key hex 前 16 位）
│   ├── manifest.json                     # 封板快照清单（完整 materialization_key、factor_ids、文件 SHA256 等）
│   └── values/shard=<SHARD>/year=YYYY.parquet  # 固定 6 分片 × 年宽表
├── factor_sets/<factor_set_id>/<factor_set_version>.json  # Factor Set Manifest 不可变配方落点
├── registry/
│   ├── approved_default.json             # 全局唯一默认指针（排他文件锁 + 门禁后临时文件原子替换）
│   ├── approval_audit.jsonl              # 审批迁移审计（append-only，永久保留）
│   └── output_index.jsonl                # 已发布报告/回测产物索引（含 contains_holdout_metrics，供账本外产物对账）
├── ledgers/
│   ├── holdout_ledger.jsonl              # Holdout 解封事件流（append-only、排他锁、fsync、永久保留）
│   └── .holdout_ledger.lock              # 排他锁文件（锁本体不写业务内容）
├── runs/<run_id>/
│   ├── run_manifest.json                 # 启动即冻结写入，写后不改
│   ├── receipt.json                      # 完成状态、错误码（若失败）、输出文件与 SHA256 清单、完成时间
│   └── staging/                          # 未完成物化/计算的临时续跑工作区（按同一 materialization_key 校验续跑）
├── reports/<run_id>/                     # 研究报告正式目录（先写 reports/.tmp-<run_id>/，recompute_check 过再原子 rename）
└── applications/<run_id>/                # 应用信号/回测正式目录（先写 applications/.tmp-<run_id>/，过门禁再 rename）
```

**默认保留不清理**：已封板因子值快照、派生输入快照、Factor Set Manifest、报告与应用产物**默认全保留、不自动过期清理**；首版**不设 `prune` 子命令**。`inspect` 输出各目录占用字节与活动引用关系（被 Factor Set Manifest 的 `style_snapshot_ref`/`gate_metrics_snapshot_ref` 引用、被 `approved_default.json` 引用、被报告/应用 `run_manifest` 引用）。操作手册只给安全清理规程：优先清理明确放弃且无活动进程的 `runs/<run_id>/staging/` 或 `.tmp-*`；删除已封板快照前必须人工核对 `inspect` 引用计数为 0 并单独备份确认。`holdout_ledger.jsonl` 与 `approval_audit.jsonl` **永久保留、绝不清理**。

#### 3.6.2 `materialization_key`、`input_data_version` 与 `snapshot_id`

1. `input_data_version`：对输入快照 `manifest.json` 的**内容身份载荷**做 canonical JSON SHA256。载荷包含：各输入分片文件相对路径与字节 SHA256、行数、窗口起止、标的代码清单哈希、Universe 规则版本、价格尺度政策（`input_base_400_v1` 与公共锚日 `price_common_anchor_date`）、`m_t` 来源标识（`m_t_source`）及来源快照哈希、PIT/版本观测元数据（`version_observation_mode` 等影响数值解释的字段）；**剔除** `created_at`、导出耗时、机器临时路径等时间戳/环境易变字段。canonical 规则：`json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False)` 后 UTF-8 SHA256，格式 `"sha256:<64hex>"`。
2. `materialization_key`：对以下**恰 9 个键**的对象按同一 canonical JSON 规则计算 `"sha256:" + sha256_hex`：
   - `factor_ids`：本次物化因子 ID 数组，按数字编号升序；
   - `formula_set_hash`；
   - `op_semantics_version`；
   - `input_data_version`；
   - `universe_rule_version`；
   - `external_factor_binding`：`external_input_binding` 中影响原始因子值的 4 个槽位 `{bench_index_code, ff_spec_version, ff_params_hash, ff_parquet_sha256}`（不含只服务风险模型 BETA 的 `beta_market_index_code`）；
   - `recursion`：冻结 `recursion` 对象（`init_value`, `anchor_date`, `schedule` 等完整快照）；
   - `filter_history_start`；
   - `engine_version`：因子计算引擎语义版本字符串（绑定 DSL 求值器与 `input_base_400_v1` 实现版本；任何改变原始因子输出值的引擎行为修正须递增它）。
3. `snapshot_id` = `materialization_key` 去掉 `sha256:` 后前 16 位小写 hex。快照 `manifest.json` 必存完整 `materialization_key` 与 `materialization_key_payload`（完整参与哈希对象）；每次加载核目录名前缀一致、完整键重算一致、列集合与 `factor_ids` 一致。若遇目录前缀相同但完整键不同（碰撞），拒绝写入报 `snapshot_integrity_mismatch`，绝不覆盖。

#### 3.6.3 固定 6 分片宽表 Schema 与读取规则

- 6 个分片名与因子号范围固定：`Alpha001_032`（1–32）、`Alpha033_064`（33–64）、`Alpha065_096`（65–96）、`Alpha097_128`（97–128）、`Alpha129_160`（129–160）、`Alpha161_191`（161–191）。
- 文件路径：`values/shard=<分片名>/year=YYYY.parquet`（`YYYY` 按 `trade_date` 日历年）。空分片（本次物化 `factor_ids` 在该分片区间为空）不产文件，也不列入 `manifest.json.files`；非空分片每年一个 Parquet。
- 列结构：`trade_date`（Arrow `date32`）、`stock_code`（Arrow `string`）、随后为本快照在该分片内的因子列（列名规范 `Alpha1`..`Alpha191` 不带前导零，按数字编号升序，Arrow `float64`，NaN 保持 `float64` NaN 或 null 统一约定：**因子值快照内部保留 NaN 浮点语义以便区分停牌未入行，写 Parquet 时 NaN 保持 NaN 并在快照 manifest 声明 `null_semantics: "float_nan_for_uncomputed"`；导出给 AP 桥时才强制 `fill_nan(None)`**）。行按 `(trade_date, stock_code)` 升序排列，主键 `(trade_date, stock_code)` 唯一。
- Parquet key-value metadata 写入 `factor_set_manifest_hash`（若物化由具体清单发起）或 `materialize_request_hash`、`formula_version`、`formula_set_hash`、`materialization_key`、`input_data_version`（研究派生残差文件才需要 `residual_scale_mode`，原始因子值快照不写残差参数）。
- **读规则**：截面分析用列投影读取 `columns=["trade_date","stock_code", *wanted_ids]`；单票时序用 Polars lazy `scan_parquet` 谓词下推。**允许从同一快照投影其 `factor_ids` 的子集列**（例如 32 只候选清单读取 191 因子快照的对应 32 列），**严禁跨不同 `snapshot_id` 拼接因子列**。首版以 Polars 读写为主，DuckDB 非强制依赖。

#### 3.6.4 四类清单字段契约（消歧）

| 清单 | 路径与可变性 | 核心字段（Schema 外字段亦须满足下列契约） |
|---|---|---|
| Factor Set Manifest | `<store_root>/factor_sets/<factor_set_id>/<factor_set_version>.json`；同路径配方哈希不可变，仅 `approval` 块可在原子锁内迁移 | 完整字段见 §4.11；`factor_set_manifest_hash` 即其 `manifest_hash` |
| Run Manifest | `<store_root>/runs/<run_id>/run_manifest.json`；**运行启动即写入并 fsync，写后不改** | `schema_version: "factor_run_manifest/v1"`、`run_id`（UUID 或时间序唯一串，建议 `<utc_compact>-<kind>-<rand8>`）、`run_kind`（`materialize`/`research`/`apply_signal`/`apply_backtest`）、`created_at`、`command`、`cli_args_redacted`（剔除敏感环境值）、`store_root`（可省略绝对路径，用相对路径解析）、`factor_set_manifest_path`/`factor_set_manifest_sha256`/`factor_set_manifest_hash`、`input_snapshot_manifest_uri`/`input_snapshot_manifest_sha256`/`input_data_version`、`factor_snapshot_id`（消费因子快照时必填）/`materialization_key`（物化时必填）、`consumed_ff_segment_sha256`（数组）、`consumed_style_segment_sha256`（数组或 null）、`style_snapshot_ref_sha256`、`recursion_execution`（`anchor_date`、起始恢复模式 `from_anchor` 或 `from_checkpoint`、检查点文件 SHA256 与检查点覆盖末日）、`price_scale_policy_version: "input_base_400_v1"`、`engine_version`、git 代码 commit（非 git 安装记包版本/源哈希）、`strategy_params_version`、`strategy_params`（apply 时完整解析后对象，其他命令为 null）、`strategy_params_hash`（apply 必填，其他 null）、`override_diff`（apply 为相对默认差异字典，其他 null）、`non_default_strategy_params`（bool）、`simulation_mode`/`comparison_arm`/`comparison_arm_kind`（apply backtest 用，其他 null）、`target_start`/`target_end`/`as_of_trade_date`、`unseal_id`（涉 Holdout 授权时非 null）、`ap_requested`（bool） |
| 快照 `manifest.json` + 运行 `receipt.json` | 快照目录 `manifest.json` 封板后不改；`runs/<run_id>/receipt.json` 运行结束写一次 | 快照 `manifest.json`：`schema_version: "factor_value_snapshot_manifest/v1"`、`snapshot_id`、`materialization_key`、`materialization_key_payload`、`factor_ids`、`input_data_version`、`price_common_anchor_date`、`m_t_source`、`universe_rule_version`、`external_input_binding`、`recursion`、`filter_history_start`、`date_start`/`date_end`、`row_count`（各分片合计）、`factor_non_nan_coverage`（逐因子有效覆盖率字典）、`external_factor_coverage`（A30/基准段覆盖率）、`partial_test_mode`（正式快照恒 `false`；测试/烟测快照若允许生成必须 `true` 且正式 `research`/`apply` 拒绝加载 `partial_test_mode=true` 快照并报 `partial_snapshot_forbidden`）、`sealed_at`、`files`（`[{path, rows, sha256, columns}]`）、`manifest_content_sha256`（自排除字段）。`receipt.json`：`run_id`、`run_manifest_path`/`run_manifest_sha256`、`status`（`succeeded`/`failed`）、`finished_at`、`reused`（幂等命中 bool）、`snapshot_id`（若有）、`output_files`（`[{path, rows, sha256}]`）、`error_kind`（失败非空）、`recompute_check` 摘要（研究报告/回测必填摘要） |
| AP 导出/桥清单 | 桥任务目录 `task_manifest.json` 与各模式输出目录 `manifest.json` | 桥批次清单 `task_id`、`mode`（`ic_only`/`quantile_html`）、`factor_ids`（本批）、输入 Parquet 路径与 SHA256、行数、完整交易日网格标记、`nan_to_null_enforced: true`、参数（`fac_shift`, `rebalance_periods`, `return_horizons`, `rank_ic=True`, `group_by=None`, `max_workers=1`）、`alphapurify_commit`；输出清单记 `returns_files` 与 `agg_stats_files` 分开哈希列表。不替代 Factor Set/Run Manifest |

#### 3.6.5 幂等、断点与发布

- 请求物化时先算 `materialization_key`：若 `<store_root>/factor_values/snapshots/<snapshot_id>/manifest.json` 存在、状态封板完整且**全部文件字节 SHA256 与 `materialization_key` 复核通过**，直接返回 `reused=true`，不改动任何文件 mtime/内容；若快照目录存在但哈希不符或 manifest 损坏 → 报 `snapshot_integrity_mismatch`（`exit 1`），**禁止覆盖或自动删旧目录**。
- 未完成运行只在 `runs/<run_id>/staging/` 内按 `materialization_key` 续跑；每个已完成批次/年份写 receipt（含文件 SHA256），resume 只跳过本地哈希核验通过的批次；输入快照或 `materialization_key` 不同立即拒绝混写。全部完成后先写临时快照目录并 `fsync` 后原子 rename 到正式 `snapshots/<snapshot_id>/`，再写 `receipt.json(status="succeeded")`。
- 研究与应用目录：`reports/.tmp-<run_id>/` 或 `applications/.tmp-<run_id>/` 全部落盘、Parquet 行数/主键核验、`recompute_check.passed=true` 后原子 `os.rename`（同文件系统）为 `reports/<run_id>/` / `applications/<run_id>/`，随后向 `registry/output_index.jsonl` 追加索引行。若目标 `<run_id>` 已存在拒绝覆盖（重新运行用新 `run_id`，内容哈希可相同但运行身份不同；研究/回测要重算 Holdout 则由账本严格禁止）。

---

