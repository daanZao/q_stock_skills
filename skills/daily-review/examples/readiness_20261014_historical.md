# 历史模式就绪检查演练：20261014（台账启用前日期）

> **时点说明（2026-12-16 #237/#238 文档同步）**：本文保留 2026-10-17 演练原文作为历史证据。文中“演练前先 `ensure_schema`”已不是现在的 MCP 行为：schema 初始化与迁移只经 CLI；轻量初始化使用 `qstock-scheduler init`，其他现役 CLI 固定入口保留自身幂等 schema 保障；MCP 工具不隐式建表。自 #238 起当前 MCP 为 13 工具，已退出 #237 过渡期的 17 工具与四个市场写工具；文中提及的历史演练用 `fetch_board_snapshot`/`fetch_market_snapshot` 已从 MCP 删除，历史日期现役纪律为禁一切采集/写 CLI。复现时不要按旧步骤从 MCP 侧执行 `ensure_schema`，也不要把旧 MCP fetch 工具当作现役调用。

spec #71/W5 验收演练（issue #85）：以 20261014 为历史场景跑数据就绪检查，
验证**零 fetch 调用**、就绪归因**先读台账**（`query_collection_log`）。

## 场景

- 复盘日 `trade_date=20261014` < 执行日 20261017 → 步骤 1 判**历史模式**：
  `fetch_board_snapshot`/`fetch_market_snapshot`/`qstock-scheduler init`/`mx_search`
  一律不调（服务端防线为第二道，不依赖它兜底）。
- 20261014 是 spec 取证日：`market_boards` 当日缺失（板块节缺口案例日）。

## 台账归因（query_collection_log，trade_date=20261014）

| section | 台账行数 | 判定 | 归因 |
| --- | --- | --- | --- |
| boards | 0 | 未采集 | 台账启用前（20261017），采集情况不可考 |
| zt_pool | 0 | 未采集 | 同上 |
| strong_stocks | 0 | 未采集 | 同上 |
| indices | 0 | 未采集 | 同上 |
| market_snapshot | 0 | 未采集 | 同上 |
| lhb | 0 | 未采集（可选 section） | 同上 |

台账启用日之前的日期恒无台账行，归因统一写"台账启用前，采集情况不可考"，
按"未采集（非正常空数据）"同等进 `data_gaps`——与"上游确认无数据"
（`status=empty`）严格区分。

## 表行数探测（纯查询，确认实际就绪状态）

| 表 | count | 就绪 |
| --- | --- | --- |
| market_boards | 0 | 缺（与 09 取证一致：当日板块未落库） |
| zt_pool | 71 | 就绪 |
| strong_stocks | 196 | 就绪 |
| market_indices（000001 探测） | 1 | 就绪 |
| market_snapshot（aggregate=breadth,amount） | 有聚合 | 就绪 |

## 判定线适用

核心 section 永久缺失 1 项（boards）< 2 → 直接降级出报，板块轮动节按
申万官网行情缺口披露（见 SKILL.md"板块节缺口"节），不切换自算口径，就绪台账随报告落盘。
若缺失 ≥2 项，开工前提示用户确认（默认继续）。

## 复现

```bash
PG_DSN=postgresql://localhost/qstock .venv/bin/python - <<'PY'
from qstock_mcp.tools_ledger import query_collection_log
from qstock_mcp.tools_board import query_board_data
for section in ("boards", "zt_pool", "strong_stocks", "indices", "market_snapshot"):
    print(section, query_collection_log(trade_date="20261014", section=section)["count"])
print("market_boards", query_board_data("market_boards", trade_date="20261014")["count"])
PY
```

（演练前先 `ensure_schema` 把 collection_log 建到目标库；本演练于 20261017
对 qstock 库执行，全部 DDL 幂等。）
