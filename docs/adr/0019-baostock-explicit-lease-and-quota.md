# ADR 0019：baostock 实例租约、单会话与请求预算

2026-11-05，issue #163 事故复盘；2026-11-06 由 #173 修订租约归属与生命周期。
2026-12-03 由 #225 修订正常协议节流与连续连接失败熔断；实现与真实短窗探针已完成，长期安全性仍待验证。
一手证据见 `docs/research/2026-11-05-baostock-session-and-quota.md`，官方规则见
<https://www.baostock.com/blacklist>。

## Context

baostock 官方黑名单页只写了一条额度规则：**每日 API 请求不超过 5 万次，并且不能并发连接访问**；
本自然年度首次被限制冻结 6 小时，同年多次按 `本年累计限制次数 × 6 小时` 增长，黑名单登录码
`10001011`。旧 `BaostockAdapter` 默认每方法调用一次 `login → query → logout`；2026-11-05
正式回填约 508 个因子日后出现 20s 无响应（`10002007`，非黑名单码）。约束首先是握手节奏与
并发，其次是日总量。

#170/#171 的文件租约只拒绝第二次 acquire，所有能读取 token 的进程都可进入数据路径。
#172 因此未通过：它不能保证不同 CLI/MCP 进程不并发。单纯在请求期间增加 OS session lock
也不足够，因为 acquire 后尚未启动数据请求时仍可被另一入口使用，且无法表达持有方 release。

## Decision

1. **租约归属具体进程实例。**
   - 租约文件 `~/.qstock-mcp/baostock.lock` 与 `baostock.token` 保持 0600；lock 记录
     `entry=cli|mcp`、PID、随机 `instance_id`、owner/command/acquired_at/reason/token_hash。
   - 数据路径与正常 release 同时校验 token 和完整实例身份。另一个进程即使属于同一入口、
     能读取 token，也不能共享租约。
   - 一次只允许一个实例租约/会话。锁冲突返回 `baostock_locked`，显示真实持有者，不重试、
     不静默换源。
2. **CLI 使用命令级自动租约。**
   - 首次实际进入 baostock 抓取时自动 acquire；同一命令后续请求只验证本实例仍持有租约，
     不重复 acquire。完全无关 baostock 的命令不申请。
   - 命令正常结束或数据异常时，先关闭 `BaostockApi` 会话，再在 finally 中正常 release。
   - 公开 `qstock-scheduler baostock-lock` 只保留 `status` 与 `release --force`；旧独立
     `acquire → 数据命令 → release` 三进程流程废止。
   - 数据成功但 logout/release 失败返回非零 `baostock_cleanup_error`，保留数据结果；数据
     已失败时保留原错误并附 cleanup 警告。
3. **MCP 使用用户确认后的实例显式租约。**
   - agent 发现无锁后先询问用户，得到确认才调用 `baostock_lock(acquire)`；工具不自动申请。
   - 相关数据工具在整个工具入口验证当前实例租约，在 PG 或其他数据源工作前返回
     `baostock_locked`。仅持有实例可正常 release，release 同时关闭当前进程会话。
   - #167 前 new `query_daily` 曾是纯 PG 并豁免租约；#167 接入自愈后该豁免取消，
     入口统一验租约，缓存命中仍可在持锁后零上游。#220 已删除该旧公共查询及公共
     `fetch_daily`/`query_daily_raw`；固定 `query_daily_qfq` 纯读免租约。其他非 baostock 工具不受影响。
4. **stale 只经人工确认，代际变更不得误删。**
   - 不做 TTL 或自动进程存活判定。`status` 展示实例信息；操作者确认持有进程终止后才执行
     `release --force`。
   - acquire、正常 release、force 共用租约操作互斥，并在操作前核对预期 token/实例代际。
     文件消失或已换成另一实例时，旧 finally/force 不得删除新租约。
   - 持有进程收尾遇到损坏或代际不明的文件时返回 cleanup error、保留现场，不盲目删除。
5. **一个实例租约内、一个进程一个会话。** 进程内 `BaostockApi` 单例 + `threading.Lock`；
   同一进程所有请求复用同一 login 会话，禁止每请求 login/logout。单请求 60s 超时；超时/协议
   错误重置会话并释放请求锁，下个请求重登；正常完成只释放请求锁。所有 baostock 入口统一走
   `BaostockApi`。
6. **日请求预算。** 本地 `baostock-budget.json` 按协议动作计（login/logout/query/page），
   Asia/Shanghai 自然日重置；acquire 与新请求检查，45,000 警告、50,000 拒绝。不做 PG 账本。
7. **错误与重试。**
   - `10001001`：重登一次，重试同一请求，不得记成“无数据”。
   - `10001011`：致命，零重试、零换源、零换 IP；终止当前批次并写审计。
   - `10001005`：致命，不自动重试。
   - `10002004`/`10002007`/超时/连接重置：重置会话，瞬时错误最多重试一次。
   - 参数类/`10004xxx`/unsupported：不重试。
   - 结构化错误保留 `baostock_locked`、`baostock_budget_exhausted`、
     `baostock_blacklisted`、`baostock_login_limit`、`baostock_timeout`、
     `baostock_upstream_error`，新增 `baostock_cleanup_error` 表示命令收尾失败。
