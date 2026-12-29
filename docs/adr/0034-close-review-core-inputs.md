# ADR 0034：收盘复盘核心输入与 CLI 采集核心分离

Status: Accepted
Baseline: 0.1.0rc1
Spec: #385

## Context

CLI 采集核心集（`CONTEXT.md`「核心 section」：盘面 `indices`/`boards`/`zt_pool`/`strong_stocks`）与 `daily-review` 收盘复盘的就绪核心长期共用「核心」一词，导致采集侧的产品边界被直接当成分析侧的出报门槛。以下事实使这一混用显形：

- #288 D9 已将收盘复盘（`mode=close`）指数表现段的收盘、涨跌幅、振幅、成交额改由 `index_daily` 当日行承载，均线、均额、区间与相关性等也全部由 `index_daily` 序列计算；`market_indices` 在正文三表中只剩「量比」一列原值来源（缺则「—」并记缺口）。但批量 runner 与 `SKILL.md` 的就绪探针仍把 `market_indices` 当核心维度，快照缺失或 `date_mismatch` 会触发「永久缺失」判定，与数据库字典已记录的目标方向相悖。
- 两张指数表是不同数据产品：`index_daily` 是指数日线，上游 K 线接口按日期区间返回、行自带 `trade_date`，历史可重取，但没有量比；`market_indices` 是 quote 报价截面快照，接口无历史日期参数，只有报价行日期仍停在目标日时才能自证归属，且其量比 `volume_ratio` 由腾讯快照源直接提供、上游日 K 行不具备该字段。指数日 K 行内另有换手率而非量比；K 线响应附带的实时报价块量比是请求时点截面，不能回填历史日。
- `strong_stocks` 是本地派生结果（固定 qfq 60 日新高 ∪ 近 10 日涨停池），输入窗口不完整时自算跳过并落 `empty`/`no_data_for_date` 台账。它既不是上游原始事实，也不驱动批量 runner 的正文指标计算，放在核心就绪槽位里既会触发「输入缺口被记成上游确认无数据」的归因混淆，又会在分子解释上产生分歧。
- 数据库字典早先设想的「`market_snapshot` 也不进收盘复盘核心、改由全市场个股日线本地聚合」依赖当晚全市场个股 qfq 已入库；在 ADR 0029 / #356 尚未交付的初期，刚收盘未跑次晨批时 qfq 可能尚未落库，因此本 ADR 最初曾将快照阶段性保留（该阶段性前提后由 ADR 0035 取代，当前有效集合见 Decision §2/§5）。

## Decision

### 1. 区分采集核心与消费核心

CLI 采集的「核心 section」与 `CORE_SECTIONS` fail-fast 语义不变。新增领域概念「收盘复盘核心输入」，仅约束 `daily-review` 的收盘复盘（`mode=close`）消费侧就绪检查、补采触发、核心故障中止与永久缺失判定。`midday` 午市模式、CLI `qstock-scheduler close` 采集行为、`market_indices` 表与 `strong_stocks` 的采集/写入口、以及其他读方（如 SEPA 快照降级）均不变。

### 2. 收盘复盘核心输入集合

收盘复盘核心输入为 3 个槽位（`market_snapshot` 已按 ADR 0035 §1 移出核心）：

- `market_boards`（板块行情）；
- `zt_pool`（涨停/跌停/炸板池事件事实）；
- `index_daily`（9 个白名单指数的指数日线，替换原 `market_indices` 槽位）。

除上述槽位自身事实外，全市场日线覆盖另按第 5 节的 `stock_daily` 覆盖判据核验。`market_snapshot`、`market_indices` 与 `strong_stocks` 均移出核心：不进入核心槽位与「永久缺失」统计分子，不作为核心补采触发条件或核心三态故障中止理由。历史模式「≥2 项永久缺失须用户确认是否仍出报」的阈值数字保持 2 不变，分子只统计上述核心槽位/覆盖项按「未采集 / 采集失败」归因的项数。CLI 或台账中 `indices`（quote 截面段）的 `error`（含 `date_mismatch`）只影响可选量比列，不触发收盘复盘核心中止。

