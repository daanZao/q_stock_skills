-- 个股公告列表（issue #329，Spec #309 簇 D D1'/§5.3，拍板 D3）：只落同花顺官方 fuyao
-- `GET /api/news/notice/list` 的公告**列表元数据 + 原文链接**。
-- 上游形状（2026-12-20 探针实测，单端点单票 2 次请求样本）：`thscode` 必填；`items[]` 8 字段
-- `seq/guid/title/time/date/type/pc_url/note_type`（**item 里没有 `thscode`、也没有逐条 `ctime`**）；
-- `data` 另有 `next_ctime`（向下翻页入参，科学计数法 epoch 秒字符串）、`total`（参考值，
-- 实测同票随 `ctime` 变化 919→914，**不可当精确计数、不许算页数或家数**）、`types`、`is_classify`。
-- 不请求、不落库：`news/notice/detail` 的 `summary.items[]` 与
-- `monthly_report_interpretation.findings[].blocks[].content_html` 是上游生成解读（O4），
-- D5 已拍不落库；不做公告全文 NLP / 事件抽取 / 公告→事件库映射。
-- 覆盖边界（写进契约）：重点池按票查询、**池外公司的公告本表没有**；`thscode` 必填使全市场
-- 采集不可行（5,500 只 = 5,500 请求/日）。
--
-- 本迁移一并建三张表（同一票的自洽单元）：
--   stock_notice         公告列表元数据（业务键 `(thscode, seq)`；`guid` 辅助唯一键）
--   stock_notice_cursor  每票游标（增量水位；无游标不许全量重翻）
--   stock_notice_pool    重点池快照（每次运行落一份可复算的 code 列表，按 `pool_date` 整日替换）
--
-- 字段口径：上游 8 字段里 7 个逐字入列（`seq`/`guid`/`title`/`pc_url`/`type`/`note_type` +
-- 必填入参 `thscode`），`date` → `notice_date`（原值 `yyyy-mm-dd`）、`time` → `publish_time`
-- （上游 `time` 是 epoch 秒的科学计数法字符串，换算成 timestamptz；同值 epoch 秒原值另存
-- `publish_ts` double precision，作游标水位比较与审计）；无源列一律 NULL 不伪造。
-- `source` 唯一承载源 `fuyao`。
-- 承载：写 `qstock-scheduler stock-notice [--date D] [--limit N]`（tools_notice.fetch_stock_notice →
-- repository.replace_stock_notice_pool_day / upsert_stock_notice_rows /
-- upsert_stock_notice_cursor）；台账 section `stock_notice`（`collection_log.trade_date`
-- 记 `pool_date`）。本轮不加 MCP 工具（ADR 0022 固定工具数）→ 只 CLI 可查。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS stock_notice_pool; DROP TABLE IF EXISTS stock_notice_cursor;
--       DROP TABLE IF EXISTS stock_notice;
CREATE TABLE IF NOT EXISTS stock_notice (
    id           bigserial PRIMARY KEY,
    thscode      text NOT NULL,         -- 上游查询入参原值（如 600519.SH）
    seq          text NOT NULL,         -- 上游公告序号原串（不转整数）
    guid         text,                  -- 上游 guid（辅助唯一键；缺失为 NULL）
    title        text,                  -- 上游 title 原值
    notice_date  text,                  -- 上游 date 原值（yyyy-mm-dd，上海自然日）
    publish_time timestamptz,           -- 上游 time（epoch 秒）换算的绝对时刻
    publish_ts   double precision,      -- 同值 epoch 秒原值（游标水位比较 + 审计）
    pc_url       text,                  -- 上游 pc_url 原文链接
    type         text,                  -- 上游 type 原值（实测 null）
    note_type    text,                  -- 上游 note_type 原值（公告类型编码）
    source       text NOT NULL DEFAULT 'fuyao',
    created_at   timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT stock_notice_business_key UNIQUE (thscode, seq),
    CONSTRAINT stock_notice_guid_key UNIQUE (guid)
);
CREATE INDEX IF NOT EXISTS idx_stock_notice_thscode ON stock_notice (thscode);
CREATE INDEX IF NOT EXISTS idx_stock_notice_date ON stock_notice (notice_date);
CREATE INDEX IF NOT EXISTS idx_stock_notice_publish
    ON stock_notice (thscode, publish_ts DESC);

-- 每票游标：上游响应**没有逐条 `ctime`**（2026-12-20 探针），`ctime` 只是分页入参
-- （`data.next_ctime` = 向下翻更早一页的入参）。因此增量水位取「该票已见最新公告的
-- `time`」：`watermark_ts` = 已落库公告 `publish_ts` 的最大值（epoch 秒浮点，原值不取整，
-- 否则同秒新公告会被误判已知）；`last_ctime` 存最近一次响应的 `next_ctime` 原串仅审计
-- （不作增量水位）。**没有游标（`watermark_ts IS NULL`）不许全量重翻**：该票只取最新一页。
CREATE TABLE IF NOT EXISTS stock_notice_cursor (
    thscode         text PRIMARY KEY,
    watermark_ts    double precision,   -- 增量水位：已见最新公告的 time 原值（epoch 秒）
    last_ctime      text,               -- 最近一次响应的 data.next_ctime 原串（审计）
    last_status     text,               -- 最近一次该票结果（ok）
    last_rows       integer,            -- 最近一次该票新写入行数
    last_fetched_at timestamptz NOT NULL DEFAULT now()
);

-- 重点池快照：当日 `zt_pool`（三池）∪ 当日 `hot_pool` 快照 ∪ 当日 `lhb_basic` ∪
-- 当日成交额前 75（`stock_daily_qfq` 单日 `amount` 降序，沿用 daily-review #294 口径）。
-- 每次运行按 `pool_date` 整日 DELETE+INSERT 落**完整定义**的 code 列表（`--limit` 只截断
-- 实际请求的票、不改池定义），让「为什么只采这些」可复算可查；`sources` 标签固定顺序
-- `zt_pool`/`hot_pool`/`lhb_basic`/`amount_top75`，`amount_rank` 为成交额名次（1..75）。
CREATE TABLE IF NOT EXISTS stock_notice_pool (
    id          bigserial PRIMARY KEY,
    pool_date   text NOT NULL,          -- 池计算目标交易日 yyyymmdd（CLI --date 或当日）
    stock_code  text NOT NULL,          -- 6 位代码
    thscode     text NOT NULL,          -- 上游查询入参形态（<6 位>.<SH|SZ|BJ>）
    sources     text NOT NULL,          -- 池来源标签，逗号分隔（固定顺序）
    amount_rank integer,                -- 来自当日成交额前 75 时的名次（1..75），否则 NULL
    created_at  timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT stock_notice_pool_date_code_key UNIQUE (pool_date, stock_code)
);
CREATE INDEX IF NOT EXISTS idx_stock_notice_pool_date ON stock_notice_pool (pool_date);
CREATE INDEX IF NOT EXISTS idx_stock_notice_pool_code ON stock_notice_pool (stock_code);
