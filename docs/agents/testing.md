# 分层测试门禁

本指南定义文档、影响面、全量和真实上游四层验证。生产侧可以提供全市场命令，测试证据只覆盖实际执行的样本；不得用抽样结果宣称真实全市场通过。触库测试、使用 `qstock_test_qfq` 产生测试数据或销毁专用测试库前，先按根 `AGENTS.md` 的「数据库角色与生命周期」确认目标库。

## 层级与门禁

| 层级 | 触发条件 | 上游与数据库 | 时间预算 |
| --- | --- | --- | --- |
| `docs` | 仅文档、CLI 手册或测试说明变更 | fake 上游；可用 `qstock_test` | 常规环境目标 ≤2 分钟 |
| `impacted` | Python、SQL、适配器或 CLI 行为变更 | fake 上游；按用例使用 `qstock_test` | 常规环境目标 ≤5 分钟 |
| `full` | 阶段性集成、 nightly 或高风险变更 | fake 上游；`qstock_test` | #133 后目标 ≤5 分钟，未达标时报告最慢用例 |
| `live` | 数据源、解析、抽样或发布验收 | 真实上游；仅隔离测试库 | 记录实测，不设未经验证的 SLA |

时间预算是反馈环目标，不是已验证性能指标。实际耗时按 #135 的正常测试采集机制记录，不为测性能额外增加一轮。

## 套件布局与执行（#243）

测试按被测入口分目录，各套件可分别收集与执行；公共设施只在 `tests/support/`：

| 套件 | 覆盖 | 入口约束与夹具 |
| --- | --- | --- |
| `tests/cli` | `qstock_cli` 写侧与 CLI 侧接缝（`tools_*`、`scheduler`、qfq 管线、repository、DDL） | `pg_test` 只注入 `PG_DSN`（显式删掉 `MCP_PG_DSN`）；不得 import `qstock_mcp` |
| `tests/mcp` | `qstock_mcp` 工具面、DSN 与 schema 边界 | `pg_test` 只注入 `MCP_PG_DSN`，整套在 MCP DSN 作用域内；不得 import `qstock_cli` |
| `tests/core` | `qstock_core` 的 domain/utils/read_model/runtime | `qstock_cli` 只允许 `repository`/`adapters` 作写侧种子；不得 import `qstock_mcp` |
| `tests/adapters` | 适配器协议解析与映射（录制响应 fixture） | 不触 PG（无 `pg_test`、无 `psycopg2.connect`）；不 import `qstock_mcp` |
| `tests/integration` | 跨入口契约、真实 console script 与真实 stdio | 唯一允许同时 import 两个入口 |
| `tests/infra` | 设施自测与仓库级静态门禁 | 不跑产品逻辑 |

- `tests/support`：`fakes.py`（中立 fake 适配器 + 确定性行常量/构造器）、`fixtures.py`（仓库根与 `tests/fixtures/` 定位，含 `CLASSIFY_XLS`）、`pg.py`（测试库 DSN、清库、schema 重建、`ensure_schema` 转出口）。**不被收集**（目录内不得有 `test_*.py`），且不带入口依赖：只允许 `qstock_cli.ddl`（建表）与 `qstock_cli.testdb`（runner 锁），这是 MCP/core/adapters 套件唯一许可的 CLI 传递路径（门禁钉死）。CLI 专属的测试工件归本套件而不是 support，例如 `tests/cli/qfq_workbench.py`（qfq 回填固定时钟/fake 适配器/payload 构造器/runner，不含 `test_` 名、不被收集）。
- 测试文件之间不得互相 import，也不得用 `from fakes import` / `from conftest import` 这类隐式 `sys.path` 依赖；一律 `from tests.support.* import ...`。仓库根由 `pyproject.toml` 的 `[tool.pytest.ini_options] pythonpath` 显式给出。
- 布局与边界门禁是 `tests/infra/test_test_suites.py`：套件结构、不互相 import、套件 import 矩阵、DSN 注入单一、适配器套件不触 PG、无墙钟套件不读时间。跨入口用例只放 `tests/integration`，本可独立测试的单入口用例不放那里。
- 确定性口径：产品代码的默认路径允许无参读时钟（`today_str()` / `is_trading_time()` 无参即"以跑的时候为准"，是正式语义）。**测试**里 `tests/core`、`tests/adapters`、`tests/mcp`、`tests/infra` 不得出现 `date.today()` / `datetime.now()`，用固定日期常量或注入 `now=` / `monkeypatch`；`tests/cli` 与 `tests/integration` **允许**读墙钟——实时语义 section（`indices`/`boards` 历史日期防线）与收盘批用例必须用真实的今天，静态判不了，靠评审；即使在这些套件里，新增用例也优先固定交易日或注入时钟。
- MCP 套件的 PG 夹具只注入 `MCP_PG_DSN`：schema 由 `tests/support/pg.py` 的 `ensure_schema` 转出口建（DDL 只归 CLI，测试文件不直接 import 它）。

