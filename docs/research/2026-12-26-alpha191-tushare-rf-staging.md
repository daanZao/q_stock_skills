# Alpha191（#413）Tushare + RF + 本地 PG 输入快照 staging 交付（部分输入已冻结，baostock raw 待排期）

- **完成日期**：2026-12-26（采集时间窗 `21:24–23:39` Asia/Shanghai；审计与清单组装在其后纯离线完成）。
- **对应 Issue**：[#413](https://github.com/daanZao/q_stock_skills/issues/413)（父地图 [#394](https://github.com/daanZao/q_stock_skills/issues/394)）。
- **性质与范围声明**：本报告交付用户本轮拍板的「先只放量 Tushare 侧 + RF staging」部分（含本地零上游 PG 参考快照与 #413 外源对照所需文件），**不包含 baostock raw 大批量补采，也不执行 #413 正式 191 面板实测、不关闭 #413**。在 baostock raw 快照补齐前，191 因子的正式 OHLC/VWAP/`isST`/停牌剔除仍不能使用本快照单独完成（Alpha30 的 Tushare 侧输入已全部就绪，但其个股收益腿 `CLOSE/DELAY(CLOSE,1)-1` 仍须统一同尺度 qfq 面板才能正式入引擎）。
- **冻结状态**：本快照全部 Parquet 文件经 `StagingStore` SHA256 manifest 记录并全量复算校验通过；为后续追加 baostock raw 后生成**新的**总 `input_data_version` 做准备，本阶段清单与哈希不原地篡改。

---

## 1. 本地交付物位置与哈希

本地 staging 根目录（不入 git，含全部 Parquet 与 manifest）：

```text
/Users/noasasme/.pi-desktop/scratch/7b19f8bb-3a39-4729-9f83-c058762e8bcf/staging-413-full/
├── INPUT_SNAPSHOT_MANIFEST.json          # 总清单（含 input_data_version 与各子 manifest/文件 SHA256）
├── staging_full_audit.json               # 全量 SHA256/行数/财报覆盖率/m_t 一致性审计
├── local_staging_audit_tushare_rf.json   # RF 合并与 Tushare 日行数审计
├── tushare_daily_basic/                  # 2,800 天 daily_basic Parquet + manifest.json
├── tushare_adj_factor/                   # 2,800 天 adj_factor Parquet + manifest.json（M_A m_t）
├── tushare_balancesheet/                 # 4,752 只 balancesheet Parquet + manifest.json
├── rf_chinabond_1y/                      # 13 个 RF 分段 Parquet + 合并 parquet + manifest.json
├── local_pg/                             # index_daily + sw_industry_class 非 Holdout 快照
├── stock_basic_ref/                      # baostock query_stock_basic 探针快照 Parquet（元数据）
└── ch3_reference/                        # CH-3 pre-2022 对照 CSV（严格无 >=2022 行）
```

- **`input_data_version`（本阶段组成件哈希）**：`sha256:0f6f66249fec2b0088eafdee8c216b3af9a40661b95165e13d42ff6f89a545a2`
  - 组成：`tushare_daily_basic` / `tushare_adj_factor` / `tushare_balancesheet` / `local_pg` / `rf_chinabond_1y` 五个子 `manifest.json` 的 SHA256 + RF 合并文件 SHA256 + `stock_basic` 快照 Parquet SHA256 + CH-3 pre-2022 CSV SHA256 + `m_t_choice` + 行业矩阵规格标识的规范化 JSON SHA256。
  - 追加 baostock raw 时会产生**新的** `input_data_version`（绑定本阶段哈希 + raw manifest 哈希），绝不原地覆盖本版本标识。
- 机器可读审计与清单副本已入 git：`files/research-413/staging_delivery/`（含 `staging_full_audit.json`、`local_staging_audit_tushare_rf.json`、`balancesheet_target_universe.json`、`INPUT_SNAPSHOT_MANIFEST.json` 副本及其 SHA256 说明）。注意这些审计 JSON 记录的本地绝对路径为本机运行路径；跨机复算应只依赖内容 SHA256 与相对目录结构。
- **磁盘占用与剩余空间**：本批 Parquet 均为 zstd 压缩；启动前磁盘可用约 247GB，容量充足。

---

## 2. 各数据集实测行数、覆盖与完整性审计（全部全量核验，非抽样估算）

| 数据集 | 目标范围/条件 | 分片数 | 总行数 | 日期范围（已核全部 `< 2022-01-04`） | SHA256 复核结果 |
|---|---|---:|---:|---|---|
| Tushare `daily_basic` | `trade_date` ∈ `[20100630, 20211231]`（2,800 交易日，`000905` 日历） | 2,800 | **8,114,836** | `20100630`–`20211231` | **2,800/2,800 通过**，0 不匹配 |
| Tushare `adj_factor`（M_A `m_t`） | 同上 2,800 交易日（保留上游原始返回含少量 `.BJ` 行，计算时过滤沪深 A） | 2,800 | **8,492,953** | `20100630`–`20211231` | **2,800/2,800 通过**，0 不匹配，0 行上限告警（单日最大 4,683 行 `<5,900`） |
| Tushare `balancesheet` | 沪深 A 目标 4,752 只（`daily_basic` 并集 4,681 ∪ `stock_basic` 候选 4,752，`daily_basic` 并集为其子集），公告窗参数 `20100101–20210630` | 4,752 | **156,265**（覆盖 4,715 个非空 `ts_code`，37 只返回 0 行） | `f_ann_date` ∈ `[20100104, 20210630]`（最大 `20210630`） | **4,752/4,752 通过**，0 剩余失败 |
| 中债 1 年期国债收益率（RF） | 年度段 `2010–2021` 各年 `0101–1230`（严格 `<1 年`）+ 2020 拆半补齐 | 13 个分段分片（合并去重后 **2,989** 个交易日） | **2,989** | `2010-01-04`–`2021-12-30` | 合并文件 SHA256 记录于清单；日期冲突检查 0 冲突 |
| 本地 PG `index_daily`（只读快照） | `000905/000001/000300`，`[20050101,20211231]` | 1 | 12,396 | `20050104`–`20211231` | SHA256 通过 |
| 本地 PG `sw_industry_class`（只读快照） | `effective_date <= '2021-12-31'`（计算时按 #400/#404 过滤 `source_system='sw'`、`801890→640000`、`board_code` 定序） | 1 | 11,212 | 最大 `effective_date = 20211231` | SHA256 通过 |
| `stock_basic` 全量元数据快照 | baostock `query_stock_basic()` 探针已落盘结果转 Parquet | 1 | 9,088 | 证券主数据（无行情序列） | 文件 SHA256 记录于清单 |
| CH-3 对照序列 | `CH3_factors_daily_202610.xlsx` 提取 `<2022-01-04` 行 | 1 CSV | 5,332 | `20000104`–`20211231` | 来源 xlsx 与 CSV SHA256 均入清单 |

### 2.1 `balancesheet` 截断防护与重述越窗行处理（一手新证据）

- **截断审计**：4,752 只股票分两轮完成（第一轮 4,580 只成功，第二轮 resume 补齐其余 172 只；第一轮失败的 172 只在第二轮 0 重抓已成功分片的情况下用 172 次请求补齐）。全量 `fetch_stats` 汇总：**`leaf_max_raw_response_rows = 90`**（低于代码防截断阈值 95 和 Tushare 服务端硬上限 100），`total_bisect_splits = 0`——没有任何一只股票接近 100 行服务端截断点，防截断门禁确认零隐患。
- **重述越窗行发现（对 #450 样本结论的重要边界补充）**：第一轮有 172 只股票被 `HoldoutViolation` 硬门禁拦下，原因是 Tushare 在传入 `start_date='20100101', end_date='20210630'` 时，对少数重述/比较报表行返回了 `f_ann_date` 为 **2022–2024 年**的记录（推测服务端按 `ann_date` 过滤、而 `f_ann_date` 记录后续修订披露日）。本票遵循「先过滤出合法公告窗 `[sd, ed]`、仅保留 `f_ann_date ∈ [sd, ed]` 的行，绝不把窗口外 `f_ann_date` 行写入 Parquet」：全量共剔除 **`out_of_window_filtered = 695` 行**窗口外 `f_ann_date` 行。
  - **对 #404 PIT 语义的正确性论证**：#404 FF3 6 组合入池明确规定 `BE_common` 必须在形成日满足 **`f_ann_date <= F_y`**（`F_y` 为 6 月末形成日，2021 年形成日最晚不超过 `2021-06-30`）。凡 `f_ann_date > 2021-06-30` 的版本在**所有** `F_y` 形成日都尚未披露，本来就不具备时点可见性；且所有响应均 `<95` 行、未触发 100 行截断，所以剔除这 695 个越窗版本不会挤掉任何合法的 `f_ann_date <= F_y` 版本。代码中保留先滤窗后断言顺序，并有专门离线单测覆盖「`ann_date` 在窗内而 `f_ann_date` 在 2022+ 的重述行」用例。
- **`BE_common` 可见率（财报+`daily_basic` 层，尚未加 baostock `isST`/`tradestatus` 过滤）**：定义 `BE_common = (total_hldr_eqy_exc_min_int − COALESCE(oth_eqt_tools,0)) ÷ 10,000`（元→万元；`oth_eqt_tools` NULL 按 0 处理与 #404/#450 非银样本一致；银行 `total_ncl` NULL 问题与 `BE_common` 无关，且 #413 不消费 `LD`/`X_style`）。在每个形成年 `y` 的 `F_y`（6 月最后交易日）对 `daily_basic` 沪深 A 行取 `end_date = '{y-1}1231'` 且 `f_ann_date <= F_y` 最大 `f_ann_date` 的非空版本，实测各年可见率：
  - 2010: **96.04%**，2011: **96.38%**，2012: **97.18%**，2013: **96.12%**，2014: **96.05%**，2015: **97.65%**，2016: **97.21%**，2017: **96.86%**，2018: **96.84%**，2019: **96.85%**，2020: **96.82%**，2021: **97.66%**。
  - 按 #404 规则，缺可见 `BE_common` 的股票**不进入 6 组合池**（不是填 0、不是用未来版本回填）；各年 `total_mv > 0` 覆盖接近 100%。加上 PIT `isST=0` 与 `tradestatus=1` 过滤后的最终 6 组合池规模将在 baostock raw staging 后精确产出并写入 FF3 manifest。

### 2.2 `m_t` M_A（Tushare `adj_factor`）与本地 PG qfq 的一致性核验

为验证 Tushare `adj_factor` 比值能精确复现前复权跨期收益，在 8 个横跨 2012–2021 的真实交易日（`20120921, 20131129, 20150123, 20160323, 20170518, 20180712, 20190905, 20201109`）和 10 只跨板块样本股（9 只在部分日期有 PG qfq 共同行）上计算：

`rho(i, t) = close_qfq_pg(i, t) ÷ (close_raw_daily_basic(i, t) × adj_factor_tushare(i, t))`

若 `m_t` 正确且与 PG qfq 同规律，`rho` 应为每股常数 `K_i`（仅含 4 位小数因子与 2–4 位价格舍入噪声）。实测每股 `rho` 相对标准差 `3.5e-7`–`1.79e-5`、**偏离均值最大相对差 `5.5e-7`–`3.08e-5`**（如 `000002` max dev `5.5e-7`、`600276` `4.82e-6`、`600519` `7.92e-6`），与理论舍入量级一致。在因子引擎中**同一乘数同时用于 OHLC 与 VWAP** 时，价格同尺度与 `[LOW_qfq, HIGH_qfq]` 落内性由构造保证；跨股公共锚差仅影响个股绝对水平常数，跨除权比 `m(s)/m(t)` 对锚常数严格免疫。这些一致性数字将写入正式 #413 报告作为 `input_data_version` 的输入质量门禁证据。

### 2.3 RF 覆盖与 PIT 门控可用性（超出预期的完整结果）

- 中债 2010–2021 合并曲线含 **2,989 个唯一发布日期**（`2010-01-04`–`2021-12-30`），1 年期收益率范围 **1.1177%–4.2503%**（年化百分数单位）。
- 对 FF3 序列产出窗全部 **`2,799` 个目标交易日（`2010-07-01`–`2021-12-31`）**，按 #404 PIT 规则取「`t` 日之前（严格 `< t`）最近一个已发布曲线的 `y_1y`」：**2,799/2,799 天全部直接可用**，`rf_missing_direct_days = 0`——`LOCF` 与 `rf_fallback_zero_t` 兜底**一天都不需要触发**（正式 FF3 生成时仍会执行该兜底分支代码并输出计数 0，供机器复核）。
- 过程中记录的慢响应/超时与预算合规细节：中债单段全字段 HTML（含国债/商业银行/中短期票据三条曲线、3月~30年共 9 个期限列，实际返回含全部 9 列，我们只取国债曲线 `1年` 列）传输较大；2020 年度段 2 次 90s 硬超时失败后，拆为两个半年段各 1 次尝试（`51.78s` 与 `8.11s`）均一次成功；2021 年度段首次 90s 超时后按预算自动重试 1 次（`17.9s`）成功。所有尝试间隔均 `>=2.5s`（串行）。RF 合并文件与所有分段 Parquet 均已入 SHA256 manifest；后续 FF3 读取器使用合并去重文件（或其等价并集），不依赖固定 12 个 key。

---

## 3. 上游请求台账（本阶段精确计数，与配置纪律对应）

| 通道 | 本阶段实际 HTTP / 协议动作 | 预算与限流条件 | 结果 |
|---|---:|---|---|
| Tushare Pro HTTP API（`TushareHttpClient` 状态文件记账） | **10,528 次 HTTP 尝试**（状态文件 `_state/tushare_staging_budget.json` 记录当日 `10,528`）：`daily_basic` 2,801（含 1 次传输瞬断自动重试）、`adj_factor` 2,803（smoke 3 + 全量 2,800）、`balancesheet` 4,924（首轮 4,752 + 补 172） | `min_interval_s = 0.35s`（用户提供的官方积分表 200 次/分 `[链接](https://docs.qq.com/sheet/DT0FIYUxYakJ5c1FF?tab=BB08J2)` 下取 ~171 次/分）；本地保守日计数上限 30,000（官方各接口 100,000/日之下）；权限/限流立即停、传输最多重试 1 次、3 连败熔断 | **0 次权限/限流拒绝、0 批次熔断**；实测相邻启动间隔最小分别为：`daily_basic` 0.5291s、`adj_factor` 0.4833s、`balancesheet` 首轮 0.35s / 补跑 0.4227s。另本阶段之前受控小探针有 13 次脚本直调 HTTP（全 `code=0`）→ **本 session Tushare API 合计 10,541 次**。各接口当日累计均远低于 100,000 官方日上限。 |
| baostock | **0 次 login / 0 次 query / 0 次租约**（本阶段未触碰 baostock 上游） | 用户拍板 baostock 大批量稍后决定 | 保持探针结束时的 `lock_present=false`、当日 baostock 协议动作累计 41 不变 |
| 中债公开 HTTP | **15 次 GET 尝试**（含失败超时尝试；2010 段复用探针已下 HTML 0 新 GET） | 串行、间隔 ≥2.5s、每段原始尝试含重试 ≤2 次（失败二分半段各 1 次） | 12 个年度覆盖目标 **100% 达成**（11 个年度原段成功 + 2020 由 2 个半年段覆盖） |
| PG | 只读事务 SELECT（`readonly=True`），业务写 **0 行**、DDL **0 次** | 快照会话 `REPEATABLE READ READ ONLY` 或只读 session，`statement_timeout` 已设 | 未运行清库 pytest |

---

## 4. 尚缺输入与下一步选项（baostock raw 大批量需用户拍板排期）

要跑 #413 正式四组 191 因子实测，目前还缺**唯一的**大批量上游输入：

1. **baostock 按日 `fetch_astock_daily`（路线 R1）**：`2010-06-30`–`2021-12-31` 共 **2,800 个交易日** raw 日线 18 字段（含 raw OHLC、`preclose`、`volume`、`amount`、`tradestatus`、`isST`）。
   - 预算估算：约 **2,800–4,700 协议动作**（今日 baostock 已用 41，若今夜跨午夜进入次日自然日则计入新日额度，两日额度都远低于 45,000 警告线）。
   - 墙钟情景：约 **8–21 小时累计串行占用**（依据小探针 n=6 样本，非 SLA）。若安排在**非 cron 时段**分 1 小时租约批连续跑（每批之间自动 `logout/release` 并校验 SHA256 resume），可跨若干夜间窗口完成：
     - **今夜窗口**：从现在（约 23:45 CST）到 `07:00 CST` 有约 **7.2 小时**纯串行窗口（周末夜间无 morning 批实际抓取——`morning` 即使在周末触发也会被交易日门禁跳过，但我们仍按统一纪律在 `07:00–09:30` 与 `14:45–17:00` 保持静默窗护栏，绝不冒与日常批冲突的风险）。
     - 按中位数 9.8s/天节奏，7.2 小时可跑约 **2,600 天**（接近全部 2,800 天）；按含慢尾均值 26.8s/天节奏，7.2 小时可跑约 **960 天**，剩余分片留到后续允许窗口断点续跑（已完成分片 0 请求）。已写好的 `run_baostock_daily_shards` 内置 `in_cron_quiet_window` 启动护栏；若在接近静默窗时启动，外层调度循环会在到达 06:55 或静默窗前主动收尾释放租约，到允许时段再 resume。
2. **纯本地零上游收尾（无需等 baostock 即可先做的准备）**：
   - 本阶段已备齐的 `m_t`（M_A）、`daily_basic`、`balancesheet`、RF、CH-3 与 `X_industry` 可**先在本地构建 FF3 的 `SMB/HML` 部分结构测试**（但完整 `MKT/SMB/HML` 正式序列仍需全 A 含退市股 raw 收益与 `isST` 过滤，不能提前冒充正式 FF3）。因此建议不在 baostock raw 未齐时先跑正式 FF3，避免半成品误标 `approved`。
   - 可提前审计 #454 引擎对 #402 `operator_config` 的逐项符合度（纯离线代码审查 + 手算金标自测，0 上游、0 PG），这样 raw 一落地即可直接跑 191 面板——该工作属于纯本地代码/金标准备，不触碰上游或生产库。
