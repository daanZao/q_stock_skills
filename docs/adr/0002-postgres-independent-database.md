# ADR 0002：使用 PostgreSQL 独立数据库

Status: Accepted
Baseline: 0.1.0rc1

## Context

项目需要支持并发写入、业务键约束、JSON 结论和独立 schema 演进。SQLite 的零安装特性更便于分发，但不能提供本项目所需的写入与权限能力；与旧 B/S 系统共用数据库则会使两侧 schema 和写路径互相耦合。

## Decision

- 数据库使用 PostgreSQL，不以 SQLite 作为现役替代。
- 项目使用独立数据库，不与旧项目共用 `appdb`；DDL 拥有权归本项目。
- CLI 与核心默认使用写账号 `PG_DSN`；MCP 的数据库工具只使用独立受限 `MCP_PG_DSN`，不回退到 `PG_DSN`。stdio server 启动不依赖数据库可达。
- 旧 B/S 产品的 `posts`、`images`、`recommended_stocks`、`post_analysis_relations` 等股吧对象不进入本项目 schema。
- 数据初始化、恢复和迁移通过固定 CLI、空库 schema SQL 或可重复备份恢复工件执行，不依赖公共查询自愈。

## Considered Options

- **SQLite**：零安装、便于分发，但写并发、权限和 JSON/约束能力不满足现役边界，拒绝。
- **共用 `appdb`**：可直接复用旧数据，但会耦合旧系统写路径和 schema 演进，拒绝。

## Consequences

- 使用者需要先准备 PostgreSQL 数据库和相应账号。
- DSN 抽象保留未来重新评审数据库实现的可能，但不构成多数据库支持承诺。
- 生产角色授权与应用代码交付分别验收。
