# ADR 0039：指数 60 分钟线替代源契约（新浪主源、腾讯次选）

Status: Accepted
Baseline: 0.1.0rc1
Spec: #431（主 Spec《复盘增强数据面》；承接 ADR 0036 §2）

## Context

ADR 0036 将 `index_minute60` 的上游定为 baostock。后续一手证据推翻了这一前提：

- baostock 官方指数文档 `https://baostock.com/mainContent?file=indexData.md` 明确指数不提供分钟线；2026-12-25 的 T10P 最小只读探针（#438）对 9 大指数请求 `frequency=60`，全部 `status=ok` 但 0 行。
- 2026-12-26 AKShare/新浪探针（`docs/research/2026-12-25-b1-sina-index-minute60-probe.md`、`docs/research/2026-12-26-akshare-index-multi-probe-b2-p1-p2.md`）：新浪 `stock_zh_a_hist_min_sina(period=60, adjust="")` 9/9 指数均有数据，覆盖 `20260101` 起窗口，4 根标准时刻；8/9 量额与 `index_daily` 对拍通过。**399001 新浪 60m 量额异常**（Σvolume 约为日线 29%，Σamount 约为日线 4.7%，非固定单位因子），而 `index_daily` 与新浪/东财/腾讯日线三方一致。
- 2026-12-26 腾讯最小只读探针（`docs/research/2026-12-26-tencent-index-minute60-probe.md`）：`proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline?param=<code>,m60,,16` 对 `sh000001`、`sz399001` 返回 4 日 × 4 根；OHLC 与 `index_daily` 精确一致，volume 为手（×100 为股，Σ4 对日线在容差内，399001 量能匹配），但响应**无 amount 字段**。
- 用户 2026-12-26 决定：源优先级为 **新浪（首选）→ 腾讯（次选）→ 东财（末选，封 IP 最严、最保守节流/熔断）**；并明确先推进实现、把尚未完成的核实任务后置。东财尚未做最小只读探针，本期不启用。

## Decision

### 1. 源链与显式回退

- `index_minute60` 采集链当前启用顺序：**Sina → Tencent**；Eastmoney 仅保留为后续需探针确认的末选源，未验证前不实现/不发起请求。
- 链按**单个指数的一次抓取调用**选择源：先请求 Sina；若请求失败、返回空、或**没有任何合规交易日**（4 根标准时刻/分档对拍见 §2；逐日超差只跳过该日不整源拒收），则显式回退 Tencent；不使用东财，不在同一条 bar 上拼接多源。单日超差跳过必须在响应 `skipped_days`/`skipped_day_issues`、台账 detail 与 `coverage` 缺口披露。
- 回退必须显式留痕：响应 `indices[i].source`/`attempted_sources`/`fallback`，台账 `collection_log.section='index_minute60'` 的 `source` 与 detail，写入行 `source` 列。不得静默换源。
- Tencent 端点只有 `m60` OHLCV、无 amount：允许 `source='tencent'` 行 `amount=NULL`（数据库列可空）并在响应/元数据披露 `amount_missing=true`；对 Tencent 仅校验 volume 与 OHLC，不对 amount 做对拍；对 Sina 仍要求 amount 存在且对拍通过。
- 请求纪律：串行；默认相邻请求间隔 ≥3 秒（Sina 探针条件）或 ≥3.5 秒（Tencent 探针条件），参数旁注验证日期与条件；连续 3 个连接级失败熔断停轮；参数/校验错误零重试；限流 TPS 与长期稳定性仍「待验证」。腾讯历史窗口、9 指数覆盖、20:30 当日可得性与东财探针均后置验证，不写成已验证结论。

### 2. `index_minute60` 字段与口径

