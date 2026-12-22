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
| 日常权威 raw、qfq 追加与事件处理 | `qstock-scheduler close`（ADR 0029 起为第一生产者·收盘后批）；`qstock-scheduler morning` 保留为次晨兜底与 T+1 面 |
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
