"""测试支持设施（#243）：中立 fake、行构造器、录制响应定位与 PG 生命周期。

本包**不被收集为测试**（目录内不得出现 `test_*.py`），只提供套件共用的数据构造与
环境工具；套件本身的接入见各套件 `conftest.py`。模块分工：

- `fakes.py`：中立 fake 适配器、确定性行常量与行构造器（`weekday_rows`/`trading_rows`）；
- `fixtures.py`：仓库根与 `tests/fixtures/` 录制响应定位（不依赖测试文件所在层级）；
- `pg.py`：测试库 DSN、runner 咨询锁、清库与 schema 重建（`ensure_schema` 转出口）；
- `qfq.py`：qfq 回填测试工件（固定时钟、fake 适配器、payload 构造器与 runner）。

套件之间不得互相 import；跨入口（CLI + MCP）的用例只放 `tests/integration`。
"""
