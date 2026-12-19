"""领域错误契约（issue #241）。

单个数据源抓取失败的类型与故障分类，是 CLI 与 MCP 共用的业务契约。
"""


class FetchError(RuntimeError):
    """单个数据源抓取失败（库未安装、网络错误、接口报错、代码不支持等）。

    kind 为显式故障分类（三态契约，ADR 0007）："unsupported" 表示该源按设计
    不支持此能力（如 baostock 无全市场快照），不算抓取故障；缺省 None 由
    fetch_failure_kind 沿异常链自动判定。
    """

    def __init__(self, msg: str, *, kind: str | None = None):
        self.kind = kind
        self.source_meta: dict | None = None
        super().__init__(msg)

# 连接级故障（ADR 0007）：请求未获得任何 HTTP 响应——连接重置、TLS 后空响应、
# 超时、DNS/建连失败。按异常类名鸭子类型判定，不 import requests/urllib3（可选依赖）；
# 覆盖标准库、http.client、requests、urllib3 的对应类名。
_CONNECTION_ERROR_NAMES = frozenset(
    {
        # 标准库 / socket
        "ConnectionError",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "ConnectionRefusedError",
        "TimeoutError",
        "timeout",
        "gaierror",
        # http.client
        "RemoteDisconnected",
        "IncompleteRead",
        "BadStatusLine",
        # urllib（issue #112 腾讯薄封装）：URLError 表示请求未拿到响应
        # （DNS/连接重置/TLS 断连/超时），HTTPError 是其子类但类名不同，
        # 已收到状态码的失败仍归 other
        "URLError",
        # requests / urllib3
        "ConnectTimeout",
        "ReadTimeout",
        "ConnectTimeoutError",
        "ReadTimeoutError",
        "MaxRetryError",
        "NewConnectionError",
        "NameResolutionError",
        "ProtocolError",
        "ChunkedEncodingError",
        "SSLError",
    }
)


def iter_exception_chain(exc: BaseException):
    """沿 __cause__/__context__ 链迭代异常（按 id 去重，防环）。"""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def fetch_failure_kind(exc: BaseException) -> str:
    """抓取失败分类：unsupported / connection / other（ADR 0007 判定内核）。

    显式 kind（FetchError.kind）优先；否则沿 __cause__/__context__ 链按类名
    判定连接级故障（请求未获得任何 HTTP 响应）；收到响应后的失败（含 4xx/5xx、
    解析错误）归 other。
    """
    for want_connection in (False, True):
        for cur in iter_exception_chain(exc):
            if want_connection:
                if type(cur).__name__ in _CONNECTION_ERROR_NAMES:
                    return "connection"
            elif isinstance(cur, FetchError) and cur.kind is not None:
                return cur.kind
    return "other"
