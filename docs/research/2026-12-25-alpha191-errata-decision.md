# Alpha191 公式勘误终裁、算子边界与版本契约冻结决议（Issue #402）

- `formula_version`：`gtja191_v1`；`op_semantics_version`：`ops_v1`
- `formula_set_hash`：`sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682`
- 本文件为决策冻结工件（地图内决策产物，未写产品代码、未跑全市场回测、未写任何 PG 表）。配套机读文件：`2026-12-25-alpha191-errata-decision.json` / `.csv`；离线复验脚本：`verify_alpha191_decision_402.py`。

## 1. 拍板汇总与范围纠偏

- 191 条终局分布：**145 条不改字**（136 无异常 + 9 跨行断词拼接）+ **A 类明确排版笔误 34 条**（已证实 23 + 高概率推断 11）+ **B 类终裁 12 个因子 / 11 组决议**。
- 证据优先级：PDF 版面坐标原文 + 上游 Kakushadze WQ101 论文原文 + 代数/量纲自证 > 外部开源实现；不把 QS/POP/DDB/ta_cn 的单家改写当真值。
- **BigQuant wiki 对拍与用户的共识规则**：`https://bigquant.com/wiki/doc/Pyf0TYya6H` 正文只有导语和 191 行代码块，无算子文档；经逐字核验它是 PDF 表 6 的逐字转录件（191/191 等于 PDF 字面），并含 3 条不可解析原串（Alpha23、Alpha180、Alpha166）。用户确认：**我们推荐的规范 AST 若与 wiki AST 一致，即视为公式文本达成一致**。据此 145 条原样 + Alpha188 + Alpha173（选 `L`）直接锁定，Alpha149 公式字符串锁定（执行参数另在 B5 拍板）；A 类其余 33 条因 wiki 照抄笔误而不跟随，仍采纳规范修正式。
- **票面纠偏**：① 原 B 类举例 Alpha35/87/101/86（及 Alpha55/137）已被一手证据闭环为字面正确，归入 145 条不改字；② B 类统一为 12 个唯一因子号（30,54,143,146,149,159,165,166,173,181,183,190）11 组（Alpha165/183 合并），删除票面重复写的 183；③ Alpha190 确认不用基准列；④ 更正 #395 两处文字描述：Alpha190 首项 SUMIF 平方基修括号消除的是常数 2 的左结合偏差（非字面叙述的多一个 -1），Alpha30 外层括号仅为 AST 同构写法差异。

## 2. 全局算子规则表

