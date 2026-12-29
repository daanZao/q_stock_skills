# ADR 0024：涨跌停三池换源同花顺官方 REST，池内价格按未复权原值落库

Status: Accepted
Baseline: 0.1.0rc1

## Context

`zt_pool` 三池（涨停/跌停/炸板）现由直调同花顺 dataapi 页面接口的薄封装承载（ADR 0012）：秒级连发即触发 IP 级封禁、恢复需数分钟，不能重试也不适合按交易日重采。同花顺官方数据服务（fuyao，`X-api-key`）提供同口径三池接口，并额外给出 `is_st`/`is_new`/峰值封单额/换手率等字段。同时两边的复权口径不同：官方 `adjust=forward` 是差额法，本仓库 qfq 是 baostock `foreAdjustFactor` 的乘数法事件驱动读模型（ADR 0021），因此必须先把「池内价格属于哪套口径」钉死，否则换源后必然有人拿前复权价去校验涨停池。

## Decision

1. **池内价格口径是未复权原始价**：`latest_price`/`zt_price`/`dt_price`/`sealed_amount`/`amount` 记录的是交易日当日的真实价与金额（金额按 ADR 0006 万元），与 `stock_daily_raw` 同口径；可用于与 raw 日线的对账，**禁止**与 `stock_daily_qfq` 比较或据其派生。前复权读模型不参与 `zt_pool` 任何字段的派生与校验。
2. **官方 REST 为唯一自动采集源**：三池由 fuyao 官方 REST 采集，只发生在交易日收盘后一次，盘中不写库；旧 dataapi 薄封装保留代码但不再自动调用、不做自动回退。
3. **写入语义改为整日整池原子替换**：按 `(trade_date, pool_type)` 事务内 DELETE + INSERT，替代按键 upsert，消除换源后同一天两源并集留下的幽灵行。
4. **加列**：`is_st`、`is_new`、`max_sealed_amount`（万元）、`turnover_rate`、`continue_day_text`，2026-12-19 又以同花顺字段为准追加 `last_limit_time`（dt 末次跌停时间 / zb 末次封板时间；zt 接口只有单一 `limit_up_time`，无源→NULL）——共六列，由 `025_zt_pool_fuyao_columns.sql` 幂等加（#270）。上游 `turnover` 复用既有 `amount`，`limit_up_reason` 复用 `reason_type`；`volume`/`industry`/`dt_price` 继续恒 NULL。加列触及字段白名单、直接交付列集与 schema 快照（恢复验收业务键不变），已同一次交付同步。
5. **时间格式不变**：库内 `limit_up_time` 仍为 `HHMMSS`，上游 `HH:MM` 在适配层规范化，已落库历史零迁移。
6. **历史深度是滚动一年**：官方池接口只提供「今日 −1 年」窗口（实测 2025-12-18 可取、2025-12-01 已返回 1002），回填只能抢救当前窗口；更早历史只保留既有库内数据，不重采。
7. **凭证**：`HITHINK_FINANCE_API_KEY` 由仓库根 `.env` 提供，新增最小 `.env` 加载器（只补未被环境变量覆盖的键、不引新依赖）。缺键或上游 `2003` 视为配置错误，`zt_pool` 属核心 section，按现有语义让整次 `close` 报错，不静默跳过、不回退旧源。
8. **三池全部接线（#271）且各自独立成败**：涨停（`zt`）/跌停（`dt`）/炸板（`zb`）三池均接官方端点（`limit-up-pool`/`limit-down-pool`/`limit-break-pool`），逐池独立抓取与落库——成功池照常按 `(trade_date, pool_type)` 整日整池替换，失败池报进 `partial_error`；仅当三池**全部**失败时段才按 error 上报（连接级全败 → `upstream_unreachable` 触发核心 section 中止线）。每日一次守卫仍是 section 级。字段以同花顺为准：三池 `limit_up_time` 统一取**首封**（zt `limit_up_time` / dt `first_limit_time` / zb `first_seal_time`——后者实测返回而官方字段表未列）；zb `open_times`→`zb_info`、zb `turnover`（元 ÷ 10000）→`amount`；无源列（`zt_price`/`limit_up_type`/`volume`/`industry`/`dt_price`）一律 NULL 不伪造。
9. **ST 口径＝同花顺官方口径（含 ST）**：2026-12-19 与 `qstock_prod` 报告对账 20261218 —— fuyao zt 57 / dt 20 / zb 17 vs 旧源 50 / 12 / 17，zt 差 7 只全为 `is_st=true`、dt 差 8 只全为名称含 ST、zb 完全一致；即**官方池含 ST、旧 dataapi 源不含**。接受官方口径：不与旧数据对齐、不按名称猜 ST 过滤；下游涨停/跌停家数与炸板率按官方口径解释。

