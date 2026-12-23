# 个股 raw 日线对拍手册（`qstock-scheduler daily`）

`daily` 是固定 CLI 对拍入口：逐源直取同一交易日的**不复权 raw** 并做字段级比较，不读写 PostgreSQL 业务表，也不生成 qfq。

## 适用场景

- 比较腾讯、新浪、baostock 对同一股票、同一交易日返回的 raw 字段。
- 排查单票行情字段差异、空数据、代码归一化和数据源故障。
- 配合 `coverage` 区分“上游对拍结果”和“库内覆盖结果”。

qfq 数据准备和恢复使用独立入口：

| 任务 | 固定入口 |
| --- | --- |
| 全市场 qfq 初始化 | `qstock-scheduler qfq-backfill` |
| 日常权威 raw、qfq 追加与事件处理 | `qstock-scheduler close`（ADR 0029 起为第一生产者·收盘后批）；`qstock-scheduler morning` 保留为次晨兜底与 T+1 面（close 的收盘门禁与历史单日补采见本文末「附：`close` 收盘门禁与历史单日补采」） |
| 冻结产物后的有界追赶 | `qstock-scheduler qfq-catchup` |
| 单票完整 qfq 人工恢复 | `qstock-scheduler qfq-refresh` |
| 库内 qfq/raw 覆盖核验 | `qstock-scheduler coverage` |

## 前置条件

- 已完成 editable 安装：`.venv/bin/pip install -e ".[sources,dev]"`。
- 使用显式股票代码；命令不查询 `stock_list`，也不需要 `PG_DSN`。
- baostock 遵守实例租约：首次实际使用时自动 acquire，命令结束释放；锁冲突返回 `baostock_locked`，不静默排队或换源。

## 命令

```bash
qstock-scheduler daily --check --codes 600519,000001 --date 20261023
```

参数契约：

- `--check`：必填，明确选择只读对拍模式。
- `--codes A,B`：必填，逗号分隔股票代码；不提供全市场模式。
- `--date D`：可选交易日，格式 `YYYYMMDD` 或 `YYYY-MM-DD`；缺省为当日。
- 对拍口径固定为 `adj=none`，输出可用 `params.adj="none"` 表明该口径。
- 命令只检查 `--date` 一天，不接受区间或交易日窗口参数。

不带 `--check`、不带 `--codes` 或传入已退出参数均为参数错误。命令不提供写库、`--all`、`--limit`、`--force`、`--throttle`、`--adj`、`--start/--end/--trading-days`。

## 数据源与字段口径

链顺序为 **腾讯 → 新浪 → baostock**，对拍会逐源直取，不按 fallback 成功即停止：

- 腾讯 amount 为万元，成交量按市场从手换算为股。
- 新浪 amount 从元换算为万元，volume 为股，turnover 从 fraction 转为百分数。
- baostock amount 从元换算为万元，volume 为股，并提供权威 `tradestatus` 与 `turn`。
- 北交所旧码只在上游请求前按官方对照表归一化；baostock 不支持的市场按 `unsupported` 披露。

请求节奏遵循各适配器与 ADR 0019：腾讯多段请求段间 0.3 秒；baostock 默认随机 50–888ms、单会话串行、单请求 60 秒超时，连续 3 个逻辑查询连接失败即停止本轮。

## 输出与退出码

重点检查：

- `params`：股票代码、交易日和固定 `adj=none`。
- `sources`：逐源 `status`、实际行、`failure_kind`、错误与备注。
- `diffs`：字段级差异及对应源；空数据和连接故障不是字段差异。

退出码 0 表示对拍完成且未发现字段差异；出现字段差异（`status="mismatch"`）、执行或源访问失败退出 1，argparse 参数错误退出 2。对拍产生差异时应阅读逐源明细，命令退出码不能被解释为“所有字段一致”。

本命令不落库、不写采集台账，也不能证明库内数据完整。库内 qfq/raw 覆盖使用 `coverage`，qfq 对外查询使用 MCP `query_daily_qfq`。

## 验证

```bash
.venv/bin/pytest tests/cli/test_daily_chain.py tests/cli/test_scheduler.py
```

真实上游冒烟只选择少量显式代码和一个交易日，记录当次样本的响应与失败分类，不外推长期可用性或全市场性能。

---

## 附：`close` 收盘门禁与单日补采（ADR 0031）

`qstock-scheduler close` 是收盘后批写库入口，参数仍为 `close [--date D] [--sections A,B] [--fallback fuyao]`（不新增 CLI flag，不支持区间或 `--force`）。内部 `cmd_close` 显式传 `close_eod=True` 调 `fetch_board_snapshot`；`sw-boards`、`limitpool`、`lhb` 等其他入口不传该开关，现役契约（含历史 `realtime_section_no_backfill` 拒收）完全不变。