`strong_stocks` 移出核心后按非核心参考项处理：批量 runner 不在核心探针清单中保留它，不引入针对自算跳过的专门归因分支；`zt_pool` 补采只按 `zt_pool` 自身缺口触发（CLI 内部自然产出的 `strong_stocks` 随既有调用生成，但不单独触发补采或报错）。

### 3. `index_daily` 核心的就绪与归因判据

- **当日行齐全即当日核心事实就绪**：经 MCP 查询确认 9 个白名单指数在目标 `trade_date` 的 `index_daily` 行全部存在，即判该槽位就绪，不被历史遗留的 `error` 台账推翻。
- **缺行时按台账归因**：当日行不齐或为 0 行时，查询 `section="index_daily"` 的采集台账（`index` 命令与 `morning` 指数尾行补抓均使用此 section 名）：无台账行记「未采集」，最新行 `status=error` 记「采集失败」，最新行 `status=empty` 记「上游确认无数据」，台账 `ok` 但行缺失记为异常缺口披露。
- **窗口深度与当日事实分离**：60 根历史窗口根数作为指标计算深度单独检查。当日行齐全但窗口不足 60 根时，只对受影响的长窗指标（如 60 日相关性等）做指标级降级并记入 `data_gaps`，不回判成「指数未采集 / 核心缺失」。
- **禁止快照点位兜底混算**：收盘复盘模式下，`index_daily` 当日行或序列缺失时不回退使用 `market_indices.latest_price` 凑当日收盘价或计算区间位置；缺失如实按 `daily=null` 或指标不可用降级处理。`summary.indices[].market` 原有返回结构可保持兼容，但不作为收盘复盘价格与指标的兜底计算源。`midday` 模式对 `market_indices` 的读取保持不变。

### 4. 量比为可选增强，不触发补采与中止

收盘复盘表 1「量比」沿用 #288 D9 的口径，继续读 `market_indices.volume_ratio` 上游原值：库内存在目标日有效快照行则显示，没有则填「—」。`market_indices` 缺失时只在缺口中记录一条汇总的量比快照缺口说明（量比列标「—」），不为 9 个指数逐个重复刷缺失项。严禁把换手率或 5/20 日均额比当量比，也严禁把指数 K 线响应中附带的实时报价块量比字段当作目标日历史量比。

当日收盘后非历史模式下，`index_daily` 核心当日行缺失的固定补采入口为 `qstock-scheduler index --date <D>`（需补历史窗口时按既有 `index` 区间参数补抓）并经 MCP 重查，不再为重补指数核心而整批重跑 CLI `close`。量比对应的 `market_indices` 缺失时，当日模式也不自动触发补采 CLI。历史模式维持禁止一切采集/写 CLI 不变。

### 5. `market_snapshot` 移出核心与替代广度判据

「`market_snapshot` 移出核心」已由 ADR 0035 §1（#421 决策，实施 #433）落地，本 ADR 同步生效口径如下：

- 收盘复盘核心输入由 4 槽收敛为 **3 槽**（`market_boards`/`zt_pool`/`index_daily`）；`market_snapshot` 缺失只记 `data_gaps`，不触发核心补采或核心中止，存在时仅作口径交叉披露，其表与写链、其他读方不变。这与数据库字典「两张快照表均不作 close 核心门槛」的原目标一致。
- **替代就绪判据**：除各槽自身事实外，全市场日线覆盖以「`query_collection_log(section='stock_daily')` 最新有效台账为 `ok` 且 `query_amount_rank(trade_date, limit=75)` 当日回满 75 行」判定；覆盖不足按既有归因（无台账 = 未采集、`error` = 采集失败）计入核心缺失分子；台账 `ok` 但名单为空或骤降属异常缺口披露、不冒充就绪。
- 收盘复盘广度与成交额前 75 主口径相应改为 `stock_daily_qfq` 全市场聚合（剔除北交所）与 `query_amount_rank`，具体指标公式见 ADR 0035 §2；runner（`review_runner.py` `CORE_INPUT_SLOTS`/`CORE_COVERAGE_SLOTS`）与 `skills/daily-review/SKILL.md` 已按此 3 槽 + 日线覆盖口径运行。

