"""设施自测套件（#243）：测试设施与仓库级静态门禁。

- `test_pg_reset`：PG 夹具清理/runner 锁自测；
- `test_test_suites`：套件布局与 import 边界门禁；
- `test_core_import_boundaries`、`test_adr_baseline`、`test_rc1_anchors`：仓库级静态门禁。

这些用例不跑产品逻辑，也不触上游。
"""