**ADR 0029（#356 已实施）**：同一 `close` 入口同时承载三个非核心面——`snapshot`（全市场快照，台账 section=`market_snapshot`）、`index_daily`（9 大指数尾行缺失即补，台账 section=`index_daily`）与 `stock_daily`（当日 `stock_daily_raw` + `stock_daily_qfq` 增量，复用 `tools_morning._stock_qfq_parts` 与共享当日守卫：当日台账已 ok 且 qfq 覆盖当日则跳过并记 skip 明细）。三段在显式历史目标下按 `realtime_section_no_backfill` 拒收（ADR 0031 历史放行仍仅 `boards`/`indices`；历史补数走 `index`/`morning` 固定入口）。内部顺序仅 `stock_daily` 提前到最前，其余保持原相对次序（`zt_pool` 仍先于 `strong_stocks` 自算）；`--sections` 取值含 `snapshot`/`index_daily`/`stock_daily`；三者不进 `CORE_SECTIONS` fail-fast，逐段独立成败并落采集台账。

### 1. 统一收盘门禁（所有 close 调用先生效）

目标日 `effective` 取 `--date`（支持 `YYYYMMDD`/`YYYY-MM-DD`），缺省为执行当天 `today_str()`——**缺省不自动改成最近已收盘交易日**。`effective` 必须同时满足 `is_trading_day(effective)` 且 `effective <= last_closed_trading_day()`（交易日 15:00 起，含 15:00 整点，当天视为已收盘；不额外硬编码等到 15:30）。任一不满足即整体拒绝本次 close（覆盖交易日开盘前与 09:30–15:00 盘中、以及过去或当天的非交易日目标）：

- 响应所有请求段 `status="error"`、`detail="close_target_not_closed"`、`error_kind="unsupported"`（非 `upstream_unreachable`），全部进 `failed_sections`；CLI 退出码 1，响应顶层带 `detail="close_target_not_closed"`。
- **零上游请求、零业务表写入**；每个请求段只落一条审计 `collection_log`（`status="error"`、`error_kind="unsupported"`、detail 含 `close_target_not_closed` 与原因）。
- 门禁放行后：`indices`（当日及已收盘历史）统一走逐源日期证明；`boards` 当日走 current，显式历史目标（`effective < today`）走下方历史 trend 路径；zt_pool/strong_stocks/lhb 不变。

### 2. 当日目标（`effective == today`）行为

- `boards` 继续 `fetch_boards` current（生产申万官网单源），表内 `source` 为 `NULL`；`indices` 走第 3 节逐源日期证明（不再沿用非 close 路径对 `trade_date=None` 的容忍）；zt_pool/strong_stocks/lhb 不变。
- `--fallback fuyao` 仅当日 `indices` 主源链全败（含网络全败与日期证明全败）后按 ADR 0026 灾备降级（`trade_date` 取本地交易日历并披露缺失字段；若降级日期与目标日因时钟异常不等则拒绝写入并报 `date_mismatch`）。非 close 当日 indices 路径完全不变。

### 3. indices 逐源日期证明（当日 `D == today` 与已收盘历史 `D < today` 通用）

**indices（腾讯→新浪逐源日期证明）**

- 逐源串行候选验证（单源连接/普通异常沿用 `DEFAULT_MAX_RETRIES=2` 同源重试，异常失败记 `attempted_sources` 后转下一源）。非空列表须**每个元素都是 dict 且 `trade_date` 非空并等于 `D`**：任一行日期缺失/不符/结构不可验证即该源结果作废、**不做同源重试**（`attempted_sources` 记 `failure_kind="other"`（ADR 0007 词表）与 `reason="date_mismatch"`、`attempts=1`）、不写任何行并转下一源。
- 主源验证通过后在**当前候选源内**做白名单补漏 `_patch_major_indices([当前源], data)`；补漏返回的所有行同样须 `trade_date == D` 且结构有效，否则整源作废、零写入并转下一源。补漏自身的网络/上游失败沿用 `patch.failed` 非致命披露（成功台账 detail 记 `patch_failed=code:error_kind`），不拖垮已通过验证的主源行。
- 空列表 `[]` 为正常空、不触发 fallback：section `status="ok"` + `empty_kind="no_data_for_date"`、`rows=0`、台账 `status="empty"` / `error_kind="no_data_for_date"`，不再请求后续源，也不误报为 `date_mismatch`。
- 全部源都无法提供有效日期证明：section `status="error"`；纯日期/结构失败时 `error_kind="date_mismatch"`、`detail="date_mismatch"`（错误说明在 `error` 字段），若 `attempted_sources` 中混有连接故障且无成功源则聚合为 `upstream_unreachable`（不把上游不可达伪报成日期不符）。`market_indices` **本段零业务写入**，库内既有旧行不删不改；台账 `section="indices", status="error"`。
- **`fuyao` 降级边界**：当日目标在主源链全败（网络或日期证明）且显式 `fallback="fuyao"` 时可执行 `degrade_market_indices`，响应与台账披露主源失败原因、`missing_fields`（`volume_ratio=NULL`）与本地日历归因；历史目标即使传 `--fallback fuyao` 也不调用 `degrade_market_indices`、不写本地日历猜测行，响应 `note` 与台账 `detail` 披露 fuyao 历史禁用。