### 6. 非目标与实施边界

本决策不删除 `market_indices` 或 `strong_stocks` 表，不修改 CLI `close`/`index` 的采集段与参数，不改变采集台账 `status` 词表（`ok`/`empty`/`error`/`planned_absent`），不新增 MCP 工具或 CLI 子命令，也不授权生产补采。消费侧 `review_runner.py` 与 `skills/daily-review/SKILL.md` 的操作规则在同一实现交付中原子更新，保持 skill 执行契约与 runner 行为一致。

## Consequences

- 采集核心与消费核心的职责分开：CLI 可以继续多采截面快照与自算强势股供其他消费者使用，而收盘复盘只被自身真正依赖的 3 类核心输入加日线覆盖判据约束。
- 历史复盘中，只要 `index_daily` 当日行可重取并落库，即使 quote 报价已翻篇导致 `market_indices` 无法自证或缺失，指数核心行情与技术指标仍可正常就绪；代价仅是量比列在缺快照时为「—」。
- 「≥2 项永久缺失」的阈值数字不变，核心槽位收敛为 3 槽并排除 `market_snapshot`（快照缺失改由日线覆盖判据与 `data_gaps` 披露承担），且排除了本地派生结果 `strong_stocks` 和仅含量比用途的 `market_indices`；历史模式出报确认行为更少被非核心截面卡住。
- #195 数据库字典「快照表均不进 close 核心」的原目标已完全落地：`market_indices` 与 `market_snapshot` 均已移出收盘复盘核心。
- 实施验收须覆盖：当日 `index_daily` 行齐全而 `market_indices` 缺失/`date_mismatch` 时指数就绪且只记一条量比缺口；`index_daily` 当日行缺而 `market_indices` 有行时不被快照行掩盖且不用快照价兜底；窗口不足 60 根只降级长窗指标；`strong_stocks` 与 `market_snapshot` 缺失/0 行不触发核心中止；日线覆盖判据（台账与 `query_amount_rank` 回满 75 行）单独核验；`midday` 模式行为不回归。

## Rejected alternatives

- **合并或删除 `market_indices` 表，或用指数日 K 填充该表冒充截面**：会丢失或伪造量比字段，混淆截面与日 K 产品边界，且破坏其他读方与 CLI 契约。
- **把 K 线响应附带的实时报价块量比写入历史行**：该字段是请求时点实时值而非 K 线日期值，会直接造成历史日期污染。
- **本次改用本地派生量比替代上游量比列**：虽然收盘后「当日量 ÷ 前 5 日均量」在限定样本（23 条、3 个交易日）与上游量比原值两位小数舍入一致，但样本有限且需扩展指标管道或修订 D9 口径；保留为后续可选演进，不在本次扩大范围。
- **在日线聚合与 `stock_daily` 覆盖判据就绪前立即把 `market_snapshot` 也移出核心**（原初稿选项，现已由 ADR 0035 取代）：当时 #356 未交付、当晚 qfq 未必入库，过早移出会丢掉当晚广度/成交额来源；待 ADR 0035 确立以 `stock_daily_qfq` 聚合与 `query_amount_rank` 为替代口径后该顾虑解除，快照已正式移出核心。
- **保留 `strong_stocks` 核心槽位仅改归因标签**：仍把一个不驱动 runner 正文指标的本地派生结果放在核心出报门槛上，需要持续维护特殊归因分支，复杂度高于直接移出核心。
