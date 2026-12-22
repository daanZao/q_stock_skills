# ADR 0029：收盘后批（close）整合当日全部可得数据

Status: Accepted
Baseline: 0.1.0rc1

## Context

2026-12-21 本日复盘的一手经验：凑齐当日复盘数据要跑 5 个 CLI——`close` →
`snapshot` → `morning --date <D>` → `limitpool`（重跑）→ `lhb`（重试），而且顺序里有
一条**隐藏依赖**：`close` 的 `strong_stocks` 是库内自算，输入正是当日
`stock_daily_qfq` 行，先跑 `close` 时该段返回 0 行并记
`input_gaps.qfq_days_missing=["20261221"]`。

同时暴露两个事实：

- `morning` 的语义是次晨批，目标日缺省＝前一交易日（`tools_morning.fetch_morning_batch`），
  当日数据必须显式 `--date <当日>` 才拿得到；
- baostock 当日全市场 raw 就绪很晚：`docs/scheduler-launchd.md` 记「实测 18:00 前后尚无
  当日 bar」，而 2026-12-21 22:07 CST 实测可用（`query_daily_history_k_AStock` 一次
  query 得全市场 5223 行，样本条件：单轮、单日、串行）。18:00–22:00 之间的确切时点
  **未验证**。

现状归属：`close` 只覆盖盘面五 section；`market_snapshot` 归 `snapshot`、`index_daily`
归 `index`/`morning`、当日 raw/qfq 归 `morning`。执行者（agent）必须自己把顺序推理
出来，推错就空一段。

## Decision

1. **`close` = 收盘后批**，覆盖当日全部可得数据：盘面五 section（boards / zt_pool /
   strong_stocks / lhb / indices）＋ 全市场快照（`market_snapshot`）＋ 9 大指数当日行
   （`index_daily`）＋ 当日个股 raw/qfq 增量（`stock_daily_raw` / `stock_daily_qfq`）。
2. **内部顺序**：raw/qfq 增量先于 `strong_stocks` 自算，其余 section 次序不变。
3. **新增面为非核心部分**：不进核心 fail-fast 集（`CORE_SECTIONS` 与 issue #47 语义不变），
   逐部分独立成败、写采集台账、不触发整批 error。核心 section 仍按 ADR 0007 / issue #47
   fail-fast。
4. **`--sections` 取值扩展到 `snapshot` / `index_daily` / `stock_daily`**，让「只重试缺失
   分段」的纪律在合并后继续成立。
5. **共享当日守卫**：`stock_daily` 面在「当日采集台账已有 ok 行且 qfq 已覆盖当日」时跳过
   并记 skip 明细；同一判断供 `morning` 复用。`morning` 的四个 part、命令名与 08:30 定时
   **一律不动**，定位收窄为 T+1 面（申万板块估值）与失败兜底——否则次晨会把这天再抓一遍
   （13 个 baostock 请求 + 全市场 raw 整日 DELETE/INSERT）。
6. **不进 close 的面**：`sw_board_valuation`（申万板块估值，T+1 发布，当晚物理上不存在）、
   `hot_pool`（执行时刻快照，复盘不消费）。
7. **定时窗口**：close 的调度从「15:30 之后」移到晚间，先取保守值 **20:30**，并在
   `docs/scheduler-launchd.md` 标注「待验证」；用一轮限定样本最小探针（连续 3 个交易日
   18:00 / 19:00 / 20:00 / 21:00 各一次，不写库）收窄后再定。
8. 外部契约快照无需重采：子命令名不变（`--sections` 取值不进契约快照）。

文档落地见 issue #355，CLI 实现见 issue #356。

## Consequences

- 一条 `qstock-scheduler close` 跑完当日复盘所需；agent 不必推理多个 CLI 的顺序。
- `close` 变重：2026-12-21 分解实测为 close 约 6 分钟、snapshot 约 1 分钟、morning 约
  4 分钟（13 个 baostock 请求）、limitpool 约 1 分钟；合并后单次 12–15 分钟**未实测**。
  正因如此，第 4、5 条（分段重试 + 当日守卫）是必需项而不是可选优化。
- 盘面五 section 的落库时间晚约 4 小时（20:30 而非 15:30）；每日复盘窗口本就建议 19:30
  之后（`skills/daily-review/SKILL.md`），若 close 定时与复盘重叠，agent 直接调 `close`
  （幂等）。
- baostock 是单源：`stock_daily` 面失败只影响该部分，不再可能打挂整批盘面采集。
- `morning` 保留：close 未跑或失败时次晨仍能补上；close 已成功时其当日面零请求跳过。
- 术语面：「收盘后批」「次晨批」两条定义随之重写（`CONTEXT.md`）。

## Rejected alternatives

- **只改 skill 文档写死顺序**：agent 仍会踩 `strong_stocks` 空的坑，且两份文档迟早漂移。
- **新增统一编排命令**（如 `close --all` / `daily-prep`）：多一个入口，两套入口迟早漂移。
- **close 拆两段定时**（15:30 盘面 + 20:30 raw/qfq）：又出现两条命令与顺序依赖，正是本次
  要消除的坑。
- **把 raw/qfq 留给次晨 `morning`**（现状）：当日复盘消费不到当日 qfq（`strong_stocks`、
  52 周中位/分位、技术状态都吃当日行），且 `morning` 的缺省目标日是前一交易日，覆盖不到当日。
- **让 `close` 保留 15:30 定时、baostock 未就绪时记 empty**：会落一条
  `empty/no_data_for_date` 的永久台账行，而那天其实有数据（2026-12-21 实测已验证该语义
  危害：历史模式就绪归因会把「未采集」误判成「上游确认无数据」）。
- **把 `sw_board_valuation` 塞进 close**：申万 T+1 发布，当晚只会产生空结果台账行。
- **退役 `morning`**：失去「close 失败 → 次晨补齐」的自动兜底，且 T+1 估值面无处安放。

## 待验证与风险

- baostock 当日全市场 raw 的发布时点（18:00–22:00 区间）：目前只有 2026-12-21 22:07 单
  样本可用 + 旧文档「18:00 前后尚无」；20:30 是保守缺省，不是已验证结论。
- 合并后单次 close 耗时未实测（分解值见 Consequences）。
- baostock 协议节流与日预算沿用 ADR 0019（45,000 警告 / 50,000 停止），守卫用于防止重复消耗。
- 决策记录：2026-12-21 与用户逐条对齐（issue #355 正文），非单方面拍板。
