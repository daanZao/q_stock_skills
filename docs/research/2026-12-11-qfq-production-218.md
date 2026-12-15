# #218 生产导入 qfq 交付产物与缺口追赶执行报告

日期：2026-12-11  
目标库：`qstock_prod`  
恢复目标日：20261211  
结论：**生产导入、冻结后追赶和受影响派生重放已完成；生产切读未执行，继续停服等待 #219。**

## 1. 前序与执行边界

- #217、#223、#224、#215、#216、#220 均已关闭。#223 根 manifest 为 `delivery_complete=true`，qfq 为完整生产候选，冻结窗口 20120101–20261204，Universe 哈希为 `1b704e9a494a3c37e2b1cc961b3427d7ef74d3c68bde9bc689e3795b76faa910`。
- `qstock_prod` 是新建库，四族 `direct-restore` 均有 dry-run/正式恢复报告和逐票哈希核验；本次没有重复清表或重复导入，没有执行生产默认全市场 qfq 回填。
- 用户在 implement 流程中明确授权开始 #218 并指定 `qstock_prod`。全程单进程串行；#219 前保持停服，不回退 legacy/hfq，不删除旧表。
- 预检、备份及派生预检分别见 `files/qfq-production-218_20261207_20261211/preflight.json`、`derived-preflight.json`。完整 PostgreSQL custom dump 为 `backup/qstock_prod_before.dump`，SHA256 为 `ef990cc389f4a8b309aa80386376fed717d908118d89faa4b31d0531e554a5c0`，已通过 `pg_restore --list`。冻结 qfq 逻辑工件与提交台账工件也均可定位并已完成恢复核验。

## 2. 固定入口与审查修正

新增 `qstock-scheduler qfq-catchup`，复用 #217 的 `run_incremental_acceptance`：

- 强制 #217 `verified/allow_223`、零 pending、#223 完整生产交付和显式 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`；首轮按根 manifest 定位 qfq 家族 manifest、校验 SHA256，并绑定库内冻结截止日、行数和 Universe。
- 备份必须可列出；resume 必须匹配窗口、备份和 Universe，并核验成功日库内 raw/qfq 覆盖后才跳过。逐票超时日记为失败，不允许后续 resume 误判成功。
- 日常追加默认仍拒绝较早缺失日期；只有 resume 显式允许补历史缺行，已存在历史行保持幂等。
- 内部候选事件恢复补齐 `max_runtime_seconds=7200`，避免生产单票刷新以 `invalid_args` 失败。

生产 `derived-replay` 复用 #224 核心，强制生产开关、可验证备份和 `--export`，确保全量机检与独立抽样不被跳过；生产 manifest 明确 `production_imported=true`、`cutover=false`。

两轴代码审查提出的生产备份/恢复、旧汇总跳日、前序证据、超时误标、根/家族 manifest 层级和派生强制复核问题均已修正。

## 3. 追赶过程与请求消耗

冻结后追赶窗口为 `(20261204,20261211]`，即 20261207、08、09、10、11 共五个交易日。首轮与四次续跑均保留独立 summary（`incremental-summary[-first/-second/-third/-fourth].json`），最终 `incremental-summary.json` 为 `status=ok`、`failures=[]`，四个成功日跳过、仅重试 20261207。

- 首轮 baostock 网络接收失败和候选事件恢复失败被保留；后续逐日重取、单票完整刷新和顺序补偿完成。
- 20261207 首轮缺行通过显式 resume 补齐；002438 及 20261207 的 5 个候选事件经完整刷新和最终复核稳定。
- 总追赶墙钟时间约 3,577 秒（含失败续跑）；baostock 当日协议消耗为 login 8、logout 8、query 461、page 128，**合计 605**，低于 45,000/50,000 预算阈值。租约已释放。
- THS/申万初次失败源于 macOS 系统代理 `127.0.0.1:7897` 拒绝连接。仅对 `data.10jqka.com.cn` 和 `www.swsresearch.com` 设置 `NO_PROXY/no_proxy` 后恢复，未改变数据源、未并发请求或调低 THS 退避。
- #248 已补充 58 个混合隔离代码、THS/申万逻辑请求与可重建重试边界、逐日事件/新增股票实际结果及申万追加范围决策，见 `docs/research/2026-12-15-qfq-production-evidence-248.md`。申万失败命令的精确重试次数无原始记录，补记明确标为不可重建。

## 4. 最终 qfq/raw/事件证据

详见 `files/qfq-production-218_20261207_20261211/qfq-postflight.json`、`mixed-quarantine-verify.json`、`query-smoke.json`。

| 项目 | 结果 |
| --- | --- |
| qfq | 13,110,852 行，5,226 股，20120104–20261211 |
| 可用 qfq | 5,168 股；另有 58 只混合响应股票整窗隔离 |
| adjustflag | `2` 13,104,093 行；`3` 6,759 行 |
| 新增股票 | `301661`，显式单票初始化，查询至 20261211 |
| raw | 仅 20261207–20261211，共 26,123 行；逐日 5,224/5,225/5,225/5,225/5,224 |
| raw_identity | 41,476 行参与逐字段比对，与权威 raw **0 差异** |
| 事件 | 44 条、44 只股票，20261207–20261211 |
| pending | **0**；清表和隔离行未用作健康证据 |
| 混合隔离 | 58 个窗口冻结截止日前业务哈希全部一致；001239 查询仍返回 `mixed_adjustflag` |

raw 未补冻结截止日前历史，也未从 qfq 反推。600519 与 301661 的纯读查询均到 20261211，pending 为 false。

## 5. 直接事实追加与派生重放

- THS 三池按逐日串行、每池每日一次和池间 20 秒退避追加 20261202–20261211 共 8 个交易日，新增 862 行，zt_pool 总计 2,714 行；每日均有成功台账。12 月 2 日的初始代理故障台账保留，成功重试未覆盖历史审计。
- 申万 20261211 current 写入 155 行。20261210 trend 155 个板块均为官方空响应、零请求失败；保留该缺口，不以自算或 current 拼接历史。
- `derived-replay --force --export` 在 20261126–20261211 共 12 个交易日重放，**3,284 行**，上游请求为 0。
- 全量机检 12/12 日通过，无陈旧/落选残留、无窗口外派生日；独立抽样 80 项全部通过。
- 输出内容哈希：`8c2078e0dc32a401cd14ac0f2df3d0d4c340a4c55f4bde510e0758eb2903703b`。工件为 `files/qfq-production-218_20261207_20261211/derived/`。

## 6. 自动化验证与遗留项

- 最终完整核心回归：**1,102 passed、1 failed**。失败为既有的 `tests/test_pg_reset.py::test_shared_runner_lock_rejects_second_pytest`：测试期望“另一个 pytest/live 进程”，实际 runner-lock 文案为“另一个测试 runner”，与本次修改无关，未改动该测试。
- 受影响回归：62 passed；indicator-tools：97 passed。
- `qfq_acceptance.py`、`tools_daily.py`、`derived_replay.py`、`scheduler.py` mypy 通过；`git diff --check` 通过。`repository.py` 全文件 mypy 另有原有的 psycopg2 stub 缺失及第 797 行类型错误，本次未修改这些位置。
- #218 完成不等于生产切读或旧表退出完成。#219 验收前继续停服；旧内部模型清退归 #230，物理表删除归 #221。