- 表：单表 `index_minute60`，业务键 `(index_code, trade_date, bar_time)`；9 大指数白名单（`MAJOR_INDICES`）；窗口 `20260101` 起；无 qfq/pending/停牌豁免字段。
- `bar_time`：统一规范为 **17 位 `YYYYMMDDHHMMSSsss`**（bar 收盘时刻，`103000000` / `113000000` / `140000000` / `150000000`），与既有 `stock_minute60_*` 的 17 位格式对齐；由 Sina `YYYY-MM-DD HH:MM:SS` 或 Tencent `YYYYMMDDHHMM` 映射补零毫秒得到，`trade_date` 取 `bar_time` 前 8 位。不是上游原串的逐字拷贝，映射规则固定在适配器/ADR。
- 价格：指数点位原值；开/高/低/收聚合对拍用首根 open、4 根最高、4 根最低、末根 close。用户 2026-12-27（#479，全 238 日实测最大开收差 0.694 点/0.017%、高低最大差 0.02 点）决定：**首根 open / 末根 close 相对容差 0.1%（99.9% 一致）**，**high/low 相对容差 1%（99% 一致）**；均按 `|Δ| ≤ |日线值| × 容差` 比较，为工程阈值、**待验证**。
- 数量与金额：`volume` 为 **股**（Sina 原生股；Tencent 手 ×100，Decimal 换算要求结果为整数股）；`amount` 为 **万元**（Sina 元 ÷10000；Tencent 无 amount → NULL）。用户 2026-12-27 决定 `volume` 对拍容差初定 2%，后因 20260625 7 指数实测差 3.5%–4.2%（最大 000852 -4.166%，amount 正常）且差额可接受，放宽为 **相对 5%（95% 一致）+ 绝对 1 手（100 股）**；`amount`（仅 Sina）仍为 `相对 0.1% + 绝对 1 万元`；均为工程阈值、**待验证**。
- 写前校验：必须命中 9 指数白名单、4 根标准收盘时刻、OHLC/volume 有效、且与 `index_daily` 对应交易日分档对拍（无 `index_daily` 参考的日期不落行并计 `reference_missing`）；Sina 还须 amount 对拍通过。校验按**交易日逐日**判定：合规日写入，超差日进入 `skipped_days`/`skipped_day_issues` 与台账披露、由 `coverage` 记为缺口，不再整源拒收；仅当该源无任何合规日时回退下一源（399001 Sina 全窗量额异常属此类）。无上游数据（含 20:30 前当日未齐）不伪造、不等待。
- `source` 记录实际源（`sina`/`tencent`）；`updated_at` 记写入刷新时间。

### 3. 采集入口与消费边界

- `qstock-scheduler index --frequency d|60`（缺省 `d`）：`--frequency 60` 支持 `--codes`/`--date`/`--start --end`/`--trading-days`；不新增顶层命令，不挂 `qfq-*`。
- `close` 新增非核心 section `index_minute60`（CLI 默认 `CLOSE_SECTIONS` 含；不进 `CORE_SECTIONS`、不改 `COVERAGE_SECTIONS`/默认七段）；20:30 前当日 60m 未齐记缺失，不伪造、不轮询；失败只影响该 section，不触发核心中止线。
- `coverage` 新增可选子段 `index_minute60`：窗口早于 `20260101` 返回 `applicable=false`；默认七段不变；按 4 根标准时刻逐指数逐日核验。
- MCP 新增 `query_index_minute60`、`query_minute60_qfq` 只读面；`query_index_minute60` 返回行与目标日/范围就绪元数据（bar 数、期望 4 根、缺时刻/缺日、是否在窗口内、amount_missing 披露）；`query_minute60_qfq` 支持逐股行与 `aggregate="market"` 服务端聚合（不返回全市场原始行）。两者只读库内、不触发上游/租约。
- 消费端 `daily-review` 60m 三层仍按 ADR 0036：指数层/全市场个股聚合层/窄池逐股明细层独立就绪与降级，四标签 `data_gaps`，六项指标（CLV 来自日线，不由 60m 反推）；未就绪不得冒充就绪。
- 生产回填 `20260101` 至今另立生产执行票，本 ADR 不授权采集/写入生产库。

## Consequences

- ADR 0036 §2 的「baostock 上游 / 探针先行」由本 ADR 替换为「Sina 主源 + Tencent 次选」；ADR 0036 其余消费契约、四标签、阈值、红线保持有效。
- 399001 的 `index_minute60` 行将标 `source='tencent'` 且 `amount=NULL`；任何依赖 amount 的 60m 量能/金额对拍不得对该源虚构金额，只按 volume 校验并披露 amount_missing。若未来需要完整 amount，须先验证 Eastmoney 末选并另立契约变更。
- 腾讯仅返回最近窗口（实测样本 4 日；640 根/历史覆盖与 20:30 当日仍未验证），因此 399001 早期 `20260101` 起的历史可能留缺口，必须由 `coverage`/就绪元数据/生产回填票披露，不能当完整窗口。
- 未验证项（9 指数腾讯全量、640 上限/分页、20:30 当日可得性、长期限流/TPS、东财探针、全市场 ≥95% 与分档容差 0.1%/1%/2%）继续标「待验证」，不得写成已验证结论。
- 2026-12-27 全窗口实测辅助证据：Tencent `mkline m60` `count=1200` 仅返回 320 根、`count=640` 返回 640 根，均不足 `20260101` 起 238 日全窗；Eastmoney `klt=60` 单次只读探针仅 124 根。399001 全窗缺口继续由生产票与 coverage 披露，东财启用仍需另立探针/契约票。
