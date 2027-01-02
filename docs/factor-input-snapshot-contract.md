# 因子输入快照契约（`factor_input_snapshot_manifest/v1`）

- **权威级别**：本文冻结外部数据获取侧「因子输入快照」封板清单的共享字段契约，供外部 staging 工具（D0，`#462`）与因子域消费方 `materialize`（T3，`#465`）、风险/派生输入预计算（T6，`#468`）共同对齐。
- **边界**：按 T1 票设计，本契约**不另增** `src/qstock_factor/data/` 下的第 5 份包内 JSON Schema（包内仍严格只有 Spec 终审的 4 份 Schema + 3 份冻结 JSON）；字段合法性由 D0 封板器与 T3/T6 加载器按本文双向断言。
- **存储与运行铁律**：输入快照是仓库工作区外（或显式快照根目录下）**封板后不可变**的 Parquet + `manifest.json` 目录。因子域运行期只读它，**零上游请求、零 PG 连接/写库、零 MCP**；缺行或校验失败时报 `input_snapshot_not_ready` / `input_snapshot_integrity_error`（exit 1），严禁回查活库「补几行」或在线抓上游补齐。

## 1. 目录与文件引用规则

- 快照目录固定含 `manifest.json` 与其引用的 Parquet/JSON 分片文件（封板后不改、不原地覆盖；更新数据生成新目录/新版本）。
- `files[].path` 及任何 `uri` 引用在快照内部一律使用**相对于快照根目录的 POSIX 相对路径**（如 `raw/year=2020/part-0.parquet`），禁止在参与内容哈希的字段中写入机器临时绝对路径。
- 组合多个已核验 staging 目录封板时，可使用源引用清单或同卷硬链接避免重复占盘；无论物理策略如何，`files[]` 中每个相对路径都必须能解析到文件并按其字节计算 SHA256 核验。

## 2. `manifest.json` 字段契约

下表「哈希载荷」列标明该字段是否进入 §3 的 `input_data_version` 内容身份哈希。

