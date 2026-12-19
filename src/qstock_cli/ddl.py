"""schema DDL（只归 CLI，issue #241/#242）。

`ensure_schema` 幂等执行 `sql/*.sql` 全部 DDL，由 CLI 初始化/迁移路径调用；
MCP 不执行 DDL、不隐式建表。连接不在这里——用 `qstock_core.runtime.db.connect`。
"""

from importlib import resources


def ensure_schema(conn) -> list[str]:
    """幂等执行全部 DDL（sql/*.sql，按文件名排序），返回执行的文件名列表。"""
    sql_dir = resources.files("qstock_cli").joinpath("sql")
    applied = []
    with conn.cursor() as cur:
        for entry in sorted(sql_dir.iterdir(), key=lambda e: e.name):
            if entry.name.endswith(".sql"):
                cur.execute(entry.read_text(encoding="utf-8"))
                applied.append(entry.name)
    conn.commit()
    return applied
