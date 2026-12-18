# 2026-12-18 RC1 生产追赶与每日复盘增量评估（#252）

## 范围与基线

- RC1 正式候选基线仍为 #240 记录的提交与工件；本报告不重写其通过结论。
- 本次新增代码修复：`5284b69`（已验证提交水位门禁）、`4b602d2`（追赶水位披露与旧 schema 显式错误）。两提交已进入当前分支，晚于 #240 的候选标记。
- 本次生产目标为 `qstock_prod`、窗口 `20261214–20261217`，复盘目标为 `20261217 close`。
- 源数据库连接显式使用 `noasasme@localhost/qstock_prod`，PostgreSQL 18.7。

## 已验证事实

### 1. 恢复与 qfq 追赶

- 新的完整备份与隔离恢复验证通过：22 表、360 固定抽样行、8 个真实 stdio MCP 查询，上游请求 0；工件在 `files/prod-catchup-252_20261214_20261217/restore-acceptance/`。
- `688121`、`688496` 的 qfq-refresh 均 `status=ok / stage=restored`；它们的完整响应末日期为 `20261203` / `20261210`，不是停牌或退市证明。
- 新基线 schema 2 记录两票 `verified_commit_lag`；`qfq-catchup` 首轮最终 `status=ok`（经同 manifest resume 后），`appended=20892`、`new_initialized=0`、`applied_events=22`、`pending_unresolved=0`。
- 最终 `stock_daily_qfq`、`stock_daily_raw` 最大日期均为 `20261217`，四日窗口各 20,892 行；pending=0，窗口 `adjustflag=3`=0。
- coverage 结果仍有 `002717`、`688121`、`688496` 四日 `expected_absent`；这是已披露的逐票水位边界，不宣称三票历史完整。

### 2. 当日市场数据

| 对象 | 最终状态 |
|---|---|
| `market_snapshot` 20261217 | 5583 行，腾讯源，API 日期确认 |
| `market_indices` 20261217 | 7 个主要指数 |
| `market_boards` 20261217 | 155 行，申万官网 current |
| `zt_pool` 20261217 | 47 行；跌停/炸板子池传输失败 |
| `index_daily` 20261214–20261217 | 7 指数各 4 行，覆盖验证通过 |
| `strong_stocks` 20261217 | 0 行；因 20261216 zt_pool 输入缺口正常 empty |
| `lhb_basic` 20261217 | 47 行；上交所及营业部子榜部分失败 |

### 3. 每日复盘产物

- 报告：`skills/daily-review/reports/daily_review_20261217_close.md`。
- 结论：`daily_review.close` 已通过 MCP `save_conclusion` 插入，并由 `query_conclusions` 回读为唯一一行，`report_path` 与报告文件一致。
- 涨停子结论：`limit_up.close` 已插入并回读为唯一一行；因昨日涨停池缺失，`promote` 返回 `insufficient_data`，梯队、晋级率、龙头与偏离值降级，未手算补造。
- 本次报告明确披露 8 项数据缺口：qfq 三票水位边界、14–16 日快照缺失、16 日涨停池失败、17 日跌停/炸板失败、申万 trend 缺日、龙虎榜子项失败、`MX_APIKEY` 缺失、MCP 无申万成分字典查询入口。

### 4. 自动化门禁

- 核心测试：`.venv/bin/pytest -q tests/` → `1066 passed`。
- 技能测试：`.venv/bin/pytest -q skills/indicator-tools/tests/ skills/daily-review/tests/` → `113 passed`。
- 类型检查：`.venv/bin/mypy src/qstock_mcp` → 77 个源文件零错误。
- 外部契约：`scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json` → `ok=true`，MCP/CLI 无差异。
- 新增 #253 测试：基线正例、反例（hash、窗口、pending、mixed、rows、首末日、anchor、最新提交）、追赶水位披露、基线/旧 schema 篡改拒绝均通过。

## RC1 功能完备性评估

### 结论

**RC1 的正式 CLI + MCP 核心门禁在原 #240 证据下成立；本批生产链路也已完成一次真实端到端闭环，但“整体生产可用”仍不是一个无保留的结论。**

### 成立的部分

- 13 个 MCP 工具与 27 个 CLI 命令的外部契约校验通过。
- 备份/恢复保真、历史水位基线、有界追赶、指数/快照/板块/涨停池/日线查询链路均有本次生产证据。
- `qfq-restore-baseline` 与 `qfq-catchup` 已验证提交水位修复可处理本次两票早末日，同时保持无证据 fail-closed。
- 每日复盘可产出合法 Markdown 并完成结论落库/回读。

### 仍需披露或修复的完备性缺口

1. **每日复盘的前 75 行业归属**：MCP 没有 `sw_industry_class` 查询入口，技能又禁止直查数据库；本次覆盖率 0/75，行业聚类无法形成。这是消费面功能缺口，不是数据缺失。
2. **涨停子技能昨日缺失语义**：昨日 `zt_pool` 缺失时 `promote` 返回 `insufficient_data`，未输出今日 ladder；与技能“今日梯队照常分析、仅晋级率降级”的期望存在衔接缺口。
3. **数据源可靠性**：16 日 THS 涨停池失败、17 日跌停/炸板失败、申万 trend 回补超时、龙虎榜上交所及部分营业部失败、`MX_APIKEY` 未配置。前 75 和当日核心指标可降级出报，但这些不是全量生产保证。
4. **历史窗口不完整**：14–16 日快照/历史实时盘面无法事后重建；本次只恢复了 17 日完整复盘所需的核心新数据，未把 14–16 日历史快照伪造为已补齐。
5. **产品边界**：#240 已声明四个 skill 不是 RC1 独立完备产品，本报告不推翻该边界；正式发布、生产角色/MCP_PG_DSN 切换、tag 推送和外部 client 切换仍未执行。

## 后续分流

- 每日自动未对齐原因诊断：已建 #254，按用户决定暂不实施，不阻塞本报告。
- 生产消费面行业查询、`promote` 昨日缺失语义、数据源重试/降级策略应分别建票或补充到后续迭代；本次没有静默修改技能或放宽门禁。
- 生产角色授权、`MCP_PG_DSN` 切换、tag/Release 推送保持未执行，需单独授权。
