# baostock 60 分钟线 + 周线落库：复用面 vs 改动面地图

调研范围：只读仓库 `/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills`（HEAD 工作树）。零数据库写入、零 baostock 调用。
前提模型：ADR 0021 内部 `stock_daily_raw` + 对外 `stock_daily_qfq` + `stock_qfq_event` 事件重锚；ADR 0019 baostock 实例租约 + 每日协议动作额度；规格 #206；CLI 设计 `docs/qfq-cli-design.md`。

> 全文 `file:line` 均为仓库相对路径（venv 内 baostock 常量标 `.venv/...`）。

---

# A. 频率耦合面

## A1. baostock 调用链

### A1.1 `src/qstock_core/runtime/baostock_api.py` —— 只有 2 处写死频率

| 位置 | 内容 | 判定 |
|---|---|---|
| `baostock_api.py:159-174` `query()` | 逻辑查询入口：会话复用 + `min_interval_s` 覆盖 + 预算计数 | **频率无关，可直接复用** |
| `baostock_api.py:176-196` `fetch_daily()` | `client.query_history_k_data_plus(..., frequency="d", adjustflag=adjustflag)`，`frequency="d"` 写死在 **`:192`** | **需参数化**（加 `frequency` 形参即可，字段仍是调用方传 `fields`） |
| `baostock_api.py:198-205` `fetch_astock_daily()` | `query_daily_history_k_AStock(date=...)` 某交易日**全市场日线一把抓**（单页上限 20,000 行） | **日线专有 API**：客户端 `history.py:140` 注释「获取某日所有股票**日**K线数据」；周线/60 分钟**没有同款全市场一把抓** → 必须逐票请求（新调用点，见 A4/B 影响） |
| `baostock_api.py:207-217` `fetch_daily_adjust_factor()` | 某交易日全市场复权因子事件 `query_daily_adjust_factor(date=...)` | **频率无关可复用**（事件是「日期 → 除权事件集合」，与 K 线频率正交） |
| `baostock_api.py:219-231` `fetch_qfq_factor_history()` | 单票 `query_adjust_factor(code, start, end)`，只消费 `foreAdjustFactor` | **频率无关可复用**（无 frequency 形参） |
| `baostock_api.py:240-259` `fetch_index_daily()` | `frequency="d"` 写死在 **`:255`**，`adjustflag="3"` | 需参数化（若指数也要周线/60 分钟；否则不动） |
| `baostock_api.py:316-418` `_execute_locked()` | 单会话重登（`10001001` 重试一次）、瞬时错误重置重试、60s 硬超时、`query` 计数（`:324`）、翻页计数（`:347-363`、`:386`） | **频率无关，直接复用** |
| `baostock_api.py:420-469` `_ensure_session_locked` / `_reset_locked` / `_discard_locked` | 登录前查预算、logout 计数、黑名单不 logout | **频率无关** |
| `baostock_api.py:471-494` `_pace_locked` / `_record_or_raise_locked` / `_record_pages_locked` | 统一节流与动作计数（login/logout/query/page） | **频率无关** |
| `baostock_api.py:565-588` `_classify_error` | 错误码 → 异常分类 | **频率无关** |
| `baostock_api.py:591-599` `_will_fetch_page` + `:602-607` `_page_number` | 翻页终止/页号判定，`per_page_count` 缺省 2000 | **频率无关**（页大小对 60 分钟是否仍 2000 属**待验证**：`.venv/lib/python3.12/site-packages/baostock/common/contants.py:187` `BAOSTOCK_PER_PAGE_COUNT = 2000`，但客户端不按频率校验，`security/history.py:71-77` 只把 frequency 原串发服务端，服务端是否换页大小需真实探针） |

> 另：`.venv/.../baostock/common/contants.py:123` `DEFAULT_START_DATE = "2015-01-01"` —— 即「60 分钟默认起始 2015-01-01」的**客户端**出处（`security/history.py:50-51`），是代码默认值，不等于上游服务端可用起点（**待上游调研确认**）。

### A1.2 `src/qstock_cli/adapters/baostock_adapter.py` —— 「单票 qfq 完整响应」是频率绑定的最紧一层

| 位置 | 内容 | 判定 |
|---|---|---|
| `baostock_adapter.py:175-187` `_call_api()` | 租约校验 `BaostockLease().require(auto=entry=="cli")` + 异常转 `FetchError` | **频率无关，直接复用**（新 adapter 方法照走这条路） |
| `baostock_adapter.py:23-27` `_FIELDS` / `_QFQ_FIELDS` | 字段串写死为日线字段 | **需新增**：60 分钟无 `preclose/turn/adjustflag/tradestatus/isST`、多 `time`（字段集属**待上游验证**） |
| `baostock_adapter.py:57-79` `map_baostock_rows()` | `trade_date ← r["date"]`、`preclose/tradestatus/turn` 直取 | 需参数化/新增（无列时得显式 None，不臆造；参考同文件 `:72-74` 对 amplitude/change_amount 的既成做法） |
| `baostock_adapter.py:82-103` `map_qfq_rows()` | 主映射：`stock_code`/`trade_date`/OHLC/preclose/volume/amount(元÷1e4)/adjustflag/turnover_rate/tradestatus/change_percent/isST | **需参数化**（60 分钟只能填可得的列；周线的 `turn/tradestatus/isST` 语义不同，见 A3） |
| `baostock_adapter.py:110-143` `map_astock_daily_rows()` | 全市场一把抓映射（`adj` 映射 `:107`） | 日线专有（随一把抓 API 一起） |
| `baostock_adapter.py:146-157` `map_qfq_daily_event_rows()` | 只取 `code` + `dividOperateDate` | **频率无关，直接复用** |
| `baostock_adapter.py:160-172` `map_qfq_factor_rows()` | 只取 `foreAdjustFactor` | **频率无关，直接复用** |
| `baostock_adapter.py:209-231` `fetch_qfq_daily_result()` | 调 `fetch_daily`（d）+ `fields=_QFQ_FIELDS` + `adjustflag="2"`，返回 `{fields, raw_rows, rows, pages}` | **需新增同形方法**（如 `fetch_qfq_weekly_result` / `fetch_qfq_60m_result`）——整条回填链的总线契约就是这 4 个键（见 A2 `_adapter_result`） |
| `baostock_adapter.py:233-234` `fetch_qfq_daily()` | 取 `["rows"]` | 同上下一条 |
| `baostock_adapter.py:240-246` `fetch_astock_daily()` | 全市场一把抓 | 日线专有（`query_daily_history_k_AStock` 无频率参数） |
| `baostock_adapter.py:248-250` `fetch_qfq_daily_events()` | 某日全市场事件 | **频率无关** |
| `baostock_adapter.py:252-263` `fetch_qfq_factor_history()` | 单票 fore 历史 | **频率无关** |
| `adapters/base.py:30-42` `QfqDailyAdapter` Protocol | `fetch_qfq_daily` + `fetch_qfq_daily_result` 两方法 + `name` | 新频率要么给这两个方法加 `frequency` 形参（改协议），要么新协议 `QfqFrequencyAdapter` |
| `adapters/__init__.py:104-113` `default_qfq_adapters` / `default_qfq_event_adapters` | 单源 `BaostockAdapter()` | 新频率沿用同一 adapter 实例即可（**零改动**，若方法内加 frequency 参数） |