```bash
.venv/bin/pytest -q tests/cli
.venv/bin/pytest -q tests/mcp
.venv/bin/pytest -q tests/core
.venv/bin/pytest -q tests/adapters
.venv/bin/pytest -q tests/integration
.venv/bin/pytest -q tests/infra
```

## docs：文档与 CLI 说明

先运行静态检查，再运行首次使用契约和受影响 CLI/核心测试：

```bash
git diff --check
.venv/bin/pytest -q tests/cli/test_first_run.py
# 按实际修改的 CLI 追加对应测试文件，例如：
.venv/bin/pytest -q tests/cli/test_lhb_tools.py tests/adapters/test_lhb_exchange_adapter.py
```

文档审查必须核对命令可执行、参数与实现一致、测试证据声明没有超出实际样本。仅文档变更不默认运行 `full`，也不执行真实上游回补。

## impacted：按影响面选择

先跑修改文件直接对应的测试，再跑共享契约；不为“覆盖率形式”扩大范围。

| 修改范围 | 必跑测试 |
| --- | --- |
| `tools_lhb.py`、`tools_board.py`、LHB CLI | `tests/cli/test_lhb_tools.py`、`tests/cli/test_fetch_board.py`、`tests/integration/test_collection_log.py` |
| LHB 适配器或解析器 | `tests/adapters/test_lhb_exchange_adapter.py`、`tests/adapters/test_lhb_parsers.py`、`tests/adapters/test_lhb_ths_adapter.py` |
| `fetch_chain.py` | `tests/cli/test_fetch_chain.py` 及受影响数据源的核心测试 |
| `daily` 链 | `tests/cli/test_daily_chain.py`、`tests/cli/test_scheduler.py`、`tests/cli/test_qfq_incremental.py` 及对应适配器测试 |
| `index` 链 | `tests/cli/test_index_chain.py` 及对应指数适配器测试 |
| 申万板块或自算 | `tests/cli/test_sw_boards.py`、`tests/cli/test_sw_backfill.py`、`tests/core/test_sw_board_daily.py` |
| schema / repository | 对应 repository 测试和所有受影响写入面的核心测试 |
| MCP 输出契约 | 对应工具测试及消费方契约测试 |
| 数据库备份/恢复保真 | `tests/integration/test_restore_acceptance.py`、`tests/cli/test_qfq_restore_baseline.py`；真实 `pg_dump/pg_restore` + stdio MCP |

共享 PG 测试库由 pytest 会话级 runner 锁保护，不并行启动多个触库 pytest 进程；其他触库 CLI 必须使用独立隔离库并避开 pytest 运行窗口，不得声称共用该锁。测试失败时先缩短到失败用例定位，不以跳过失败或缩小断言收尾。

## full：阶段性自动化回归

```bash
.venv/bin/pytest -q tests/
.venv/bin/pytest -q skills/indicator-tools/tests/
.venv/bin/pytest -q skills/daily-review/tests/
```

`full` 使用 fake 数据源，不访问真实上游。它用于 nightly、阶段性集成或高风险变更，不是每个小编辑的机械步骤。#133 负责降低 PG fixture 成本；性能未达标时公开最慢用例，不靠减少测试覆盖达标。

## live：真实上游抽样

live 只执行对应数据源手册中的限定样本探针或验收命令，记录实际接口、代码、窗口、请求条件、耗时、来源和样本限制，不默认运行全市场流程，也不把结果写成长期可用性或全市场通过。#134 的 legacy `live-sample` 已随 #220 退役，不再是固定验收入口；#217/#218/#219 的 qfq 验收命令与报告只作历史证据，#235 退役顶层 `qfq-acceptance` 后不再把它列为 live 固定入口。需要真实 qfq 抽样时只使用 backfill/refresh 手册规定的测试库限定短窗；生产追赶遵守现有人工门禁。#250 的恢复后追赶验收使用真实 `qstock_test` 与 fake 上游，直接构造恢复后状态并覆盖基线→有界追赶→resume，不执行来源备份的恢复；测试中的 `pg_dump` 仅用于保留写前安全备份门禁。#221 才执行实际备份、恢复、三级恢复保真检查和生产全链路验收。

live 不属于常规提交门禁。会清空或写入隔离库的命令必须先核对 `qstock_test*` 门禁、备份恢复和 runner 锁，不得指向生产业务库。

## 完成证据

每次交付记录实际执行的层级、命令、测试数量、耗时和未执行项。下列情况不得声称完成：

- 目标测试失败、被跳过或以缩小断言通过；
- 把 fake 结果写成真实上游结果；
- 把代表股或板块样本写成真实全市场结果；
- 把未运行的 full/live 层级写成已通过。
