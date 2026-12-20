"""#283：lhb_yyb_* 旧索引名收口迁移的幂等性（027_lhb_yyb_legacy_index_names.sql）。

prod 现库留着改名前的 `idx_lhb_yyb_{capital,most}_date`，迁移真源 / 空库快照是
`..._fetch_date`。迁移把旧名幂等收口到真源名：真源名不存在则改名，已存在（每轮
`ensure_schema` 都会按 007 先建出真源名）则丢弃旧名这一重复索引。不改任何数据行。
"""

import psycopg2

from qstock_cli.ddl import ensure_schema


LEGACY = ("idx_lhb_yyb_capital_date", "idx_lhb_yyb_most_date")
TARGET = ("idx_lhb_yyb_capital_fetch_date", "idx_lhb_yyb_most_fetch_date")


def _index_names(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        )
        return {row[0] for row in cur.fetchall()}


def test_legacy_yyb_index_names_are_normalised_idempotently(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        names = _index_names(conn)
        assert set(TARGET) <= names and not (set(LEGACY) & names)

        # 模拟 prod 现库：真源名换成旧名（两个索引都造出来 → 走改名分支）
        with conn.cursor() as cur:
            cur.execute("DROP INDEX public.idx_lhb_yyb_capital_fetch_date")
            cur.execute(
                "CREATE INDEX idx_lhb_yyb_capital_date ON public.lhb_yyb_capital (fetch_date)"
            )
            cur.execute("DROP INDEX public.idx_lhb_yyb_most_fetch_date")
            cur.execute(
                "CREATE INDEX idx_lhb_yyb_most_date ON public.lhb_yyb_most (fetch_date)"
            )
        conn.commit()
        assert set(LEGACY) <= _index_names(conn)

        ensure_schema(conn)
        names = _index_names(conn)
        assert set(TARGET) <= names and not (set(LEGACY) & names)

        # 重复执行不再变化（no-op），也不再产生重复索引
        ensure_schema(conn)
        assert _index_names(conn) == names
    finally:
        conn.close()


def test_legacy_duplicate_index_is_dropped_when_target_already_exists(pg_test) -> None:
    conn = psycopg2.connect(pg_test)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE INDEX idx_lhb_yyb_capital_date ON public.lhb_yyb_capital (fetch_date)"
            )
        conn.commit()

        ensure_schema(conn)
        names = _index_names(conn)
        assert "idx_lhb_yyb_capital_fetch_date" in names
        assert "idx_lhb_yyb_capital_date" not in names
    finally:
        conn.close()