| G 项 ID | 主题 | 冻结规则 |
| --- | --- | --- |
| G-RANK | RANK | `average_rank / N_valid ∈ (0,1]`；平局 `average`；NaN 不进分母且保持 NaN；`N_valid < 30` 整截面 NaN（整数名次与含 0 分位已排除；幂底数安全） |
| G-TSRANK | TSRANK | `rank_last / n ∈ (0,1]`；平局 `average`；窗口满 n 个非 NaN 槽位否则 NaN（与 RANK 同尺度，消除 MIN/MAX 支路短路） |
| G-MINMAX | MAX/MIN 与 TSMAX/TSMIN | 规范 AST 直接写 `TSMAX/TSMIN`；PDF 导入时 `MAX/MIN(非常数序列, 整数常数 k≥2)` 归一滚动窗口，`MAX(x,0)`/`MAX(0,x)`/序列二元仍取元素极值 |
| G-POW | `^` 幂运算 | 实数幂 `pow`；`base>0` 任意实指数，`base=0` 仅 `exp>0` 为 0，`base<0` 仅整数指数，其余与非有限结果置 NaN；不采用 XOR 或 signedpower |
| G-SMA | SMA(A,n,m) | 同点递推 `α=m/n`、`Y_t=αA_t+(1-α)Y_{t-1}`；首有效值种子 `Y_0=A_0`、首值即输出（不屏蔽 n−1）；输入 NaN 时状态冻结、当日输出 NaN；全局结构预热保持 `L_max=252` |
| G-WMA | WMA(A,n) | 几何权重 `0.9^i`（今天 i=0）除以权重和归一；满 n 非 NaN 窗；表 15 `0.9i` 认定为上标丢失 |
| G-DECAY | DECAYLINEAR(A,d) | 当期权重 d、最老 1，权重和归一；满 d 非 NaN 窗 |
| G-REGR | REGBETA / REGRESI | 第一参 y、第二参 x、含截距 OLS 用 `lstsq`（禁 `inv(X'X)`/`solve`），NaN 成对掩码；`REGBETA` 取斜率（x 零方差 NaN）、`REGRESI` 取窗口末端当期残差标量；常规满 n 配对样本；2 参省略 n 兼容并在规范 AST 显式补第 3 参；`REGRESI` 采用 B1 O1 可变参数签名 `(Y,X1..Xk,n)` |
| G-HLDAY | HIGHDAY / LOWDAY | 0 起间隔（0=今天），并列极值取最近；`LOWDAY` 取最小值（表 15 中文释义修正）；满 n 窗 |
| G-SUMAC | SUMAC | `SUMAC(A,n)=SUM(A,n)`；1 参省略窗口随 B7/B11 补 N 并直接规范为 `SUM(A,N)` |
| G-SELF | SELF 递推框架 | `SELF_0=1.0`、`anchor_date='2010-12-22'`（对齐 staging 首日）、顺序物化、停牌延续上一有效状态、manifest 记录 `recursion`；上市晚于锚点的股票在各自首个有效计算日以 1.0 初始化；乘数毛收益见 B3 E1 |
| G-DDOF | STD / COVIANCE | 统一 `ddof=1`；样本不足输出 NaN |
| G-CORR0 | CORR 零方差 | 窗口配对不足 n 或任一序列方差为 0 输出 NaN，禁止填 0 伪造零相关 |
| G-NAN | 缺失与定义域异常 | 按交易日历固定 n 槽位满窗（已拍板 SMA 状态规则与 A149 `min_valid` 为例外）；除零、`LOG(x≤0)`、负开方、域外幂与 `±inf` 一律置 NaN；严禁截面填 0；停牌日不进截面、不 LOCF |
| G-BOOL | 布尔、三值逻辑与优先级 | Kleene 三值逻辑；`cond=NaN` 时三元输出 NaN；禁止 `cond*T+(1-cond)*F`，用安全掩码后再选择；True→1/False→0；自建 AST 解析器（禁 Python 裸 `eval`），优先级 `?:` < `\|\|` < `&` < `==` < `<` 等比较 < `+-` < `*/` < 一元正负 < `^`（右结合） |
| G-FILTER | FILTER（仅 Alpha149） | 见 B5 `C1`：DSL 字符串不变，`operator_config.FILTER` 用 compact 顺序累计抽取（`max_samples=252, min_valid=126, history_start=2010-12-22`），成对掩码、绝不填 (0,0) |
| G-MISC-OK | 其余基础算子 | `DELAY/DELTA/SIGN/SUM/MEAN/TSMIN/TSMAX/COUNT/SUMIF/PROD/SEQUENCE` 与宏 `DTM/DBM/TR/HD/LD` 固化；`COUNT` 按 `cond==True` 真值计数（非非空计数）、`SUMIF` 固定 `(A,n,cond)` 且非破坏性掩码求和；表 15 `MKE→MKT` |

### 内置序列与宏定义（随 `ops_v1` 冻结并进入 `formula_set_hash`）

