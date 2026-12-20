# fuyao 官方源限速实测（#327 D10 ②）与三源限速配置独立化（#327 D10 ① / ③）

日期：2026-12-20（周日）13:47:40–13:49:16 CST。issue [#327](https://github.com/daanZao/q_stock_skills/issues/327)，
Spec [#309](https://github.com/daanZao/q_stock_skills/issues/309) §8 D10，拍板原文在 #310 D10。

> **本文数字只代表当次样本**（时刻、请求数、成败见 §1/§3），**不外推**为「0.5 秒长期安全」
> 「无日额度」「429 边界已摸清」一类结论。未触达的边界一律保持 **待验证**。
>
> **只读上游**：单端点串行 GET，零数据库连接、零写入、零 `collection_log`、零落库；
> API Key 只经环境变量 `HITHINK_FINANCE_API_KEY`（主检出根 `.env` 只读取用），
> **key 值与响应 `request_id` 之外的任何凭据都未写入本文、日志或提交**。

---

## 0. 结论摘要（先看这五条）

1. **9 次串行请求（两段）里 7 次 HTTP 200 / `code=0`，0 次 429、0 次 `code=4001`、0 次
   `rate_limited` / `daily_limited`**；无 `Retry-After`、无 `X-RateLimit-*`（与 2026-12-19 /
   2026-12-20 上游观测一致）。
2. **另 2 次以传输层 TLS EOF 结束**（`URLError: [SSL: UNEXPECTED_EOF_WHILE_READING]`，分别在
   13:48:22 与 13:49:16 之后）→ 探针按设计**立即停整轮**，未重试、未续跑。这不是限流信号
   （上游连 HTTP 响应都没给出），与 2026-12-19 实采那次 TLS EOF 同族，支持 ADR 0024 里
   「网络错误有界退避」的既有处理，但**本轮未验证**该退避是否足以恢复。
3. **本轮延迟远大于配置间隔**：单请求耗时 **2.1–10.3 s**（成功样本），故相邻请求的
   **起始**间隔实际是 **3–12 s**（配置值 1.5 s / 1.0 s 从未成为瓶颈）。
   ⇒ 用本探针**无法**判定「秒级窗口的可用最小间隔」（要压出秒级到达速率必须并发或压实，
   ADR 0012 明令不做）→ **`MIN_INTERVAL_S = 0.5` 是否足以避免 `rate_limited` 仍待验证**。
4. **测不出日额度边界**：本轮 9 次请求离任何可能的日额度量级相去甚远，「日额度数值」
   **仍待验证**（官方文档明写存在 `daily_limited`，数值全无）。
5. 结论落到代码注释：`src/qstock_core/runtime/fuyao.py` 模块头注「数据源纪律」+ 参数常量旁
   （日期/接口/样本/条件/成败齐全）。

---

## 1. 请求条件

| 项 | 值 |
| --- | --- |
| 接口 | `GET https://fuyao.aicubes.cn/api/a-share/special-data/limit-up-pool`（REST，唯一端点；**不碰 MCP、不碰 dump/S3**） |
| query | `page=1&size=1&sort_field=last_price&sort_dir=desc`（与 `limitup --probe` 同一最小请求形状，无 `date_ms`） |
| 请求头 | `X-api-key: <HITHINK_FINANCE_API_KEY>`、`Accept: application/json` |
| 并发 | **严格串行**、单线程同步、无并发、无流水（ADR 0012：不做并发与压力测试） |
| 最小间隔 | 每级固定间隔，**≥ 0.5 s**；实现为「上一请求**完成**后至少等 `interval` 秒再发下一条」 |
| 单轮请求上限 | **≤ 40**（梯子合计 40；本日实发 9 次，两段：8 + 1） |
| 停轮条件 | 任何非 `HTTP 200 且 code=0`（含 `4001`/`daily_limited`/`rate_limited`/任何其他 message）、任何传输层异常 → **立即停整轮**，原样记录 |
| 超时 | 单请求 `urllib` 超时 20 s（与生产 `TIMEOUT_SEC = 20` 同值） |
| 凭证来源 | 环境变量 `HITHINK_FINANCE_API_KEY`（由主检出 `.env` 只读注入，`set -a; . .env; set +a`）；**key 不入库、不进输出** |
| 时刻 | round 1：13:47:40–13:48:22 CST；round 2：13:48:59–13:49:16 CST（`Asia/Shanghai`，UTC+8） |
| 写作用域 | **零数据库写入**、零落库、零台账（观测原样留在会话 scratch，见 §7） |

分级放量梯子（`LADDER`，从保守到本仓库缺省）：

| level | 配置间隔 | 计划次数 | 实发次数 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | 1.5 s | 5 | 5 | 5/5 `code=0` |
| 2 | 1.0 s | 10 | 3 | 2 次 `code=0` + 第 3 次传输层 TLS EOF → 停整轮（剩 7 次未发） |
| 3 | 0.6 s | 15 | 0 | 未跑（round 1 已停轮） |
| 4 | 0.5 s | 10 | 1 | round 2 单跑本级：第 1 次即 TLS EOF → 停整轮（剩 9 次未发） |
| 合计 | — | 40 | **9** | 7 `code=0` + 2 传输层失败 |

> round 2 只跑 level 4（`--levels 4`）：round 1 停在 level 2 后，想直接看「本仓库缺省 0.5 s」
> 这一级；结果第 1 条就撞 TLS EOF，**没有再加跑第三段**（保守停手）。

---

## 2. 逐请求记录

`latency_ms` = 本机单调时钟测得的整条 `urlopen` + 读 body 耗时（含 DNS/TLS/首字节/传输）。
`item_count` = 信封 `data.item` 长度。

| # | 段 | 时刻 (CST) | level（间隔） | HTTP | `code` | `message` | `latency_ms` | `item_count` | `Retry-After` | `X-RateLimit-*` | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | r1 | 13:47:40 | 1（1.5 s） | 200 | 0 | success | 5,018 | 0 | 无 | 无 | — |
| 2 | r1 | 13:47:47 | 1（1.5 s） | 200 | 0 | success | 10,329 | 0 | 无 | 无 | 首跳最慢 |
| 3 | r1 | 13:47:59 | 1（1.5 s） | 200 | 0 | success | 2,274 | 0 | 无 | 无 | — |
| 4 | r1 | 13:48:02 | 1（1.5 s） | 200 | 0 | success | 2,138 | 0 | 无 | 无 | 本轮最快 |
| 5 | r1 | 13:48:06 | 1（1.5 s） | 200 | 0 | success | 5,181 | 0 | 无 | 无 | — |
| 6 | r1 | 13:48:12 | 2（1.0 s） | 200 | 0 | success | 4,736 | 0 | 无 | 无 | — |
| 7 | r1 | 13:48:18 | 2（1.0 s） | 200 | 0 | success | 3,463 | 0 | 无 | 无 | — |
| 8 | r1 | 13:48:22 | 2（1.0 s） | — | — | — | 11,689 | — | — | — | **传输层失败**：`URLError: <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol (_ssl.c:1010)>` → 停整轮 |
| 9 | r2 | 13:48:59 | 4（0.5 s） | — | — | — | 16,542 | — | — | — | **同一 TLS EOF** → 停整轮 |

- 相邻请求的**起始**间隔（由 `observed_at` 相减）= 7 / 12 / 3 / 4 / 6 / 6 / 4 s，
  即「配置间隔 + 上一条请求耗时」；**没有任何一次的真实到达速率接近秒级**。
- `item_count = 0` 是**非交易日**语义（请求不带 `date_ms`，官方回退服务端当前自然日；
  2026-12-20 是周日 → 当日涨停池为空）。这是附带观察，**与限流无关**，也不构成对
  `limit-up-pool` 字段面的任何新结论。
- 响应头里只有 CDN/网关字段，**没有 `Retry-After`、没有 `X-RateLimit-*`**——与
  `docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §8 的复核一致。

延迟分布（样本内）：

| 集合 | n | min | 中位 | max | 均值 |
| --- | --- | --- | --- | --- | --- |
| 成功（`code=0`） | 7 | 2,138 ms | 4,736 ms | 10,329 ms | 4,734 ms |
| 含 2 次 TLS EOF | 9 | 2,138 ms | 5,018 ms | 16,542 ms | 6,819 ms |

---

## 3. 已验证 / 待验证（措辞纪律，AGENTS.md 数据源纪律）

**本轮样本内已验证（单样本、只代表当次条件）**：

- 2026-12-20 13:47–13:49 CST，`limit-up-pool` `page=1&size=1`，串行 9 次请求（配置间隔
  1.5 s / 1.0 s / 0.5 s 三档，实际起始间隔 3–12 s）：**7 次 `HTTP 200 + code=0`，未触发
  429 / `code=4001` / `rate_limited` / `daily_limited`**，响应无 `Retry-After`、无 `X-RateLimit-*`。
- 同窗口观察到 **2 次传输层 TLS EOF**（`SSL: UNEXPECTED_EOF_WHILE_READING`，耗时 11.7 s /
  16.5 s 后才失败），**非限流**（无 HTTP 响应）。⇒ 「上游偶发 TLS EOF」是**可复现的现象**
  （2026-12-19 一次 + 本轮两次），不是一次偶发。

**仍待验证（不得写成已验证结论）**：

- **V1-a 秒级限流窗口与 `MIN_INTERVAL_S = 0.5` 的安全性**：本轮延迟远大于配置间隔，
  真实到达速率从未接近 0.5 s/次；要触达秒级窗口必须并发或压实（ADR 0012 禁止）→
  **待验证**。不得把「本轮未触发 429」读成「0.5 秒已验证安全」。
- **V1-b 日额度数值**：9 次请求离任何可辨认的日额度量级都太远 → **待验证**。
- **V1-c 429 的 `message` 真实形状**：本轮未触发，`User quota exceeded: …` 前缀形态仍只有
  官方 SDK/CLI 源码依据（`docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §8 + §6 疑点 13），
  线上响应未实测 → **待验证**（判据修复按「两种形态都命中」实现，见 §5）。
- **V1-d `Retry-After` 上限 30 s 的接线**：上游从未返回该头 → **接线行为本身也未经真实响应验证**。
  #309 收口后内核已读响应头：`code=4001` 且 message 属限流（`rate_limited`/缺失/未知；
  `daily_limited` 仍立即致命、不等待）时，若头里是**数字秒**（缺失/非数字/负值忽略）就等
  `min(值, RETRY_AFTER_CAP_S=30s)` 后走同一份限流重试预算；**无该头时等待序列与旧行为逐位
  相同**（`(1,2,4)` 秒）。上游至今没给过该头，故「按头等待」只是照决策接线的**未验证缺省 /**
  **待验证**，不是「已确认真实限流响应会带该头」的结论（回归 `tests/core/test_fuyao_round_controls.py`）。
- **V1-e 并发上限**：不做并发（ADR 0012）→ 永不实测，按「未采用任何并发」处理。
- **V1-f 退避序列长度与真实限流窗口是否匹配**：本轮未触发限流 → 未验证。
- **V1-g TLS EOF 的自动重试恢复率**：本轮探针**不重试**（停整轮），生产内核的
  `NETWORK_BACKOFF_S = (1,2,4) × 3` 能否在 3 次内恢复 → 未验证。
- **REST 与 MCP 是否共用额度**：本轮只走 REST（#327 前置约束）→ 未验证。

---

## 4. 与既有观测的关系（不改写旧结论）

| 日期 | 请求条件 | 请求数 | 429/`4001` | 传输层失败 | 出处 |
| --- | --- | --- | --- | --- | --- |
| 2026-12-18 | 串行（多端点调研） | ≈90 | 0 | 有 TLS EOF 记录 | `docs/research/2026-12-18-fuyao-hithink-finance-api.md` |
| 2026-12-19 | 串行（三池/热榜/清单） | 13 | 0 | 1 次 TLS EOF（促成「网络错误有界退避」决策） | `docs/research/2026-12-19-ths-fuyao-source-triage.md` |
| 2026-12-20 10:27–10:35 | 串行，间隔 ≥1.5 s（#301 dump 观测） | 6（4 API + 2 S3） | 0 | 0 | `docs/research/2026-12-20-fuyao-dump-observation-301.md` |
| **2026-12-20 13:47–13:49**（本文） | **串行，间隔 1.5/1.0/0.5 s，单端点** | **9** | **0** | **2 次 TLS EOF** | 本文 §2 |

每行都是**当次样本**；跨行合并只说明「至今未见限流痕迹」，**不构成「无日额度」「0.5 秒安全」
「长期稳定」的结论**（官方文档明写存在 `daily_limited`，数值全缺）。

---

## 5. 三源限速配置独立化（#327 D10 ①）与判据修复（#327 D10 ③）

### 5.1 各源各一套参数，预算不共享

| 源 | 参数所在（唯一来源） | 缺省（截至 2026-12-20） | 状态 |
| --- | --- | --- | --- |
| **baostock** | `baostock_throttle.ThrottlePolicy`（区间节流）、`baostock_api.DEFAULT_RETRY_BACKOFF_S = 1.5` / `DEFAULT_TIMEOUT_S = 60.0`、`baostock_lease.WARN_AT/STOP_AT = 45,000/50,000`（本地自然日协议动作预算）、`baostock_breaker.ConnectionFailureBreaker(threshold=3)` | 50–888 ms 区间节流；异常重试固定 1.5 s | 长期安全性与 TPS **待验证**（ADR 0019 / #225），**本票不动** |
| **妙想 MX** | `mx_quota.MxQuota`（`MX_DAILY_LIMIT` / `MX_DAILY_LIMIT_<SKILL>`，文件 `MX_QUOTA_FILE`） | 缺省 20 次/日/skill | 保守缺省（issue #23/T1），**本票不动** |
| **fuyao** | `qstock_core.runtime.fuyao.FuyaoRateLimit`（`DEFAULT_RATE_LIMIT`）：`min_interval_s` / `rate_limit_backoff_s` / `network_backoff_s` / `retry_after_cap_s` / `max_requests_per_round` + 派生 `worst_case_attempts_per_request` | 0.5 s 串行；限流 `(1,2,4)` s×3；网络 `(1,2,4)` s×3；单请求最坏 7 次；`Retry-After` 上限 30 s（已接线、无该头与旧行为逐位相同）；单轮请求上限 `max_requests_per_round` 缺省 `None` = 由各采集面自带页数/批数上限约束 | **未验证缺省**（用户 2026-12-19 决策，ADR 0024；#309 收口接线，ADR 0028），待验证 |

- 三个源**互不共享预算**：fuyao 的秒间隔/退避只在 `FuyaoRateLimit` 一处，baostock 与妙想不读它；
  反向也不读。`fallback.RETRY_BACKOFF_S`（跨源 fallback 的同源重试序列 `(0.5,1,2)`，±25% 抖动）
  **不是**任何源的节奏参数，fuyao 内核也不读它（`_request` 只读自己注入的 `FuyaoRateLimit`）。
- fuyao 的退避预算挂在 **`FuyaoRestClient` 实例**上（不是模块/全局）：实例 A 烧完 3 档限流预算后，
  实例 B 仍是完整预算。
- **#309 收口接线（未验证缺省，待验证）**：`Retry-After` 上限 30 s（`code=4001` 且 message 属
  限流、响应头带数字秒时等 `min(值, 30s)` 后走同一限流预算；`daily_limited` 仍立即致命不等待；
  无该头时等待序列与旧行为逐位相同）与 `FuyaoRateLimit.max_requests_per_round` 单轮请求上限
  （缺省 `None` = 由各采集面自带页数/批数上限约束；设正整数时按**每次 HTTP 请求尝试**含重试在
  客户端实例内计数，超限抛不可重试的 `FuyaoRoundRequestCapError`）已接线，回归
  `tests/core/test_fuyao_round_controls.py`。上游至今从未返回 `Retry-After`、单轮上限也无实测
  容量依据 → 两者都**保持「未验证缺省 / 待验证」措辞**，不得写成已验证结论。
- 隔离测试：`tests/core/test_source_rate_limits.py`（钉三源各自的参数归属、「fuyao 撞限退避期间
  baostock 节流序列与预算计数一字不动」、「fuyao 活动不消耗 baostock 日预算/熔断计数/妙想日配额」
  及反向）。
- **采集行为零变化**：`FuyaoRateLimit` 的缺省值与原模块常量逐项相等（0.5 / (1,2,4) / (1,2,4)），
  `zt_pool` 三池与 `hot_pool` 热榜的请求节奏、重试次数、sleep 序列与改动前逐位相同
  （既有适配器测试全绿，未改断言）。

### 5.2 `daily_limited` 判据修复（现役缺陷）

- 缺陷：内核用 `msg == "daily_limited"` **精确等值**；官方 TS CLI 用正则
  `^User quota exceeded: daily_limited(?:;|$)`（一手：官方 CLI `client.ts`，见
  `docs/research/2026-12-19-ths-hot-list-fuyao-api.md` §8 与 §6 疑点 13），真实日额度响应形如
  `User quota exceeded: daily_limited; 今日额度已达上限，请明日重试` → 精确等值命中不了，
  会掉进「4001 未知 message」白烧 3 次退避（最终仍报错不写库，但违背「日限时立即停」，
  并把当天额度耗在无用重试上）。
- 修复：新增 `fuyao.limit_message_kind(message)` → `daily_limited` / `rate_limited` / `unknown`。
  * `daily_limited`：**裸词**（`daily_limited`，官方文档表格与本仓库既有 fixture 形态）**或**
    「前缀 `User quota exceeded: daily_limited` + `;`/end」；两种形态都 → `FuyaoDailyLimitError`
    **立即致命、零重试零等待**（`no_retry = True`，上游 fallback 单次即弃）。
  * `rate_limited`：**裸词或同前缀形态**（`User quota exceeded: rate_limited` + `;`/end），
    与缺失/未知 message 一起走限流预算 `(1,2,4)` 秒最多 3 次重试——同法核对：**不进**日额度分支。
  * 边界：前缀后既非 `;` 也非 end（如 `… daily_limited extra`）、子串（`quota_daily_limited`）、
    大小写不符（`user quota exceeded: …`）→ `unknown`（走限流预算），不误判成日额度。
- fixture：`tests/fixtures/fuyao/daily_limited_prefixed.json`（真实样例形态）、
  `tests/fixtures/fuyao/rate_limited_prefixed.json`（同法构造的前缀形态，**非实测录制**）；
  既有 `daily_limited.json` / `rate_limited.json`（裸词）保留。
- 回归测试：`tests/core/test_fuyao_limit_classification.py`（判据三档 + 两种真实形态立即致命 +
  `rate_limited` 退避 + 边界不误判）；`tests/adapters/test_fuyao_zt_pool_adapter.py::TestRateLimit`
  加一条前缀形态用例（采集面上同样立即停轮）。

---

## 6. Spec #300 V1 状态更新措辞（可直接引用）

> **V1 限流/日额度/并发数值** → **仍待验证**（样本条件：2026-12-20 13:47–13:49 CST，
> `limit-up-pool` `page=1&size=1` 串行 9 次，配置间隔 1.5/1.0/0.5 s、实际起始间隔 3–12 s；
> 7 次 `code=0`、**0 次 429/`4001`**、2 次传输层 TLS EOF 即停；响应无 `Retry-After`/`X-RateLimit-*`）。
> 单轮样本不外推：秒限额数值、日额度数值、并发上限与窗口仍无任何数值；
> 「本轮未触发 429」**不等于**「0.5 秒已验证安全」。
> 新增可引用的现象级观察：`SSL: UNEXPECTED_EOF_WHILE_READING` 在该端点可复现（2026-12-19 一次 +
> 2026-12-20 两次），非限流信号。

---

## 7. 复跑办法与留痕

探针是**会话 scratch 里的纯 stdlib 脚本**（`$PI_SCRATCH_DIR/probes/327/fuyao_rate_limit_probe.py`），
**未进仓库**（#327 不改采集代码，也不新增长期运行脚本）：

```bash
set -a; . <主检出>/.env; set +a           # 只读注入 HITHINK_FINANCE_API_KEY
python $PI_SCRATCH_DIR/probes/327/fuyao_rate_limit_probe.py --out <out.json>   # 全梯子 40 次
python $PI_SCRATCH_DIR/probes/327/fuyao_rate_limit_probe.py --levels 4 --out <out.json>  # 只跑某一级
```

- 输出 JSON 含逐请求 `seq/level/level_interval_s/observed_at/http/code/message/latency_ms/
  retry_after/ratelimit_headers/request_id/item_count/transport_error` 与汇总
  （`requests/ok/http_429/code_4001/retry_after_seen/ratelimit_headers_seen/latency_ms/stopped`）。
- 本次两份原始输出：`$PI_SCRATCH_DIR/probes/327/probe-20261220.json`（round 1，8 次）与
  `probe-20261220-round2-05s.json`（round 2，1 次）——**仓库外**，随会话 scratch 删除；
  本文 §2 已把全部行抄全（无 key、无凭据）。
- 复跑纪律与本次相同：只 REST、串行、≥0.5 s、单轮 ≤40、非 `200+code=0` 即停整轮；
  遇到 `daily_limited` 就是最有力的证据，原样记进本文并当日停手。
