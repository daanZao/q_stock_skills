# 固定口径派生重放与交付手册（#224）

适用场景：以 #223 冻结并恢复的直接接口事实为基线，在可证明完整的连续窗口内重放 `strong_stocks`，完成全量机检、独立抽样与派生工件导出，为 #215/#216 消费者迁移提供明确结论。冻结后追加输入以导出时生成的实际有效输入快照绑定，不能只用旧根 manifest 的窗口或哈希代表追加后的输入。本入口不做直接数据采集（zt_pool 追加冻结归 #229），不做消费者迁移、生产导入或切读。

## 1. 边界与完成语义

- 固定入口 `qstock-scheduler derived-replay`，核心层 `derived_replay.py`；默认仅允许 `qstock_test*`。#218 在生产追赶后可经 CLI 并显式设置 `QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true` 运行，且必须同时提供 `--export` 和经 `pg_restore --list` 验证的 `--backup`。核心层直接调用默认 `allow_production=False`，同样只允许测试库；生产直接调用必须显式传入 `allow_production=True`，并满足同一生产写开关、导出和备份约束。纯本地重放，`upstream_requests` 恒为 0，缺事实只报告缺口，不自动转为重新采集。
- 派生计算显式读取 `stock_daily_qfq` / `zt_pool` / `stock_list` 等冻结事实；qfq 初始化、每日来源与事件版本以 ADR 0021 为准。#215 已将 close/limitpool 公共强势股入口委托同一核心，#216 已完成 skills 的 qfq 消费迁移。
- 规则不变（ADR 0012）：60 交易日 qfq 收盘新高 ∪ 近 10 交易日 `zt_pool` 涨停 ≥ 2 次。窗口外 60/10 日窗前输入只作计算输入，不写作目标输出。
- 输入完整性：每个目标日先核验 60 日 qfq 窗（窗口内每个交易日全市场有行）与 10 日 `zt_pool` 窗（每日有 ok/empty 采集台账）。`zt_pool` 缺失是输入缺口，不是零涨停；不完整日不写派生行、不判完整交付，不得只算单一分支冒充完整并集。
- 含 `adjustflag=3` 窗口对 60 日新高分支整窗不可用（#226）：相关股票不取 `2` 行拼凑，只作隔离披露；`adjustment_status` 非空为 pending 披露，同样只影响新高分支。多次涨停分支仅依赖 `zt_pool`，两者均不受影响。窗口完整性按可用 Universe 判定，隔离/pending 清单单独披露。
- 申万：历史只读官网 trend/current 落库行（`check_sw_window`），缺日披露不转自算、不引入当前成分历史回看；成交额加权自算仅供研究/诊断（`compute_sw_fallback_rows` 以 `today` 强制当日边界），与官网指数未证明对齐，不进入正式报告，非价格字段可计算但保留 pending/混合隔离披露，不落历史序列。
- 成功日事务内整日替换 `strong_stocks`：空结果日清除旧行、修订后落选行不残留；失败日保留旧版本并可断点重试。
- 派生交付不等于消费者迁移或生产切读完成；输入变化后必须重算受影响结果，不导入陈旧派生快照。

## 2. 前置

1. #223 冻结工件经 `direct-restore` 恢复到目标 `qstock_test*` 库（qfq、zt_pool、reference、sw 四族）；#229 追加冻结后使用其新 manifest。#218 这类冻结后追赶场景继续传原 #223 根 manifest 作为 `frozen_baseline`，导出必须生成覆盖实际 60/10 日输入窗的 qfq、zt_pool、zt_pool 台账内容快照；根 manifest 截止日早于派生截止日时，不得省略这些有效输入快照或宣称旧族哈希覆盖追加数据。
2. 目标完整窗口以冻结证据为准：#224 的基准窗口为 **20261126–20261201（4 个交易日）**，其中 20261113–20261125 为 zt_pool 输入期，不作目标输出；#218 以生产实际可证明连续窗口为准。
3. 执行预检记录：目标库、窗口、当前最大日期、预计断点命中数、上游请求数（必须为 0）、写入表（`strong_stocks`、`collection_log`）、耗时上限与备份/恢复方式；预检不符即停止。

## 3. 命令

```bash
# 重放 + 断点续跑（已有 ok/empty 派生台账的日期跳过）
PG_DSN=postgresql://localhost/qstock_test \
.venv/bin/qstock-scheduler derived-replay --start 20261126 --end 20261201

# 输入修订后整窗强制重算（原子替换，落选行不残留）
PG_DSN=postgresql://localhost/qstock_test \
.venv/bin/qstock-scheduler derived-replay --start 20261126 --end 20261201 --force

# 全量机检 + 独立抽样全过后导出派生工件，绑定 #223 输入哈希
PG_DSN=postgresql://localhost/qstock_test \
.venv/bin/qstock-scheduler derived-replay --start 20261126 --end 20261201 \
  --export \
  --input-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --report-dir files/derived-delivery-224_20261126_20261201
```

任一目标日计算失败 exit 1；参数错误 exit 2。`--export` 缺 `--input-manifest` 按参数错误处理；机检或抽样未过不导出。

#218 生产重放必须强制导出并使用可验证备份：