| 名称 | 定义 / 尺度 |
| --- | --- |
| `OPEN` | qfq_price；前复权开盘价；尺度政策 input_base_400_v1 |
| `HIGH` | qfq_price；前复权最高价；DELTA 类绝对价差因子按 #400 第 5 条使用 as-of-t qfq |
| `LOW` | qfq_price；前复权最低价；尺度政策 input_base_400_v1 |
| `CLOSE` | qfq_price；前复权收盘价；as-of-t 规则同 #400 |
| `VWAP` | VWAP_qfq = (amount_wan * 10000 / volume_shares) * foreAdjustFactor_t；volume=0 或停牌输出 NaN，禁止分钟均价替代 |
| `VOLUME` | raw_shares；成交量，单位股，保持原始口径不乘复权因子 |
| `AMOUNT` | raw_wan_yuan；成交额，单位固定为万元（库内口径），公式内所有 AMOUNT 统一该单位 |
| `RET` | close_qfq / preclose_qfq - 1；按 #400 Resolution 锁定的 RET 口径（qfq 除权参考价 preclose），不同于公式中显式写出的 CLOSE/DELAY(CLOSE,1)-1 字面比值 |
| `SELF` | state；Alpha143 内部递推状态，使用同股票上一有效计算日已物化值 |
| `DTM`（宏） | `OPEN<=DELAY(OPEN,1)?0:MAX(HIGH-OPEN,OPEN-DELAY(OPEN,1))` |
| `DBM`（宏） | `OPEN>=DELAY(OPEN,1)?0:MAX(OPEN-LOW,OPEN-DELAY(OPEN,1))` |
| `TR`（宏） | `MAX(MAX(HIGH-LOW,ABS(HIGH-DELAY(CLOSE,1))),ABS(LOW-DELAY(CLOSE,1)))` |
| `HD`（宏） | `HIGH-DELAY(HIGH,1)` |
| `LD`（宏） | `DELAY(LOW,1)-LOW` |

## 3. C 类外源接口签名

- `BENCH_CLOSE` / `BENCH_OPEN`：基准指数原始日收盘/开盘点位；按 `trade_date` 广播到个股网格，严禁按位置拼接。原拼写 `BANCHMARKINDEXCLOSE/OPEN` 仅作导入别名。精确用于 Alpha75、Alpha149（仅 CLOSE）、Alpha181（仅 CLOSE）、Alpha182。具体指数由 #404 选（建议候选中证500 `000905`，同时披露报告 p24 中证500 与 p29 沪深300 的内部差异）。
- `MKT` / `SMB` / `HML`：日频小数收益率序列（如 `0.012`），按变量名注入，仅用于 Alpha30；表 15 `MKE` 改 `MKT`。FF 构建口径由 #404 定，Alpha30 首版是否默认启用由 #405 定；输入缺失输出 `NaN`/显式不可用，严禁填 0。

## 4. A 类 34 条终裁结果（全部采纳规范修正式）

