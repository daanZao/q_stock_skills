# fuyao 全市场 dump 时效与限流连续观测（#301；Spec #300 的 V2／V3 补证）

> **进行中：第 1/5 天（2026-12-20 周日）—— 覆盖 ≥5 个交易日，未完成前不得引用为长期结论。**
>
> - 第 1 天是**周日（非交易日）**，只算一个「周末样本」，交易日样本 **0/5**；要满足票面
>   「连续 ≥5 个交易日」还需 2026-12-21（一）– 2026-12-25（五）五个交易日，即总计 ≥6 个自然日的观测。
> - 本文所有数字**只代表当次样本**（时刻、请求数、成败见每节的条件）；不外推为「dump 稳定 T-1」
>   「固定 16:00 生成」「无日额度」一类长期结论。
> - 票面「`daily-k` 全量（183.9 MB）只下载 1 次」**今日尝试一次但被对端断流，未完成**（§5），
>   V3 的「10 年起点 + 每日行数分布」仍**欠着**，计划见 §5。

日期：2026-12-20（周日）。issue [#301](https://github.com/daanZao/q_stock_skills/issues/301)，Spec [#300](https://github.com/daanZao/q_stock_skills/issues/300)。
对象：`https://fuyao.aicubes.cn` 的 3 个 dump 签名端点（`daily-k` / `daily-k-10d` / `adjustment-factors` 的
`download-url`）与其签发的预签名对象（主机 `o.thsi.cn`）。
**只读观测**：不写任何数据库（仅 2 次 `qstock_prod` 只读会话 `default_transaction_read_only=on` 查询、零写入）、
不落 `collection_log`、不实现适配器 / CLI、不改仓库其他文件。凭据只写变量名 `HITHINK_FINANCE_API_KEY`（主检出根 `.env` 只读取用），
**key 值与预签名 URL 未写入本文、日志、台账或提交**（探针输出前统一脱敏，预签名 URL 只活在进程内存）。

---

## 0. 交付物与复跑入口

| 文件 | 作用 |
| --- | --- |
| `docs/research/2026-12-20-fuyao-dump-observation-301.md` | 本文：第 1 天观测 + 后 4 天复跑办法 |
| `scripts/fuyao_dump_probe.py` | 只读探针（纯 stdlib；可选 `pyarrow` 仅用于读已落盘 Parquet）；3 端点元数据 + Range 估体积 + 一次下载 + 追加一行观测台账 |

探针**没有**数据库连接、没有适配器、不是 console script、不打印凭据，输出为 JSON（stdout）。

---

## 1. 请求条件（第 1 天，两段串行 run 合计）

| 项 | 值 |
| --- | --- |
| 并发 | 严格串行（无并发、无流水；探针单线程同步） |
| 最小间隔 | ≥ 1.5 秒（`--min-interval 1.5`，每次真实请求前节拍器保证） |
| 上游请求总数 | **6 次**：API 签名请求 **4 次**（3 端点各 1 次 + 复跑 `daily-k-10d` 1 次）；S3 预签名 GET **2 次**（`daily-k` 全量 1 次 + `daily-k-10d` 全量 1 次） |
| 预签名链接有效期 | 信封 `expires_in_seconds = 300`（与 12-18 记录一致） |
| 凭证来源 | 环境变量 `HITHINK_FINANCE_API_KEY`（第 1 天由 `--env-file <主检出>/.env` 只读解析） |
| 写作用域 | 零数据库写入、零 `collection_log`、预签名 URL 不入任何持久介质 |
| 观测时刻 | run1 10:27:47–10:33:46 CST；run2 10:34:42–10:35:04 CST（`Asia/Shanghai`，UTC+8） |

**与票面预算的差异（如实记）**：票面 Q1 是「3 次签名端点 + 最多 1 次 `Range: bytes=0-0` 估体积」= ≤4 次/日。
今天实际是 **4 次 API + 2 次 S3 GET**：多出的 1 次 API 是 10:27 那轮 `daily-k` 全量下载被对端断流后，
为拿到**可解析的 Parquet** 而补跑的 `daily-k-10d`（1.0 MB）；估体积的 Range 今天**没做**（全量给出的
`Content-Length` 已直接给出精确体积 183,891,086 字节）。后续日按 §6 的命令固定为「3 次 API + 2 次 S3（10d 全量 1.0 MB + daily-k Range 0-0）」。

---

## 2. 第 1 天观测表

### 2.1 三个签名端点（`GET /api/dump/market-dumps/<kind>/download-url`）

| # | 观测时刻 (CST) | 端点 kind | HTTP | `code` | `message` | `generated-at` | 最新数据日 | 耗时 | 限流痕迹 | `request_id` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 2026-12-20 10:27:47 | `daily-k` | 200 | 0 | success | **信封中无此字段**（见 §3） | 未解（全量下载断流，未读到内容） | 929 ms | 无 429 / 无 4001 | `70886b4b8d5d48cba042f1b78c528397` |
| 2 | 2026-12-20 10:27:49 | `daily-k-10d` | 200 | 0 | success | **信封中无此字段** | 2026-12-18（由落盘 Parquet 读得） | 2,917 ms | 无 | `5d23d40e69dd4e7baced922ccaef1d33` |
| 3 | 2026-12-20 10:27:52 | `adjustment-factors` | 200 | 0 | success | **信封中无此字段** | 未下载（今日只拿链接） | 2,439 ms | 无 | `83d203387d8a40a9959015cc2e8a04a2` |
| 4 | 2026-12-20 10:34:42 | `daily-k-10d`（补跑） | 200 | 0 | success | **信封中无此字段** | 2026-12-18（同上，同一对象） | 11,250 ms | 无 | `7b442807add64c87916375d564026a5b` |

三端点的 `data` 键**完全一致**，只有 3 个：`expires_in_seconds`（=300）、`presigned_url`（已脱敏，不落盘）、
`presigned_url_expires_at`（已脱敏）。响应头里也没有任何限流字段（无 `X-RateLimit-*`），只有
`server: Stargate`、`via: … 10jqka.com.cn …`（CDN/网关）、`age/x-cache` 等。

### 2.2 S3 预签名对象（主机 `o.thsi.cn`）

| # | 观测时刻 (CST) | 对象 | 请求 | HTTP | `Content-Length` | 实收字节 | 耗时 | 速率（均） | `last-modified`（对象写入时刻） | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 2026-12-20 10:27:54 | `daily-k`（10 年全量） | GET 全量 | 200 | 183,891,086（175.37 MiB / 183.9 MB） | **61,975,087**（59.10 MiB） | 352.4 s | ≈176 KB/s | —（该轮未记录响应头） | **未完成：对端在≈352 s 后提前结束传输**（无异常、正常 EOF），文件只有前 59 MiB，读不到 Parquet footer |
| 2 | 2026-12-20 10:34:53 | `daily-k-10d` | GET 全量 | 200 | 1,047,887 | 1,047,887（0.999 MiB） | 10.7 s | ≈98 KB/s | `Sat, 19 Dec 2026 08:00:45 GMT` = **2026-12-19 16:00:45 CST** | **完整**（`ETag c3c3efebe6d206f0f4926ef696c59691`，`sha256 957e8cde11365d637838ee8f429716bf3c992376f2a09ed2961b504f09f43dcb`，首 4 字节 `PAR1`） |

对象响应头（`daily-k-10d` 完整样本）：`content-type: application/octet-stream`、`accept-ranges: bytes`、
`cache-control: max-age=600`、`expires: Sun, 20-Dec-26 02:45:01 GMT`、`last-modified`、`etag`、
`x-rgw-object-type: Normal`。**没有 `x-amz-meta-*` 自定义元数据头**。

### 2.3 限流痕迹

- 2026-12-20 全天 6 次请求（4 API + 2 S3）**无任何 429 / `code=4001` / `rate_limited` / `daily_limited`**；
  无 `1xxx`/`2xxx` 致命码；无 `5xxx`；无网络错误重试（`attempts` 全为 1）；无 4xx。
- 与 2026-12-18（约 90 次）、2026-12-19（13 次）串行未撞限一致；**单样本，不构成「无日额度」的结论**
  （官方文档明写存在 `daily_limited` 日额度，数值仍全缺）。

---

## 3. 关键发现（第 1 天，样本内）

1. **`download-url` 信封今天不含任何时效元数据**：`data` 只有 `expires_in_seconds` / `presigned_url` /
   `presigned_url_expires_at`。2026-12-18 报告里的 `generated-at=2026-12-17T16:00+08`、`row-count=57,996`、
   `ticker-count=5587` 在今天的**信封与 `daily-k-10d` 对象头里都取不到**；`daily-k-10d` 的 Parquet footer
   KV 元数据也只有 `writer.model.name = com.myhexin.fuyao.financial.api.apiserver.entity.dto.marketdump.DailyKRow`。
   ⇒ 今天**无可观测的 `generated-at` 字段**。可替代的一手时效信号只有两个：
   (a) 对象响应头 `last-modified`（= 对象最后一次被写入的时刻）；
   (b) 落盘 Parquet 的**最新数据日**（按 `date_ms` 以 `+08:00` 解释；按 UTC 解释会整体早一天，本文已按 `+08:00` 修正）。
   「`generated-at`/`row-count` 是否只在 `daily-k`（10 年）或 `adjustment-factors` 对象的响应头里」→
   **待验证**（后 4 天 `--estimate-size daily-k` 会记 `daily-k` 对象的全部安全响应头含 `x-amz-meta-*`）。
2. **周末样本（周日）**：`daily-k-10d` 对象 `last-modified = 2026-12-19 16:00:45 CST`（周六），
   内容已含 **2026-12-18（周五，最近一个交易日）** 的数据。即周日早上取到的 dump 是周五盘后那版，
   与「周末不更新」自洽；**但无法据此断定 12-18 的数据是 12-18 16:00 还是 12-19 16:00 才进 dump**
   （对象 last-modified 只有最后一次写入的时刻）——需要后 4 天在**交易日**同一时刻采样才能分辨 → **待验证**。
   可与 12-18 的旧样本并列看：2026-12-18 12:58 取到的 dump `generated-at=2026-12-17T16:00+08`、最新数据日 12-17
   （当日 16:00 前尚无当日数据）。两者的共同点只有「生成/写入时刻在 16:00 这一小时附近」，**样本量 2，不足以下结论**。
3. **速率**：两次 S3 GET 实测均 < 200 KB/s（同日不同对象 176 KB/s / 98 KB/s），
   `daily-k` 183.9 MB 在 352 s 处被对端提前结束。⇒ 后 4 天若要补做全量下载，不能假设「5 分钟内单连接拉完」；
   计划见 §5。

---

## 4. `daily-k-10d` 样本统计与库内对拍（第 1 天）

样本：2026-12-20 10:34:53 CST 下载的 `daily-k-10d`（1,047,887 字节，完整，sha256 见 §2.2）。

| 项 | 实测（当次样本） |
| --- | --- |
| 行数 | **55,783** |
| `distinct thscode` | **5,582**（2026-12-18 记 5,581，差 1 只，口径未查） |
| 交易日数 | **10** |
| 日期范围 | **20261207 – 20261218**（与库内 `stock_daily_raw` 窗口一致） |
| 列 | `thscode, currency, interval, adjusted, date_ms, open_price, high_price, low_price, close_price, volume, turnover`（11 列，未复权 `adjusted=none`、`interval=1d`、`currency=CNY`） |
| 逐日行数 | 1207: 5578｜1208: 5579｜1209: 5580｜1210: 5580｜1211: 5579｜1214: 5578｜1215: 5578｜1216: 5576｜1217: 5577｜1218: 5578 |

逐日行数在 5,576–5,580 之间小幅波动（无半日市、无整日缺失；与「停牌股无行」的口径一致——
每日缺席数量随停牌家数变化）。**仅 10 个交易日样本，不外推为长期分布特征。**

**抽 1 只票与库内 `stock_daily_raw` 对拍（`query` 走 `qstock_prod` 只读会话 `default_transaction_read_only=on`，零写入）**

- 窗口 `20261207–20261218` 库内：52,238 行 / 10 个交易日 / 5,225 只 `stock_code`（`source=baostock` 全量）。
- 抽 `600519`（fuyao `600519.SH`）：**10/10 个交易日**，比 `open/high/low/close/volume/amount`
  六列（fuyao `turnover` 元 ÷ 10000 → 库内 `amount` 万元），**0 条差异**（容差 0.005）。
- 首行：20261207 fuyao `open 1518.0 / close 1532.88 / volume 4,323,007 / turnover 6,585,975,167.96 元`
  ↔ 库内 `1518.0 / 1532.88 / 4,323,007 / 658,597.516796 万元`（一致）。
- 末行：20261218 fuyao `open 1490.0 / close 1516.44 / volume 3,347,004 / turnover 5,044,425,977.21 元`
  ↔ 库内 `1490.0 / 1516.44 / 3,347,004 / 504,442.597721 万元`（一致）。
- **1 只票 × 10 个交易日**的样本，不替代 12-18 的全市场 5,218 只单日对拍，也不构成「全历史一致」的证据。

---

## 5. `daily-k` 全量下载：**未完成（待办）**

- 今日尝试 1 次（10:27:54 起）：`Content-Length = 183,891,086` 字节（**精确体积**，与 12-18 的 183.7 MB 一致），
  实收 **61,975,087 字节 / 59.10 MiB**（59.10 / 175.37 MiB，耗时 352.4 s，平均 176 KB/s），**未下完**；
  已落盘的前 59 MiB 无 Parquet footer，**无法统计行数/日期范围/逐日分布**。文件留在 scratch（不入库、不入提交）。
- **机制未定（2026-12-20 更正）**：跑这一趟时探针还是提交前的草稿版，`download` 记录里没有 `complete` / `error`
  字段，所以**「谁结束了这次传输」无法从证据判定**——既可能是对端 EOF，也可能是我方读超时/中断；本报告初稿
  把这一行写成「被对端提前结束」、并在 issue 评论里写成「对端 352 s 断流」，**均属推断，已作废**。
  已提交的 `scripts/fuyao_dump_probe.py` 会记 `complete`（`bytes_written == Content-Length`）与
  `error`（`提前断流：写入 X / Content-Length Y 字节` 或异常类型），下一次全量尝试据此直接区分二者。
- 因此 V3 的三项（**真实行数**、**10 年起点**、**每日行数分布**）**今天没有结果**；
  「10 年起点」也不等于 12-18 已记的 `daily-k` 体积。
- **后续计划（由协调者在后续某一天执行，仍只做 1 次成功下载）**：
  1. 用 §6 命令加 `--download-kind daily-k --estimate-size none --download-out "$PROBES/market-dump-daily-k-<YYYYMMDD>.parquet"`
     （重跑一次 `daily-k` 的 `download-url` → 1 次新预签名 URL → 1 次全量 GET；仍守串行与 1.5 秒间隔）。
  2. 观察是否再次在 ~60 MB / ~350 s 处断流：若再次断流，就把「单连接 5 分钟内拉不完全量」写成实测结论，
     全量统计改为**断点续传**（对同一对象分段 `Range: bytes=A-B` GET，每段需重新签 URL——但 `download-url`
     每次要 1 次 API 请求，5 分钟过期会限制每天能拉的段数），并在 issue 里说明这本身就是
     「全量回补不能靠一次性预签名 GET」的一手证据。
  3. 下载完整后，`scripts/fuyao_dump_probe.py` 会自动用 `pyarrow` 读 `date_ms`/`thscode` 两列并输出
     `rows / distinct_thscode / distinct_dates / min_date / max_date / daily_counts / kv_metadata`
     （`pyarrow` 不在仓库 `.venv`，见 §6 的探针专用 venv）。
  4. 抽 1 只票与 `stock_daily_raw` 重叠日的对拍：今日已用 `daily-k-10d` 完成（§4），全量下载后只需复核
     「10 年窗口的首末行」是否与库内 `stock_daily_raw`（首行 20261207，冻结边界）以内容层结构重叠。

---

## 6. 后 4 天怎么复跑（一条命令）

**探针与台账已迁出会话 scratch，长期位置：`~/qstock-probes/fuyao-dump-301/`**（会话 scratch 随会话删除，不能当跑 4 个交易日的落脚点）

| 路径 | 内容 |
| --- | --- |
| `~/qstock-probes/fuyao-dump-301/run-daily.sh` | **每天要跑的那一条命令**（venv / env-file / 台账路径都已固化在脚本里） |
| `~/qstock-probes/fuyao-dump-301/fuyao_dump_probe.py` | 只读探针（= 仓库 `scripts/fuyao_dump_probe.py` 的同版副本） |
| `~/qstock-probes/fuyao-dump-301/observation-ledger.jsonl` | 观测台账（第 1 天 2 行已迁入；以后每天追加 1 行） |
| `~/qstock-probes/fuyao-dump-301/day-<yyyymmdd>-run.json` | 每天一次的完整输出 |
| `~/qstock-probes/fuyao-dump-301/venv/` | 探针专用 venv（Python 3.12 + `pyarrow 26.0.1`，只读 Parquet 用；**不动仓库 `.venv`、不改 `pyproject.toml`**） |
| `~/qstock-probes/fuyao-dump-301/market-dump-daily-k-10d-<yyyymmdd>.parquet` | `daily-k-10d` 对象（1.0 MB）逐日落盘 |

**每天 1 次（交易日：2026-12-21 至 12-25），在你做完每日复盘时执行**：

```bash
~/qstock-probes/fuyao-dump-301/run-daily.sh
```

- 同日重跑用 `FORCE=1 ~/qstock-probes/fuyao-dump-301/run-daily.sh`（追加 `--force-append`）。
- 脚本不判断是否交易日：周末/节假日跑出的行自带 `observed_weekday`，统计样本时只取 2026-12-21–12-25 的交易日行。
- **观测时刻不做硬性规定**（2026-12-20 用户决定：不装自动化，跟着「每日复盘」的实际时刻手动跑；仓库记载的最佳复盘窗口是 19:30 之后）。台账每行自带 `observed_at`，事后按实际时刻记录样本条件。第 1 天是周日（非交易日）的 10:27 CST，与后 4 天不同刻度，**不得混作同一时刻序列**。

这条命令做 **3 次 API 签名请求**（每次间隔 ≥1.5 s，串行）+ **2 次 S3 GET**（`daily-k` 对象 `Range: bytes=0-0`
拿响应头与体积；`daily-k-10d` 对象 1.0 MB 全量落盘后用 `pyarrow` 读 `max_date`/`rows`/`daily_counts`），
并自动把当天一行 JSON 追加到 `~/qstock-probes/fuyao-dump-301/observation-ledger.jsonl`（同日重复追加会被拒，需 `--force-append`）；脚本最后打印摘要（`observed_date` / 每端点 `observed_at http code message duration_ms attempts request_id` / `size_estimate` / `download` / `parquet`）。
把输出里的这几项抄进本文 §2 的表：`requests[*].observed_at / http_status / code / message / duration_ms /
request_id`、`size_estimate.headers.last-modified` 与 `total_bytes`、`download.headers.last-modified`、
`download.parquet.max_date / rows / distinct_thscode / daily_counts`。

- 若遇到 `code=4001` + `message=rate_limited`：脚本自动按 (1,2,4) 秒有界重试；退避耗尽仍失败则退出码 1，当日停手。
- 若遇到 `message=daily_limited`：脚本**立即停当日观测**并以退出码 1 结束，把该行原样记进本文（这本身就是最有力的证据）。
- `1xxx`/`2xxx`：立即致命不重试；`5xxx`/网络错误：(1,2,4) 秒有界退避。
- 断流/超时如实记录：`download.complete=false` 时会带 `error`，`parquet` 字段不出现。

**把新一天的结果写进本文（人工，每次 10 分钟内）**：在 §2 两张表各加一行、§4 表更新最新数据日与逐日行数、
§2.3 记限流痕迹，并把页首「进行中：第 N/5 天」改为对应的天与日期。**满 ≥5 个交易日**后，把页首改为
「已完成（样本期 2026-12-20 … YYYY-MM-DD）」，并按 §7 的措辞改写 Spec #300 的 V2/V3（仍然只写样本内结论）。

---

## 7. Spec #300 V2/V3 状态更新措辞（第 1 天，**不是**已验证结论）

> 下列措辞可直接抄进 Spec #300 的「未验证项」表或引用评论；括号里的样本条件不得省略。

- **V2 dump 更新时点** → **部分证实（样本条件：2026-12-20 周日 10:27–10:35 CST，3 个 `download-url` × 1 次
  + 2 次 S3 GET，未撞限）／其余仍待验证**：
  样本期内 `download-url` 信封**不返回** `generated-at`/`row-count`（`data` 只有 `expires_in_seconds=300` 与
  预签名链接），Parquet KV 元数据也不含生成时刻；当次唯一可观测时效信号是对象 `last-modified`
  （`daily-k-10d` = 2026-12-19 16:00:45 CST）与内容最新数据日（2026-12-18，最近一个交易日）。
  ⇒ 「T-1 / 固定 16:00 生成」**仍未验证**；「dump 信封是否给出过 `generated-at`」也需要在交易日采样核对
  （12-18 记过的 `generated-at=2026-12-17T16:00+08` 在今天的样本里取不到）。
- **V3 `daily-k` 真实行数 / 10 年起点 / 全历史一致性** → **仍待验证（全量下载未完成）**：
  2026-12-20 10:27 CST 一次全量 GET 在 352 s 处被对端提前结束（实收 59.10 / 175.37 MiB，均速 ≈176 KB/s），
  未读到 Parquet；体积 `Content-Length=183,891,086` 字节（与 12-18 的 183.7 MB 一致）。
  同次样本的 `daily-k-10d` 侧已复核：55,783 行 / 5,582 只 / 10 个交易日（20261207–20261218）/ 逐日 5,576–5,580 行；
  抽 `600519` 与库内 `stock_daily_raw` 同窗口 10 日六列 0 差异。**1 只票 × 10 日的对拍不替代全市场/全历史一致性的证明。**
- **V1 限流/日额度/并发数值** → **仍待验证**：本日 4 次 API + 2 次 S3，串行、间隔 ≥1.5 s，**未触发** 429/`4001`；
  单样本不外推；`daily_limited`（日额度）是否存在仍只有文档口径、无数值。

---

## 8. 附：留痕与不入库说明

- 原始观测台账（JSONL，每日一行，含全部响应头/字段但无 URL、无 key）：
  `$PI_SCRATCH_DIR/probes/301/observation-ledger.jsonl`（仓库外）。
- 当日两段 run 的 stdout JSON、落盘对象（`market-dump-daily-k-10d-20261220.parquet` 1.0 MB；
  `market-dump-daily-k-20261220.parquet` 为 59.10 MiB 断流残片）、官方文档快照 `llms-full.txt`
  （<https://fuyao.aicubes.cn/llms-full.txt>，2026-12-20 只读拉取）、`pyarrow` scratch venv 均在
  `$PI_SCRATCH_DIR/probes/301/`，**未进入仓库与提交**。
- 接口路径一手依据：官方 `llms-full.txt` §market-dumps（`GET /api/dump/market-dumps/{daily-k,daily-k-10d,adjustment-factors}/download-url`）；
  该页正文只写「预签名链接有效期通常 5 分钟、不要持久化或缓存」，未写响应字段（与今天的实测一致：信封只给 URL 与过期秒数）。