8. **正常协议动作只有一个节流事实来源。**
   - 引入 `ThrottlePolicy(min_ms, max_ms, seed)`，正常 login/query/page/logout 统一由
     `BaostockApi` 限速。默认在 50–888ms 内均匀随机，平均约 469ms；`min_ms=max_ms=1500`
     表达旧固定 1.5 秒策略，不另设固定值算法。
   - 移除 qfq、adjustment、daily 等外层 Pacer 与请求级硬编码 1.5 秒最低值，避免双重等待；
     单会话、单线程、串行查询及租约/日预算不变，不引入并发。
   - 连接异常、被踢后的重试退避独立保持固定 1.5 秒；`10001011`、`10001005` 仍零重试。
     正常随机间隔不表示所有异常等待都低于 888ms。
   - manifest 冻结区间、seed、算法版本和策略迁移历史，协议日志记录实际动作与等待。
     相同动作序列可复现即可，不额外持久化 RNG cursor，不要求 resume 后等待逐项一致。
   - 50–888ms 是用户在 #225 明确接受并决定直接启用的默认值，长期安全性仍待验证；
     不得写为上游 SLA、已验证 TPS 或长期可用性结论。
9. **连续连接失败必须熔断。**
   - 同一命令内连续 3 个逻辑查询最终以连接类错误失败即安全停止本轮；内部自动重试不重复计数。
   - 收到上游响应即重置连接失败计数；业务校验失败不算连接故障，本地提交失败不伪造上游健康。
   - 熔断输出 `stopped=upstream_unreachable`、`partial_error`、连续失败数和剩余清单，当前股票
     保持可 resume 状态。人工 resume 后重新计数，不自动后台重试或 cooldown。
10. **契约同步与迁移。** MCP 描述、server instructions、相关 skill 必须声明用户确认和实例
    归属；#169 主 spec、#172 验收、#163 手册同步。#170/#171 的历史验收保留，但冲突口径由
    本修订取代。#172 重新验收通过前，#163 正式回填保持暂停。当前 #211 下次 resume 必须
    显式记录旧固定策略到新随机策略的迁移，已提交股票零重抓，其他旧 manifest 不静默迁移；
    自动化回归和一次真实短窗探针通过前不得恢复该全市场运行。

## Considered Options

- **主机级许可，互斥只在 acquire**：仍允许同机数据进程共享 token，不能满足官方禁止并发和
  #169 的程序保证；否决。
- **只在活动请求期间加 OS session lock**：能阻止部分并发，但 acquire 后空闲期仍可通过，
  且不满足持有方正常 release；否决。
- **保留独立 CLI acquire → 数据命令 → release**：三个进程的实例身份不同，无法与进程级归属
  同时成立；以命令级自动生命周期替代。
- **MCP 数据工具自动 acquire**：会在用户未确认时占用上游使用权；否决。
- **用 OS flock 代替文件租约**：崩溃自动释放虽方便，但不能保留持有者信息，也不能满足人工
  确认 stale 的恢复契约；操作互斥可使用稳定文件的 flock，但不替代逻辑租约。
- **每请求 login/logout**：2026-11-05 事故直接成因；否决。
- **多个外层 Pacer 与协议层同时限速**：独立时钟会叠加等待且无法统一审计；以 `BaostockApi`
  的单一协议策略替代。
- **所有异常重试也使用随机 50–888ms**：会放大故障期间的请求频率；正常节流与重试退避分离。
- **连接失败后无限逐票继续**：#211 已产生连续 71 次登录网络接收错误；以连续 3 次逻辑查询
  连接失败熔断替代。
- **为 resume 持久化 RNG cursor**：等待不影响业务幂等，严格序列复现不能抵消其恢复复杂度；
  保留 seed 与实际等待日志即可。
- **50–888ms 经分级放量后才启用**：用户明确选择直接启用并接受未验证风险；保留最小真实探针
  和连续失败熔断，不将其写成已验证安全参数。

## Consequences

- CLI 使用更简单，但锁生命周期从操作者手工控制改为命令级自动管理；MCP 保留显式确认。
- 进程重启后旧实例锁不能由新实例正常 release，必须确认 stale 后 force；这是防止活跃锁被
  误释放的代价。
- 公开 CLI 锁命令和 #163 续跑流程发生不兼容变更，手册与验收必须同步，不能只改实现。
- 45k/50k 与单主机假设仍是保守策略；不同锁目录、不同用户和仓库外 baostock 客户端不属于
  同一协作锁作用域，多主机共享 IP 仍需额外协调。
- 全局默认间隔降低会改变各 baostock 管线的上游节奏；单会话串行和日预算不变，但长期 TPS、
  最小安全间隔与持续服务能力仍待验证。#225 的自动化回归和一次真实短窗探针是当前 #211
  resume 的硬前置，探针成功也不外推为长期或全市场安全。
- 决策与实施任务：[#225 baostock 统一协议级随机节流与连接失败熔断](https://github.com/daanZao/q_stock_skills/issues/225)。