| 因子 | 置信度 | 规范表达式 canonical_expr |
| --- | --- | --- |
| Alpha3 | 已证实 | `SUM((CLOSE==DELAY(CLOSE,1)?0:CLOSE-(CLOSE>DELAY(CLOSE,1)?MIN(LOW,DELAY(CLOSE,1)):MAX(HIGH,DELAY(CLOSE,1)))),6)` |
| Alpha7 | 已证实 | `(RANK(TSMAX(VWAP - CLOSE, 3)) + RANK(TSMIN(VWAP - CLOSE, 3))) * RANK(DELTA(VOLUME, 3))` |
| Alpha10 | 已证实 | `(RANK(TSMAX(((RET < 0) ? STD(RET, 20) : CLOSE)^2, 5)))` |
| Alpha11 | 已证实 | `SUM(((CLOSE-LOW)-(HIGH-CLOSE))/(HIGH-LOW)*VOLUME,6)` |
| Alpha17 | 高概率建议 | `RANK(VWAP - TSMAX(VWAP, 15))^DELTA(CLOSE, 5)` |
| Alpha19 | 已证实 | `(CLOSE<DELAY(CLOSE,5)?(CLOSE-DELAY(CLOSE,5))/DELAY(CLOSE,5):(CLOSE==DELAY(CLOSE,5)?0:(CLOSE-DELAY(CLOSE,5))/CLOSE))` |
| Alpha21 | 已证实 | `REGBETA(MEAN(CLOSE,6),SEQUENCE(6),6)` |
| Alpha22 | 高概率建议 | `SMA(((CLOSE-MEAN(CLOSE,6))/MEAN(CLOSE,6)-DELAY((CLOSE-MEAN(CLOSE,6))/MEAN(CLOSE,6),3)),12,1)` |
| Alpha23 | 已证实 | `SMA((CLOSE>DELAY(CLOSE,1)?STD(CLOSE,20):0),20,1)/(SMA((CLOSE>DELAY(CLOSE,1)?STD(CLOSE,20):0),20,1)+SMA((CLOSE<=DELAY(CLOSE,1)?STD(CLOSE,20):0),20,1))*100` |
| Alpha28 | 高概率建议 | `3*SMA((CLOSE-TSMIN(LOW,9))/(TSMAX(HIGH,9)-TSMIN(LOW,9))*100,3,1)-2*SMA(SMA((CLOSE-TSMIN(LOW,9))/(TSMAX(HIGH,9)-TSMIN(LOW,9))*100,3,1),3,1)` |
| Alpha36 | 已证实 | `RANK(SUM(CORR(RANK(VOLUME), RANK(VWAP), 6), 2))` |
| Alpha41 | 高概率建议 | `RANK(TSMAX(DELTA(VWAP, 3), 5)) * -1` |
| Alpha52 | 已证实 | `SUM(MAX(0,HIGH-DELAY((HIGH+LOW+CLOSE)/3,1)),26)/SUM(MAX(0,DELAY((HIGH+LOW+CLOSE)/3,1)-LOW),26)*100` |
| Alpha59 | 已证实 | `SUM((CLOSE==DELAY(CLOSE,1)?0:CLOSE-(CLOSE>DELAY(CLOSE,1)?MIN(LOW,DELAY(CLOSE,1)):MAX(HIGH,DELAY(CLOSE,1)))),20)` |
| Alpha60 | 已证实 | `SUM(((CLOSE-LOW)-(HIGH-CLOSE))/(HIGH-LOW)*VOLUME,20)` |
| Alpha64 | 高概率建议 | `MAX(RANK(DECAYLINEAR(CORR(RANK(VWAP), RANK(VOLUME), 4), 4)), RANK(DECAYLINEAR(TSMAX(CORR(RANK(CLOSE), RANK(MEAN(VOLUME, 60)), 4), 13), 14))) * -1` |
| Alpha69 | 已证实 | `(SUM(DTM,20)>SUM(DBM,20)?(SUM(DTM,20)-SUM(DBM,20))/SUM(DTM,20):(SUM(DTM,20)==SUM(DBM,20)?0:(SUM(DTM,20)-SUM(DBM,20))/SUM(DBM,20)))` |
| Alpha78 | 高概率建议 | `((HIGH+LOW+CLOSE)/3-MEAN((HIGH+LOW+CLOSE)/3,12))/(0.015*MEAN(ABS(CLOSE-MEAN((HIGH+LOW+CLOSE)/3,12)),12))` |
| Alpha91 | 高概率建议 | `RANK(CLOSE - TSMAX(CLOSE, 5)) * RANK(CORR(MEAN(VOLUME, 40), LOW, 5)) * -1` |
| Alpha108 | 已证实 | `RANK(HIGH - TSMIN(HIGH, 2))^RANK(CORR(VWAP, MEAN(VOLUME, 120), 6)) * -1` |
| Alpha111 | 已证实 | `SMA(VOLUME*((CLOSE-LOW)-(HIGH-CLOSE))/(HIGH-LOW),11,2)-SMA(VOLUME*((CLOSE-LOW)-(HIGH-CLOSE))/(HIGH-LOW),4,2)` |
| Alpha116 | 已证实 | `REGBETA(CLOSE,SEQUENCE(20),20)` |
| Alpha119 | 高概率建议 | `RANK(DECAYLINEAR(CORR(VWAP, SUM(MEAN(VOLUME, 5), 26), 5), 7)) - RANK(DECAYLINEAR(TSRANK(TSMIN(CORR(RANK(OPEN), RANK(MEAN(VOLUME, 15)), 21), 9), 7), 8))` |
| Alpha121 | 已证实 | `RANK(VWAP - TSMIN(VWAP, 12))^TSRANK(CORR(TSRANK(VWAP, 20), TSRANK(MEAN(VOLUME, 60), 2), 18), 3) * -1` |
| Alpha127 | 高概率建议 | `MEAN((100 * (CLOSE - TSMAX(CLOSE, 12)) / TSMAX(CLOSE, 12))^2, 12)^(1 / 2)` |
| Alpha131 | 已证实 | `(RANK(DELTA(VWAP, 1))^TSRANK(CORR(CLOSE,MEAN(VOLUME,50), 18), 18))` |
| Alpha147 | 已证实 | `REGBETA(MEAN(CLOSE,12),SEQUENCE(12),12)` |
| Alpha154 | 已证实 | `VWAP - TSMIN(VWAP, 16) < CORR(VWAP, MEAN(VOLUME, 180), 18)` |
| Alpha157 | 已证实 | `TSMIN(PROD(RANK(RANK(LOG(SUM(TSMIN(RANK(RANK(-1 * RANK(DELTA(CLOSE - 1, 5)))), 2), 1)))), 1), 5) + TSRANK(DELAY(-1 * RET, 6), 5)` |
| Alpha162 | 高概率建议 | `(SMA(MAX(CLOSE - DELAY(CLOSE, 1), 0), 12, 1) / SMA(ABS(CLOSE - DELAY(CLOSE, 1)), 12, 1) * 100 - TSMIN(SMA(MAX(CLOSE - DELAY(CLOSE, 1), 0), 12, 1) / SMA(ABS(CLOSE - DELAY(CLOSE, 1)), 12, 1) * 100, 12)) / (TSMAX(SMA(MAX(CLOSE - DELAY(CLOSE, 1), 0), 12, 1) / SMA(ABS(CLOSE - DELAY(CLOSE, 1)), 12, 1) * 100, 12) - TSMIN(SMA(MAX(CLOSE - DELAY(CLOSE, 1), 0), 12, 1) / SMA(ABS(CLOSE - DELAY(CLOSE, 1)), 12, 1) * 100, 12))` |
| Alpha164 | 高概率建议 | `SMA((((CLOSE > DELAY(CLOSE, 1) ? 1 / (CLOSE - DELAY(CLOSE, 1)) : 1)) - TSMIN((CLOSE > DELAY(CLOSE, 1) ? 1 / (CLOSE - DELAY(CLOSE, 1)) : 1), 12)) / (HIGH - LOW) * 100, 13, 2)` |
| Alpha180 | 已证实 | `((MEAN(VOLUME,20) < VOLUME) ? ((-1 * TSRANK(ABS(DELTA(CLOSE, 7)), 60)) * SIGN(DELTA(CLOSE, 7))) : (-1 * VOLUME))` |
| Alpha182 | 已证实 | `COUNT((CLOSE>OPEN & BENCH_CLOSE>BENCH_OPEN)\|\|(CLOSE<OPEN &BENCH_CLOSE<BENCH_OPEN),20)/20` |
| Alpha188 | 已证实 | `((HIGH-LOW-SMA(HIGH-LOW,11,2))/SMA(HIGH-LOW,11,2))*100` |