| 字段 | 类型 | 必填 | 哈希载荷 | 规则与语义 |
|---|---|---|---|---|
| `schema_version` | string | 是 | 是 | 固定常量 `"factor_input_snapshot_manifest/v1"` |
| `snapshot_version` | string | 是 | 是 | 输入快照语义/封板版本号（如 `"1.0.0"`；分片或字段口径升级时递增） |
| `files` | array[object] | 是 | 是 | 每项含 `path`（相对路径）、`rows`（整数行数）、`sha256`（`"sha256:<64hex>"` 文件字节哈希）、`columns`（字符串数组）、`kind`（数据集标识，如 `raw`/`adj_factor`/`daily_basic`/`balancesheet`/`index_weight`/`index_daily`/`sw_industry_class`/`trade_calendar` 等），以及该分片 `date_start`/`date_end`（适用时）。排序须确定性（按 `path` 字典序规范化） |
| `row_counts` | object | 是 | 是 | 按数据集/分片键汇总行数的字典（键集合与 `files` 中 `kind`/分片粒度一一对应，值为非负整数；总行数亦等于 `sum(row_counts.values())` 或各文件 `rows` 之和，封板器自洽断言） |
| `date_start` | string | 是 | 是 | 快照覆盖窗口起始交易日，`YYYY-MM-DD` |
| `date_end` | string | 是 | 是 | 快照覆盖窗口结束交易日，`YYYY-MM-DD`，且 `date_start <= date_end` |
| `universe_rule_version` | string | 是 | 是 | Universe 规则版本，当前为 `"hs_a_non_st_bj_excl_pit_sw_v1"` |
| `universe_codes_sha256` | string | 是 | 是 | 标的代码清单哈希（规范排序后的代码集合 canonical JSON SHA256 或行 SHA，封板器固定一种并在本文记为 `"sha256:<64hex>"`） |
| `universe_includes_delisted` | boolean | 是 | 是 | 实测声明 Universe 是否含退市股；为 `true` 时 `delisted_staging_ref` 必填非 null |
| `delisted_staging_ref` | object \| null | 是 | 是 | 退市名单/staging 引用 `{uri, sha256, as_of_date}`（无退市 staging 且 `universe_includes_delisted=false` 时为 `null`） |
| `price_scale_policy_version` | string | 是 | 是 | 价格尺度政策版本，固定 `"input_base_400_v1"`（Spec C6：`P_qfq(u)=raw(u)·m(u)` 公共锚，27 个含 `DELTA` 因子在计算侧使用 as-of-t 视图） |
| `price_common_anchor_date` | string | 是 | 是 | 固定公共锚日 `YYYY-MM-DD`（与 `m_common_sha256` 对应；非 PG 逐股异锚读模型锚） |
| `m_t_source` | string | 是 | 是 | 复权乘数 `m_t` 来源标识（如 `baostock.foreAdjustFactor` 或本地冻结因子分片标识） |
| `m_t_source_snapshot_sha256` | string | 是 | 是 | `m_t_source` 来源快照/分片的内容哈希（`"sha256:<64hex>"`），绑定复权因子来源水位 |
| `m_common_sha256` | string | 是 | 是 | 公共锚复权乘数序列 `m_common` 内容哈希（`"sha256:<64hex>"`） |
| `version_observation_mode` | string | 是 | 是 | 财报版本观测枚举：`"single_f_ann_date_observed_only"` 或 `"multi_version_f_ann_date"`（C8） |
| `restatement_bias` | string | 是 | 是 | 与观测模式一一对应：`"possible_unobserved_in_place_revision"` 或 `"multi_version_pit_filtered"` |
| `report_type_priority` | array[string] | 是 | 是 | 财报 `report_type` 优先顺序；默认 `["1"]`，仅在有 P0-b 探针证据后调整并披露 |
| `panel_source_mix` | object | 是 | 是 | 面板来源构成披露（如 baostock 天数 / Tushare fill 天数 / 重叠窗口对拍最大差值等），来源不同数值解释时必须显式记录 |
| `partial_test_mode` | boolean | 是 | 是 | 正式快照恒为 `false`；测试/冒烟快照必须为 `true`，正式 `materialize`/`research`/`apply` 加载到 `true` 时拒绝并报 `partial_snapshot_forbidden` |
| `coverage_gaps` | array[object] | 是 | 是 | 覆盖窗口与声明交易日历对账后显式声明的缺日/缺口区间列表，每项 `{start, end, reason, dataset}`（无缺口写 `[]`，不得隐瞒缺失） |
| `source_manifest_sha256s` | array[string] | 是 | 是 | 参与组合封板的各上游 staging 源 `manifest` 文件 SHA256 列表（按字典序排序，记录溯源构成） |
| `created_at` | string | 是 | **否** | 封板时间戳（ISO 8601）；仅作审计，不参与 `input_data_version` |
| `export_duration_seconds` | number \| null | 否 | **否** | 导出耗时等运行环境审计信息；不参与 `input_data_version` |
| `input_data_version` | string | 是 | **自排除** | 按 §3 计算的内容身份哈希 `"sha256:<64hex>"`，加载时重算比对 |

> 说明：`files[].path` 不得含机器绝对路径；导出器临时目录名、staging 缓存目录位置、主机名等环境易变字段一律不进哈希载荷。本表字段均为顶层键（除 `files[]`/`coverage_gaps[]` 子对象字段外）。

## 3. `input_data_version` 计算规则（与 §3.6.2 一致）

