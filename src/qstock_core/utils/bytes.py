"""JSON 体量预算截断（issue #241）。

纯函数：给定行列表与字节上限，返回不超限的最大前缀，不触网、不落库。
"""

import json


# 工具响应的 JSON 体量预算（契约 ≤50KB）：query_collection_log 与
# query_board_data(sw_industry_class) 共用同一上限，超限从尾部截断
MAX_JSON_BYTES = 50 * 1024

def truncate_rows_to_bytes(
    rows: list[dict], max_bytes: int = MAX_JSON_BYTES
) -> tuple[list[dict], bool]:
    """按 JSON 体量上限截断行列表，返回 (保留行, 是否截断)。

    保留"序列化体量不超过 max_bytes 的最大前缀"（调用方按稳定顺序给出行，
    截断只丢尾部）；二分查找前缀长度，避免逐行 pop + 重序列化在万行级结果
    上的 O(n²) 代价（#256 全量成分字典查询需要）。query_collection_log 与
    query_board_data(sw_industry_class) 共用同一预算口径。
    """
    if len(json.dumps(rows, ensure_ascii=False).encode()) <= max_bytes:
        return rows, False
    low, high = 0, len(rows)
    while low < high:
        mid = (low + high + 1) // 2
        if len(json.dumps(rows[:mid], ensure_ascii=False).encode()) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    return rows[:low], True