## 5. B 类终裁结果（12 因子 / 11 组）

| 组 | 因子 | 选定项 | 说明 | 规范表达式 canonical_expr |
| --- | --- | --- | --- | --- |
| B1 | Alpha30 | O1 | 多自变量 REGRESI 可变参数签名；特质收益平方的 20 日几何 WMA | WMA(REGRESI(CLOSE/DELAY(CLOSE,1)-1,MKT,SMB,HML,60)^2,20) |
| B2 | Alpha54 | W5 | STD 窗口补 5（与上游 WQ#18 原文一致） | (-1 * RANK((STD(ABS(CLOSE - OPEN), 5) + (CLOSE - OPEN)) + CORR(CLOSE, OPEN, 10))) |
| B3 | Alpha143 | E1 | 上涨日乘毛收益 CLOSE/DELAY(CLOSE,1)，消除 r*SELF 下溢归零锁死 | CLOSE>DELAY(CLOSE,1)?CLOSE/DELAY(CLOSE,1)*SELF:SELF |
| B4 | Alpha146 | E1 | 分母取同一偏离序列偏差平方 SMA(dev^2,60,1)，保留 PDF 窗口 60 | MEAN((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1) - SMA((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1), 61, 2), 20) * ((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1) - SMA((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1), 61, 2)) / SMA(((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1) - SMA((CLOSE - DELAY(CLOSE, 1)) / DELAY(CLOSE, 1), 61, 2))^2, 60, 1) |
| B5 | Alpha149 | C1 | DSL 字符串保留 PDF 原式；FILTER 执行模式选顺序累计 compact 抽取（F1b 改进） | REGBETA(FILTER(CLOSE/DELAY(CLOSE,1)-1,BENCH_CLOSE<DELAY(BENCH_CLOSE,1)),FILTER(BENCH_CLOSE/DELAY(BENCH_CLOSE,1)-1,BENCH_CLOSE<DELAY(BENCH_CLOSE,1)),252) |
| B6 | Alpha159 | E | 第三项乘数改 6*12，与分母两两乘积集合 {288,144,72} 严格归一 | ((CLOSE - SUM(MIN(LOW, DELAY(CLOSE, 1)), 6)) / SUM(MAX(HIGH, DELAY(CLOSE, 1)) - MIN(LOW, DELAY(CLOSE, 1)), 6) * 12 * 24 + (CLOSE - SUM(MIN(LOW, DELAY(CLOSE, 1)), 12)) / SUM(MAX(HIGH, DELAY(CLOSE, 1)) - MIN(LOW, DELAY(CLOSE, 1)), 12) * 6 * 24 + (CLOSE - SUM(MIN(LOW, DELAY(CLOSE, 1)), 24)) / SUM(MAX(HIGH, DELAY(CLOSE, 1)) - MIN(LOW, DELAY(CLOSE, 1)), 24) * 6 * 12) * 100 / (6 * 12 + 6 * 24 + 12 * 24) |
| B7 | Alpha165（与 Alpha183 同规则） | R1 | SUMAC 补窗口 N 写 SUM(A,N)，1 参 MAX/MIN 写 TSMAX/TSMIN，极差整体除以 STD | (TSMAX(SUM(CLOSE - MEAN(CLOSE, 48), 48), 48) - TSMIN(SUM(CLOSE - MEAN(CLOSE, 48), 48), 48)) / STD(CLOSE, 48) |
| B8 | Alpha166 | S | 按 G1 偏度常数指纹重构 -SKEW（分子三次方、分母二阶矩^1.5） | -20 * (20 - 1)^1.5 * SUM((CLOSE / DELAY(CLOSE, 1) - MEAN(CLOSE / DELAY(CLOSE, 1), 20))^3, 20) / ((20 - 1) * (20 - 2) * SUM((CLOSE / DELAY(CLOSE, 1) - MEAN(CLOSE / DELAY(CLOSE, 1), 20))^2, 20)^1.5) |
| B9 | Alpha173 | L | 按 wiki 一致确认规则锁定字面 L：保留 -2 与 LOG(CLOSE)，去末尾分号 | 3*SMA(CLOSE,13,2)-2*SMA(SMA(CLOSE,13,2),13,2)+SMA(SMA(SMA(LOG(CLOSE),13,2),13,2),13,2) |
| B10 | Alpha181 | L | 仅补分母 SUM 窗口 ,20，其余按 PDF 字面保留（披露 D<0 时截面方向翻转） | SUM(((CLOSE/DELAY(CLOSE,1)-1)-MEAN((CLOSE/DELAY(CLOSE,1)-1),20))-(BENCH_CLOSE-MEAN(BENCH_CLOSE,20))^2,20)/SUM((BENCH_CLOSE-MEAN(BENCH_CLOSE,20))^3,20) |
| B11 | Alpha183（与 Alpha165 同规则） | R1 | 与 Alpha165 同规则合并终裁（N=24） | (TSMAX(SUM(CLOSE - MEAN(CLOSE, 24), 24), 24) - TSMIN(SUM(CLOSE - MEAN(CLOSE, 24), 24), 24)) / STD(CLOSE, 24) |
| B12 | Alpha190 | L | 保留 COUNT(...,20)-1，LOG 输入非正由全局规则置 NaN | LOG((COUNT(CLOSE / DELAY(CLOSE, 1) - 1 > (CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1, 20) - 1) * SUMIF((CLOSE / DELAY(CLOSE, 1) - 1 - ((CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1))^2, 20, CLOSE / DELAY(CLOSE, 1) - 1 < (CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1) / (COUNT(CLOSE / DELAY(CLOSE, 1) - 1 < (CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1, 20) * SUMIF((CLOSE / DELAY(CLOSE, 1) - 1 - ((CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1))^2, 20, CLOSE / DELAY(CLOSE, 1) - 1 > (CLOSE / DELAY(CLOSE, 19))^(1 / 20) - 1))) |

其余 145 条不改字因子的完整规范表达式与哈希见 JSON/CSV。

## 6. 版本、哈希、不可变存储与可复算上下文

- `operator_names`：TSMAX/TSMIN explicit in canonical AST; SMEAN->SMA, MA->MEAN, DELAT->DELTA, COVIANCE canonical, MKE->MKT
- `identifiers`：VOL->VOLUME, HGIH->HIGH, L->LOW (audited fix only), BANCHMARKINDEXCLOSE/OPEN->BENCH_CLOSE/BENCH_OPEN; macros DTM/DBM/TR/HD/LD and builtin RET kept as pinned builtin nodes whose definitions are in macro_definitions/builtin_series and hashed in formula_set_hash_payload
- `comparison_logic`：single '=' normalized to '=='; OR/&& normalized to '||'/'&'; fullwidth punctuation and MATLAB ./ .* normalized
- `parentheses_and_whitespace`：redundant author parentheses and whitespace removed; parentheses re-emitted only per frozen G-BOOL precedence and associativity (ast-serializer in verify_alpha191_decision_402.py)
- `numbers`：integers without .0; non-integer floats via shortest round-trip decimal representation
- `explicit_arity`：REGBETA explicit third n in canonical AST; canonical operators use fixed arities except variadic REGRESI(Y,X1..Xk,n)
- `no_algebraic_reordering`：commutative/associative reorderings such as A+B -> B+A are NOT performed (preserves evaluation order and semantics)
- `formula_set_hash` 计算口径：`sha256` over canonical JSON（`ensure_ascii=False, sort_keys=True, separators=(',', ':')`），载荷为 `formula_set_hash_payload`（含 1..191 升序的 `factor_id/definition_hash`、`op_semantics_version`、算子语义与 `operator_config`、递推配置、内置序列/宏定义、外源接口槽位语义；不含时间戳、行情快照哈希、Universe 与残差开关）。
- 不可变铁律：注册表保证 `formula_version` ↔ `formula_set_hash` 不可变一一映射；改任一规范式、算子规则/配置、外源接口语义或递推初值/锚点必须递增 `gtja191_v(n+1)`；已物化 Parquet 快照绝不原地覆盖。字面原版对比可另建独立定义集 `gtja191_legacy_literal_v1`，不进 `gtja191_v1` 和默认 `report191`。
- 外源绑定交接：#404 首次选定 `bench_index_code` / `ff_spec_version` 后在首次物化前写入 #405 Factor Set Manifest 的 `external_input_binding`（由 `manifest_hash` 绑定）。v1 已有物化快照后，改变 FF 构建规格版本或已冻结基准标的身份须递增 `formula_version`；同定义下行情数据重抓/除权重锚只更新 Run Manifest 的 `input_data_version`。
- 非 PIT 输入与可复算：因子值库在一份冻结快照 manifest 内按 `(formula_version, trade_date, stock_code)` 定位，manifest 同时绑定 `formula_set_hash` + `input_data_version`（输入内容哈希、qfq 尺度/锚水位、`m_t` 来源快照）+ `universe_rule_version`（截面 RANK 分母依赖 Universe）+ `external_input_binding` + `recursion`。`stock_daily_qfq` 非 PIT（ADR 0021）不会导致公式版本号随除权事件空转，又能保证每个冻结快照精确复算。

## 7. 残差化与共同截面契约（下游配置，不进 formula_version）

- 因子值库保存**公式直接输出的原始因子值**；Step1 行业/风格正交残差是下游研究派生结果。
- 顺序：`±inf→NaN` → 确定截面集合 → Alpha 截面 `mean ± 3σ` 缩尾（平台惯例参数，纯字面模式关闭）→ 对 #404 行业矩阵 + #401 `X_style` 用 `lstsq` 做含截距/行业效应 OLS → 残差模式。
- 双模式：`spec_recommended_zresid`（残差 `ddof=1` z-score，`std<1e-12` 全 NaN，默认推荐基准）与 `report_literal_raw_resid`（不缩尾、残差不 z-score，报告纯字面）。
- 联合回归/组合预测必须在同一共同截面 `S_{s,J}` 上对所有 J 因子投影（保护 FWL 正交性）；单因子检验可用自身 `S_{k,t}` 并记录样本数。具体截面样本数门槛、各环节默认残差模式选择，以及 Alpha149 初始预热段与 `T=250` 历史收益窗衔接规则交 #404/#405 登记。

## 8. 预热与 #400 衔接

- 保持 #400 已拍板 `t0=2012-01-04`、窗前 staging 首日 `2010-12-22`（252 个前序交易日）、固定窗口预取 `L_max=252`。
- `SMA` `emit` 模式下全局结构 `L_max` 仍为 252。如实披露：慢 `SMA` 在 252 天 staging 后仍有小初值种子残余权重（如 `SMA(61,2)` 约 0.022%，Alpha146 E1 外层 `SMA(60,1)` 约 1.45%），属已定递推模式参数而非结构窗口缺失。
- Alpha149 `C1` 从固定 `filter_history_start='2010-12-22'` 顺序累计有效配对样本：无需 2010-12-22 之前的额外行情；累计有效样本数单调不减，达到 126 后永不回落 NaN，避免固定 252 日历窗在大涨日反复造成全市场同步 NaN。代价是攒够 126 对前为初始预热 NaN（p=0.5/0.48/0.45 下 t0 时已攒够概率为 52.5%/28.3%/6.3%，参数模型非实测）；与 #405 的 T=250 因子收益历史窗衔接规则见第 7 节。
- 地图 `#394` 中 **`^` 幂保护专项对拍** 条件迷雾因采纳 `(0,1]` RANK/TSRANK 而**作废不触发**，交由地图协调 session 串行从地图正文移除并补写 Decisions so far。

## 9. 领域词条草案（交 #406 / #409 收口进 CONTEXT.md）

- **公式勘误**：对研报公式文本及算子表中的排版笔误、缺参与多解歧义，依据版面原文、上游原型与代数自证裁决出唯一默认实现口径的过程；只改变因子定义，不修改上游行情、不原地覆盖已物化因子值。
  - _Avoid_: 上游数据更正、历史行情回补、无版本改公式
- **规范表达式（canonical expression）**：一条因子经勘误终裁并按统一算子语义与 AST 规范化规则表示后的唯一默认表达式；同一集合版本内每个因子恰有一个。
  - _Avoid_: PDF 原印字符串、外部开源库实现代码、同一版本多默认式
- **字面原版（legacy-literal）**：对争议项保留 PDF 明确字面结构（仅做去断词、去尾部分号等最小清理）的非默认备选表达式；只能进入独立命名的定义集合，不混入勘误后的默认集。
  - _Avoid_: 默认勘误版、修改 report191 默认集语义的原地替换
- **公式定义版本（formula_version）**：一组冻结的因子规范表达式、全局算子语义与显式算子配置、外源接口语义及递推契约的不可变版本标识。
  - _Avoid_: 行情输入快照版本、残差化或风险模型配置版本、可原地复用的标签
- **递推起算锚点（recursion anchor）**：含 SELF 等跨日状态递推的因子在全历史顺序物化时的固定状态初始化交易日；属公式复算契约的一部分，与策略回测信号起点解耦。
  - _Avoid_: 回测 t0、滚动窗口长度 L、按单次运行临时选取的起算日

## 10. 离线复验命令

```bash
python3 docs/research/verify_alpha191_decision_402.py \
  docs/research/2026-12-25-alpha191-errata-decision.json \
  docs/research/2026-12-25-alpha191-errata-decision.csv
```

