# Changelog

## v0.1.0-alpha
> 对应 `main` 发布标签 `v0.1.0-alpha`（prerelease）；打包版本位与 ADR `Baseline:` 仍为 `0.1.0rc1`，见 [发布标签规约](docs/release-tags.md)。

> 发布候选基线，验收已通过。本页只描述候选版本的当前能力和边界，不回顾开发历史。

### 核心能力

- `qstock-scheduler` 提供 30 个命令，承担市场数据采集、派生、轻量初始化、备份恢复和恢复后追赶。
- `qstock-mcp` 提供 13 个工具，覆盖统一查询、资讯、分析结论和无 PostgreSQL 写入的透传能力。
- 对外个股日线固定为纯读 qfq；raw 仅供内部采集、恢复和数据质量核验。

### 数据库与权限边界

- 提供由现役 DDL 生成的空库建表 SQL；CLI 继续支持幂等建表、轻量数据初始化和存量库迁移。
- 市场数据与运行期 schema 迁移由 CLI 负责；MCP 不执行市场数据写入或 DDL。
- MCP 的 10 个数据库工具只使用独立受限 `MCP_PG_DSN`，不回退 `PG_DSN`；资讯与结论是指定写例外。
- 支持备份恢复、表定义与固定种子行哈希核验，以及恢复后的有界追赶。

### 数据边界

- 申万自算行情仅用于研究和诊断，不替代官网 current/trend 正式口径。
- 北交所 qfq、混合响应隔离和其他未完备数据面按实际支持范围披露，不把缺口伪装成普通空数据。
- 同花顺官方源（fuyao）的 B 级灾备只经显式开关 `--fallback fuyao` 生效（默认关闭、不进自动 fallback 链）：`index_daily` 限近 5 个自然年滚动窗口内（越界不降级只报错）、`market_indices` 当日 7 大指数截面（降级行 `volume_ratio=NULL` 并披露）、`stock_qfq_event` 仅只读事后旁证（不写事件行、不参与重锚）；见 `docs/fuyao-fallback-cli.md` 与 ADR 0026 §5。
- 三大报表（利润表/资产负债表/现金流量表）由 CLI `financials-store` 落三张自有事实表（科目名逐字照上游、金额元→万元、可回源核对）；`financials/indicators` 不落库（O3，只继续走 `get_fundamentals` 的透传 section）。

### Skill 边界

- 四个 skill 当前作为 MCP 的集成消费与验证工具。
- Skill 层不作为独立完备产品发布，后续继续打磨；现有测试不构成四个 skill 具有同等独立测试覆盖的声明。

### 发布形态

- 带 tag 的源码树保存完整项目、skill、文档和脚本；wheel/sdist 用于 Python CLI/MCP 安装。
- 候选版本的依赖快照、参考环境、测试与恢复证据、工件 SHA256 和生产未执行项以 RC 报告为准。
