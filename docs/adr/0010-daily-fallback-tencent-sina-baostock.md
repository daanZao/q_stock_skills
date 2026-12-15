# ADR 0010：个股 raw 日线对拍链为腾讯 → 新浪 → baostock

2026-10-21，issue #112（spec #111；调研 #100/#104）。
2026-12-15 修订：#234 将 `daily` 收窄为 raw-only 单日对拍。个股 qfq 的写入、来源和每日事件处理统一由 ADR 0021 规定；本 ADR 只保留三源 raw 获取与对拍决策，原多口径写库决策不再有效。

## Context

2026-10-19 东财 push2 行情接口对本机连接级不可达，原有个股日线链的前两源都依赖东财。限定样本实测表明，腾讯 K 线与新浪日线可提供当日 raw 行情，baostock 提供权威交易状态、换手率和次晨复核能力。腾讯与新浪可承担单票 raw 对拍，但不能替代 baostock 的全市场权威 raw 与复权事件输入。

腾讯的 akshare 封装存在列位和单位问题，因此腾讯、新浪与 baostock 的 raw 获取都在适配层显式处理字段、代码和单位，不依赖公共 MCP 查询补数。

## Decision

### 1. 固定 raw 对拍链

`default_daily_adapters()` 的顺序为 **腾讯 → 新浪 → baostock**，只服务 `daily_parity.compare_daily_sources` 的逐源直取对拍：

```bash
qstock-scheduler daily --check --codes 600519,000001 --date 20261023
```

- `--check` 与 `--codes` 必填，`--date` 缺省为当日。
- 固定 `adj=none`，不提供复权口径参数，不读取或写入数据库业务表。
- 不提供全市场、区间、强制刷新或写库参数；全市场 qfq 初始化走 `qfq-backfill`，日常 raw/qfq 走 `morning` / `qfq-catchup`。
- 对拍逐源直接请求同一个交易日并做字段级比较，差异、空数据和源故障按各自语义披露。

### 2. 适配器职责

- **腾讯**：自研 stdlib urllib 薄封装调用 K 线接口，按原始列位解析。单请求最多 640 根，区间获取按结束日向前分段并本地裁剪；amount 原生万元，成交量按市场从手换算为股。
- **新浪**：经 akshare 的新浪日线接口取得 raw；amount 元转万元、turnover fraction 转百分数、volume 保持股。全历史下载慢且上游有封禁风险，只用于单票对拍，不用于全市场回填。
- **baostock**：提供 raw、权威 `tradestatus`、`turn` 和前复权事件输入。它在日常管线中的写入职责由 ADR 0021 规定，不由本对拍命令触发。
- 东财个股日线保持退役，不得重新接入 raw 对拍链。

### 3. 北交所代码归一化

`adapters/_bse_codes.py` 与 `data/bse_code_map.csv` 使用北交所官方新旧代码对照表。请求前将旧码归一化到 920 新码；对照表未覆盖的旧码保留原样请求。归一化只影响上游请求，响应仍保留调用方代码。

`base.is_bse_code` 是 baostock 的拒绝守卫，不是全市场路由规则；新增北交所数据源时使用 `_bse_codes.market_of`，不得复用拒绝守卫推断市场。

### 4. 请求节奏

腾讯多段请求段间等待 0.3 秒。baostock 的 login/query/page/logout 统一执行 ADR 0019 的协议级节流、会话、预算和连续连接失败熔断；对拍命令不叠加第二层 baostock 节流。

## Consequences

- `daily` 是只读上游的数据质量工具，不再是行情生产入口；对拍成功不表示库内 raw/qfq 覆盖完整。
- 腾讯/新浪缺少权威交易状态和部分权威修订字段，其结果只用于字段对拍，不能据此生成 qfq 或推断复权事件。
- 日常权威 raw 由 `morning` / `qfq-catchup` 写入；qfq 初始化来自 baostock `adjustflag=2` 完整响应，每日新增和事件重锚分别使用 `raw_identity` 与 `local_reanchor`。
- 北交所可以被单票 raw 对拍源支持，但这不把它纳入默认 qfq Universe；qfq Universe 仍按 ADR 0021 §1.1 判定。
