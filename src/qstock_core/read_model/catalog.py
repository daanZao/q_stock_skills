"""数据库目录只读查询（issue #241）。

只发 SELECT，不建表、不改表、不提交事务。
"""


def list_tables(conn) -> list[str]:
    """列出 public schema 下的现役表名。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )
        return [row[0] for row in cur.fetchall()]
