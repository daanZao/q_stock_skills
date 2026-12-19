"""MCP 侧唯一的 PG 写入面：`conclusions` 与 `news_items`（issue #242，ADR 0022）。

CLI 负责全部市场数据、派生结果、台账与 DDL 写入；`qstock_mcp` 只保留两条
指定写例外（#236 Q1–Q19 决策）：

- `conclusions`：`save_conclusion` 按业务键 (subject_type, subject_code,
  trade_date, conclusion_type) upsert（docs/adr/0003，issue #7），payload 为
  任意 JSON，server 不校验结构。
- `news_items`：`mx_search` 搜索成功即按业务键 (news_code, subject_type,
  subject_code) 幂等 upsert（issue #24/T2）。

其他市场表一律只读（`qstock_core.read_model`）；市场写实现仍在
`qstock_cli.repository`，本模块不 import 它，两者互不依赖。
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from psycopg2.extras import Json, execute_values

from qstock_core.read_model.repository import NEWS_COLS

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- 结论存储（issue #7）

# 业务唯一键 (subject_type, subject_code, trade_date, conclusion_type) 在 schema 层
# 钉死（sql/008_conclusions.sql，docs/adr/0003）；payload 结构 server 不校验。
# inserted/updated 判定用 CTE 预查业务键（语句级快照），不用 xmax 内部列。
_UPSERT_CONCLUSION_SQL = """
WITH prior AS (
    SELECT 1 FROM conclusions
    WHERE subject_type = %s AND subject_code = %s
      AND trade_date = %s AND conclusion_type = %s
), write AS (
    INSERT INTO conclusions (subject_type, subject_code, trade_date, conclusion_type, payload)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (subject_type, subject_code, trade_date, conclusion_type) DO UPDATE SET
        payload = EXCLUDED.payload,
        updated_at = CURRENT_TIMESTAMP
)
SELECT EXISTS (SELECT 1 FROM prior)
"""


def upsert_conclusion(
    conn,
    subject_type: str,
    subject_code: str,
    trade_date: str,
    conclusion_type: str,
    payload: Any,
) -> str:
    """按业务键 upsert 一条结论；返回 "inserted" 或 "updated"。"""
    key = (subject_type, subject_code, trade_date, conclusion_type)
    with conn.cursor() as cur:
        cur.execute(_UPSERT_CONCLUSION_SQL, key + key + (Json(payload),))
        existed = cur.fetchone()[0]
    conn.commit()
    return "updated" if existed else "inserted"


# ---------------------------------------------------------------- 资讯条目（issue #24/T2）


_UPSERT_NEWS_SQL = """
INSERT INTO news_items ({cols}, fetched_at)
VALUES %s
ON CONFLICT (news_code, subject_type, subject_code) DO UPDATE SET
    information_type = EXCLUDED.information_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    publish_time = EXCLUDED.publish_time,
    source = EXCLUDED.source,
    url = EXCLUDED.url,
    author = EXCLUDED.author,
    ins_name = EXCLUDED.ins_name,
    rating = EXCLUDED.rating,
    raw = EXCLUDED.raw,
    fetched_at = now()
""".format(cols=", ".join(NEWS_COLS))

# 上游 date 字段实测为 "2026-08-28 19:22:00"；容忍常见变体，解析失败跳过该条
_NEWS_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")
# 上游时间为东八区（A 股资讯语境，无夏令时）；naive 写 timestamptz 会按会话时区解释
_NEWS_TZ = timezone(timedelta(hours=8))


def _parse_publish_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    for fmt in _NEWS_DATE_FORMATS:
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=_NEWS_TZ)
        except ValueError:
            continue
    return None


def _fallback_news_code(title: Any, date: Any) -> str | None:
    """上游缺条目 id 时的业务键兜底：标题 + 发布时间复合（ticket #24）。"""
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(date, str) or not date.strip():
        return None
    return f"fb:{title.strip()}|{date.strip()}"


def upsert_news_items(
    conn, subject_type: str, subject_code: str, items: list[dict]
) -> dict:
    """按业务键 upsert 一批资讯条目，返回 {"inserted", "updated", "skipped"} 计数。

    items 为上游 news-search 条目 dict（字段名为上游 camelCase）。可选字段
    缺失映射为 None；业务键取上游条目 id，缺失时用标题+发布时间复合兜底；
    date 解析失败、业务键兜底也凑不出、批内键重复的条目跳过并计入
    skipped（一行脏数据不拖垮整批）。
    """
    values = []
    seen: set = set()
    skipped = 0
    for item in items:
        publish_time = _parse_publish_time(item.get("date"))
        code = item.get("code") or _fallback_news_code(
            item.get("title"), item.get("date")
        )
        if not code or publish_time is None or code in seen:
            skipped += 1
            continue
        seen.add(code)
        values.append(
            [
                code,
                subject_type,
                subject_code,
                item.get("informationType"),
                item.get("title"),
                item.get("content"),
                publish_time,
                item.get("source"),
                item.get("jumpUrl"),
                item.get("author"),
                item.get("insName"),
                item.get("rating"),
                Json(item),
            ]
        )
    if not values:
        return {"inserted": 0, "updated": 0, "skipped": skipped}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT news_code FROM news_items"
            " WHERE subject_type = %s AND subject_code = %s AND news_code = ANY(%s)",
            (subject_type, subject_code, [v[0] for v in values]),
        )
        existing = {row[0] for row in cur.fetchall()}
        execute_values(
            cur,
            _UPSERT_NEWS_SQL,
            values,
            template="(" + ", ".join(["%s"] * len(NEWS_COLS)) + ", now())",
        )
    conn.commit()
    inserted = sum(1 for v in values if v[0] not in existing)
    return {"inserted": inserted, "updated": len(values) - inserted, "skipped": skipped}