## Consequences

- 既有 zt_pool 冻结交付族（17 列）已不含新列；#270 已把表扩到 22 列（新增 6 列），需以新源重做冻结与恢复验收（#273），老族标「已被新源取代」但保留审计，不删。
- 三处契约（字段白名单、交付列集、恢复业务键）与 schema 快照必须同一次交付改齐，否则直接交付恢复会破。
- 官方**写明限流机制却一个数值都不公布**：2026-12-19 复核 `docs/api/README.md` 错误处理段与错误码表，秒限额/日限额触发时 HTTP 429 + `code=4001`，`message` 分 `rate_limited`（降频退避重试）与 `daily_limited`（停止自动重试、明日再试）；日额度确实存在，但秒限额数值、额度数值、并发上限与窗口仍无（调研 §5）。采集因此串行、低频起跑：请求最短间隔 0.5 秒；**请求失败按官方错误处理逻辑**（2026-12-19 用户决策修订——初版把网络错误与 `5xxx` 当致命不重试，当天实采撞到一次传输层 TLS EOF 后改为照官方「网络错误和 `5xxx` 可在有界次数内退避重试」）：限流预算 `(1,2,4)` 秒最多 3 次重试（`rate_limited` 与 `message` 缺失/未知的 `4001`）与网络预算 `(1,2,4)` 秒最多 3 次重试（传输层异常、非 JSON 信封的 HTTP 错误、HTTP 200 非 JSON 响应体、`5000..5999`）**各一份独立预算**，单页请求最坏 7 次；`daily_limited`（官方明示停止自动重试、明日再试）、`2003` 与其余 `1xxx`/`2xxx` 立即致命不重试。**这组参数是 2026-12-19 用户决策的未验证缺省**（不按「没写就是没有」处理，也不做分级放量），因此注释与验收记录必须标「待验证」，不得写成已验证结论。上游 `1002` 在池接口上的真实原因是「超年限」还是「日期格式」仍未定位。
- 换源后官方口径含 ST，涨停家数与跌停家数分别高出一档（20261218：57 vs 旧源 50、20 vs 12），炸板率随之由旧口径 25.37% 变为官方口径 22.97%（17/(57+17)）。这是**口径变化、不是数据错误**；skill 与报告须按官方口径表述，跨换源日的历史序列不作平滑。
- 回填要面对旧源同期行的去留；按本 ADR 采用新源覆盖，因此旧源行在覆盖范围内会被替换，覆盖范围的边界要在交付记录里写清。
- **运维提示（尤其针对从 `qstock_prod` 备份还原的数据库）**：**换源不等于旧源行已清**。换源窗口内 `20261215`、`20261216`、`20261218` 等日的 `zt_pool` 行因「当日已有行（不重抓不覆盖）」守卫跳过了 fuyao 重采而残留旧 `ths` 源数据，`consecutive_boards` 因此虚增（002045 实例与只读复核见 ADR 0035 §Context/§6），`is_st`/`continue_day_text` 等官方列缺失。凡从 `qstock_prod` 备份还原或恢复历史快照的数据库，都须先检查上述换源窗口日期的 `zt_pool` 来源台账（`collection_log` 中非纯 `fuyao`/混源日期）并核对涨停数据；修复统一走显式入口 `qstock-scheduler zt-pool-repair --start --end --backup-dir [--dry-run]`（绕开每日一次守卫，逐日整日整池原子替换重取 fuyao 官方行并补齐官方列，写前逐日逻辑备份，可 `--restore` 还原，不自算改写官方行），详见 `docs/zt-pool-repair-cli.md` 与 `docs/database-dictionary.md` `zt_pool` 节。存量覆盖窗口内的交易日处于官方一年滚动窗口内可重取，超出滚动窗口的历史不能依赖上游重采。
