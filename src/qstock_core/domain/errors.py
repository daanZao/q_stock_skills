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
