# #239 MCP 受限账号接入与端到端验收

2026-12-16。本文记录 #239 的实现与隔离环境验收，供 #240 建立 RC 回归锚点使用。生产角色创建、授权、密码设置和 `MCP_PG_DSN` 切换均未执行；生产操作见 `docs/mcp-pg-role.md`。

## 1. 交付边界

- `src/qstock_mcp/db.py` 以 ContextVar 选择 DSN 环境变量，核心与 CLI 默认读取 `PG_DSN`。
- `src/qstock_mcp/server.py` 的 10 个数据库工具只在 `MCP_PG_DSN` 作用域调用核心。缺失时返回统一配置错误，不回退 `PG_DSN`；`mx_search` 在 MX 配额和上游调用前预检。
- stdio 启动、`initialize` 和 `tools/list` 不依赖 PostgreSQL。不可达 `MCP_PG_DSN` 只在数据库工具调用时返回连接错误。
- `restore-verify` 不从 CLI 的 `PG_DSN` 派生 MCP 连接串；操作者分别显式提供 CLI 的 `PG_DSN` 与子 stdio MCP 的 `MCP_PG_DSN`。
- 权限仍由 #237 的固定 SQL 工件承载。所有新增权限与端到端用例只使用 `qstock_test` 或随机 `qstock_test_mcp_role_*` 隔离库，上游请求为 0。

## 2. 真实权限与 13 工具 stdio 验收

`tests/test_mcp_pg_role.py` 在随机隔离库执行 active schema 和真实授权 SQL，覆盖市场表只读、`news_items`/`conclusions` 指定写、序列权限，以及 DELETE、TRUNCATE、DDL、拒绝表和额外授权回收矩阵。

新增的 `test_mcp_stdio_restricted_role_cli_to_db_full_tool_surface` 先以管理员 `PG_DSN` 执行真实 `qstock-scheduler sw-meta`，再仅以受限角色 `MCP_PG_DSN` 启动真实 stdio MCP：

- `tools/list` 恰好返回 13 个工具，并实际调用全部 13 个工具。
- 8 个数据库查询接口均返回 `status=ok`；合法空结果按 `count=0` 验收。`query_collection_log` 非空读回 CLI 写入的 `sw_industry_meta` / `ok` / `seed_csv` 台账，完成 CLI→DB→MCP 链路。
- `save_conclusion` 对同一业务键依次返回 `inserted`、`updated`，`query_conclusions` 读回更新后的 payload。
- `baostock_lock(status)` 返回正常未持锁状态。
- `mx_search`、`mx_query` 在未配置 `MX_APIKEY` 时返回预期配置错误；`get_fundamentals` 在无实例租约时返回 `baostock_locked`。这三项证明真实 stdio 注册和前置门禁，不声称上游成功路径已经实测。
- `news_items` 的真实受限角色 INSERT/UPDATE/upsert 由权限矩阵验证；`mx_search` 的成功编排由核心 fake client 测试覆盖。验收未访问妙想、baostock 或其他真实上游。

`tests/test_mcp_stdio_dsn.py` 另覆盖无双 DSN 启动、只有可达 `PG_DSN` 时拒绝回退且结论零写入，以及不可达 `MCP_PG_DSN` 下 server 继续可用。

## 3. 执行证据

以下定向集合彼此及与全量核心测试有重叠，不累计为独立用例数：

```bash
.venv/bin/pytest -q \
  tests/test_mcp_dsn.py tests/test_mcp_stdio_dsn.py \
  tests/test_mcp_pg_role.py tests/test_restore_acceptance.py \
  tests/test_external_contract.py tests/test_mcp_schema_boundary.py -rs
# 59 passed in 10.97s

.venv/bin/pytest -q \
  tests/test_scheduler.py tests/test_scheduler_parity.py \
  tests/test_scheduler_baostock_lock.py tests/test_morning_batch.py \
  tests/test_qfq_catchup.py -rs
# 105 passed in 68.15s
```

最终全量行为回归：

```bash
.venv/bin/pytest -q tests/ -rs
# 1026 passed in 184.81s

.venv/bin/pytest -q skills/indicator-tools/tests/ -rs
# 97 passed in 0.05s

.venv/bin/pytest -q skills/daily-review/tests/ -rs
# 16 passed in 0.07s
```

以上命令均无 skip、xfail 或 deselect。关键 PostgreSQL、权限和真实 stdio 用例实际执行。

类型与差异检查：

```bash
.venv/bin/mypy \
  src/qstock_mcp/db.py src/qstock_mcp/server.py \
  src/qstock_mcp/restore_acceptance.py src/qstock_mcp/scheduler.py

git diff --check HEAD
```

修改及直接受影响模块的 mypy 与差异检查通过。全包 `.venv/bin/mypy src/qstock_mcp` 另报告 44 个既有错误，位于本次未修改的适配器、调度辅助和旧类型标注中；#239 未扩散修复这些非目标问题。

## 4. #240 交接

- 外部工具面保持 13 工具，CLI 保持 27 命令；外部契约快照无需变更。
- 配置锚点：MCP 数据库工具只认 `MCP_PG_DSN`，CLI 只认 `PG_DSN`，无回退；stdio 工具清单不触库。
- 权限锚点：`tests/test_mcp_pg_role.py` 的真实角色矩阵和 CLI→DB→MCP 全工具表面用例。
- 恢复锚点：`tests/test_restore_acceptance.py` 显式提供双 DSN，8 个保留查询接口允许合法空结果。
- 生产状态：未授权、未切换、未执行写探测。生产前置、只读核验、SQL 与运行时回滚、恢复后重授权见 `docs/mcp-pg-role.md`。