**boards（申万官方 trend，仅显式历史 `D < today`，验证 `bargaindate` 映射的 `trade_date`）**

- 适配器：生产实例化 `SwSResearchAdapter`（自带 0.4s 串行节流、≤2 req/s、串行不并发）；测试注入 `adapters` 时用注入链实现申万专属协议。先 `fetch_sw_board_list_with_fallback` 取板块清单（失败则 section `boards` error、台账 `section="boards", status="error"`、零业务写），再逐板串行 `with_retry_fallback(..., DEFAULT_MAX_RETRIES)`：优先调用 `fetch_sw_board_trend_rows(board)` 取未过滤全历史，**先验全部行 `trade_date`（由 `bargaindate` 映射）均为非空字符串**（任何 `bargaindate` 缺失/无法解析即日期/结构不可验证，触发整段拒收；其他合法历史日期 `trade_date != D` 不触发不符拒收），再筛出 `trade_date == D` 的行验证 `board_code`/`board_type`（筛后为空为该板正常空）；适配器未实现 `fetch_sw_board_trend_rows` 时回退 `fetch_sw_board_history(board, D, D)` 并要求返回切片每行 `trade_date == D`。
- **日期/结构污染 → 整段零业务写入**：循环期间只把已验证行存内存（不写库），验证每行均为 dict、`trade_date == D`、`board_code`/`board_type` 与该目标板一致。一旦发现任一行不符/不可验证：立即停止剩余板块请求（响应 `polluted_board` 披露污染板块与原因）、`conn.rollback()`，绝不调用 `upsert_board_history`/`_upsert_section`；section `status="error"`、`error_kind="date_mismatch"`、进 `failed_sections`、CLI exit 1，落一条台账 `section="boards", status="error", error_kind="date_mismatch"`，库内既有行不动。
- **部分逐板上游失败 / 熔断 → 保留已验证行但不就绪**：某板 `AllSourcesFailed` 不丢弃其他已验证成功行；记录 `failed_boards`（code/name/error/error_kind）、维护连续失败计数并在 ok/empty 响应时重置；连续失败达 `CIRCUIT_BREAKER_CONSECUTIVE_FAILURES=10` 时熔断停止剩余板块并披露 `aborted=True`/`abort_reason`。循环结束一次性 `upsert_board_history(conn, verified_rows, "swsresearch")` 幂等写入：有任何失败或熔断时 section `status="error"`、`error_kind` 由失败 attempted 聚合（非 None）、`written_rows` 为本轮实际写入行数、进 `failed_sections`、**CLI exit 1**（不因库里有行而就绪）；台账一条汇总 `section="boards", status="error", source="swsresearch", rows=written, error_kind=<聚合>`（detail 含 `trend`、失败板块与熔断信息）。
- **正常成功 / 正常空**：无上游失败且写入 >0 → section `status="ok", source="swsresearch", fetch_method="trend"`，`planned_absent_fields` 与现役 boards 相同，台账 `section="boards", status="ok", source="swsresearch"`（detail 含 `trend`）；无失败且全空 → section `status="ok", empty_kind="no_data_for_date", source="swsresearch"`，台账 `status="empty", error_kind="no_data_for_date"`。台账 section 名统一为 `boards`（readiness 读取口径），不写 backfill 的 `market_boards` section 台账。
- **重跑与来源口径**：不走 backfill 的按窗口台账跳过守卫，也不因库内已有行而跳过验证；同日重跑仍逐板请求上游并验证后再按 `(trade_date, board_type, board_name)` 幂等写入 `source='swsresearch'`（覆盖同键 current 行时 `source` 同步变为 `'swsresearch'`）。
- **历史边界与成本披露**：板块清单取当前清单（不等于历史全时点板块全集）；上游 trend 实际深度受当前官网能力限制（#261 于 2026-12-18 样本实测为 2014-02-21 起且存在缺日与 T+1 发布滞后，单轮样本不外推）。全量约 155 板 = 约 155 次串行 trend 请求（按 0.4s 节流估算数分钟量级，实际视上游响应而定）。

### 4. 生产补采授权与技能边界

- **代码完成 ≠ 已执行生产补采**。对 `qstock_prod` 运行历史 `close` 前须单独获得用户授权并完成预检（记录目标库、目标日期、库内当前最大日期与预计断点、预计上游请求数、写入表 `market_boards`/`market_indices`、耗时上限、备份与恢复方式；预检不符停止）。本实现票未执行任何生产补采。
- `daily-review` / `limit-up-analysis` 历史模式仍禁止自动调用采集/写 CLI；需要补数时由操作者单独显式执行。
- 验证：`pytest tests/cli/test_close_eod_date_gate.py tests/cli/test_realtime_section_guard.py tests/cli/test_scheduler.py`。
