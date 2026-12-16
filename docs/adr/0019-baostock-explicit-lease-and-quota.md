# ADR 0019：baostock 实例租约、单会话、节流与请求预算

Status: Accepted
Baseline: 0.1.0rc1

## Context

baostock 官方规则限制每日请求量并禁止并发连接访问。每请求 login/logout 会放大握手成本和失败面，单纯文件锁或请求期互斥又不能表达“哪个进程实例持有上游使用权”。租约必须覆盖 acquire 到 release 的完整生命周期，并与会话、日预算和异常熔断共同工作。

## Decision

### 1. 实例租约

- 同一时刻只允许一个实例租约和一个上游会话。锁记录 entry、PID、随机 instance_id、owner、命令、获取时间、原因和 token 哈希；锁与 token 文件权限为 0600。
- 数据路径和正常 release 同时校验 token 与完整实例身份。其他进程即使属于同一入口或能读取 token，也不能共享租约。
- 锁冲突返回 `baostock_locked` 和真实持有者，不重试、不静默换源。
- CLI 在命令首次实际使用 baostock 时自动 acquire，整个命令复用，finally 中先关闭会话再 release。公开锁命令只保留 status 和 `release --force`。
- 数据成功但 logout/release 失败时返回非零 `baostock_cleanup_error` 并保留数据结果；数据已失败时保留原错误并增加 cleanup 警告。
- MCP 由 agent 先取得用户确认，再显式 acquire；相关工具在入口验证当前实例租约，只有持有实例可以正常 release，release 同时关闭当前进程会话。
- `query_daily_qfq` 纯读 PostgreSQL，不需要 baostock 租约。

### 2. stale 与代际

- 不设置 TTL，不自动判定进程失效。操作者确认持有进程终止后才允许 `release --force`。
- acquire、正常 release 和 force 共用租约操作互斥，并在操作前核对预期 token 和实例代际。
- 文件消失或已属于新实例时，旧 finally/force 不得删除新租约；损坏或代际不明时返回 cleanup error 并保留现场。

### 3. 单会话与超时

- 进程内使用 `BaostockApi` 单例和互斥锁，同一租约内所有请求复用一个 login 会话，禁止每请求 login/logout。
- 单请求超时为 60 秒。超时或协议错误重置会话并释放请求锁；正常完成只释放请求锁。
- 所有 baostock 入口统一经过 `BaostockApi`，查询保持串行。

### 4. 日预算

- 本地预算按协议动作 login/logout/query/page 计数，以 Asia/Shanghai 自然日重置。
- 45,000 次警告，50,000 次拒绝新请求；acquire 和新请求均检查预算。
- 预算不使用 PostgreSQL 账本。大型回填不得与 morning、close、daily 或其他 baostock 数据进程并发。

### 5. 错误与重试

- `10001001` 重登一次并重试同一请求，不得记成无数据。
- `10001011` 和 `10001005` 为致命错误，零重试、零换源、零换 IP。
- `10002004`、`10002007`、超时和连接重置可重置会话后最多重试一次。
- 参数错误、`10004xxx` 和 unsupported 不重试。
- 结构化错误保留 locked、budget_exhausted、blacklisted、login_limit、timeout、upstream_error 和 cleanup_error 等明确分类。

### 6. 协议节流

- 正常 login/query/page/logout 统一由 `BaostockApi` 的 `ThrottlePolicy(min_ms, max_ms, seed)` 限速，默认在 50–888ms 内均匀随机。
- `min_ms=max_ms=1500` 表示固定 1.5 秒策略，不另设一套固定值算法。
- 外层业务管线不得叠加独立 Pacer 或硬编码最低等待。
- 异常重试退避固定 1.5 秒，与正常随机节流分离。
- manifest 记录策略区间、seed、算法版本和迁移信息，协议日志记录实际动作与等待；不持久化 RNG cursor。
- 50–888ms 是已接受但长期安全性待验证的默认值，不得表述为上游 SLA、已验证 TPS 或长期安全参数。旧运行恢复时必须显式迁移节流策略并保留已提交数据。

### 7. 连续失败熔断

- 同一命令内连续 3 个逻辑查询最终以连接类错误失败即停止本轮，内部自动重试不重复计数。
- 收到上游响应即重置连接失败计数；业务校验失败不算连接故障，本地提交失败不伪造上游健康。
- 熔断输出停止原因、连续失败数和剩余清单，保留可 resume 状态；人工 resume 后重新计数，不自动后台重试。

### 8. 契约同步

- MCP 工具描述、server instructions、CLI 手册和相关 skill 必须声明用户确认、实例归属、锁冲突和显式 release 语义。
- 实现与描述同步变更，不得先声明不存在的租约能力。

## Considered Options

- **只在 acquire 时互斥**：允许其他进程共享 token，不能保证禁止并发，拒绝。
- **只在活动请求期间加 OS 锁**：空闲持有期仍可能被其他入口使用，也无法表达正常 release 归属，拒绝。
- **保留独立 CLI acquire、数据命令、release 三进程流程**：三个进程身份不同，与实例级正常 release 冲突，拒绝。
- **MCP 自动 acquire**：会在用户未确认时占用上游使用权，拒绝。
- **每请求 login/logout**：放大握手和失败面，拒绝。
- **多层 Pacer 同时限速**：叠加等待且无法统一审计，拒绝。
- **持久化 RNG cursor**：增加恢复复杂度而业务幂等不需要，拒绝。
- **连接失败后无限继续**：会持续放大上游故障，改为连续 3 个逻辑查询失败后熔断。

## Consequences

- 进程重启后，新实例不能正常 release 旧实例锁，必须人工确认 stale 后 force。
- 45k/50k 预算和单主机锁是保守协作边界；不同锁目录、用户、主机和仓库外客户端需要额外协调。
- 随机默认间隔会改变管线耗时，单会话串行、业务幂等和日预算不变。
- 真实短窗探针只代表当次样本，不证明长期 TPS、最小安全间隔或全市场工期。
