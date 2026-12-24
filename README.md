# q_stock_skills

**让 AI agent 直接获取 A 股数据、执行分析并沉淀结论。**

项目核心交付是可接入 Claude Code / Kimi Code 等客户端的 **MCP 数据服务**和统一的 **`qstock-scheduler` CLI**，同时附带四个可独立加载的 **agent skill**。数据落 PostgreSQL，采集与补录由 CLI 执行。`v0.1.0-alpha` 以 CLI + MCP 为正式验收核心；skill 当前作为 MCP 的集成消费与验证工具，后续继续打磨，不视为四个独立完备产品。

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)](pyproject.toml)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-336791)](src/qstock_cli/sql/)
[![MCP](https://img.shields.io/badge/Protocol-MCP-6f42c1)](src/qstock_mcp/server.py)

## 为什么用它

- **数据与分析一站式接入**：个股、指数、板块、龙虎榜、涨停池、资讯、基本面与分析结论。
- **为 agent 设计**：统一 MCP 工具、自描述 JSON、明确的错误分类，无需理解底层数据源细节。
- **历史数据可准备**：按交易日窗口回补与整窗刷新，用覆盖核验确认数据是否就绪。
- **日常采集可调度**：次晨批、收盘后批和单数据面命令共用同一 CLI。
- **结果可复用**：分析结论持久化，四个 skill 覆盖指标计算、SEPA、每日复盘与涨停分析。

## 核心组成

### MCP 数据服务

| 能力 | 内容 |
| --- | --- |
| 统一查询 | 固定 qfq 个股日线、指数日线、全市场快照、盘面与板块数据 |
| 基本面与资讯 | 基本面透传、妙想自然语言查数、资讯搜索与查询 |
| 结论存储 | 通用 JSON 结论表，供不同分析 skill 复用 |

市场数据与 schema 的生产写方是 `qstock-scheduler`；MCP 消费库内数据。资讯与业务产物是指定的 MCP 写例外，职责决策见 ADR 0022。

当前边界（2026-12-20）：MCP 恰好 14 个工具（#294 票 A 新增 `query_amount_rank`），已退出 #237 时点保留的四个市场写工具（`import_board_classification`、`import_sw_industry_meta`、`fetch_market_snapshot`、`fetch_board_snapshot`）；市场数据与派生只经 `qstock-scheduler` CLI 写入，CLI 共 36 个命令，含 `sw-dict --file PATH`（与 `--url` 互斥，固定 `sw`）、`sw-meta` 导入命令、热榜快照 `hotpool`、qfq 事件旁证 `qfq-event-witness`（#314，只读）、三大报表落库 `financials-store`（#331，手册 [docs/financial-statements-cli.md](docs/financial-statements-cli.md)）与个股公告列表 `stock-notice`（#329，手册 [docs/stock-notice-cli.md](docs/stock-notice-cli.md)）、旧源 `zt_pool` 修复 `zt-pool-repair`（#435，手册 [docs/zt-pool-repair-cli.md](docs/zt-pool-repair-cli.md)）。`mx_search`/`save_conclusion` 保留为指定写例外。外部契约快照见 [docs/contracts/qstock-external-contract.json](docs/contracts/qstock-external-contract.json)，生成/校验脚本为 `scripts/qstock_external_contract.py`（capture/verify），黑盒测试为 `tests/integration/test_external_contract.py`。

### Agent skill

| Skill | 用途 |
| --- | --- |
| [`indicator-tools`](skills/indicator-tools/) | MA、MACD、BOLL、RSI、相关性、晋级率等指标计算管道 |
| [`sepa`](skills/sepa/) | SEPA 方法论选股与判断 |
| [`daily-review`](skills/daily-review/) | 每日市场复盘、数据就绪检查、报告与结论落库 |
| [`limit-up-analysis`](skills/limit-up-analysis/) | 涨停结构、连板梯队、题材归因与龙头分析 |

## 安装与接入

要求 **Python ≥3.11** 和一个 **PostgreSQL** 数据库。

### 1. 安装

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[sources,dev]"
```

同一次安装会注册 `qstock-mcp` 和 `qstock-scheduler`。

### 2. 配置 MCP client

```json
{
  "mcpServers": {
    "qstock": {
      "command": "/path/to/q_stock_skills/.venv/bin/qstock-mcp",
      "env": {
        "MCP_PG_DSN": "postgresql://qstock_mcp@host:5432/qstock"
      }
    }
  }
}
```

把 `command` 换成实际绝对路径，并设置自己的数据库连接串。保存后重启 client。

> 这是 stdio MCP server，由 client 自动拉起，**不需要手动启动常驻服务**。GUI client 不一定继承 shell 环境变量，因此 `MCP_PG_DSN` 应写进配置的 `env`。
>
> 当前契约（2026-12-16 #239）：MCP 的 11 个 DB 工具只读 `MCP_PG_DSN`，缺失时返回统一配置错误且不回退到 `PG_DSN`；`mx_search` 在调用 MX 上游前先预检该配置。CLI 与核心默认使用 `PG_DSN`；stdio MCP 启动本身不依赖 PostgreSQL 可达。受限角色授权 SQL、回滚与操作手册见 [docs/mcp-pg-role.md](docs/mcp-pg-role.md)；生产角色授权未执行。

<details>
<summary>可选环境变量</summary>

| 变量 | 说明 |
| --- | --- |
| `MCP_PG_DSN` | MCP 受限账号连接串：MCP 的 11 个 DB 工具只读该变量，缺失返回统一配置错误，不回退到 `PG_DSN` |
| `PG_DSN` | CLI/核心写账号连接串；MCP 不读取 |
| `MX_APIKEY` | 妙想开放平台 apikey，仅 `mx_query` / `mx_search` 需要 |
| `MX_DAILY_LIMIT` | 妙想工具每日配额，默认 500 |
| `MX_DAILY_LIMIT_MX_DATA` / `MX_DAILY_LIMIT_MX_SEARCH` | 单工具配额覆盖 |
| `MX_QUOTA_FILE` | 配额记录路径，默认 `~/.qstock-mcp/quota.json` |

</details>

### 3. 初始化并准备历史数据

执行一次固定 CLI 初始化入口：

```bash
.venv/bin/qstock-scheduler init
```

这一步完成建表和轻量初始化，**不等于全市场历史数据已经就绪**。MCP 不提供 `init_database`，也不执行 DDL；轻量初始化固定为 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障，存量库迁移只经 CLI；MCP 工具不隐式执行 `ensure_schema`。

独立空库也可以先执行纯 SQL bootstrap，再运行上述 `init` 准备轻量数据：

```bash
createdb <数据库名>
psql -d <数据库名> -v ON_ERROR_STOP=1 -f scripts/qstock_schema.sql
.venv/bin/qstock-scheduler init
```

`scripts/qstock_schema.sql` 由现役 DDL 生成，只支持空库一次性执行，不支持已有库升级。可用 `QSTOCK_TEST_MAINT_DSN=postgresql://localhost/postgres .venv/bin/python scripts/qstock_schema.py` 重新生成；生成器只创建并销毁随机 `qstock_test_schema_*` 专用库，上游请求为 0。

随后按照 **[首次使用快速引导](docs/first-run.md)** 准备历史数据。全市场 qfq 初始化使用 `qfq-backfill`，首轮默认从 2012 年开始；先用少量股票和独立测试库验证，再按运行工件执行全量初始化与覆盖验收。

## 常用命令

`qstock-scheduler` 直调核心工具层，不经过 MCP 协议；MCP server 本身不会按点采集。

| 任务 | 命令 |
| --- | --- |
| 首次安装与轻量初始化 | `qstock-scheduler init` |
| 全市场 qfq 初始化 | `qstock-scheduler qfq-backfill --all --end YYYYMMDD` |
| 次晨全市场 raw、qfq 追加/事件处理、新上市初始化与指数补采 | `qstock-scheduler morning` |
| 收盘后盘面采集 | `qstock-scheduler close` |
| 单票 raw 三源对拍（不写库） | `qstock-scheduler daily --check --codes 600519,000001 --date 20261023` |
| 指数日线回补 | `qstock-scheduler index --trading-days 90` |
| 申万板块历史回补 | `qstock-scheduler backfill --source sw --trading-days 90 --force` |
| 申万成分字典导入（本地文件／官网在线） | `qstock-scheduler sw-dict --file <分类 xls>` 或 `qstock-scheduler sw-dict` |
| 申万行业名称表种子导入 | `qstock-scheduler sw-meta` |
| 龙虎榜历史回补 | `qstock-scheduler lhb --trading-days 90` |
| 历史覆盖核验 | `qstock-scheduler coverage --trading-days 90` |

**[查看调度 CLI 命令手册](docs/first-run.md#第二章调度-cli-命令手册)** · **[launchd 定时采集配置](docs/scheduler-launchd.md)**

建议交易日 **19:30 之后**执行每日复盘。当日 qfq 的日常生产由次晨 `morning` 完成；`daily` 只用于 raw 数据质量对拍，不能补写行情。

> 历史分析就绪不等于历史每日复盘完整可重做。全市场快照、实时板块快照、营业部累计榜等数据无法全部事后恢复；涨停池的历史深度也有限。日常采集与告警不能由事后补录替代。

## 前复权数据链

- **对外服务**：MCP `query_daily_qfq` 经 `tools_daily.query_daily_qfq` 和 `repository.select_daily_qfq` 纯读 `stock_daily_qfq`。工具固定 qfq、不接受 `adj`、不触发补抓，返回 10 位价格字符串、行级来源/锚日期和股票级 pending；raw 不对外提供。
- **数据来源**：`qfq-backfill` / `qfq-refresh` 从 baostock 获取完整 `adjustflag=2` 响应，初始化价格记 `upstream_qfq`。每日无事件新增行以权威 raw 恒等追加，记 `raw_identity`；事件导致的历史价格调整记 `local_reanchor`。成交量、成交额、换手率等非价格字段不随事件乘算。
- **每日事件**：`morning` / `qfq-catchup` 经 `run_daily_qfq_increment` 调用 `append_daily_qfq`。事件只使用相邻 `foreAdjustFactor`，以 `f_T=fore_prev/fore_cur` 调整 `date<T` 的 OHLC/preclose；经双日核验统一推进全股锚，失败走单票完整刷新并保留 pending。完整算法见 [ADR 0021](docs/adr/0021-raw-qfq-event-reanchor.md)。

## 数据源与可靠性

| 数据面 | 主要承载 |
| --- | --- |
| 个股 qfq 初始化/恢复 | baostock `adjustflag=2` 完整单票响应 |
| 个股日常 raw 与事件 | baostock 全市场权威 raw + 前复权事件；腾讯/新浪只用于 raw 对拍 |
| 全市场快照 | 腾讯批量报价 → 腾讯 rank → 新浪 |
| 指数 | 腾讯 → baostock / 新浪（按日线或快照能力区分） |
| 申万板块 | 官网 current/trend 为唯一正式口径；本地自算仅研究/诊断 |
| 龙虎榜 | 单日为交易所官方源；深圳历史同花顺主采，校验通过即完整，失败才由官方补缺并保留完整官方日；其他市场可显式后备；新浪用于互补对拍 |
| 涨停池（zt_pool 三池） | 同花顺官方数据服务（fuyao REST，`X-api-key`）；三池逐池独立成败、串行 0.5 秒、限流/网络有界退避（ADR 0024），旧 dataapi 封装保留但不自动调用 |
| 热榜快照（hot_pool） | 同花顺官方数据服务（fuyao REST，`X-api-key`）当前榜两端点 `hot-stock-list`/`skyrocket-list`（`period=day`、`limit=100`）；按 CLI 执行时刻落当日快照（自然日键、同日重跑覆盖、两榜独立成败，ADR 0025），history 日榜/小时榜/rank-trend 不落库 |

- **不伪造数据**：失败明确报错，空数据与连接故障分开表达。
- **baostock 实例租约**：CLI 数据命令首次实际使用 baostock 时自动申请、命令结束自动释放；MCP 由 agent 获得用户确认后显式申请。租约归属具体进程实例，一个租约一个会话；锁冲突返回 `baostock_locked`，崩溃残留经人工确认后 force 清理。详见 [baostock-lease.md](docs/baostock-lease.md)（ADR 0019，#173）。
- **统一数据单位**：库内金额列均为万元，成交量均为股；baostock 成交额在适配层由元除以 10000。
- **可重复执行**：业务键幂等写入，采集动作进入 append-only 台账。
- **结果机器可读**：stdout 输出结构化 JSON，日志与进度走 stderr。
- **质量可核验**：支持逐源对拍、指数覆盖检查与历史窗口统一覆盖核验。

## 测试

日常变更按 [分层测试门禁](docs/agents/testing.md) 选择 `docs` 或 `impacted`，不机械执行全量。测试按套件分目录（#243）：

| 套件 | 覆盖 | 入口与夹具 |
| --- | --- | --- |
| `tests/cli` | `qstock_cli` 写侧与 CLI 侧接缝（`tools_*`、`scheduler`、qfq 管线、repository、DDL） | 只注入 `PG_DSN`；不得 import `qstock_mcp` |
| `tests/mcp` | `qstock_mcp` 工具面、DSN 与 schema 边界 | 只注入 `MCP_PG_DSN`；不得 import `qstock_cli` |
| `tests/core` | `qstock_core` 的 domain/utils/read_model/runtime | 不得 import `qstock_mcp` |
| `tests/adapters` | 适配器协议解析与映射（录制响应 fixture） | 纯解析，不触 PG |
| `tests/integration` | 跨入口契约、真实 console script 与真实 stdio | 唯一允许同时 import 两个入口 |
| `tests/infra` | 测试设施自测与仓库级静态门禁 | 不跑产品逻辑 |

`tests/support` 是共享设施（fake 适配器、行构造器、录制响应定位、PG 生命周期），不被收集；测试文件之间不互相 import，也不再依赖隐式 `sys.path`。布局与 import 边界由 `tests/infra/test_test_suites.py` 静态把关。

阶段性/nightly 回归命令为：

```bash
.venv/bin/pytest tests/
.venv/bin/pytest skills/indicator-tools/tests/
.venv/bin/pytest skills/daily-review/tests/
```

单套件执行：`.venv/bin/pytest tests/cli`（其余套件同理，可分别收集与执行）。

外部契约锚点由 `scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json` 与 `tests/integration/test_external_contract.py` 校验（MCP 14 工具名/`inputSchema`、CLI 34 命令集）。自动化测试使用 fake 适配器与 PostgreSQL 测试库；PG 不可达时自动跳过，真实网络抓取不进入自动化测试。真实 live 仅执行门禁指南定义的隔离抽样，不要求真实全市场流程。RC1 以 CLI + MCP 的完整行为、权限、构建和安装验收为核心；现有 skill 测试是补充集成证据，SEPA 与 limit-up-analysis 不在 #240 新增独立测试套件。

## 文档导航

- **[首次使用与 CLI 手册](docs/first-run.md)**：90 日数据准备、全部调度命令
- **[MCP 受限角色授权](docs/mcp-pg-role.md)**：受限账号 SQL、回滚、验证与 `MCP_PG_DSN` 现役契约
- **[项目知识图谱](docs/knowledge-graph.md)**：架构、实体、关键流程与修改入口
- **专项 CLI 手册**：[daily](docs/daily-source-cli.md) · [index](docs/index-source-cli.md) · [sw-boards](docs/sw-boards-cli.md) · [lhb](docs/lhb-source-cli.md) · [limitpool](docs/limitpool-cli.md) · [hotpool（热榜快照）](docs/hot-pool-cli.md) · [snapshot](docs/snapshot-source-cli.md) · [stock-list](docs/stock-list-cli.md) · [parity](docs/parity-cli.md) · [直接数据冻结导出/恢复](docs/direct-delivery-cli.md) · [数据库备份恢复与保真验收](docs/restore-acceptance-cli.md)
- **[领域词汇](CONTEXT.md)**：统一术语与数据口径
- **[v0.1.0-alpha 能力与边界](CHANGELOG.md)**：发布基线的简明能力与边界说明
- **[发布标签规约](docs/release-tags.md)**：`main` 发布 tag 带 `v`、开发分支阶段 tag 数字开头
- **[0.1.0rc1 验收记录](docs/research/2026-12-17-rc1-release-240.md)**：候选提交、工件哈希、测试与恢复证据（历史记录，沿用版本号位）
- **[架构决策记录](docs/adr/)**：关键设计选择及其原因
- **[Agent 协作约定](docs/agents/)**：Issue 流程与 triage 标签