```bash
QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true PG_DSN=postgresql://localhost/qstock_prod \
.venv/bin/qstock-scheduler derived-replay --start 20261126 --end 20261211 --force \
  --export --backup files/qfq-production-218_20261207_20261211/backup/qstock_prod_before.dump \
  --input-manifest files/direct-delivery-229_20120101_20261204/manifest.json \
  --report-dir files/qfq-production-218_20261207_20261211/derived
```

## 4. 输出与台账语义

响应含 `window`、逐日 `days`、`summary`（ok/empty/input_incomplete/failed/skipped）、`delivery_complete` 与 `upstream_requests`。`delivery_complete=true` 当且仅当窗口内每个交易日都有 ok/empty 派生台账（含断点跳过日）；存在 input_incomplete 或 failed 时必为 false。

派生重放的台账 section 为 `strong_stocks_derived`，与公共自算的台账（section `strong_stocks`、source=selfcalc）区分。本手册中「台账」指 `collection_log` 行（`section` 区分来源），「`strong_stocks` 表行」指派生数据行本身——行内没有来源列，不能据表行区分公共自算与派生重放；不存在名为 `strong_stocks_derived` 的表，该字符串仅是派生重放的台账 section 值。

台账状态取值：

| status | error_kind | 含义 |
|---|---|---|
| `ok` | — | 完整重放，整日替换成功 |
| `empty` | — | 输入完整、空结果日，当日旧行已清除 |
| `error` | `input_incomplete` | 输入缺口（detail 列缺日清单），未写派生行、旧行保留 |
| `error` | `derived_failed` | 计算/写入失败，旧版本保留，可重试 |

## 5. 机检、抽样与派生工件

`--export` 先执行全量机检（`verify.json`）：逐日重算输入完整性与派生结果，与库内行逐字段比对（证明覆盖、原子替换、修订落选不残留），检查窗口外无派生台账，输出整窗 `content_sha256`。随后独立抽样（`sample.json`）：固定种子（缺省 20261209）在 Python 侧重算规则复核入选理由与负例；抽样不替代全量覆盖证明，申万官网与本地加权不作逐值相等断言。

全部通过后写出 `manifest.json` + `data/strong_stocks.jsonl.gz`：`input.role=frozen_baseline` 绑定根 manifest 路径/文件哈希/run_id/各族冻结内容哈希；`effective_inputs` 记录实际参与计算的 qfq（60 日窗）、zt_pool（10 日窗）与 zt_pool 完整性台账的窗口、列集、行数和内容哈希，并记录 stock_list 的当前行数和内容哈希。旧根 manifest 的截止日只表示冻结基线，有效输入哈希必须来自重放时的当前库；重跑导出会重算这些哈希，输入追加或修订可据此核验。另记录 `rule_version`、`implementation_version`、目标窗口、输出行数与内容哈希、机检与抽样结论；`consumer_migration_allowed` 给出是否允许进入 #215/#216 的明确结论。测试库导出记 `production_imported=false`，#218 在生产库直接重放记 `production_imported=true`，两者均记 `consumer_migrated=false`；生产派生完成不等于 #219 切读。#247 已在历史 `qstock_prod` 以只读事务重导出 20261126–20261211 的可验证 schema 2 工件，输出哈希与 #219 最终值一致；证据见 `docs/research/2026-12-15-derived-provenance-247.md`，原 #218/#219 工件保留。清单等内容输入变化后必须重放，不得沿用旧输出哈希（#219）。

## 6. 断点续跑、重算与灾难恢复

- 断点：非 `--force` 时已有 ok/empty 派生台账的日期跳过；input_incomplete/failed 日在输入修复或故障消除后重跑同一命令即可续跑。
- 崩溃安全：整日替换与台账分批提交时，无 ok/empty 台账的日期会被重跑，替换幂等。
- 结果变更靠重算，不靠删除：派生重放的输出由冻结输入决定，公共 close/limitpool 自算读库内当前事实，两者都按日整日原子替换并追加台账，落选行随替换清除。输入修订后按 §3 对受影响窗口加 `--force` 重放。本入口不提供按窗口删除 `strong_stocks` 数据行的操作，删行不产生正确性，只制造缺口。
- 本入口不删除、不回滚台账：`collection_log` 是 append-only 审计表（`docs/database-dictionary.md`），派生台账只用于断点跳过与审计，重跑追加新行、历史行保留。要强制重算用 `--force`，不需要删台账解锁。下一条的整库备份恢复把整库回到备份时点，不属于按窗口删行。
- 生产灾难恢复：执行前必须提供经 `pg_restore --list` 验证的 `--backup`（§1、§3）。需要回到执行前版本时保持停服，按 `docs/restore-acceptance-cli.md` 恢复完整备份并执行恢复保真检查；不做按窗口的部分回滚——`strong_stocks` 行没有来源列，公共自算与派生重放写同一张表，按日期删行会同时删除公共自算结果，并留下指向空数据的自算 ok 台账。
- 测试库：`qstock_test*` 可随时 drop 重建后重新 `direct-restore`。
- 输入或结果出现差异时，用重算与追加台账澄清；不删除 `zt_pool`、`strong_stocks` 数据行或任何 `collection_log` 台账行来掩盖差异。
