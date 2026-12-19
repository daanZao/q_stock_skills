"""上游值 → JSON 安全值（透传的序列化步骤，issue #241/#242）。"""


def json_safe(value):
    """上游值 → JSON 安全值（透传的序列化步骤，不改键名与语义）。

    NaN/NaT/Inf → None；numpy 标量 → Python 标量；日期时间 → ISO 字符串；
    dict/list 递归。不 import pandas/numpy（可选依赖），全部鸭子类型判定。
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    item = getattr(value, "item", None)  # numpy 标量
    if callable(item):
        try:
            return json_safe(item())
        except Exception:  # noqa: BLE001 - 序列化失败按 None 处理
            return None
    iso = getattr(value, "isoformat", None)  # date/datetime/Timestamp
    if callable(iso):
        try:
            return iso()
        except Exception:  # noqa: BLE001 - NaT 等不支持 isoformat
            return None
    return str(value)
