"""妙想 fake 客户端（issue #442）：按问句内 `名称(代码)` 提取实体并生成响应；零网络。"""

from __future__ import annotations

import re

from qstock_core.runtime.mx_client import MXError

_ENTITY_CODE_RE = re.compile(r"\((\d{6})\)")


def codes_in_query(query: str) -> list[str]:
    return list(dict.fromkeys(_ENTITY_CODE_RE.findall(query)))


class RoutingMxClient:
    """记录问句并按 responder(query, codes) 返回 body 或抛异常的 fake MX 客户端。"""

    def __init__(self, responder):
        self._responder = responder
        self.calls: list[str] = []
        self.batch_codes: list[list[str]] = []

    def query(self, tool_query: str) -> dict:
        self.calls.append(tool_query)
        codes = codes_in_query(tool_query)
        self.batch_codes.append(codes)
        return self._responder(tool_query, codes)


def connection_error(message: str = "conn reset") -> MXError:
    exc = MXError(f"MX 传输错误：{message}")
    exc.__cause__ = ConnectionResetError(message)
    return exc


def upstream_code_error(code: int, message: str = "quota") -> dict:
    return {"success": False, "status": 0, "code": code, "message": message, "data": None}