**结论（A1）**：登录/租约/节流/翻页/超时/重试/熔断/事件因子这六层**全部频率无关，直复用**；真正写死 `d` 的只有 `baostock_api.py:192`、`:255` 两行，以及适配层「字段串 + `fetch_qfq_daily_result` 方法名」和「全市场一把抓只有日线」这两个结构性假设。

---

## A2. qfq 事件与重锚逻辑：函数级判定

### `src/qstock_cli/qfq_backfill.py`

| 函数（行号） | 判定 | 理由 / 失效点 |
|---|---|---|
| `select_universe` `:96-101` | 频率无关 | 只按代码排序去重 + 排北交所 |
| `resolve_end` `:104-118` | **需参数化** | `:113` 用 `is_trading_day(today)` + `_CLOSE=15:00`（`:82`）判「当日必须收盘后」。周线只有周五收盘才完整、60 分钟当日 15:00 后才有最后一根——日线口径的「交易日 15:00」对周线不够（周内任一天都能拿到"未收盘的周线"） |
| `_canon_row` `:182-202` + `HASH_FIELDS` `:73-77` | **需重写（60 分钟）/ 需参数化（周线）** | 哈希字段里只有 `trade_date`，且 `:185` 取 `row["trade_date"]`。60 分钟一天 4 行同 `trade_date`，规范载荷 `:207-209` 又只按 `trade_date` 排序 → staged 与「DB 读回」顺序不确定，`business_hash` 会假不相等（见 `_commit_stock:836-841` 提交后校验必挂）。必须把 `bar_time`（或 `bar_dt`）并入 `HASH_FIELDS` 与排序键 |
| `business_hash` `:205-213` | 同上 | 排序键 `str(row["trade_date"])` `:209` |
| `_completeness` `:226-235` | 频率无关 | 只看 `count`/`pages`/`PAGE_SIZE=2000`（`:60`），页大小是否频率相关属待验证 |
| `validate_qfq_payload` `:238-338` | **需参数化 + 部分重写** | ①`:251-253` 强制 `fields == list(FIELDS)`（日线 14 列）→ 60 分钟字段集不同直接 `invalid_response`；②`:273-275` 判「同 `date` 重复」→ 60 分钟同日 4 行必然报重复，必须改成 `(date, time)` 唯一；③`:288` `mapped.sort(key=trade_date)` → 需含 time；④`:299` `anchor = mapped[-1]["trade_date"]` → 60 分钟锚应是「最后一根 bar 的时刻」，否则当日部分窗口与完整窗口不可区分；⑤`:268-269` `adjustflag == "2"` 保留（60 分钟同样支持 adjustflag，待验证）；⑥`:311-322` `null_counts` 以 `isST/tradestatus/turn/pctChg` 为源列，60 分钟这几个源列不存在 |
| `_adapter_result` `:341-348` | 频率无关（形） | 只取 `{fields, raw_rows, rows, pages}` 四键——即新频率 adapter 必须回同形状 |
| `build_manifest` `:357-416` | **需参数化** | `:383` `schema_version 2`、`:398` `"fields": list(FIELDS)`、`:400` `"adjustflag": 2`、`:412-414` `implementation_version/normalization_version/hash_algorithm` 全为日线写死；新频率若不写进 manifest，resume 无法区分是哪种 K 线 |
| `validate_manifest_for_resume` `:419-437` | **需参数化** | `:430` `manifest["fields"] != list(FIELDS)` 直接拒——新频率必须在 manifest 里带 `frequency` 并按频率比对字段集 |
| `_preflight` `:595-693` | 部分复用 / 需参数化 | ①`:643`/`:647` 读 `max(trade_date) FROM stock_daily_qfq` 判「库内最新日期不晚于 end」→ 必须按频率读对应表；②`:636`+`PRODUCTION_STARTS`（`:63-65` = 20120101/20050101）：生产 `--start` 白名单是日线口径，60 分钟窗口 20150101 会被拒；③`:675-679` `request_estimate.pages_estimate = selected_count * 2.2` 是 #208 二十只**日线**样本线性外推，新频率需各自页数公式；④`:680` `write_tables` 写死 `["stock_daily_qfq","qfq_backfill_commit","collection_log"]`；⑤`:612-638` 生产授权/备份/Universe 检查与频率无关，可复用；⑥`:688` 连接失败熔断阈值 3，可复用 |
| 咨询锁 `_qfq_lock_key` `:698-704`、`lock_qfq_stock_session` `:707-715`、`try_lock_qfq_run` `:717-737` | **频率无关可复用（但有一个设计点）** | key 是 `qfq_stock:{code}` 与固定 `_GLOBAL_RUN_LOCK_KEY`：同票不同频率会互相阻塞、全局只允许一个 qfq 运行。是「共用序列化」还是「按频率分锁」是设计决定，不是 bug |
| `_commit_stock` `:740-908` | **骨架复用，需参数化** | 事务骨架（锁→冲突检查→窗口替换→台账→回读哈希，`:766-857`）与频率无关；失效点：①`:769-779` `SELECT max(trade_date)` 与「latest > end 禁止覆盖」按日期比较——60 分钟需按 bar 时刻，否则同日部分窗口被误判；②`:820-835` 调 `replace_daily_qfq_rows` / `insert_qfq_commit`（表名写死）；③`:886-898` 台账 `section="stock_daily_qfq"`；④`:846-850` 首末日期校验按 `trade_date` |
| `_recover_committing` `:911-968` | **频率无关（骨架）** | 只用哈希 + 台账互证；同样依赖 `business_hash`（见上） |
| `_run_qfq_operation` `:1109-1792` | **需参数化/新入口** | 参数校验 `:1140-1170` 与 `--resume` 只能配 `--report-dir` 的语义与频率无关；写死处：`:312/`:328`-系 `DEFAULT_START="20120101"`（`:63`）、`:1234-1239` 生产 `--start` 白名单、`:1211` `_refresh_window_over_limit`（`:1103`）183 自然日测试上限、`:1258` `resolve_end`、`:1477` `_adapter_result` → `:1566` `validate_qfq_payload` → `:1627` `_commit_stock` 这条主链 |

### `src/qstock_cli/qfq_incremental.py`

| 函数（行号） | 判定 | 理由 / 失效点 |
|---|---|---|
| `_fetch_with_retries` `:39-60` | 频率无关 | 次数/退避 + 熔断器接线（`:26-27` `_RETRIES=3`、`_BACKOFF_S`） |
| `_ingest_raw_day` `:63-179` | **需重写** | ①`:74` `adapter.fetch_astock_daily(trade_date)` ——全市场日线一把抓，周线/60 分钟**无对应上游 API**；②`:101` 校验「每行 `trade_date` == 请求日」；③`:147-159` `DELETE FROM stock_daily_raw WHERE trade_date=%s` + 整日 INSERT，键只有 `(stock_code, trade_date)` → 60 分钟必须改成 `(stock_code, trade_date, bar_time)`；④方案选择：周线可「日线 raw 聚合」或「逐票周线请求」，两者动作数差 3 个数量级（见 B） |
| `_PreloadedEventAdapter` `:182-201` | **频率无关可复用** | 按 `trade_date` 预载事件集并转发 `fetch_qfq_factor_history`/`fetch_qfq_daily_result`；只需透传新频率方法名（`:200-201` 转发的是 `fetch_qfq_daily_result`，60 分钟需转发新方法） |
| `run_daily_qfq_increment` `:204-437` | **需参数化 + 局部重写** | ①`:238-246` 日列表来自 `trading_days_between`（日线交易日历）——周线应以「周」为步长，60 分钟应以「bar 时刻」为步长；②`:285-287` 每日一次 `fetch_qfq_daily_events(day)`（事件按日，频率无关但循环粒度需变）；③`:297-346` `raw_codes` vs `existing`（写死表名 `stock_daily_raw` `:301`、`stock_daily_qfq` `:298`）+ 「缺代码逐个 probe」`：312-332` 用 `fetch_daily(code, day, day, adj="none")`——日线单日 probe，60 分钟需探 4 根/日；④`:359` `append_daily_qfq(code, day, ...)`、`:408` `initialize_daily_qfq(code, start=DEFAULT_START, end=day)` 都是日线签名与 2012 起点；⑤`:369-372` 请求计数公式 `2 * event_processed` 是日线经验值 |
| `_RAW_SECTION = "stock_daily_raw"` `:23` | 需参数化 | 台账 section 名 |

### `src/qstock_cli/tools_daily.py` + `src/qstock_cli/repository.py`（事件/重锚实际写路径）

| 函数（行号） | 判定 | 理由 / 失效点 |
|---|---|---|
| `initialize_daily_qfq` `tools_daily.py:48-160` | 需参数化 | `:151-159` 返回 `data_range`/`rows_upserted` 结构可复用；写表走 `replace_daily_qfq_rows`，起点默认 2012 |
| `_qfq_event_factor` `tools_daily.py:163-182` | **需重写（周线必挂）** | ①`:171` 拒「因子日期晚于 trade_date」；②`:177-178` 要求事件日**恰好是表内某根 bar 的日期**——周线 bar 落在周最后交易日，除权日（如周三）不在 bar 日期集合里 → `单票因子历史缺少事件日` 直接抛；③`:180-181` 「前一事件因子」取 `< trade_date` 最大值，逻辑本身频率无关。正确做法是「事件日 → 第一个 ≥ ex_date 的 bar」 |
| `_update_qfq_pending` `:185-192` / `set_qfq_adjustment_status` `repository.py:157-170` | 频率无关（表名参数化） | 按 `(stock_code, trade_date)` 写 pending 状态；60 分钟需扩到 bar 时刻或整日 |
| `_apply_qfq_event` `:195-204` | 频率无关 | 直接转 `reanchor_daily_qfq` |
| `_fail_qfq_append` `:207-250` | 基本复用 | 台账 `section="stock_daily_qfq"`（`:242`）需参数化 |
| `_append_daily_qfq_once` `:253-...`（主链到 ~`:570`） | **需重写（60 分钟）/ 需参数化（周线）** | ①`:261` `resolve_range(None, trade_date, trade_date)`——单日窗口；②`:283-299` 取锚基线 + `upsert_qfq_raw_identity` + 查 `stock_daily_raw WHERE stock_code=%s AND trade_date=%s`（`:294-298`）单行假设；③`:339-363` pending 工作队列按 `pending_day <= day` 升序——「事件日升序」顺序语义（`:357-361`）在 60 分钟要变成「事件日 → 该日及之后全部 bar」；④`:352-355` `ex_date == day` 的严格相等判当日事件 |
| `upsert_qfq_raw_identity` `repository.py:97-154` | **需重写** | ①`:101-107` 「未初始化即报错」/`:108-127` 「早于尾日补写要查后续已处理事件」全按 `trade_date` 比较；②`:134-153` `INSERT ... SELECT ... FROM stock_daily_raw WHERE stock_code AND trade_date`——**一天一根**假设；60 分钟要一次 4 行、周线要 1 行/周；③`:128-133` 锚继承 `max(qfq_anchor_date)` 频率无关 |
| `reanchor_daily_qfq` `repository.py:184-229` | **骨架频率无关，需参数化** | `:203-215` `UPDATE ... SET open=round(open*%s,10) ... WHERE stock_code=%s AND trade_date < %s` 的「重锚 ex_date 之前全部行」形状对周线/60 分钟同样成立（边界应从「`trade_date < ex_date`」改成「bar 时刻 < ex_date 首根」）；`:216-221` 事件去重插入 `stock_qfq_event`；`:222-227` 统一锚推进 |
| `replace_daily_qfq_rows` `repository.py:40-90` | 需参数化 | 表名/列名写死（`:83-87`），`adjustment_status` 默认值 `None`；`DELETE ... BETWEEN start AND end` 窗口语义可复用 |
| `insert_qfq_commit` `repository.py:232-...` | 需参数化或新台账 | `window_start/window_end` 是 `text` 日期；60 分钟窗口需时刻粒度（text 比较 `"20261221100000" > "20261221"` 近似可用，但 PK 只有 `(run_id, stock_code)`，同 run 跨频率冲突） |
| 读侧 `src/qstock_core/read_model/repository.py:14-160` | 表名参数化即可复用 | `select_latest_qfq_trade_date` `:14`、`select_qfq_anchor_baseline` `:23`（注意 `:34` 把 `created_at` 转东八区取日期当「锚创建日」）、`select_qfq_business_rows` `:43`（列清单 `_QFQ_BUSINESS_COLUMNS` `:37-41` 与 `HASH_FIELDS` 必须同构）、`select_qfq_commit` `:56`、`select_qfq_mixed_window` `:78`、`select_daily_qfq` `:108`、`select_qfq_pending_rows` `:143` |

---

## A3. 表与约束

### `src/qstock_cli/sql/019_stock_daily_raw.sql`
- 业务键：`PRIMARY KEY (stock_code, trade_date)`（`:22`）；索引 `idx_stock_daily_raw_date (trade_date)`（`:25`）。
- 列：`open/high/low/close/preclose/volume/amount/amplitude/change_percent/change_amount/turnover_rate/tradestatus` + `source NOT NULL` + `updated_at`（`:6-21`）。**无 CHECK 约束**。
- 复用新频率时失效处：
  - 主键缺 bar 维度 → 60 分钟必须 `(stock_code, trade_date, bar_time)` 或 `(stock_code, bar_dt)`；
  - **60 分钟可得列**（baostock 60 分钟字段集：`date,time,code,open,high,low,close,volume,amount,adjustflag`，**待上游一手验证**）：`preclose / turnover_rate / change_percent / tradestatus` **全部无来源 → 恒 NULL**；这不是可选项，而是「权威停牌状态」（`CONTEXT.md:133`）与 raw 恒等语义的**能力降级**，必须显式记录；
  - 周线可得的 `turn`（周换手，口径是周累计还是周均**待验证**）、`tradestatus`（是周最后交易日状态还是周内曾停牌**待验证**）、`isST`（周快照口径）语义与日线不同，直接复用列名会混淆语义。

### `src/qstock_cli/sql/021_stock_daily_qfq.sql`
- 业务键 `PRIMARY KEY (stock_code, trade_date)`（`:25`）；索引 `idx_stock_daily_qfq_date (trade_date)`（`:36-37`）。
- CHECK：`stock_daily_qfq_adjustflag CHECK (adjustflag IN (2,3))`（`:26`）、`value_origin IN ('upstream_qfq','raw_identity','local_reanchor')`（`:27-29`）、`adjustment_status IS NULL OR IN ('factor_unverified','reanchor_pending')`（`:30-33`）。带一次性约束迁移 DO 块（`:39-55`，把旧 `adjustflag IN (2)` 放宽到 `(2,3)`）。
- 复用判定：**三条 CHECK 语义全部频率无关，可直接照搬**；失效处是主键（同上，需 bar 维度）、`qfq_anchor_date` 语义（日线锚是"事件版本水位 = 实际数据截止交易日"，见 `CONTEXT.md:296-297`；60 分钟需锚到 bar 时刻）、以及 `is_st`（60 分钟无 `isST` 列 → 恒 NULL）。列类型 `numeric(30,10)` 价格精度对 60 分钟足够。

### `src/qstock_cli/sql/022_qfq_backfill_commit.sql`
- 业务键 `PRIMARY KEY (run_id, stock_code)`（`:19`）；索引 `idx_qfq_backfill_commit_stock (stock_code)`（`:22-23`）。
- 无 CHECK；`:26-30` 为存量库补列（`window_start/window_end`）与 `anchor_date DROP NOT NULL`。
- 复用判定：**隔离的提交台账，最值得复用**；失效点：`window_start/window_end` 只有日期粒度（60 分钟需要时刻）、`anchor_date` 同、PK 无频率列 → 同 run 跨频率不可区分。建议要么加 `frequency` 列进 PK，要么按频率分表。

### `src/qstock_cli/sql/023_stock_qfq_event.sql`
- 业务键 `PRIMARY KEY (stock_code, ex_date)`（`:12`）；CHECK `fore_latest > 0`（`:13`）、`event_factor > 0`（`:14`）。
- 复用判定：**完全频率无关**（事件是「单票某除权日的 fore 乘数」，与 K 线频率正交，见 `CONTEXT.md:220-226`）。唯一注意点：`ex_date` 是事件真实除权日，周线/60 分钟 bar 键里没有这一天 → 需要在读时做「ex_date → 首根 ≥ ex_date 的 bar」映射（与 `_qfq_event_factor` 的失效点同源）。

### 新增频率表时的连带 DDL 落点
- `src/qstock_cli/ddl.py:10-20` `ensure_schema` 按文件名排序执行 `sql/*.sql` → 新文件（如 `027_stock_weekly_*.sql`）自动被应用，**无需改 ddl.py**。
- 但「新增表」的强制同步面见 A5/A6：`scripts/qstock_schema.sql`、`docs/contracts/qstock-rc1-database-anchor.json` + `tests/infra/test_rc1_anchors.py:8-31`、`restore_acceptance.RESTORE_TABLE_KEYS`、`scripts/mcp_pg_role.sql` 白名单。

---

## A4. 入口面

### `src/qstock_cli/scheduler.py`
| 位置 | 写死的日线假设 |
|---|---|
| `:308-365` `cmd_qfq_backfill` | `start: str = "20120101"`（`:312`）+ `--resume` 时 `start != "20120101"` 即报错（`:328`）；`budget_provider=BaostockApi.get().budget.snapshot()`（`:357`，可复用） |
| `:1252-1276` `qfq-backfill` 参数 | `--start` 缺省 `20120101`、`--all/--codes/--limit/--report-dir/--throttle/--max-runtime-seconds/--resume/--migrate-throttle/--backup-dir`；**无 `--frequency`** |
| `:1292-1309` `qfq-catchup` | 参数无频率维度（`--end/--report-dir/--backup/--restore-baseline/--acceptance-report`） |
| `:1310-1322` `qfq-refresh` | 单票 + `--reason`，无频率维度 |
| `:1323-1328` `qfq-restore` / `:1286-1291` `qfq-restore-baseline` | 备份/基线都是 `stock_daily_qfq` 单表口径 |
| `:1329-1343` `direct-export` / `:1359-1368` `direct-restore` | 冻结族仅「qfq 族」+ 非 qfq 族；新频率新表要决定是否进冻结族 |
| `:1236-1239` `morning` | 次晨批 `--date` 缺省前一交易日（日线交易日语义） |

**契约影响**：`scripts/qstock_external_contract.py:221-248` `capture_cli_commands` 只抓 `--help` 的**顶层子命令名**（`docs/contracts/qstock-external-contract.json` `cli.commands` 28 项）。所以：新增**子命令**（如 `qfq-backfill-60m`）→ 必须改契约快照；给 `qfq-backfill` 加 `--frequency` → **不需要**改快照（参数不进快照）。← 后者成本显著更低。

### `src/qstock_cli/tools_morning.py`
- `:43-83` `_stock_qfq_parts(conn, adapter, target)`：`run_daily_qfq_increment(conn, adapter, start=target, end=target)`（`:44`）→ 一天一次；返回 `stock_daily` + `stock_daily_qfq` 两 part（`:259-265` 组装）。新频率若要做日常增量，需新增 part 名、并把「一天」换成「一周/一日 4 根」。

### `src/qstock_cli/tools_coverage.py`
- `:47-51` `COVERAGE_SECTIONS` 写死 `stock_daily`（无频率维度）；`:77` 只接受 `adj in ("qfq","none")` 且文案「覆盖核验仅支持固定 qfq 或内部 raw」；`:86` `price_table = "stock_daily_qfq" if adj=="qfq" else "stock_daily_raw"`；`:96-112` pending/mixed 判定挂 `select_qfq_pending_rows` / `select_qfq_mixed_window`（日线表）。→ **需参数化**（加 `frequency` 或新 section 名）。

### `src/qstock_cli/qfq_catchup_gate.py`
- `:23-26` `_start_after(baseline_date)` = 基线日 +1 自然日（日线追赶语义）；`:167-186` `SELECT max(trade_date) FROM stock_daily_qfq`、resume 时逐日 `count(*) FROM stock_daily_raw/stock_daily_qfq WHERE trade_date=%s`（`:181`、`:183`）。→ 全表名 + 日粒度写死，**需参数化**（60 分钟「逐日 count」会退化成「逐日 count 4 根」）。

### `src/qstock_cli/qfq_refresh.py`（39 行）
- `:12-37` 纯薄包装：转调 `_run_qfq_operation(..., operation=REFRESH_TOOL)`，`start: str = DEFAULT_START`。→ **加一个 `frequency` 透传即可**，无需改结构。

### `src/qstock_cli/qfq_reconcile.py`
- `:16` `FIXED_SAMPLE_DAY = "20150105"`、`:19` `PRICE_FIELDS`（含 `preclose`，60 分钟无此列 → 对拍口径要换）、`:20-21` 样本报告与容差版本常量（绑定 #208 日线 20 只样本）。→ 样本/容差常量**需按频率重建**。

---

## A5. 读侧与契约

### MCP 工具面（`src/qstock_mcp/server.py`，13 工具）
- `:101-126` `query_daily_qfq(stock_code, days, start, end)` → `src/qstock_core/read_model/daily.py:1`（纯读 `stock_daily_qfq`）+ `read_model/repository.py:108-141` `select_daily_qfq`。**参数只有代码与日期，无频率/周期维度**。
- `:126-149` `query_sw_board_daily`（`read_model/sw_board.py`）在 SQL 里 join `stock_daily_qfq`（见 `derived.py:389` 同型写法）。
- `:237-265` `query_collection_log` 文案提到 `stock_daily_raw/market_snapshot` 的 section 枚举。
- 结论：**新频率的读面需要新 MCP 工具（或给 `query_daily_qfq` 加周期参数）**——两者都会改 MCP 工具契约快照（见下）。仓内先例是 `hot_pool` 「不接 MCP 查询面」（`docs/knowledge-graph.md:36`），即**新增表不一定非进 MCP**。

### 外部契约快照 `docs/contracts/qstock-external-contract.json`
- 顶层键仅 `schema_version / issue / mcp{tool_count, tools[inputSchema]} / cli{command_count, commands} / excluded_tools`（`scripts/qstock_external_contract.py:250-258`）。
- **不收录任何表名/列名**（全文检索无 `stock_daily_*`），也不连库（脚本无 `psycopg`/`information_schema`）。
- 结论：**新表 DDL 不进外部契约快照**；但 **新增 MCP 工具或新增 CLI 顶层子命令会打破快照**（`verify` 会 diff）。改 `--frequency` 类参数不进快照。

### 数据库锚点 `docs/contracts/qstock-rc1-database-anchor.json`
- `tests/infra/test_rc1_anchors.py:6-31` `EXPECTED_KEYS` **固定 23 张表集合**（含 `stock_daily_qfq/stock_daily_raw/stock_qfq_event/qfq_backfill_commit`），`:39` 断言 `set(anchor["tables"]) == set(EXPECTED_KEYS)`；`tests/cli/test_schema_script.py:101` 也读锚点。
- 结论：**新增表必须同时改锚点 JSON + 该测试**（先例 `docs/knowledge-graph.md:36` 的 `hot_pool`：「`docs/contracts/qstock-rc1-database-anchor.json` 加 `hot_pool`（0 行 0 抽样）…`restore_acceptance.RESTORE_TABLE_KEYS` + 恢复验收 22→23、`scripts/mcp_pg_role.sql`/`docs/mcp-pg-role.md` 只读白名单 17→18」）。

### 其他读/写面（新表必须决定是否纳入）
- `src/qstock_cli/direct_delivery.py:238-261, 348, 380, 421, 490-491, 961-978, 1083-1160`：冻结交付族固定 `stock_daily_qfq` + `qfq_backfill_commit` + `stock_list`。
- `src/qstock_cli/restore_acceptance.py:40-44` `RESTORE_TABLE_KEYS`（4 张 qfq 表）+ `:340`。
- `src/qstock_cli/qfq_restore_baseline.py:44, 91-97`：基线三表 `stock_daily_qfq/stock_daily_raw/stock_qfq_event`。
- `src/qstock_core/read_model/derived.py:93, 128, 141, 147, 184, 195, 389, 435, 441, 478`：#224 派生核心（强势股/涨停自算）直接读 `stock_daily_qfq`；`sw_board.py` 同。
- `scripts/mcp_pg_role.sql:14-15, 34-35, 240-241, 311, 392`：MCP 只读角色表白名单（含 `stock_daily_qfq/qfq_backfill_commit`；`stock_daily_raw/stock_qfq_event` 在 exclusion 段）→ 新表若给 MCP 读，必须加白名单；`tests/integration/test_mcp_pg_role.py` 有 20 处断言。
- `src/qstock_cli/qfq_backup.py` / `qfq_restore_baseline.py` / `qfq_production_reset`（`scripts/qfq_production_reset.sql`）：生产重置脚本表清单。
- `src/qstock_core/read_model/repository.py:343-347` `select_stock_codes`（`stock_list` 全量代码，Universe 来源）。

---

## A6. 测试与门禁

### 需要补/改的套件
| 套件 | 现有 qfq 相关文件 | 新频率要补 |
|---|---|---|
| `tests/cli` | `test_qfq_backfill.py`、`test_qfq_incremental.py`、`test_qfq_daily_append.py`、`test_qfq_refresh.py`、`test_qfq_catchup.py`、`test_qfq_restore_baseline.py`、`test_qfq_restore_catchup.py`、`test_qfq_mixed_quarantine.py`、`test_qfq_production_reset.py`、`test_qfq_reconcile.py`、`test_qfq_backup.py`、`test_morning_batch.py`、`test_direct_delivery.py`、`test_consumer_migration.py`、`test_consumer_fixed_qfq.py`、`test_coverage_and_valuation_cli.py`、`test_scheduler.py`、`test_schema_script.py` | 每个频率至少：满窗/多页完整性、`business_hash` 排序（60 分钟同日多行）、事件日映射（周线非 bar 日除权）、窗口追赶/冲突、台账恢复；`test_schema_script.py` 表数 23→N |
| `tests/cli/qfq_workbench.py`（共享工件，非 test_ 文件） | `:26-46` `FakeQfqAdapter`（只有 `fetch_qfq_daily_result`）、`:53-57` `raw_row()` 按日线 14 字段硬编、`:60-64` `days_from()` 连排自然日、`:67-78` `qfq_payload()`（`:72` 页数按 `(len+1999)//2000`）、`:81-91` `run_backfill`（`:83` `start=START="20050101"`） | **必须扩**：60 分钟行构造器（含 `time` 列）、周线行构造器、多页构造器；新频率 fake 方法名 |
| `tests/support/fakes.py` | `:16-79` 日线 fake（`weekday_rows`/`trading_rows`/`DailyFakeAdapter.fetch_daily` `:71`）；`:117-135` 快照 fake | 若新频率走「全市场整日 raw」以外的路径，需新 fake protocol；`tests/support` 只放中立设施（`tests/infra/test_test_suites.py:1-15`） |
| `tests/core` | `test_baostock_api.py:384, 408` 有 `frequency: "d"` 断言（消息体断言） | 参数化 frequency 后 `fetch_daily` 默认值不变的断言 + 新频率用例 |
| `tests/adapters` | `test_adapters.py`（引用 `baostock_adapter` 映射） | 新 `map_*` 纯函数逐字段用例 + 「无来源列置 None 不伪造」断言 |
| `tests/integration` | `test_qfq_walking_skeleton.py`、`test_collection_log.py`、`test_restore_acceptance.py`、`test_mcp_pg_role.py`、`test_baostock_process_mutex.py`、`test_external_contract.py` | 新表进 restore/角色白名单断言；契约快照（若加子命令/工具） |
| `tests/infra` | `test_rc1_anchors.py:8-31,39` | **必须改** `EXPECTED_KEYS` + 锚点 JSON |

### 门禁是否受影响
- `tests/infra/test_core_import_boundaries.py:1-16`：只查包间依赖方向（`qstock_core` 不得 import 入口、`read_model` 只读不得出现写语句/DDL、DDL 只归 `qstock_cli`）。→ **新频率代码放在 `qstock_cli`（写侧）与 `qstock_core/read_model`（读侧）内即不触发新违规**；但若把 60 分钟写路径塞进 `qstock_core/read_model` 会直接被门禁拦。
- `tests/infra/test_test_suites.py:1-25`：套件布局与 import 边界；「`tests/cli` 只注入 `PG_DSN`」「跨入口 import 只在 `tests/integration`」→ 新测试按套件放即可，无额外门禁。
- `tests/infra/test_adr_baseline.py`：ADR 净化基线（新增 ADR/改动 old ADR 会触碰）。
- 时序门禁：`test_test_suites.py` 要求 `core/adapters/mcp/infra` 套件不直接读墙钟 → 新频率测试沿用固定时钟（`qfq_workbench.py:21` `NOW`）。

---

## A7. 文档义务（改表/加数据源必须同步的登记点）

| 文档 | 行号 | 登记内容 |
|---|---|---|
| `docs/database-dictionary.md` | `:81-84` | 表清单（按日期轴）：`stock_daily_raw` / `stock_daily_qfq` / `stock_qfq_event` / `qfq_backfill_commit` 四行 → **新表必须加行业务键与日期轴** |
| | `:134-141` | `stock_daily_qfq` 词条（含义/键 `:136`、获取边界 `:140`，含生产 13,110,852 行/5,226 股证据） |
| | `:142-149` | `stock_qfq_event` 词条 |
| | `:150-157` | `qfq_backfill_commit` 词条 |
| | `:158-161` | `stock_daily_raw` 词条（「何时写/来源」`：161` 挂 morning / qfq-catchup） |
| | `:307` | 「个股前复权日线 \| `query_daily_qfq` 纯读 `stock_daily_qfq`」能力面映射表 → 新频率读面须登记 |
| `docs/knowledge-graph.md` | `:14-15`、`:21` | 生产基线与 RC1 锚点摘要（含 22/23 表、13,110,852 行/5,226 股） |
| | `:36` | `hot_pool` 先例条目——**列全了「加一张表要同步的所有工件」**，照它抄清单 |
| | `:149` | `init` 条目（「全市场 qfq 历史初始化统一走 `qfq-backfill`」） |
| | `:160` | `scheduler.py` 条目：当前共 28 个子命令 + 逐子命令说明（含 morning/qfq-backfill/qfq-catchup/qfq-refresh 语义）→ **加子命令必改此行** |
| | `:198` | 适配器链条目：`default_qfq_adapters` / `default_qfq_event_adapters` = baostock 单源；新频率 adapter 归属要写在这里 |
| `CONTEXT.md` | `:25-26` | `qstock_test_qfq` 基准库窗口 `20120101`–`20261201` → 60 分钟/周线测试库窗口需另立 |
| | `:75` | 「个股历史只经 `query_daily_qfq` 纯读固定 qfq」——术语权威句，新频率读面要在此界定 |
| | `:96` | 「全市场 qfq 历史初始化统一经 `qstock-scheduler qfq-backfill`」 |
| | `:201` | `morning` 词条（目标日恒为前一交易日、raw 口径） |
| | `:220-230` | **前复权事件版本 / 前复权段乘数（fore）/ 前复权读模型** 三条术语（`_Avoid_` 列明禁用词）→ 周线/60 分钟若引入新概念（如「bar 时刻锚」）必须在此定义 |
| | `:248-250` | 「全市场 qfq」Universe 定义（`stock_list` 沪深 A 股 + 排北交所） |
| | `:284-302` | 提交台账 / 前复权重锚 / 前复权锚日期 / qfq 价格字段来源 四条术语 |
| | `:341` | 「baostock 协议动作日额度 45,000 警告 / 50,000 停止」 |
| `docs/qfq-cli-design.md` | `:5` | 决策更新块（Universe/起点 2012/北交所） |
| | `:236` | 串行 + 50–888ms 节流 + 动作口径（45,000/50,000） |
| | `:238` | #208 样本（20 只、2.2 页/股、13.527 s/股、最大 25.183 s）——**B 部分外推的唯一实测锚** |
| | `:336`、`:343` | 预算停止流程、写前逻辑备份口径 |
| `AGENTS.md` | 「数据源与性能纪律」段 | 「大回填不得与 morning/close/daily 并发」「未验证指标不得写成已验证结论」→ 60 分钟回填排期必须引用 |
| 另需新文档 | — | 新频率 CLI 手册（先例 `docs/hot-pool-cli.md`、`docs/qfq-cli-design.md`）+ 新 ADR（如 ADR 0026）如引入新决策 |

---

# B. 量级与额度估算

## B0. 前提与口径（全部来自仓库，非联网）

| 前提 | 取值 | 出处 |
|---|---|---|
| 页大小 | 2000 行/页 | `.venv/lib/python3.12/site-packages/baostock/common/contants.py:187` `BAOSTOCK_PER_PAGE_COUNT = 2000`；`qfq_backfill.py:60` `PAGE_SIZE = 2000`；`baostock_api.py:595` 运行期读 `per_page_count` 缺省 2000 |
| Universe（现役全市场） | **5,226 股**（沪深 A 股，排北交所） | `docs/database-dictionary.md:140`「最终 13,110,852 行、**5,226 股**」；`docs/knowledge-graph.md:14-15`；定义见 `CONTEXT.md:248-250`，代码来源 → `read_model/repository.py:343-347` `select_stock_codes` |
| 日额度 | 45,000 警告 / 50,000 停止（本地自然日，Asia/Shanghai 重置） | `src/qstock_core/runtime/baostock_lease.py:46-47`；`baostock_api.py:10`；`CONTEXT.md:341` |
| 协议动作定义 | `login` + `logout` + `query` + `page` | `baostock_api.py:10`、`:324`、`:363`、`:386`、`:489`、`:494`、`:516` |
| 每逻辑查询动作数 | **= 页数**（首次 `query` 记 1，其后每翻一页记 1 `page`） | `baostock_api.py:324`（query）+ `:360-363`（页号推进即计数）+ `:386`（失败页保守 +1） |
| 每租约固定开销 | +2 动作（login + logout） | `baostock_api.py:430`、`:516` |
| 节流 | 均匀 50–888 ms，均值 **469 ms** | `src/qstock_core/runtime/baostock_throttle.py:13-14`（`DEFAULT_MIN_MS=50`/`DEFAULT_MAX_MS=888`）；`docs/qfq-cli-design.md:236`；AGENTS「#225」；长期安全性**待验证** |
| 实测页耗时锚 | **6.15 s/页**（= 13.527 s/股 ÷ 2.2 页/股） | `docs/qfq-cli-design.md:238`（#208，20 只日线样本，2026-11）；`qfq_backfill.py:677` 的 2.2 页口径 |
| 交易日历（仓库口径 `is_trading_day` = 非周末且不在休市表） | 2012-01-01..2026-12-21 = **3,831** 天；2015-01-01..2026-12-21 = **3,048** 天；2012-01-01..2026-12-04 = 3,820 天 | `src/qstock_core/utils/dates.py:78-81`、`:149-157`（本次脚本按该函数实算） |
| 含交易日周数 | 2012-01-01..2026-12-21 = **778** 周（2015 起 = 622 周） | 同上，按 ISO 周聚合含交易日自然周实算 |
| 现役日线实测密度 k | **k = 2,509 / 3,820 = 0.657** 行/股·交易日（2,509 = 13,110,852 ÷ 5,226） | `docs/database-dictionary.md:140` 生产实测口径；混合了晚上市 + 停牌无行，只作量级估算假设 |

## B1. 周线 2012-01-01 → 2026-12-21

| 步骤 | 算式 | 结果 |
|---|---|---|
| 满窗上市 bar 数（上限） | 778 周 × 1 根/周 | **778 根/股** |
| 均值 bar 数（按现役密度） | 778 × 0.657 | **≈ 511 根/股** |
| 页数/股 | ceil(511/2000)（上限也可用 ceil(778/2000)） | **1 页**（两口径都是 1） |
| 动作/股 | 页数 | **1** |
| 全市场动作 | 5,226 × 1 + 2（login+logout） | **5,228 动作** = 50,000 停止线的 **10.5%**、45,000 警告线的 11.6% |
| 串行耗时（仅节流，均值 469ms，RTT=0） | 5,228 × 0.469 s | **2,452 s ≈ 41 min**（min 50ms → 4.4 min；max 888ms → 77 min） |
| 串行耗时（#208 实测外推 6.15 s/页） | 5,228 × 6.15 s | **32,152 s ≈ 8.9 h** |
| 存量（单表） | 511 × 5,226 | **≈ 2.67M 行**（上限 4.07M） |
| 存量（raw + qfq 两表） | 2 × 2.67M | **≈ 5.3M 行** |

## B2. 60 分钟线 2015-01-01 → 2026-12-21（4 根/交易日）

| 步骤 | 算式 | 结果 |
|---|---|---|
| 满窗上市 bar 数（上限） | 3,048 交易日 × 4 | **12,192 根/股** |
| 均值 bar 数 | 3,048 × 0.657 × 4 | **≈ 8,008 根/股** |
| 页数/股 | ceil(8,008/2,000)=5（上限 ceil(12,192/2,000)=7） | **5–7 页，取 6** |
| 动作/股 | 页数 | 5–7 |
| 全市场动作 | 5,226 × 6 + 2（下界 26,132 / 上界 36,584） | **31,358 动作** = 停止线的 **62.7%**、警告线的 **69.7%** |
| 串行耗时（仅节流，均值 469ms） | 31,358 × 0.469 s | **14,707 s ≈ 4.1 h**（下界 3.4 h / 上界 4.8 h；max 888ms → 27.9 h） |
| 串行耗时（#208 外推 6.15 s/页） | 31,358 × 6.15 s | **192,852 s ≈ 53.6 h ≈ 2.2 天连续**（下界 44.6 h / 上界 62.5 h） |
| 单日可覆盖票数（24h，实测节奏） | 86,400 ÷ (6×6.15 = 36.9 s/股) | **≈ 2,341 股/日 ≈ 44.8% 全市场** |
| 单日可覆盖票数（20h 有效窗口） | 72,000 ÷ 36.9 | **≈ 1,951 股/日 → 需 3 天**（`--resume` 断点续跑） |
| 存量（单表） | 8,008 × 5,226 | **≈ 41.9M 行**（上限 63.7M） |
| 存量（raw + qfq 两表） | 2 × 41.9M | **≈ 83.7M 行**（现役 `stock_daily_qfq` 13.1M 行的 **6.4×**） |

## B3. 存储量级（粗估，未连库实测；本机无 psql）

单行字节假设（PG heap + btree）：
- `stock_daily_qfq` 同构表 ≈ **275 B/行**（heap ≈ 200 B：5×`numeric(30,10)`≈60 B + 6×8 B 数值 + 3×text 短串 + 2×timestamptz + 24 B tuple header；PK `(stock_code, trade_date)` ≈ 45 B；`trade_date` 索引 ≈ 30 B）。
- raw 同构表 ≈ **225 B/行**（少 `adjustflag/is_st/value_origin/qfq_anchor_date/adjustment_status`，heap ≈ 150 B；两索引同上）。

| 对象 | 行数 | 估算存储 |
|---|---|---|
| 60 分钟 qfq 表 | 41.9M | **≈ 11.5 GB** |
| 60 分钟 raw 表 | 41.9M | **≈ 9.4 GB** |
| **60 分钟两表合计** | 83.7M | **≈ 21 GB**（含索引；加 bar 维度后约 +5% → ≈ 22 GB） |
| 周线两表合计 | 5.3M | **≈ 1.3 GB** |
| 对照：现役 `stock_daily_qfq` | 13.1M | ≈ 3.6 GB（同口径外推） |

> 说明：无 psql 可用（`psql` 不在 PATH，未连库），以上为按 PG 行格式的解析估算，**误差 ±30% 量级**；真实值应在测试库建表后以 `pg_total_relation_size` 复核（属实施期验证项，不是已验证结论）。

## B4. 结论：哪些窗口一天能跑完 / 必须多日 / 与日常任务的冲突

| 窗口 | 动作数 | 占 50k 停止线 | 节流下界耗时 | #208 节奏外推 | 一天能否跑完 |
|---|---|---|---|---|---|
| 周线全市场 2012→2026-12-21 | 5,228 | 10.5% | 41 min | **8.9 h** | **能**（需 ~9 h 连续串行窗口；节流下限仅 41 min） |
| 60 分钟全市场 2015→2026-12-21 | 31,358 | 62.7% | 4.1 h | **53.6 h** | **不能**：额度够、**墙钟不够** → 必须 ≥2.2 天连续，按 20 h/日有效窗口 **需 3 天**，靠 manifest `--resume` 断点（`qfq_backfill.py:1200-1255`） |
| 单票 60 分钟（refresh） | 6 | — | 2.8 s | 36.9 s | 能（183 自然日测试窗上限 `qfq_backfill.py:1103` 对单票 60 分钟够用：183 日 × 4 = 732 根 → 1 页） |

**共享 5 万预算 & 并发冲突点**
1. **额度侧冲突极小**：`morning` 的 baostock 成本是「1 次全市场一把抓 raw + 1 次全市场事件查询（+可能的翻页）+ 尾行指数」量级 ≈ 个位数到十几动作（`baostock_api.py:198-217`、`tools_morning.py:43-83`），`close` 完全不碰 baostock。即使与 60 分钟回填同日，31,358 + ~15 ≈ 31,373 仍在 45,000 警告线之下 → **纯额度不是瓶颈**。
2. **真正的冲突是单租约串行 + 明文禁令**：`AGENTS.md`「大回填不得与 morning/close/daily 并发」+ `BaostockLease` 单实例锁（`baostock_adapter.py:180`、`baostock_lease.py`）。跑 60 分钟回填当天必须停 `morning`（或把回填排在 morning 之后），这是**排期冲突，不是额度冲突**。
3. **自然日重置语义**：预算按 Asia/Shanghai 自然日重置（`baostock_lease.py:46-47`、`CONTEXT.md:341`）。60 分钟拆 3 天时，**必须按自然日切分并在每日额度重置后继续**；跨零点连续跑会让「当日总额度」语义与断点归属变得不可解释（建议每天 `--max-runtime-seconds` 显式封口，`qfq_backfill.py:1186-1189` 生产强制要求）。
4. **按 3 天切分后每日动作 ≈ 10,450**（= 31,358/3），占 45,000 警告线 23% → 与 morning 的个位数动作**无额度竞争**，唯一约束仍是「不得并发」。
5. **周线若改走「逐票周线请求」而非「日线 raw 聚合」**：动作 5,228，比日线全市场增量（一把抓，日线每日约 1–2 动作）贵 ~3 个数量级/年（每年 243 天 × 1 = 243 → 周线回填一次性 5,228，可接受）；**但日常周线增量若逐票刷新，每周 5,226 动作 = 45,000 警告线的 11.6%/周**，必须走「日线 raw 聚合 → 周线」或「每票一次、周为单位」的显式设计（这是设计分支点，需在 spec 里定）。
6. **60 分钟日常增量重估**：若每日 5,226 票 × 4 根逐票请求 = 5,226 动作/日（占停止线 10.5%），可负担但需 5,226 × ~6 s ≈ 8.7 h/日串行——**与 morning 抢同一租约窗口**，因此 60 分钟日常增量在工程上比历史回填更棘手（历史回填是一次性 3 天，日常是每交易日 8.7 h）。若改为「不落 60 分钟原始、由日线派生」则完全避开此问题——**建议把「60 分钟是否做日常增量」列为 spec 待决项**。

---

## 附：本次未能验证 / 必须留作"待验证"的项
1. baostock 周线 / 60 分钟的实际字段集（尤其周线是否含 `tradestatus/isST`、`turn` 口径；60 分钟是否含 `preclose`）——**未调用上游，禁止假设**；需 1 只样本真实探针（`baostock_adapter.py:23-27` 现役日线字段串为参照）。
2. 60 分钟可用起点是否真为 2015-01-01（客户端默认值 `contants.py:123` 不等于服务端可用起点）；周线可用起点。
3. 60 分钟/周线是否同样 2000 行/页（`baostock_api.py:595` 运行期读 `per_page_count`，理论自适应，但需实测确认服务端不换页大小）。
4. `frequency=60` 的字段里 `time` 格式（`HHMMSSsss` 或 `HH:MM:SS`）与排序语义 → 直接决定 `HASH_FIELDS` 的 bar 键设计。
5. #208 的 6.15 s/页是否可外推到 60 分钟（样本是 20 只日线、2.2 页/股，属**当轮样本，不得外推为长期容量**，`docs/qfq-cli-design.md:238`）。
6. 存储字节估算（未连库，`psql` 不可用）。