1. 从完整 `manifest.json` 对象构造「内容身份载荷」：
   - **包含**：`schema_version`、`snapshot_version`、`files`（按 `path` 字典序排序）、`row_counts`、`date_start`、`date_end`、`universe_rule_version`、`universe_codes_sha256`、`universe_includes_delisted`、`delisted_staging_ref`、`price_scale_policy_version`、`price_common_anchor_date`、`m_t_source`、`m_t_source_snapshot_sha256`、`m_common_sha256`、`version_observation_mode`、`restatement_bias`、`report_type_priority`、`panel_source_mix`、`partial_test_mode`、`coverage_gaps`、`source_manifest_sha256s`。
   - **排除**：`input_data_version` 自身、`created_at`、`export_duration_seconds` 以及任何导出耗时、机器临时路径、绝对 staging 路径等时间戳/环境易变字段（未知扩展审计字段若不入载荷须在封板器白名单显式排除，禁止默示漏哈希数值字段）。
2. 序列化与哈希：
   `json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)` → UTF-8 编码 → SHA256 hex → 前缀 `"sha256:"`。
   - 含 `NaN` / `±Infinity` 直接抛错（`allow_nan=False`），绝不静默写 `NaN` 字面量。
   - 加载器（T3/T6）读取快照时先逐文件核对 `files[].sha256` 与 `rows`，再重算 `input_data_version` 并与 `manifest.json` 中记录值比对；任一不符拒绝加载。

## 4. 完整性成立条件与 PIT / Holdout 门

原始事实「因子输入快照」只有在以下条件**同时满足**时才可证明可用：

1. 目录已封板，`files[]` 每个文件存在、行数与字节 SHA256 与 manifest 一致，`input_data_version` 重算匹配。
2. 覆盖窗口与声明交易日历对账，所有缺日/缺口区间均在 `coverage_gaps` 显式列出，无隐瞒断档。
3. 时间字段/公告日来源记录完整（如财报 `f_ann_date` 原始字符串与窄窗分段 receipt 审计可追溯），不依赖 `report_date_ms` 门控；财报单段行数 `<100` 硬断言的审计回执可复核（段行数 `>=100` 必须已二分或有明确人工审计解释）。
4. **非 Holdout 快照边界**：非 Holdout 输入快照不得混入未授权 Holdout（`>= 2022-01-04`）区间行；封板器与消费方均核窗口/分区日期上界（含财报前瞻标签窗口约束由因子计算侧再守因果右端）。

不满足任一条时唯一行为：拒绝加载（`input_snapshot_not_ready` 或 `input_snapshot_integrity_error`），绝不回查活库补行。

## 5. 与三类清单及派生输入引用的消歧

本输入快照 `manifest.json` **不是**以下任何清单，不可互相替代：

| 清单 / 契约 | `schema_version` / `schema` | 生命周期与差异 |
|---|---|---|
| **因子输入快照 manifest**（本文） | `factor_input_snapshot_manifest/v1` | 冻结外部原始事实封板；含 `input_data_version`（内容身份哈希）与文件 SHA；不写 `factor_ids`/`approval` |
| **Factor Set Manifest（因子集清单）** | `factor_set_manifest/v1`（包内 Schema 真源） | 配方与审批契约（`factor_ids`、`selection`、`approval` 等 34 顶层键）；`manifest_hash` 排除 `approval`，**不含**每日变化的 `input_data_version`（经 Run Manifest 绑定实际输入快照） |
| **Run Manifest（因子物化/运行清单）** | `factor_run_manifest/v1` | 单次运行上下文，启动即写后不改；记录本次消费的 `input_data_version`、`factor_set_manifest_hash`、`materialization_key`、实际 FF/`X_style` 分段 SHA 等 |
| **因子值快照 manifest** | `factor_value_snapshot_manifest/v1` | 派生因子值快照封板清单；含 `snapshot_id`、`materialization_key`（9 键）与 `materialization_key_payload`、`null_semantics` 等，不是输入事实快照 |

下游 `X_style` 物化索引 `x_style_payload_index/v1`（`style_snapshot_ref` 外壳 `{uri, sha256}` 引用的被引用 JSON，`schema` 字段名区别于顶层 `schema_version`）属于 `derived_inputs/` 派生输入快照，同样只消费本契约冻结输入快照纯函数生成，不在本输入快照 `manifest.json` 内混写风格载荷路径。
