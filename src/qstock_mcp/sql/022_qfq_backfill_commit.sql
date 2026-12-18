-- qfq 初始化运行的提交台账（issue #211，spec #206，ADR 0021）。
-- 承载：qfq-backfill 的 committing 断点判据及 #223 direct-restore；#226 qfq-mixed-import 仅留历史台账。每股票一行，与 stock_daily_qfq
-- 的窗口替换同事务写入；write-before=target 的内容幂等场景靠本表区分
-- “已提交但本地标记缺失”和“未提交”。
-- 读方：qfq-backfill resume/恢复矩阵、历史 #226 混合窗口查询/重锚隔离判据、#223 direct-export/restore 信任链及 #253 恢复基线的已验证提交水位互证。
-- collection_log 仍是 append-only 审计，不承担断点判据。
CREATE TABLE IF NOT EXISTS qfq_backfill_commit (
    run_id       text NOT NULL,
    stock_code   text NOT NULL,
    target_hash  text NOT NULL,
    pre_hash     text,
    window_start text,
    window_end   text,
    rows         integer NOT NULL,
    first_date   text NOT NULL,
    last_date    text NOT NULL,
    anchor_date  text,
    committed_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, stock_code)
);

CREATE INDEX IF NOT EXISTS idx_qfq_backfill_commit_stock
    ON qfq_backfill_commit (stock_code);

-- 已存在的台账补列（新表由上面的 CREATE 带上；旧行 window 为 NULL）。
ALTER TABLE qfq_backfill_commit ADD COLUMN IF NOT EXISTS window_start text;
ALTER TABLE qfq_backfill_commit ADD COLUMN IF NOT EXISTS window_end text;

-- #226：混合响应整窗无 qfq 锚，允许台账 anchor_date 为空。
ALTER TABLE qfq_backfill_commit ALTER COLUMN anchor_date DROP NOT NULL;
