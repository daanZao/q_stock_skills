-- 异动监控（issue #330，Spec #309 D4）：同花顺官方 fuyao
-- `GET /api/a-share/special-data/abnormal-monitor-list` 两端点 `state=current`
-- （当前在监）/ `state=history`（历史在监；实测 2026-12-20 取到 757 条、26 页翻到最后）。
-- 口径：**交易所认定 + 平台归类 = O1/O3 混合**——「某票自某日起进入异动监控期」是
-- 交易所公开认定的异动事实（O1），`monitor_type`/`monitor_label` 的归类码与标签文本是
-- 平台（同花顺）口径（O3）；故两列**逐字原样落库、不二次分类、不改写上游标签语义**
-- （实测 `monitor_label` 恒「严重异动」、`monitor_type` 取 1/2；其它取值原样保留）。
-- 日期轴：`monitor_start_date` = `start_date_ms` 按 `Asia/Shanghai` 折算的 `yyyymmdd`
-- （**业务键**：缺失/非法则整轮拒绝，不伪造）；`end_date` = `end_date_ms` 同法折算，
-- 上游 `null` → NULL 不补造。同日可有多段监控区间，故 `end_date` 不在键内。
-- 业务键 `(thscode, monitor_start_date, monitor_type)`：同一票可有多段监控区间，同一区间
-- 也可同时有两个 `monitor_type`（实测 `688066.SH` 20261127 同时有 type=1 与 type=2）。
-- `thscode` 上游原值（带交易所后缀，实测还含转债如 `123270.SZ`）——**不剥后缀、不换算成
-- `stock_code`**；上游 `thscode`/`name` 为 `null` 时原样 NULL **不补造**（此时该行不受唯一
-- 约束保护：PostgreSQL 唯一约束把 NULL 视为互不相等；实测 770 行 0 例）。
-- 承载：写 `qstock-scheduler abnormal-monitor [--state current|history]`
-- （`tools_abnormal` → `repository.upsert_abnormal_monitor_rows`：按业务键 upsert，
-- **不删除任何行**——异动监控记录是「当时能取到的记录」，上游撤下不等于从未发生）；
-- 台账 section `abnormal_monitor`（`collection_log.trade_date` 记**抓取日**上海自然日：
-- 本表无交易日轴列）。MCP 暂无查询面（ADR 0022 固定 13 工具）。
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不重复迁移。
-- 回滚：DROP TABLE IF EXISTS abnormal_monitor;
CREATE TABLE IF NOT EXISTS abnormal_monitor (
    id                  bigserial PRIMARY KEY,
    thscode             text,                -- 上游原值（含交易所后缀；可空，不补造）
    stock_name          text,                -- 上游 name 原值（可空，不补造）
    monitor_start_date  text NOT NULL,       -- yyyymmdd，start_date_ms → Asia/Shanghai
    end_date            text,                -- yyyymmdd，end_date_ms 折算；上游 null → NULL
    monitor_type        integer NOT NULL,    -- 上游 monitor_type 原始业务类型码（不二次分类）
    monitor_label       text,                -- 上游 monitor_label 原值（不改写标签语义）
    source              text NOT NULL DEFAULT 'fuyao',
    created_at          timestamp DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT abnormal_monitor_key
        UNIQUE (thscode, monitor_start_date, monitor_type)
);
CREATE INDEX IF NOT EXISTS idx_abnormal_monitor_thscode ON abnormal_monitor (thscode);
CREATE INDEX IF NOT EXISTS idx_abnormal_monitor_start ON abnormal_monitor (monitor_start_date);
CREATE INDEX IF NOT EXISTS idx_abnormal_monitor_end ON abnormal_monitor (end_date);
